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

# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0008
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
"""Cloud Run `find` and `verify` workflow orchestration for `cm-gitlab`."""

from collections.abc import Callable, Sequence
import logging
from pathlib import Path

from artifactstore import base as artifactstore_base
from launcher import base as launcher_base
from launcher import cache as launcher_cache
from repohost import base as repohost_base
from repohost import formatting
from repohost import models
from repohost import workflow
from repohost.gitlab import runner

logger = logging.getLogger(__name__)

_GITLAB_VERIFY_RETRY_HINT = (
    "Reply with `@codemender verify` and re-run the codemender-verify job to"
    " retry."
)


def _evaluate_find_exit_code(
    config: runner.GitLabRunnerConfig,
    outcome: workflow.WorkflowFindOutcome,
) -> int:
  """Logs clear failure or findings-gate diagnostics and returns `0` or `1`."""
  if not outcome.ok:
    error_message = (outcome.error or "unknown error").rstrip(".")
    logger.error(
        "CodeMender scan failed: %s. Check the CI job log for worker details.",
        error_message,
    )
    return 1
  if (
      config.fail_on_findings
      and outcome.status == workflow.FindStatus.ACTIONABLE
  ):
    finding_count = len(outcome.findings) or len(outcome.finding_ids)
    logger.error(
        "CodeMender detected %d actionable security finding(s)"
        " (CODEMENDER_FAIL_ON_FINDINGS=true); remediate the finding(s) or set"
        " CODEMENDER_FAIL_ON_FINDINGS=false to report without failing the"
        " pipeline.",
        finding_count,
    )
    return 1
  return 0


def _build_find_workflow(
    config: runner.GitLabRunnerConfig,
    *,
    host: repohost_base.RepoHost,
    launcher: launcher_base.Launcher,
    workspace_dir: Path,
) -> workflow.Workflow:
  """Constructs `Workflow` configured for GitLab's MR scan and fix policy."""
  workflow_config = workflow.WorkflowConfig(
      workspace_dir,
      fix_enabled=config.fix_enabled,
      # GitLab gates merge requests via job exit code, never commit status.
      fail_on_findings=False,
      max_parallel=config.max_workers,
      best_effort_summary=True,
  )
  return workflow.Workflow(host, launcher, workflow_config)


def run_find(
    config: runner.GitLabRunnerConfig,
    *,
    host: repohost_base.RepoHost,
    launcher: launcher_base.Launcher,
    scan_cache: launcher_cache.ArtifactCache,
    workspace_dir: Path,
) -> int:
  """Runs an MR scan (and optional fixes) and exports job artifacts.

  Args:
    config: Validated `GitLabRunnerConfig` for gating, fixes, and workers.
    host: Repository host adapter for MR context, summary notes, and fixes.
    launcher: Cloud Run launcher executing the differential scan and fixes.
    scan_cache: Deterministic MR + commit transit cache for worker outputs.
    workspace_dir: Local repository checkout where job artifacts are exported.

  Returns:
    `0` when clean or `CODEMENDER_FAIL_ON_FINDINGS=false`; `1` on scan
    failure, cancellation, or actionable findings when gating is enabled.

  Raises:
    models.RepoHostError: If resolving merge request context fails before find.
  """
  scan_workflow = _build_find_workflow(
      config,
      host=host,
      launcher=launcher,
      workspace_dir=workspace_dir,
  )
  try:
    outcome = scan_workflow.run_find()
  except KeyboardInterrupt:
    logger.error("CodeMender scan was cancelled by signal before completion.")
    scan_workflow.cancel()
    return 1
  finally:
    # Resolve top-level workspace symlinks (such as /var -> /private/var) so the
    # symlink guard only rejects symlinks inside the checked-out repository.
    workflow.export_scan_artifacts(scan_cache, workspace_dir.resolve())

  return _evaluate_find_exit_code(config, outcome)


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
def _build_verify_reply_renderer(job_url: str = "") -> Callable[..., str]:
  """Builds a GitLab verify reply formatter with optional job log links.

  Args:
    job_url: Optional GitLab CI job URL appended as `[Pipeline job logs]`.

  Returns:
    Callable compatible with `Workflow(render_verify_reply=...)`.
  """
  formatted_link = formatting.format_cell_link("Pipeline job logs", job_url)
  job_link = (
      formatted_link
      if formatted_link.startswith("[Pipeline job logs](")
      else ""
  )

  def _render(
      finding_id: str,
      status: formatting.VerifyReplyStatus,
      reason: str | None = None,
  ) -> str:
    rendered = formatting.default_render_verify_reply(
        finding_id,
        status,
        reason=reason,
        retry_hint=_GITLAB_VERIFY_RETRY_HINT,
    )
    if job_link:
      return f"{rendered}\n\n{job_link}"
    return rendered

  return _render


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
def _evaluate_verify_exit_code(
    outcome: workflow.WorkflowBatchVerifyOutcome,
) -> int:
  """Logs batch verify status diagnostics and returns exit code `0` or `1`."""
  unposted_count = sum(
      1 for item in outcome.outcomes if not item.reply_posted
  )
  failed_count = sum(
      1 for item in outcome.outcomes if item.reply_posted and not item.ok
  )
  if outcome.cancelled:
    logger.error(
        "CodeMender verification was cancelled before completion. Reply with"
        " @codemender verify on unfinished threads and re-run the"
        " codemender-verify job to retry."
    )
  if unposted_count:
    logger.error(
        "CodeMender failed to post %d verification reply(ies) to GitLab."
        " Verify CODEMENDER_GITLAB_TOKEN has api scope and Reporter access,"
        " then re-run codemender-verify.",
        unposted_count,
    )
  if failed_count and outcome.fatal_error is None and not outcome.cancelled:
    logger.warning(
        "CodeMender verification failed for %d finding(s). Check the merge"
        " request threads for details.",
        failed_count,
    )
  if (
      outcome.fatal_error is not None
      or outcome.cancelled
      or unposted_count > 0
      or failed_count > 0
  ):
    return 1
  return 0


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
def run_verify(
    config: runner.GitLabRunnerConfig,
    *,
    host: repohost_base.RepoHost,
    launcher: launcher_base.Launcher,
    scan_cache: launcher_cache.ArtifactCache,
    artifact_store: artifactstore_base.ArtifactStore,
    threads: Sequence[models.Comment],
    workspace_dir: Path,
    job_url: str = "",
) -> int:
  """Runs on-demand batch verification for eligible MR finding threads.

  Args:
    config: Validated `GitLabRunnerConfig` for concurrency and timeouts.
    host: Repository host adapter for posting replies and summary updates.
    launcher: Cloud Run launcher executing finding verification tasks.
    scan_cache: Deterministic MR + commit transit cache for worker outputs.
    artifact_store: Artifact store hydrating `report.sarif` finding slices.
    threads: Authorized, deduplicated finding threads ready for verification.
    workspace_dir: Local repository checkout where `verified/` is exported.
    job_url: Optional GitLab CI job URL linked in verification replies.

  Returns:
    `0` when every selected finding posts a completed verdict, or `1` on
    any finding failure, unposted reply, batch failure, or cancellation
    (surfacing a non-blocking GitLab job warning).
  """
  workflow_config = workflow.WorkflowConfig(
      workspace_dir,
      fix_enabled=False,
      # GitLab gates merge requests via job exit code, never commit status.
      fail_on_findings=False,
      max_parallel=config.max_workers,
      best_effort_summary=True,
  )
  verify_workflow = workflow.Workflow(
      host=host,
      launcher=launcher,
      config=workflow_config,
      artifact_store=artifact_store,
      render_verify_reply=_build_verify_reply_renderer(job_url),
  )
  try:
    outcome = verify_workflow.run_verify_batch(threads)
  finally:
    # Resolve top-level workspace symlinks (such as /var -> /private/var) so the
    # symlink guard only rejects symlinks inside the checked-out repository.
    workflow.export_verify_artifacts(
        scan_cache,
        [thread.finding_id for thread in threads if thread.finding_id],
        workspace_dir.resolve(),
    )

  return _evaluate_verify_exit_code(outcome)
