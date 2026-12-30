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
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
"""Unit tests for cm-gitlab configuration, secret redaction, and WIF setup."""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import stat
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from codemender import log_format
from launcher import base as launcher_base
from launcher import cache as launcher_cache
from repohost import models
from repohost.gitlab import __main__ as gitlab_main
from repohost.gitlab import checkout as gitlab_checkout
from repohost.gitlab import repo_host as gitlab_repo_host
from repohost.gitlab import runner
from repohost.gitlab import store as gitlab_store
from repohost.gitlab import test_gitlab_helpers as gitlab_helpers

_SAMPLE_OIDC_TOKEN = gitlab_helpers.SAMPLE_OIDC_TOKEN
_SAMPLE_GITLAB_TOKEN = gitlab_helpers.SAMPLE_GITLAB_TOKEN
_SAMPLE_JOB_TOKEN = gitlab_helpers.SAMPLE_JOB_TOKEN
_SAMPLE_PROVIDER = gitlab_helpers.SAMPLE_PROVIDER
_NON_NUMERIC_PROVIDER = (
    "projects/not-a-number/locations/global/"
    "workloadIdentityPools/cm-pool/providers/cm-prov"
)
_REGIONAL_PROVIDER = (
    "projects/123456789012/locations/us-central1/"
    "workloadIdentityPools/cm-pool/providers/cm-prov"
)
_SAMPLE_SA = gitlab_helpers.SAMPLE_SERVICE_ACCOUNT
_REQUIRED_KEYS = (
    "GCP_PROJECT_ID",
    "GCP_WIF_PROVIDER",
    "GCP_SERVICE_ACCOUNT",
    "CODEMENDER_GCS_TRANSIT_BUCKET",
    "CODEMENDER_CLOUD_RUN_JOB_NAME",
    "CODEMENDER_GCP_REGION",
    "GCP_OIDC_TOKEN",
)
_valid_env = gitlab_helpers.valid_env
_run_cli = gitlab_helpers.run_cli
_IsolatedEnvironTestCase = gitlab_helpers.IsolatedEnvironTestCase


class TestGitLabRunnerConfigValidation(_IsolatedEnvironTestCase):
  """Tests for required, rejected, and optional environment variables."""

  def test_missing_required_variables_exit_one_naming_variable(self) -> None:
    for key in _REQUIRED_KEYS:
      with self.subTest(missing=key):
        env = _valid_env()
        del env[key]
        code, stdout, stderr = _run_cli(["find"], env)
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn(key, stderr)
        self.assertNotIn(_SAMPLE_OIDC_TOKEN, stderr)
        self.assertNotIn(_SAMPLE_GITLAB_TOKEN, stderr)
        self.assertNotIn(_SAMPLE_JOB_TOKEN, stderr)

  def test_reports_all_missing_required_variables_together(self) -> None:
    code, _, stderr = _run_cli(["find"], {})
    self.assertEqual(code, 1)
    for key in _REQUIRED_KEYS:
      self.assertIn(key, stderr)

  def test_invalid_required_variables_exit_one_without_leaking_tokens(
      self,
  ) -> None:
    cases = (
        ("GCP_PROJECT_ID", "Bad_Project"),
        ("GCP_PROJECT_ID", "short"),
        ("GCP_WIF_PROVIDER", f"https://iam.googleapis.com/{_SAMPLE_PROVIDER}"),
        ("GCP_WIF_PROVIDER", f"//iam.googleapis.com/{_SAMPLE_PROVIDER}"),
        ("GCP_WIF_PROVIDER", _NON_NUMERIC_PROVIDER),
        ("GCP_WIF_PROVIDER", _REGIONAL_PROVIDER),
        ("GCP_SERVICE_ACCOUNT", "user@example.com"),
        (
            "GCP_SERVICE_ACCOUNT",
            "cm-caller@my-proj.example.org.iam.gserviceaccount.com",
        ),
        ("CODEMENDER_GCS_TRANSIT_BUCKET", "gs://cm-transit-bucket-01"),
        ("CODEMENDER_GCS_TRANSIT_BUCKET", "cm-transit-bucket-01/subpath"),
        ("CODEMENDER_GCS_TRANSIT_BUCKET", ".tmp.bucket"),
        ("CODEMENDER_CLOUD_RUN_JOB_NAME", "projects/p/jobs/j"),
        ("CODEMENDER_CLOUD_RUN_JOB_NAME", "-leading-dash"),
        ("CODEMENDER_CLOUD_RUN_JOB_NAME", "trailing-dash-"),
        ("CODEMENDER_CLOUD_RUN_JOB_NAME", "Upper_Case"),
        ("CODEMENDER_CLOUD_RUN_JOB_NAME", "1starts-with-digit"),
        ("CODEMENDER_GCP_REGION", "global"),
        ("CODEMENDER_GCP_REGION", "GLOBAL"),
        ("GCP_OIDC_TOKEN", "token with spaces"),
    )
    for key, bad_value in cases:
      with self.subTest(key=key, bad_value=bad_value):
        env = _valid_env(**{key: bad_value})
        code, stdout, stderr = _run_cli(["find"], env)
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn(key, stderr)
        self.assertNotIn(_SAMPLE_OIDC_TOKEN, stderr)
        self.assertNotIn(_SAMPLE_GITLAB_TOKEN, stderr)

  def test_rejected_backend_and_sandbox_variables_exit_one(self) -> None:
    cases = (
        ("CODEMENDER_BACKEND", "local"),
        ("CODEMENDER_BACKEND", "cloudrun"),
        ("CODEMENDER_SANDBOX_MODE", "off"),
        ("CODEMENDER_SANDBOX_NETWORK", ""),
    )
    for key, value in cases:
      with self.subTest(key=key, value=value):
        code, stdout, stderr = _run_cli(["find"], _valid_env(**{key: value}))
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn(key, stderr)

  def test_optional_variable_defaults_and_overrides(self) -> None:
    base = _valid_env()
    del base["CODEMENDER_GITLAB_TOKEN"]
    del base["CI_JOB_TOKEN"]
    cfg = runner.GitLabRunnerConfig.from_env(base)
    self.assertEqual(cfg.gitlab_token, "")
    self.assertEqual(cfg.log_level, "info")
    self.assertFalse(cfg.fail_on_findings)
    self.assertTrue(cfg.fix_enabled)
    self.assertEqual(cfg.max_workers, 4)

    for blank in ("", "   "):
      with self.subTest(blank_log_level=blank):
        blank_level = runner.GitLabRunnerConfig.from_env(
            _valid_env(CODEMENDER_LOG_LEVEL=blank)
        )
        self.assertEqual(blank_level.log_level, "info")

    for crit in ("critical", " CRITICAL \n"):
      with self.subTest(critical_log_level=crit):
        crit_level = runner.GitLabRunnerConfig.from_env(
            _valid_env(CODEMENDER_LOG_LEVEL=crit)
        )
        self.assertEqual(crit_level.log_level, "error")

    custom = runner.GitLabRunnerConfig.from_env(
        _valid_env(
            CODEMENDER_LOG_LEVEL="WARNING",
            CODEMENDER_FAIL_ON_FINDINGS="true",
            CODEMENDER_FIX_ENABLED="0",
            CODEMENDER_MAX_WORKERS="8",
        )
    )
    self.assertEqual(custom.log_level, "warning")
    self.assertTrue(custom.fail_on_findings)
    self.assertFalse(custom.fix_enabled)
    self.assertEqual(custom.max_workers, 8)

  def test_invalid_optional_variables_exit_one(self) -> None:
    env_cases = (
        ("CODEMENDER_GITLAB_TOKEN", "bad token"),
        ("CODEMENDER_LOG_LEVEL", "trace"),
        ("CODEMENDER_LOG_LEVEL", "info\x00"),
        ("CODEMENDER_FAIL_ON_FINDINGS", "fasle"),
        ("CODEMENDER_FIX_ENABLED", "maybe"),
        ("CODEMENDER_MAX_WORKERS", "0"),
        ("CODEMENDER_MAX_WORKERS", "-3"),
        ("CODEMENDER_MAX_WORKERS", "four"),
    )
    for key, bad_value in env_cases:
      with self.subTest(key=key, bad_value=bad_value):
        code, _, stderr = _run_cli(["find"], _valid_env(**{key: bad_value}))
        self.assertEqual(code, 1)
        self.assertIn(key, stderr)


class TestSecretReprAndDispatch(_IsolatedEnvironTestCase):
  """Tests for config `repr` redaction, read-only `from_env`, and CLI dispatch."""

  def test_config_repr_hides_tokens_and_from_env_is_read_only(self) -> None:
    mutable_ok = _valid_env()
    cfg = runner.GitLabRunnerConfig.from_env(mutable_ok)
    self.assertNotIn(_SAMPLE_OIDC_TOKEN, repr(cfg))
    self.assertNotIn(_SAMPLE_GITLAB_TOKEN, repr(cfg))
    for key in ("GCP_OIDC_TOKEN", "CODEMENDER_GITLAB_TOKEN", "CI_JOB_TOKEN"):
      self.assertIn(key, mutable_ok)

    readonly_ok = types.MappingProxyType(_valid_env())
    readonly_cfg = runner.GitLabRunnerConfig.from_env(readonly_ok)
    self.assertEqual(readonly_cfg.gcp_oidc_token, _SAMPLE_OIDC_TOKEN)

    mutable_bad = _valid_env(GCP_PROJECT_ID="BAD")
    with self.assertRaises(runner.GitLabConfigError):
      runner.GitLabRunnerConfig.from_env(mutable_bad)
    for key in ("GCP_OIDC_TOKEN", "CODEMENDER_GITLAB_TOKEN", "CI_JOB_TOKEN"):
      self.assertIn(key, mutable_bad)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0004
  def test_unsupported_subcommand_defaults_to_error(self) -> None:
    with mock.patch.object(
        gitlab_main,
        "_parse_subcommand",
        return_value="unknown",
    ):
      code, stdout, stderr = _run_cli(["unknown"], _valid_env())
    self.assertEqual(code, 1)
    self.assertEqual(stdout, "")
    self.assertIn("Unsupported cm-gitlab subcommand", stderr)


class TestSetupWifCredentials(_IsolatedEnvironTestCase):
  """Tests for in-process WIF credential staging, isolation, and cleanup."""

  def test_writes_0600_files_in_0700_dir_outside_workspace_and_cleans_up(
      self,
  ) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    os.environ["GOOGLE_CLOUD_PROJECT"] = "prior-project"
    os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
    os.environ.pop("CLOUDSDK_CORE_PROJECT", None)

    with tempfile.TemporaryDirectory() as workspace_str:
      workspace = Path(workspace_str)
      with runner.setup_wif_credentials(
          cfg, workspace_dir=workspace
      ) as adc_path:
        temp_dir = adc_path.parent
        token_file = temp_dir / "oidc_token.jwt"
        self.assertFalse(temp_dir.resolve().is_relative_to(workspace.resolve()))
        self.assertEqual(stat.S_IMODE(temp_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(adc_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)
        self.assertEqual(
            token_file.read_text(encoding="utf-8"), _SAMPLE_OIDC_TOKEN
        )
        self.assertEqual(
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"], str(adc_path)
        )
        self.assertEqual(os.environ["GOOGLE_CLOUD_PROJECT"], cfg.gcp_project_id)
        self.assertEqual(
            os.environ["CLOUDSDK_CORE_PROJECT"], cfg.gcp_project_id
        )

      self.assertFalse(adc_path.exists())
      self.assertFalse(temp_dir.exists())
      self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", os.environ)
      self.assertEqual(os.environ["GOOGLE_CLOUD_PROJECT"], "prior-project")
      self.assertNotIn("CLOUDSDK_CORE_PROJECT", os.environ)

  def test_adc_json_matches_google_external_account_contract(self) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    with (
        tempfile.TemporaryDirectory() as workspace_str,
        runner.setup_wif_credentials(
            cfg, workspace_dir=Path(workspace_str)
        ) as adc_path,
    ):
      payload = json.loads(adc_path.read_text(encoding="utf-8"))
      token_path = adc_path.parent / "oidc_token.jwt"
      self.assertEqual(
          payload,
          {
              "type": "external_account",
              "audience": f"//iam.googleapis.com/{_SAMPLE_PROVIDER}",
              "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
              "token_url": "https://sts.googleapis.com/v1/token",
              "credential_source": {
                  "file": str(token_path),
                  "format": {"type": "text"},
              },
              "service_account_impersonation_url": (
                  "https://iamcredentials.googleapis.com/v1/projects/-/"
                  f"serviceAccounts/{_SAMPLE_SA}:generateAccessToken"
              ),
          },
      )

  def test_rejects_tmpdir_inside_or_symlinked_into_workspace(self) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    with tempfile.TemporaryDirectory() as outer_str:
      outer = Path(outer_str)
      workspace = outer / "ci-project"
      nested_inside = workspace / "tmp" / "nested"
      nested_inside.mkdir(parents=True)
      symlink_tmp = outer / "symlink-tmp"
      symlink_tmp.symlink_to(workspace / "tmp")
      symlink_child = symlink_tmp / "nested"

      prior_tempdir = tempfile.tempdir
      self.addCleanup(setattr, tempfile, "tempdir", prior_tempdir)
      # Test a repo subfolder, a direct symlink into the repo, and a path whose
      # parent directory is a symlink into the repo.
      for bad_tmp in (workspace / "tmp", symlink_tmp, symlink_child):
        with self.subTest(tmpdir=str(bad_tmp)):
          # Reset Python's cached temp dir to prove we never probe `bad_tmp`.
          tempfile.tempdir = None
          os.environ["CI_PROJECT_DIR"] = str(workspace)
          os.environ["TMPDIR"] = str(bad_tmp)
          with runner.setup_wif_credentials(cfg) as adc_path:
            self.assertFalse(
                adc_path.resolve().is_relative_to(workspace.resolve())
            )
            self.assertFalse(
                Path(os.environ["TMPDIR"])
                .resolve()
                .is_relative_to(workspace.resolve())
            )
          # Confirm zero probe or credential files were created inside the repo.
          self.assertEqual(list((workspace / "tmp").iterdir()), [nested_inside])

  def test_accepts_symlinked_tmpdir_pointing_outside_workspace(self) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    with tempfile.TemporaryDirectory() as outer_str:
      outer = Path(outer_str)
      workspace = outer / "ci-project"
      real_tmp = outer / "private-tmp"
      symlink_tmp = outer / "tmp-link"
      workspace.mkdir()
      real_tmp.mkdir()
      symlink_tmp.symlink_to(real_tmp)
      with runner.setup_wif_credentials(
          cfg, workspace_dir=workspace, env={"TMPDIR": str(symlink_tmp)}
      ) as adc_path:
        self.assertTrue(adc_path.is_relative_to(real_tmp.resolve()))
        self.assertEqual(os.environ["TMPDIR"], str(real_tmp.resolve()))

  def test_raises_when_no_outside_workspace_temp_dir_exists(self) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    with (
        self.assertRaises(runner.GitLabConfigError),
        runner.setup_wif_credentials(cfg, workspace_dir=Path("/")),
    ):
      pass

  def test_warns_and_ignores_preexisting_gac_without_leaking_value(
      self,
  ) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    secret_path = "/secret-keys/preexisting-sa-key-999.json"
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = secret_path

    with (
        tempfile.TemporaryDirectory() as workspace_str,
        self.assertLogs(runner.logger, level="WARNING") as captured,
        runner.setup_wif_credentials(
            cfg, workspace_dir=Path(workspace_str)
        ) as adc_path,
    ):
      self.assertEqual(
          os.environ["GOOGLE_APPLICATION_CREDENTIALS"],
          str(adc_path),
      )
    joined_logs = "\n".join(captured.output)
    self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", joined_logs)
    self.assertNotIn(secret_path, joined_logs)
    self.assertEqual(os.environ["GOOGLE_APPLICATION_CREDENTIALS"], secret_path)

    with (
        tempfile.TemporaryDirectory() as workspace_str,
        self.assertNoLogs(runner.logger, level="WARNING"),
        runner.setup_wif_credentials(
            cfg, workspace_dir=Path(workspace_str), env={}
        ),
    ):
      pass

  def test_cleans_up_files_and_restores_env_on_exception(self) -> None:
    cfg = runner.GitLabRunnerConfig.from_env(_valid_env())
    os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
    captured_adc: Path | None = None
    with (
        tempfile.TemporaryDirectory() as workspace_str,
        self.assertRaises(RuntimeError),
        runner.setup_wif_credentials(
            cfg, workspace_dir=Path(workspace_str)
        ) as adc_path,
    ):
      captured_adc = adc_path
      raise RuntimeError("boom")

    self.assertIsNotNone(captured_adc)
    assert captured_adc is not None
    self.assertFalse(captured_adc.exists())
    self.assertFalse(captured_adc.parent.exists())
    self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", os.environ)

  def test_fails_closed_without_oidc_token_even_with_gac_key_file(self) -> None:
    with tempfile.TemporaryDirectory() as tmp_str:
      key_file = Path(tmp_str) / "sa-key.json"
      key_file.write_text('{"type": "service_account"}', encoding="utf-8")
      env = _valid_env(GOOGLE_APPLICATION_CREDENTIALS=str(key_file))
      del env["GCP_OIDC_TOKEN"]
      code, stdout, stderr = _run_cli(["find"], env)
      self.assertEqual(code, 1)
      self.assertEqual(stdout, "")
      self.assertIn("GCP_OIDC_TOKEN", stderr)
      self.assertNotIn(str(key_file), stderr)
      self.assertTrue(key_file.is_file())


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0004
class TestCmGitLabCliEntrypoint(_IsolatedEnvironTestCase):
  """Tests for `repohost.gitlab.__main__.main` subcommands."""

  def test_entrypoint_disables_gce_metadata_check_on_import(self) -> None:
    os.environ["NO_GCE_CHECK"] = "false"
    importlib.reload(gitlab_main)
    self.assertEqual(os.environ.get("NO_GCE_CHECK"), "true")

  def test_cli_command_parsing_and_unknown_flags_exit_one(self) -> None:
    for subcommand in ("find", "verify"):
      with self.subTest(help_subcommand=subcommand):
        code, stdout, stderr = _run_cli([subcommand, "--help"], {})
        self.assertEqual((code, stdout), (0, ""))
        self.assertIn(subcommand, stderr)

    for bad_argv in (
        ["unknown-cmd"],
        ["find", "--extra"],
        ["verify", "--findings", "all"],
    ):
      with self.subTest(argv=bad_argv):
        code, stdout, _ = _run_cli(bad_argv, _valid_env())
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
  def test_error_messages_stay_visible_and_actionable(self) -> None:
    _, _, multi_error = _run_cli(["find"], {})
    self.assertIn("\n  - ", multi_error)
    self.assertIn("id_tokens", multi_error)
    self.assertRegex(
        multi_error,
        r"(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z "
        r"\[ERROR\] repohost\.gitlab cm-gitlab configuration error:",
    )

    critical_env = _valid_env(CODEMENDER_LOG_LEVEL="critical")
    self.assertEqual(
        runner.GitLabRunnerConfig.from_env(critical_env).log_level, "error"
    )
    with (
        mock.patch.object(runner, "setup_wif_credentials"),
        mock.patch.object(
            gitlab_main,
            "_prepare_host_and_checkout",
            side_effect=models.RepoHostError("post-config MR lookup failed"),
        ),
    ):
      code, _, critical_stderr = _run_cli(["find"], critical_env)
    self.assertEqual(code, 1)
    self.assertRegex(
        critical_stderr,
        r"(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z "
        r"\[ERROR\] repohost\.gitlab cm-gitlab: post-config MR lookup failed$",
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
  def test_debug_log_level_scopes_debug_and_restores_levels(self) -> None:
    initial_snapshot = log_format.snapshot_log_levels()
    self.addCleanup(log_format.restore_log_levels, initial_snapshot)

    logging.getLogger().setLevel(logging.WARNING)
    logging.getLogger("repohost").setLevel(logging.ERROR)
    logging.getLogger("launcher").setLevel(logging.NOTSET)
    sentinel_snapshot = log_format.snapshot_log_levels()

    observed_levels: list[tuple[int, dict[str, int]]] = []

    def _emit_logs(
        _config: runner.GitLabRunnerConfig,
        _env: object,
        *,
        should_fail: bool,
    ) -> int:
      observed_levels.append(log_format.snapshot_log_levels())
      logging.getLogger("repohost.gitlab").debug("package debug visible")
      logging.getLogger("thirdparty.noise").debug("thirdparty debug hidden")
      logging.getLogger("thirdparty.noise").info("thirdparty info visible")
      if should_fail:
        raise RuntimeError("boom")
      return 0

    for should_fail, expected_code in ((False, 0), (True, 1)):
      with self.subTest(should_fail=should_fail):
        observed_levels.clear()
        with mock.patch.object(
            gitlab_main,
            "_run_find_command",
            side_effect=lambda cfg, env, fail=should_fail: _emit_logs(
                cfg, env, should_fail=fail
            ),
        ):
          code, stdout, stderr = _run_cli(
              ["find"], _valid_env(CODEMENDER_LOG_LEVEL="debug")
          )
        self.assertEqual((code, stdout), (expected_code, ""))
        self.assertEqual(
            observed_levels,
            [
                (
                    logging.INFO,
                    {
                        name: logging.DEBUG
                        for name in log_format.PACKAGE_LOGGERS
                    },
                )
            ],
        )
        self.assertRegex(
            stderr,
            r"(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z "
            r"\[DEBUG\] repohost\.gitlab package debug visible$",
        )
        self.assertNotIn("thirdparty debug hidden", stderr)
        self.assertRegex(
            stderr,
            r"(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z "
            r"\[INFO\] thirdparty\.noise thirdparty info visible$",
        )
        self.assertEqual(log_format.snapshot_log_levels(), sentinel_snapshot)


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
class TestCmGitLabVerifyCommand(_IsolatedEnvironTestCase):
  """Behavioral tests for `cm-gitlab verify` two-phase gating and setup."""

  @staticmethod
  def _eligible_thread(finding_id: str = "finding-001") -> models.Comment:
    return models.Comment(
        comment_id="1001",
        finding_id=finding_id,
        body=f"<!-- codemender-finding:{finding_id} -->\nPatch",
    )

  @staticmethod
  def _fake_host(
      *,
      is_fork: bool = False,
      live_head_sha: str | None = None,
      threads: list[models.Comment] | None = None,
  ) -> mock.MagicMock:
    head_sha = "1" * 40
    host = mock.MagicMock(spec=gitlab_repo_host.GitLabRepoHost)
    host.get_change_context.return_value = models.ChangeContext(
        repo_id="group/project",
        change_id="19",
        base_sha="0" * 40,
        head_sha=head_sha,
        base_ref="main",
        head_ref="feat/demo",
        is_fork=is_fork,
    )
    host.get_live_head_sha.return_value = live_head_sha or head_sha
    host.list_verify_threads.return_value = (
        [] if threads is None else list(threads)
    )
    return host

  def test_verify_fork_env_exits_zero_before_secret_validation(self) -> None:
    fork_env_without_secrets = {
        "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "200",
        "CI_MERGE_REQUEST_PROJECT_ID": "100",
        "CI_PROJECT_ID": "200",
        "CI_MERGE_REQUEST_IID": "19",
    }
    with (
        mock.patch.object(
            gitlab_repo_host, "GitLabRepoHost"
        ) as mock_host_class,
        mock.patch.object(runner, "setup_wif_credentials") as mock_wif,
    ):
      code, stdout, stderr = _run_cli(["verify"], fork_env_without_secrets)

    self.assertEqual((code, stdout), (0, ""))
    self.assertIn("fork merge requests are not supported", stderr)
    mock_host_class.assert_not_called()
    mock_wif.assert_not_called()

  def test_verify_reports_missing_gitlab_token_with_other_config_errors(
      self,
  ) -> None:
    env = _valid_env()
    del env["CODEMENDER_GITLAB_TOKEN"]
    del env["GCP_PROJECT_ID"]
    with (
        mock.patch.object(
            gitlab_repo_host, "GitLabRepoHost"
        ) as mock_host_class,
        mock.patch.object(runner, "setup_wif_credentials") as mock_wif,
    ):
      code, stdout, stderr = _run_cli(["verify"], env)

    self.assertEqual((code, stdout), (1, ""))
    self.assertIn("GCP_PROJECT_ID", stderr)
    self.assertIn("CODEMENDER_GITLAB_TOKEN", stderr)
    self.assertIn("Reporter", stderr)
    self.assertIn("api", stderr)
    self.assertIn("Masked", stderr)
    mock_host_class.assert_not_called()
    mock_wif.assert_not_called()

  def test_verify_phase1_gating_exits_before_wif(self) -> None:
    fork_host = self._fake_host(
        is_fork=True, threads=[self._eligible_thread()]
    )
    stale_host = self._fake_host(
        live_head_sha="9" * 40, threads=[self._eligible_thread()]
    )
    empty_host = self._fake_host(threads=[])
    error_host = self._fake_host()
    error_host.list_verify_threads.side_effect = models.RepoHostAuthError(
        "401 unauthorized"
    )
    phase1_cases: tuple[tuple[str, mock.MagicMock, int, str], ...] = (
        ("fork", fork_host, 0, "fork merge requests are not supported"),
        ("stale_head", stale_host, 0, "latest pipeline"),
        ("zero_threads", empty_host, 0, "No eligible verification threads found"),
        ("phase1_auth_error", error_host, 1, "401 unauthorized"),
    )
    for label, host, expected_code, expected_message in phase1_cases:
      with (
          self.subTest(phase1_case=label),
          mock.patch.object(
              gitlab_repo_host, "GitLabRepoHost", return_value=host
          ),
          mock.patch.object(runner, "setup_wif_credentials") as mock_wif,
          mock.patch.object(
              gitlab_main, "_open_scan_resources"
          ) as mock_resources,
      ):
        code, stdout, stderr = _run_cli(["verify"], _valid_env())

        self.assertEqual((code, stdout), (expected_code, ""))
        self.assertIn(expected_message, stderr)
        mock_wif.assert_not_called()
        mock_resources.assert_not_called()
        if label == "fork":
          host.get_live_head_sha.assert_not_called()
        if label in ("fork", "stale_head"):
          host.list_verify_threads.assert_not_called()

  @staticmethod
  def _make_wif_capturer(observed_adc: list[Path]):
    real_setup_wif = runner.setup_wif_credentials

    @contextlib.contextmanager
    def _capture_wif(*args, **kwargs):
      with real_setup_wif(*args, **kwargs) as adc_path:
        observed_adc.append(adc_path)
        yield adc_path

    return _capture_wif

  def test_verify_wif_setup_failure_exits_one_without_replies(self) -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
      env = _valid_env(CI_PROJECT_DIR=temp_dir)
      host = self._fake_host(threads=[self._eligible_thread("finding-001")])
      with (
          mock.patch.object(
              gitlab_repo_host, "GitLabRepoHost", return_value=host
          ),
          mock.patch.object(
              runner,
              "setup_wif_credentials",
              side_effect=runner.GitLabConfigError("bad wif"),
          ),
      ):
        code, _, stderr = _run_cli(["verify"], env)

    self.assertEqual(code, 1)
    self.assertIn("bad wif", stderr)
    host.reply_to_comment.assert_not_called()

  def test_verify_post_wif_setup_failures_clean_wif_without_replies(
      self,
  ) -> None:
    job_url = "https://gitlab.example.com/group/project/-/jobs/77"
    setup_cases: tuple[
        tuple[str, object, str, BaseException, str], ...
    ] = (
        (
            "checkout_error",
            gitlab_checkout,
            "prepare_gitlab_mr_checkout",
            models.RepoHostError("bad checkout"),
            "bad checkout",
        ),
        (
            "cache_error",
            gitlab_main,
            "_open_scan_resources",
            launcher_cache.ArtifactCacheError("bucket denied"),
            "CODEMENDER_GCS_TRANSIT_BUCKET",
        ),
        (
            "launcher_error",
            gitlab_main,
            "_open_scan_resources",
            launcher_base.LauncherError("job missing"),
            "CODEMENDER_CLOUD_RUN_JOB_NAME",
        ),
        (
            "artifact_store_error",
            gitlab_store,
            "GitLabArtifactStore",
            RuntimeError("store boom"),
            "Unexpected error in cm-gitlab.",
        ),
        (
            "keyboard_interrupt",
            gitlab_checkout,
            "prepare_gitlab_mr_checkout",
            KeyboardInterrupt(),
            "cancelled by signal",
        ),
    )
    for (
        label,
        target_module,
        attribute_name,
        raised_error,
        expected_stderr,
    ) in setup_cases:
      with (
          self.subTest(setup_failure=label),
          tempfile.TemporaryDirectory() as temp_dir,
          contextlib.ExitStack() as stack,
      ):
        env = _valid_env(CI_PROJECT_DIR=temp_dir, CI_JOB_URL=job_url)
        threads = [
            self._eligible_thread("finding-001"),
            models.Comment(
                comment_id="1002",
                finding_id="finding-002",
                body="<!-- codemender-finding:finding-002 -->\nPatch",
            ),
        ]
        host = self._fake_host(threads=threads)
        observed_adc: list[Path] = []
        stack.enter_context(
            mock.patch.object(
                gitlab_repo_host, "GitLabRepoHost", return_value=host
            )
        )
        stack.enter_context(
            mock.patch.object(
                runner,
                "setup_wif_credentials",
                side_effect=self._make_wif_capturer(observed_adc),
            )
        )
        if target_module is not gitlab_checkout:
          stack.enter_context(
              mock.patch.object(
                  gitlab_checkout, "prepare_gitlab_mr_checkout"
              )
          )
        if target_module is gitlab_store:
          stack.enter_context(
              mock.patch.object(
                  gitlab_main,
                  "_open_scan_resources",
                  return_value=mock.MagicMock(),
              )
          )
        stack.enter_context(
            mock.patch.object(
                target_module, attribute_name, side_effect=raised_error
            )
        )
        code, _, stderr = _run_cli(["verify"], env)

        self.assertEqual(code, 1)
        self.assertIn(expected_stderr, stderr)
        for secret in (
            _SAMPLE_GITLAB_TOKEN,
            _SAMPLE_OIDC_TOKEN,
            _SAMPLE_JOB_TOKEN,
        ):
          self.assertNotIn(secret, stderr)
        host.reply_to_comment.assert_not_called()
        self.assertTrue(observed_adc)
        self.assertFalse(observed_adc[0].exists())


if __name__ == "__main__":
  unittest.main()
