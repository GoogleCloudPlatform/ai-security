# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0008
"""CLI entrypoint and composition root for `cm-gitlab`.

Parses CLI flags, stages short-lived WIF credentials, constructs concrete
GitLab/Cloud Run collaborators, and maps all errors to exit code `1` on
`stderr`.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator, Mapping, Sequence
import contextlib
import logging
import os
from pathlib import Path
import sys

# Disable GCE metadata probing before any Google Cloud SDK can be imported.
os.environ["NO_GCE_CHECK"] = "true"

from launcher import base as launcher_base  # noqa: E402
from launcher import cache as launcher_cache  # noqa: E402
from repohost import models  # noqa: E402
from repohost import workflow  # noqa: E402
from repohost.gitlab import checkout as gitlab_checkout  # noqa: E402
from repohost.gitlab import gitlab_workflow  # noqa: E402
from repohost.gitlab import repo_host as gitlab_repo_host  # noqa: E402
from repohost.gitlab import runner  # noqa: E402
from repohost.gitlab import store as gitlab_store  # noqa: E402

logger = logging.getLogger("repohost.gitlab")


def _parse_subcommand(args: Sequence[str] | None = None) -> str:
  """Parses the `cm-gitlab` CLI subcommand (`find` or `verify`)."""
  parser = argparse.ArgumentParser(
      prog="cm-gitlab",
      description="CodeMender GitLab CI Cloud Run orchestrator.",
  )
  subparsers = parser.add_subparsers(dest="subcommand", required=True)
  subparsers.add_parser(
      "find", help="Scan merge request diff and stage SARIF/fixes."
  )
  subparsers.add_parser(
      "verify", help="Verify findings from the latest merge request scan."
  )
  parsed = parser.parse_args(args)
  return str(parsed.subcommand)


@contextlib.contextmanager
def _stderr_log_handler() -> Iterator[None]:
  """Attaches a `sys.stderr` handler to the root logger during `main()`."""
  root_logger = logging.getLogger()
  previous_level = root_logger.level
  handler = logging.StreamHandler(sys.stderr)
  handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
  root_logger.addHandler(handler)
  root_logger.setLevel(logging.INFO)
  try:
    yield
  finally:
    root_logger.removeHandler(handler)
    root_logger.setLevel(previous_level)


def _apply_log_level(config: runner.GitLabRunnerConfig) -> None:
  """Sets the root log level while keeping ERROR diagnostics visible."""
  configured_level = getattr(logging, config.log_level.upper(), logging.INFO)
  # Keep ERROR logs visible even if `CODEMENDER_LOG_LEVEL=critical`.
  logging.getLogger().setLevel(min(configured_level, logging.ERROR))


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0008
def _open_scan_resources(
    config: runner.GitLabRunnerConfig,
    *,
    change_context: models.ChangeContext,
    env: Mapping[str, str],
) -> tuple[launcher_base.Launcher, launcher_cache.ArtifactCache]:
  """Opens the deterministic GCS cache and builds `CloudRunLauncher`."""
  project_id = env.get("CI_PROJECT_ID", "").strip()
  if not project_id:
    raise runner.GitLabConfigError(
        "Missing CI_PROJECT_ID (set automatically inside a GitLab CI job) "
        "required to build the GCS transit cache URI."
    )
  # Use numeric CI_PROJECT_ID with the shared URI helper so nested GitLab
  # subgroups stay a single safe segment without custom URI formatting.
  cache_uri = launcher_cache.build_gcs_cache_uri(
      config.gcs_transit_bucket,
      "gitlab",
      project_id,
      change_context.head_sha,
      pr_number=int(change_context.change_id),
  )
  scan_cache = launcher_cache.open_artifact_cache(
      cache_uri,
      project=config.gcp_project_id,
  )
  launcher = workflow.create_cloudrun_launcher(
      project=config.gcp_project_id,
      bucket=config.gcs_transit_bucket,
      job_name=config.cloud_run_job_name,
      region=config.gcp_region,
      cache=scan_cache,
      log_level=config.log_level,
      max_parallel=config.max_workers,
  )
  return launcher, scan_cache


def _prepare_host_and_checkout(
    config: runner.GitLabRunnerConfig,
    workspace_dir: Path,
    env: Mapping[str, str],
) -> tuple[gitlab_repo_host.GitLabRepoHost, models.ChangeContext]:
  """Builds `GitLabRepoHost`, rejects fork MRs, and detaches HEAD at source."""
  host = gitlab_repo_host.GitLabRepoHost(
      token=config.gitlab_token,
      env=env,
  )
  change_context = host.get_change_context()
  # Reject fork MRs and detach HEAD at the source commit before opening GCS
  # caches or dispatching Cloud Run work.
  gitlab_checkout.prepare_gitlab_mr_checkout(
      workspace_dir, change_context=change_context
  )
  return host, change_context


def _run_find_command(
    config: runner.GitLabRunnerConfig,
    env: Mapping[str, str],
) -> int:
  """Sets up WIF auth, MR checkout, and Cloud Run clients, then runs `find`."""
  workspace_dir = runner.resolve_workspace_dir(None, env)

  # Trap signals and stage WIF credentials outside the checkout so Google Cloud
  # calls (including cancellation) have ADC and temp files are always deleted.
  with (
      workflow.stop_on_signal(),
      runner.setup_wif_credentials(
          config, workspace_dir=workspace_dir, env=env
      ),
  ):
    host, change_context = _prepare_host_and_checkout(
        config, workspace_dir, env
    )
    launcher, scan_cache = _open_scan_resources(
        config, change_context=change_context, env=env
    )
    return gitlab_workflow.run_find(
        config,
        host=host,
        launcher=launcher,
        scan_cache=scan_cache,
        workspace_dir=workspace_dir,
    )


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
def _discover_verify_work(
    config: runner.GitLabRunnerConfig,
    env: Mapping[str, str],
) -> (
    tuple[
        gitlab_repo_host.GitLabRepoHost,
        models.ChangeContext,
        list[models.Comment],
    ]
    | None
):
  """Finds eligible verify threads after checking fork and live-head status."""
  host = gitlab_repo_host.GitLabRepoHost(token=config.gitlab_token, env=env)
  change_context = host.get_change_context()
  if change_context.is_fork:
    logger.info(
        "Skipping verification for merge request !%s: fork merge requests"
        " are not supported (or project IDs could not be verified).",
        change_context.change_id,
    )
    return None

  live_head_sha = host.get_live_head_sha()
  if live_head_sha.lower() != change_context.head_sha.lower():
    logger.info(
        "Skipping verification for merge request !%s: pipeline commit %s"
        " is behind current merge request head %s. Re-run codemender-verify"
        " from the latest pipeline.",
        change_context.change_id,
        change_context.head_sha,
        live_head_sha,
    )
    return None

  eligible_threads = host.list_verify_threads()
  if not eligible_threads:
    logger.info(
        "No eligible verification threads found on merge request !%s.",
        change_context.change_id,
    )
    return None

  return host, change_context, eligible_threads


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
def _run_verify_command(
    config: runner.GitLabRunnerConfig,
    env: Mapping[str, str],
) -> int:
  """Discovers eligible verify threads, stages WIF, and runs verification."""
  discovered = _discover_verify_work(config, env)
  if discovered is None:
    return 0
  host, change_context, eligible_threads = discovered

  workspace_dir = runner.resolve_workspace_dir(None, env)
  job_url = env.get("CI_JOB_URL", "").strip()

  with (
      workflow.stop_on_signal(),
      runner.setup_wif_credentials(
          config, workspace_dir=workspace_dir, env=env
      ),
  ):
    gitlab_checkout.prepare_gitlab_mr_checkout(
        workspace_dir, change_context=change_context
    )
    launcher, scan_cache = _open_scan_resources(
        config, change_context=change_context, env=env
    )
    artifact_store = gitlab_store.GitLabArtifactStore(
        gitlab_token=config.gitlab_token, env=env
    )
    return gitlab_workflow.run_verify(
        config,
        host=host,
        launcher=launcher,
        scan_cache=scan_cache,
        artifact_store=artifact_store,
        threads=eligible_threads,
        workspace_dir=workspace_dir,
        job_url=job_url,
    )


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
  """Runs `cm-gitlab` and maps all failures to exit code `1` on `stderr`.

  Args:
    argv: Optional CLI argument list; defaults to `sys.argv[1:]` when `None`.
    env: Optional environment mapping; defaults to `os.environ` when `None`.

  Returns:
    Process exit code (`0` on success or `--help`, `1` on any failure).

  Raises:
    This entrypoint catches all expected and unexpected exceptions and converts
    them into diagnostic `stderr` logs with exit code `1`.
  """
  with contextlib.redirect_stdout(sys.stderr), _stderr_log_handler():
    active_env: Mapping[str, str] = os.environ if env is None else env
    try:
      subcommand = _parse_subcommand(argv)

      # Exit cleanly on fork MRs before validating upstream cloud secrets,
      # which are intentionally absent in fork pipelines.
      if (
          subcommand == "verify"
          and gitlab_repo_host.is_fork_from_env(active_env) is True
      ):
        merge_request_iid = active_env.get("CI_MERGE_REQUEST_IID", "").strip()
        logger.info(
            "Skipping verification for merge request !%s: fork merge requests"
            " are not supported.",
            merge_request_iid or "unknown",
        )
        return 0

      config = runner.GitLabRunnerConfig.from_env(
          active_env, require_gitlab_token=(subcommand == "verify")
      )
      _apply_log_level(config)
      if subcommand == "find":
        return _run_find_command(config, active_env)
      if subcommand == "verify":
        return _run_verify_command(config, active_env)
      raise runner.GitLabConfigError(
          f"Unsupported cm-gitlab subcommand: {subcommand!r}"
      )
    except SystemExit as exc:
      # `argparse` raises SystemExit(0) on `--help` and non-zero on bad flags.
      return 0 if exc.code == 0 else 1
    except runner.GitLabConfigError as exc:
      logger.error("cm-gitlab configuration error: %s", exc)
      return 1
    except launcher_cache.ArtifactCacheError as exc:
      error_message = str(exc).rstrip(".")
      logger.error(
          "cm-gitlab transit cache error: %s. Check"
          " CODEMENDER_GCS_TRANSIT_BUCKET, GCP_PROJECT_ID, and"
          " GCP_SERVICE_ACCOUNT permissions.",
          error_message,
      )
      return 1
    except launcher_base.LauncherError as exc:
      error_message = str(exc).rstrip(".")
      logger.error(
          "cm-gitlab launcher error: %s. Check CODEMENDER_CLOUD_RUN_JOB_NAME,"
          " CODEMENDER_GCP_REGION, and GCP_SERVICE_ACCOUNT permissions.",
          error_message,
      )
      return 1
    except models.RepoHostError as exc:
      logger.error("cm-gitlab: %s", exc)
      return 1
    except KeyboardInterrupt:
      logger.error("cm-gitlab was cancelled by signal.")
      return 1
    except Exception:  # pylint: disable=broad-exception-caught
      logger.exception("Unexpected error in cm-gitlab.")
      return 1


if __name__ == "__main__":
  sys.exit(main())
