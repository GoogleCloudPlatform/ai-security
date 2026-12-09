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

# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
"""Hermetic unit tests for Layer 2 & Layer 3 sandbox timeout budgets and precedence (`Timeouts` REQ-0002)."""

import ast
import importlib
import inspect
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parents[3]
for _pkg in ("artifactstore", "codemender", "launcher"):
  _pkg_src = str(_REPO_ROOT / "packages" / _pkg / "src")
  if _pkg_src not in sys.path:
    sys.path.insert(0, _pkg_src)

from codemender import timeouts as codemender_timeouts  # pylint: disable=g-import-not-at-top
from launcher import timeouts as launcher_timeouts  # pylint: disable=g-import-not-at-top
from launcher.base import (  # pylint: disable=g-import-not-at-top
    DEFAULT_FIND_TIMEOUT_SECONDS,
    DEFAULT_FIX_TIMEOUT_SECONDS,
    DEFAULT_VERIFY_TIMEOUT_SECONDS,
    LauncherConfig,
    LauncherError,
    ParallelTask,
)
from launcher.cache import (  # pylint: disable=g-import-not-at-top
    LocalArtifactCache,
    RunManifest,
)
from launcher.cloudrun import client as cloudrun_client_mod  # pylint: disable=g-import-not-at-top
from launcher.cloudrun import cloud_run as cloud_run_mod  # pylint: disable=g-import-not-at-top
from launcher.cloudrun.client import (  # pylint: disable=g-import-not-at-top
    CloudRunClient,
    CloudRunConfig,
    CloudRunTimeoutError,
)
from launcher.cloudrun.cloud_run import CloudRunLauncher  # pylint: disable=g-import-not-at-top
from launcher.local import local_docker as local_docker_mod  # pylint: disable=g-import-not-at-top
from launcher.local.local_docker import LocalDockerLauncher  # pylint: disable=g-import-not-at-top


def _parse_module_ast(module: object) -> ast.Module:
  source_path = inspect.getsourcefile(module)
  assert source_path is not None
  return ast.parse(
      Path(source_path).read_text(encoding="utf-8"), filename=source_path
  )


def _imported_module_names(tree: ast.Module) -> list[str]:
  imported: list[str] = []
  for node in ast.walk(tree):
    if isinstance(node, ast.Import):
      for alias in node.names:
        imported.append(alias.name)
    elif isinstance(node, ast.ImportFrom):
      base = node.module or ""
      imported.append(base)
      for alias in node.names:
        imported.append(f"{base}.{alias.name}" if base else alias.name)
  return imported


def _docker_subcommand(argv: list[str], image: str = "img:sha") -> str:
  return argv[argv.index(image) + 3]


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
class TestLauncherTimeoutConstantsAndMonotonicInvariants(unittest.TestCase):
  """Verifies Layer 2 & Layer 3 constants, strict monotonic ordering, and dynamic propagation."""

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_layer2_and_layer3_constants_and_monotonic_buffers(self):
    expected_ints = {
        "CONTAINER_OVERHEAD_BUFFER_SEC": 300,
        "FIND_DIFF_CONTAINER_TIMEOUT_SECONDS": 2100,
        "FIX_CONTAINER_TIMEOUT_SECONDS": 3300,
        "VERIFY_CONTAINER_TIMEOUT_SECONDS": 3300,
        "JOB_OVERHEAD_BUFFER_SEC": 300,
        "SANDBOX_JOB_TIMEOUT_SECONDS": 3600,
    }
    for name, expected_val in expected_ints.items():
      with self.subTest(constant=name):
        self.assertTrue(
            hasattr(launcher_timeouts, name),
            f"launcher.timeouts must export {name}",
        )
        actual = getattr(launcher_timeouts, name)
        self.assertIsInstance(actual, int)
        self.assertNotIsInstance(actual, bool)
        self.assertEqual(actual, expected_val)

    # Strict monotonic ordering: 0 < Layer 1 < Layer 2 < Layer 3 with >= 300s buffers.
    for cmd_label, l1_val, l2_val in (
        (
            "find-diff",
            codemender_timeouts.FIND_DIFF_TIMEOUT_SEC,
            launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
        ),
        (
            "fix",
            codemender_timeouts.FIX_TIMEOUT_SEC,
            launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS,
        ),
        (
            "verify",
            codemender_timeouts.VERIFY_TIMEOUT_SEC,
            launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS,
        ),
    ):
      with self.subTest(command=cmd_label):
        self.assertGreater(l1_val, 0.0)
        self.assertLess(l1_val, l2_val)
        self.assertGreaterEqual(
            l2_val - l1_val,
            launcher_timeouts.CONTAINER_OVERHEAD_BUFFER_SEC,
        )
        self.assertGreaterEqual(l2_val - l1_val, 300)

    max_layer2 = max(
        launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
        launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS,
        launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS,
    )
    self.assertLess(max_layer2, launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS)
    self.assertGreaterEqual(
        launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS - max_layer2,
        launcher_timeouts.JOB_OVERHEAD_BUFFER_SEC,
    )
    self.assertGreaterEqual(
        launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS - max_layer2, 300
    )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_default_container_timeout_mapping_and_fallback(self):
    self.assertEqual(
        launcher_timeouts.default_container_timeout("find-diff"), 2100
    )
    self.assertEqual(launcher_timeouts.default_container_timeout("fix"), 3300)
    self.assertEqual(
        launcher_timeouts.default_container_timeout("verify"), 3300
    )
    for other_cmd in ("version", "init", "unknown"):
      with self.subTest(command=other_cmd):
        self.assertEqual(
            launcher_timeouts.default_container_timeout(other_cmd), 3600
        )

    cfg = LauncherConfig()
    self.assertEqual(DEFAULT_FIND_TIMEOUT_SECONDS, 2100)
    self.assertEqual(DEFAULT_FIX_TIMEOUT_SECONDS, 3300)
    self.assertEqual(DEFAULT_VERIFY_TIMEOUT_SECONDS, 3300)
    self.assertEqual(cfg.find_timeout_seconds, 2100)
    self.assertEqual(cfg.fix_timeout_seconds, 3300)
    self.assertEqual(cfg.verify_timeout_seconds, 3300)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_package_boundary_purity_zero_workflow_or_repohost_symbols(self):
    self.assertFalse(hasattr(launcher_timeouts, "WORKFLOW_TIMEOUT_MINUTES"))
    for name in vars(launcher_timeouts):
      if not name.startswith("__"):
        self.assertNotIn("WORKFLOW", name.upper())
        self.assertNotIn("REPOHOST", name.upper())

    tree = _parse_module_ast(launcher_timeouts)
    imported = _imported_module_names(tree)
    self.assertTrue(
        any(
            m == "codemender.timeouts" or m.startswith("codemender.timeouts.")
            for m in imported
        ),
        "launcher.timeouts must derive ceilings from codemender.timeouts",
    )
    for mod_name in imported:
      self.assertFalse(
          mod_name == "repohost" or mod_name.startswith("repohost."),
          f"launcher.timeouts must remain repo-host-agnostic (imported {mod_name!r})",
      )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_dynamic_propagation_when_layer1_budgets_change(self):
    try:
      codemender_timeouts.FIND_DIFF_TIMEOUT_SEC = 2400.0
      codemender_timeouts.FIX_TIMEOUT_SEC = 3600.0
      codemender_timeouts.VERIFY_TIMEOUT_SEC = 4200.0
      importlib.reload(launcher_timeouts)

      self.assertEqual(
          launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS, 2700
      )
      self.assertEqual(launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS, 3900)
      self.assertEqual(
          launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS, 4500
      )
      self.assertEqual(launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS, 4800)

      self.assertGreaterEqual(
          launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS
          - codemender_timeouts.FIND_DIFF_TIMEOUT_SEC,
          300,
      )
      self.assertGreaterEqual(
          launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS
          - codemender_timeouts.FIX_TIMEOUT_SEC,
          300,
      )
      self.assertGreaterEqual(
          launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS
          - codemender_timeouts.VERIFY_TIMEOUT_SEC,
          300,
      )
      max_l2 = max(
          launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
          launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS,
          launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS,
      )
      self.assertGreaterEqual(
          launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS - max_l2,
          300,
      )

      self.assertEqual(
          launcher_timeouts.default_container_timeout("find-diff"), 2700
      )
      self.assertEqual(
          launcher_timeouts.default_container_timeout("fix"), 3900
      )
      self.assertEqual(
          launcher_timeouts.default_container_timeout("verify"), 4500
      )
      self.assertEqual(
          launcher_timeouts.default_container_timeout("version"), 4800
      )
    finally:
      importlib.reload(codemender_timeouts)
      importlib.reload(launcher_timeouts)


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
class TestLocalDockerLauncherTimeoutPrecedence(unittest.TestCase):
  """Verifies 3-tier timeout precedence across `LocalDockerLauncher`."""

  def setUp(self):
    super().setUp()
    self.temp_dir = tempfile.mkdtemp(prefix="local_docker_timeouts_")
    self.addCleanup(shutil.rmtree, self.temp_dir, True)
    self.src_ws = os.path.join(self.temp_dir, "src")
    os.makedirs(self.src_ws, exist_ok=True)
    Path(self.src_ws, "app.py").write_text("x = 1\n", encoding="utf-8")

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_default_constructor_exposes_job_ceiling_and_dispatches_per_command_layer2_timeouts(
      self, mock_run
  ):
    mock_run.return_value = MagicMock(returncode=0, stdout=b"ok")
    launcher = LocalDockerLauncher(image="img:sha")
    self.assertEqual(
        launcher.timeout_seconds,
        launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS,
    )
    self.assertEqual(launcher.timeout_seconds, 3600)

    expected_by_cmd = {
        "find-diff": 2100,
        "fix": 3300,
        "verify": 3300,
        "version": 3600,
    }
    for cmd, expected_timeout in expected_by_cmd.items():
      mock_run.reset_mock()
      launcher.run(cmd)
      self.assertEqual(
          mock_run.call_args.kwargs["timeout"],
          expected_timeout,
          f"LocalDockerLauncher.run({cmd!r}) must dispatch {expected_timeout}s",
      )

    # `with_dirs` without `timeout_seconds` on a default launcher preserves per-command Layer 2 dispatch.
    child = launcher.with_dirs(out_dir=os.path.join(self.temp_dir, "out"))
    self.assertEqual(child.timeout_seconds, 3600)
    mock_run.reset_mock()
    child.run("verify")
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 3300)

    # `run_isolated` and `run_parallel` with `timeout_seconds=None` dispatch `default_container_timeout(task.command)`.
    mock_run.reset_mock()
    fix_task = ParallelTask(key="fix-1", command="fix", args=["--repo", "/workspace"])
    fd_task = ParallelTask(
        key="fd-1", command="find-diff", args=["--repo", "/workspace"]
    )
    launcher.run_isolated(
        fix_task,
        src_workspace=self.src_ws,
        temp_root=self.temp_dir,
        timeout_seconds=None,
    )
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 3300)

    mock_run.reset_mock()
    results = list(
        launcher.run_parallel(
            [fix_task, fd_task],
            src_workspace=self.src_ws,
            temp_root=self.temp_dir,
            timeout_seconds=None,
            max_workers=2,
        )
    )
    self.assertEqual(len(results), 2)
    observed = {
        _docker_subcommand(c.args[0]): c.kwargs["timeout"]
        for c in mock_run.call_args_list
    }
    self.assertEqual(observed, {"fix": 3300, "find-diff": 2100})

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_explicit_constructor_timeout_overrides_command_defaults_and_persists_through_with_dirs(
      self, mock_run
  ):
    self.assertEqual(launcher_timeouts.default_container_timeout("fix"), 3300)
    mock_run.return_value = MagicMock(returncode=0, stdout=b"ok")
    launcher = LocalDockerLauncher(image="img:sha", timeout_seconds=120)
    self.assertEqual(launcher.timeout_seconds, 120)

    launcher.run("fix")
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 120)

    mock_run.reset_mock()
    fix_task = ParallelTask(key="fix-1", command="fix", args=["--repo", "/workspace"])
    launcher.run_isolated(
        fix_task,
        src_workspace=self.src_ws,
        temp_root=self.temp_dir,
        timeout_seconds=None,
    )
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 120)

    mock_run.reset_mock()
    child = launcher.with_dirs(out_dir=os.path.join(self.temp_dir, "out"))
    self.assertEqual(child.timeout_seconds, 120)
    child.run("fix")
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 120)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_explicit_per_call_timeout_overrides_constructor_and_command_defaults(
      self, mock_run
  ):
    mock_run.return_value = MagicMock(returncode=0, stdout=b"ok")
    fix_task = ParallelTask(key="fix-1", command="fix", args=["--repo", "/workspace"])
    default_launcher = LocalDockerLauncher(image="img:sha")
    explicit_launcher = LocalDockerLauncher(image="img:sha", timeout_seconds=120)

    for launcher in (default_launcher, explicit_launcher):
      mock_run.reset_mock()
      launcher.run_isolated(
          fix_task,
          src_workspace=self.src_ws,
          temp_root=self.temp_dir,
          timeout_seconds=45,
      )
      self.assertEqual(mock_run.call_args.kwargs["timeout"], 45)

      mock_run.reset_mock()
      list(
          launcher.run_parallel(
              [fix_task],
              src_workspace=self.src_ws,
              temp_root=self.temp_dir,
              timeout_seconds=45,
              max_workers=1,
          )
      )
      self.assertEqual(mock_run.call_args.kwargs["timeout"], 45)

      mock_run.reset_mock()
      override_child = launcher.with_dirs(timeout_seconds=45)
      self.assertEqual(override_child.timeout_seconds, 45)
      override_child.run("fix")
      self.assertEqual(mock_run.call_args.kwargs["timeout"], 45)

    # Parent default launcher still dispatches Layer 2 command default (3300s) afterwards.
    mock_run.reset_mock()
    default_launcher.run("fix")
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 3300)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_launcher_config_tier2_override_and_constructor_sync(self, mock_run):
    mock_run.return_value = MagicMock(returncode=0, stdout=b"ok")
    cfg = LauncherConfig(
        find_timeout_seconds=901,
        fix_timeout_seconds=1502,
        verify_timeout_seconds=1503,
    )
    local_launcher = LocalDockerLauncher(image="img:sha", config=cfg)
    for cmd, expected in (
        ("find-diff", 901),
        ("fix", 1502),
        ("verify", 1503),
        ("version", 3600),
    ):
      mock_run.reset_mock()
      local_launcher.run(cmd)
      self.assertEqual(mock_run.call_args.kwargs["timeout"], expected)

    mock_client = MagicMock()
    mock_client.run.return_value = MagicMock(
        status="SUCCESS", exit_code=0, stdout=b"{}", events=[]
    )
    cr_launcher = CloudRunLauncher(client=mock_client, config=cfg)
    for cmd, expected in (
        ("find-diff", 901),
        ("fix", 1502),
        ("verify", 1503),
        ("version", 3600),
    ):
      mock_client.run.reset_mock()
      cr_launcher.run(cmd)
      self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], expected)

    # Explicit constructor timeout_seconds also populates LauncherConfig when config is omitted.
    ctor_local = LocalDockerLauncher(image="img:sha", timeout_seconds=180)
    self.assertEqual(ctor_local.config.find_timeout_seconds, 180)
    self.assertEqual(ctor_local.config.fix_timeout_seconds, 180)
    self.assertEqual(ctor_local.config.verify_timeout_seconds, 180)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_run_parallel_manifest_tasks_resolve_per_command_layer2_timeouts(
      self, mock_run
  ):
    mock_run.return_value = MagicMock(returncode=0, stdout=b"")
    cache_dir = os.path.join(self.temp_dir, "artifact_cache")
    local_cache = LocalArtifactCache(cache_dir)

    fix_manifest = RunManifest(
        command="fix",
        task_id="fix-finding-001",
        finding_key="findings/finding-001.sarif",
    )
    fd_manifest = RunManifest(
        command="find-diff",
        task_id="find",
        base_ref="main",
    )
    manifest_tasks = [
        ParallelTask(task_id="fix-finding-001", manifest=fix_manifest),
        ParallelTask(task_id="find", manifest=fd_manifest),
    ]

    local_launcher = LocalDockerLauncher(image="img:sha", cache=local_cache)
    list(local_launcher.run_parallel(manifest_tasks, max_workers=1))
    dispatched_local = [c.kwargs["timeout"] for c in mock_run.call_args_list]
    self.assertCountEqual(dispatched_local, [3300, 2100])

    # Direct run_worker(timeout_seconds=None) retains the Layer 3 job ceiling.
    mock_run.reset_mock()
    local_launcher.run_worker("fix-finding-001")
    self.assertEqual(
        mock_run.call_args.kwargs["timeout"],
        launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS,
    )

    # CloudRunLauncher with gs:// cache also resolves per-command timeouts.
    mock_client = MagicMock()
    mock_client.run_worker.return_value = 0
    mock_gcs_cache = MagicMock()
    mock_gcs_cache.uri = "gs://test-bucket/cm-cache"
    mock_gcs_cache.get_receipt.side_effect = LauncherError("missing receipt")

    cr_launcher = CloudRunLauncher(client=mock_client, cache=mock_gcs_cache)
    list(cr_launcher.run_parallel(manifest_tasks, max_workers=1))
    dispatched_cr = {
        c.kwargs["task_id"]: c.kwargs["timeout_seconds"]
        for c in mock_client.run_worker.call_args_list
    }
    self.assertEqual(dispatched_cr, {"fix-finding-001": 3300, "find": 2100})

    # LauncherConfig Tier 2 and per-call Tier 1 overrides apply to manifest tasks.
    cfg = LauncherConfig(find_timeout_seconds=901, fix_timeout_seconds=1502)
    mock_client.run_worker.reset_mock()
    cfg_cr_launcher = CloudRunLauncher(
        client=mock_client, cache=mock_gcs_cache, config=cfg
    )
    list(cfg_cr_launcher.run_parallel(manifest_tasks, max_workers=1))
    dispatched_cfg = {
        c.kwargs["task_id"]: c.kwargs["timeout_seconds"]
        for c in mock_client.run_worker.call_args_list
    }
    self.assertEqual(dispatched_cfg, {"fix-finding-001": 1502, "find": 901})

    mock_client.run_worker.reset_mock()
    list(
        cfg_cr_launcher.run_parallel(
            manifest_tasks, max_workers=1, timeout_seconds=45
        )
    )
    dispatched_override = [
        c.kwargs["timeout_seconds"]
        for c in mock_client.run_worker.call_args_list
    ]
    self.assertEqual(dispatched_override, [45, 45])

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_with_dirs_timeout_override_preserves_non_timeout_launcher_config(
      self, mock_run
  ):
    mock_run.return_value = MagicMock(returncode=0, stdout=b"ok")
    cfg = LauncherConfig(
        max_parallel=8,
        find_timeout_seconds=901,
        fix_timeout_seconds=1502,
        verify_timeout_seconds=1503,
    )

    local_parent = LocalDockerLauncher(image="img:sha", config=cfg)
    local_child = local_parent.with_dirs(timeout_seconds=45)
    self.assertEqual(local_child.config.max_parallel, 8)
    self.assertEqual(local_child.timeout_seconds, 45)
    self.assertEqual(local_child.config.find_timeout_seconds, 45)
    self.assertEqual(local_child.config.fix_timeout_seconds, 45)
    self.assertEqual(local_child.config.verify_timeout_seconds, 45)
    local_child.run("fix")
    self.assertEqual(mock_run.call_args.kwargs["timeout"], 45)

    local_dir_child = local_parent.with_dirs(out_dir="/tmp/other")
    self.assertEqual(local_dir_child.config.max_parallel, 8)
    self.assertEqual(local_dir_child.config.fix_timeout_seconds, 1502)

    mock_client = MagicMock()
    mock_client.run.return_value = MagicMock(
        status="SUCCESS", exit_code=0, stdout=b"{}", events=[]
    )
    cr_parent = CloudRunLauncher(client=mock_client, config=cfg)
    cr_child = cr_parent.with_dirs(timeout_seconds=45)
    self.assertEqual(cr_child.config.max_parallel, 8)
    self.assertEqual(cr_child.timeout_seconds, 45)
    self.assertEqual(cr_child.config.fix_timeout_seconds, 45)
    cr_child.run("fix")
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 45)


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
class TestCloudRunLauncherTimeoutPrecedence(unittest.TestCase):
  """Verifies 3-tier timeout precedence across `CloudRunLauncher` and `CloudRunClient`."""

  def setUp(self):
    super().setUp()
    self.temp_dir = tempfile.mkdtemp(prefix="cloud_run_timeouts_")
    self.addCleanup(shutil.rmtree, self.temp_dir, True)
    self.src_ws = os.path.join(self.temp_dir, "src")
    os.makedirs(self.src_ws, exist_ok=True)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_cloud_run_client_run_default_timeout_matches_sandbox_job_ceiling(self):
    sig = inspect.signature(CloudRunClient.run)
    default_timeout = sig.parameters["timeout_seconds"].default
    self.assertEqual(
        default_timeout, launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS
    )
    self.assertEqual(default_timeout, 3600)

    for label, mod in (
        ("launcher.local.local_docker", local_docker_mod),
        ("launcher.cloudrun.cloud_run", cloud_run_mod),
        ("launcher.cloudrun.client", cloudrun_client_mod),
    ):
      imported = _imported_module_names(_parse_module_ast(mod))
      self.assertTrue(
          any(
              m == "launcher.timeouts" or m.startswith("launcher.timeouts.")
              for m in imported
          ),
          f"{label} must import timeout ceilings from launcher.timeouts",
      )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_default_constructor_exposes_job_ceiling_and_dispatches_per_command_layer2_timeouts(
      self,
  ):
    mock_client = MagicMock()
    mock_client.run.return_value = MagicMock(
        status="SUCCESS", exit_code=0, stdout=b"{}", events=[]
    )

    launcher = CloudRunLauncher(client=mock_client)
    self.assertEqual(
        launcher.timeout_seconds,
        launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS,
    )
    self.assertEqual(launcher.timeout_seconds, 3600)

    for cmd, expected_timeout in (
        ("find-diff", 2100),
        ("fix", 3300),
        ("verify", 3300),
        ("version", 3600),
    ):
      mock_client.run.reset_mock()
      launcher.run(cmd)
      self.assertEqual(
          mock_client.run.call_args.kwargs["timeout_seconds"],
          expected_timeout,
          f"CloudRunLauncher.run({cmd!r}) must dispatch {expected_timeout}s",
      )

    # `with_dirs` with `timeout_seconds=None` on a default launcher preserves Layer 2 dispatch.
    child = launcher.with_dirs(out_dir="/override/out")
    self.assertEqual(child.timeout_seconds, 3600)
    mock_client.run.reset_mock()
    child.run("verify")
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 3300)

    # `run_isolated` and `run_parallel` with `timeout_seconds=None` dispatch per-command Layer 2 defaults.
    mock_client.run.reset_mock()
    fix_task = ParallelTask(key="fix-1", command="fix", args=["--repo", "/workspace"])
    fd_task = ParallelTask(
        key="fd-1", command="find-diff", args=["--repo", "/workspace"]
    )
    launcher.run_isolated(
        fix_task,
        src_workspace=self.src_ws,
        temp_root=self.temp_dir,
        timeout_seconds=None,
    )
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 3300)

    observed: dict[str, int] = {}

    def _record_client_run(command, args, log_level="info", timeout_seconds=0):
      del args, log_level
      observed[command] = timeout_seconds
      return MagicMock(status="SUCCESS", exit_code=0, stdout=b"ok", error=None)

    mock_client.run.side_effect = _record_client_run
    results = list(
        launcher.run_parallel(
            [fix_task, fd_task],
            src_workspace=self.src_ws,
            temp_root=self.temp_dir,
            timeout_seconds=None,
            max_workers=2,
        )
    )
    self.assertEqual(len(results), 2)
    self.assertEqual(observed, {"fix": 3300, "find-diff": 2100})

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_explicit_constructor_timeout_overrides_command_defaults_and_persists_through_with_dirs(
      self,
  ):
    self.assertEqual(launcher_timeouts.default_container_timeout("fix"), 3300)
    mock_client = MagicMock()
    mock_client.run.return_value = MagicMock(
        status="SUCCESS", exit_code=0, stdout=b"{}", events=[]
    )

    launcher = CloudRunLauncher(client=mock_client, timeout_seconds=120)
    self.assertEqual(launcher.timeout_seconds, 120)

    launcher.run("fix")
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 120)

    mock_client.run.reset_mock()
    fix_task = ParallelTask(key="fix-1", command="fix", args=["--repo", "/workspace"])
    launcher.run_isolated(
        fix_task,
        src_workspace=self.src_ws,
        temp_root=self.temp_dir,
        timeout_seconds=None,
    )
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 120)

    mock_client.run.reset_mock()
    child = launcher.with_dirs(out_dir="/override/out")
    self.assertEqual(child.timeout_seconds, 120)
    child.run("fix")
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 120)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  def test_explicit_per_call_timeout_overrides_constructor_and_command_defaults(
      self,
  ):
    mock_client = MagicMock()
    mock_client.run.return_value = MagicMock(
        status="SUCCESS", exit_code=0, stdout=b"{}", events=[]
    )
    fix_task = ParallelTask(key="fix-1", command="fix", args=["--repo", "/workspace"])
    default_launcher = CloudRunLauncher(client=mock_client)
    explicit_launcher = CloudRunLauncher(client=mock_client, timeout_seconds=120)

    for launcher in (default_launcher, explicit_launcher):
      mock_client.run.reset_mock()
      launcher.run_isolated(
          fix_task,
          src_workspace=self.src_ws,
          temp_root=self.temp_dir,
          timeout_seconds=45,
      )
      self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 45)

      mock_client.run.reset_mock()
      list(
          launcher.run_parallel(
              [fix_task],
              src_workspace=self.src_ws,
              temp_root=self.temp_dir,
              timeout_seconds=45,
              max_workers=1,
          )
      )
      self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 45)

      mock_client.run.reset_mock()
      override_child = launcher.with_dirs(timeout_seconds=45)
      self.assertEqual(override_child.timeout_seconds, 45)
      override_child.run("fix")
      self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 45)

    # Parent default launcher still dispatches Layer 2 command default (3300s) afterwards.
    mock_client.run.reset_mock()
    default_launcher.run("fix")
    self.assertEqual(mock_client.run.call_args.kwargs["timeout_seconds"], 3300)


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
class TestWedgedTaskContainerScenario(unittest.TestCase):
  """Covers REQ-0002 Scenario: Wedged Task Container Terminates Before Sandbox Job Ceiling."""

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.local.local_docker.subprocess.run")
  def test_scenario_local_docker_wedged_fix_container_terminates_at_3300s_before_3600s_job_ceiling(
      self, mock_run
  ):
    mock_run.side_effect = [
        subprocess.TimeoutExpired(cmd="docker", timeout=3300),
        MagicMock(returncode=0, stderr=b""),
    ]
    launcher = LocalDockerLauncher(image="img:sha")
    self.assertEqual(launcher.timeout_seconds, 3600)

    with self.assertRaises(LauncherError) as ctx:
      launcher.run("fix")

    self.assertIn("3300s", str(ctx.exception))
    self.assertEqual(mock_run.call_count, 2)
    run_call, kill_call = mock_run.call_args_list
    dispatched_timeout = run_call.kwargs["timeout"]
    self.assertEqual(dispatched_timeout, 3300)
    self.assertGreaterEqual(launcher.timeout_seconds - dispatched_timeout, 300)

    container_name = run_call.args[0][run_call.args[0].index("--name") + 1]
    self.assertEqual(kill_call.args[0], ["docker", "kill", container_name])

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
  @patch("launcher.cloudrun.client._gcloud_cancel_execution", return_value=True)
  @patch("launcher.cloudrun.client._gcloud_transfer", return_value=True)
  @patch("launcher.cloudrun.client._package_workspace")
  @patch("launcher.cloudrun.client.subprocess.Popen")
  def test_scenario_cloud_run_wedged_fix_task_cancels_execution_at_3300s_before_3600s_job_ceiling(
      self,
      mock_popen,
      mock_pkg_ws,
      mock_transfer,
      mock_cancel,
  ):
    del mock_pkg_ws, mock_transfer
    temp_dir = tempfile.mkdtemp(prefix="cloudrun_wedged_")
    self.addCleanup(shutil.rmtree, temp_dir, True)

    mock_proc = MagicMock()
    mock_proc.stdout = io.StringIO("")
    mock_proc.stderr = io.StringIO(
        "Creating execution...\nExecution [codemender-runner-wedged99]\n"
    )
    mock_proc.wait.side_effect = subprocess.TimeoutExpired(
        cmd="gcloud", timeout=3300
    )
    mock_proc.poll.return_value = None
    mock_popen.return_value = mock_proc

    client = CloudRunClient(
        CloudRunConfig(
            project="proj-test",
            bucket="bkt-test",
            job_name="codemender-runner",
            region="us-central1",
            workspace_dir=temp_dir,
        )
    )
    launcher = CloudRunLauncher(client=client)
    self.assertEqual(launcher.timeout_seconds, 3600)

    with self.assertRaises(LauncherError) as ctx:
      launcher.run("fix", ["--repo", "/workspace"])

    self.assertIn("3300s", str(ctx.exception))
    mock_proc.wait.assert_called_once_with(timeout=3300)
    self.assertGreaterEqual(launcher.timeout_seconds - 3300, 300)
    mock_cancel.assert_called_once_with(
        "codemender-runner-wedged99",
        region="us-central1",
        project="proj-test",
    )
    mock_proc.kill.assert_called_once()


if __name__ == "__main__":
  unittest.main()
