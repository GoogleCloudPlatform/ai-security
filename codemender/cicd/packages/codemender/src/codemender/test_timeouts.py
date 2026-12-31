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

# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
"""Hermetic unit tests for Layer 1 inner `cm` CLI timeout budgets (`Timeouts` REQ-0001)."""

import ast
import contextlib
import inspect
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Sequence
import unittest
from unittest.mock import MagicMock, patch

_PKG_DIR = str(Path(__file__).resolve().parents[1])
if _PKG_DIR not in sys.path:
  sys.path.insert(0, _PKG_DIR)

from codemender import cm  # pylint: disable=g-import-not-at-top
from codemender import timeouts  # pylint: disable=g-import-not-at-top
from codemender.cm import CmAdapter, CmResult, TokenUsage, detect_cm  # pylint: disable=g-import-not-at-top
from codemender.runner import __main__ as cli_main  # pylint: disable=g-import-not-at-top
from codemender.runner import exit_codes  # pylint: disable=g-import-not-at-top
from codemender.runner.commands import find_diff  # pylint: disable=g-import-not-at-top
from codemender.runner.commands import fix  # pylint: disable=g-import-not-at-top
from codemender.runner.commands import init  # pylint: disable=g-import-not-at-top
from codemender.runner.commands import verify  # pylint: disable=g-import-not-at-top
from codemender.runner.commands import version  # pylint: disable=g-import-not-at-top
from codemender.runner.events import EventEmitter  # pylint: disable=g-import-not-at-top

_SINGLE_FINDING_SARIF = json.dumps({
    "version": "2.1.0",
    "runs": [{
        "tool": {"driver": {"name": "CodeMender", "version": "0.11.0"}},
        "results": [{
            "ruleId": "CWE-78",
            "level": "error",
            "message": {"text": "OS Command Injection in ping()"},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": "app.py"},
                    "region": {"startLine": 2, "endLine": 2},
                }
            }],
        }],
    }],
})

_EMPTY_SARIF = json.dumps({
    "version": "2.1.0",
    "runs": [{
        "tool": {"driver": {"name": "CodeMender", "version": "0.11.0"}},
        "results": [],
    }],
})

_APP_PY = "import os\ndef ping(h):\n  return os.system('ping ' + h)\n"
_PATCHED_APP_PY = (
    "import os\nimport shlex\ndef ping(h):\n"
    "  return os.system('ping ' + shlex.quote(h))\n"
)


def _git(repo: str, *args: str) -> None:
  env = dict(os.environ)
  env["GIT_CONFIG_GLOBAL"] = "/dev/null"
  env["GIT_CONFIG_NOSYSTEM"] = "1"
  subprocess.run(
      ["git", *args],
      cwd=repo,
      env=env,
      check=True,
      capture_output=True,
      text=True,
      timeout=30,
  )


def _init_git_repo(root: str) -> str:
  repo = os.path.join(root, "repo")
  os.makedirs(repo, exist_ok=True)
  _git(repo, "init", "-q")
  _git(repo, "config", "user.name", "Test User")
  _git(repo, "config", "user.email", "test@example.com")
  Path(repo, "app.py").write_text(_APP_PY, encoding="utf-8")
  _git(repo, "add", "app.py")
  _git(repo, "commit", "--no-gpg-sign", "-q", "-m", "initial commit")
  return repo


def _parse_module_ast(module: object) -> ast.Module:
  source_path = inspect.getsourcefile(module)
  assert source_path is not None
  return ast.parse(
      Path(source_path).read_text(encoding="utf-8"), filename=source_path
  )


def _imported_module_names(tree: ast.Module) -> List[str]:
  imported: List[str] = []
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


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
class TestLayer1TimeoutBudgetsAndBoundaryPurity(unittest.TestCase):
  """Verifies exact Layer 1 `float` budgets and `ADR-0005` package boundary purity."""

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  def test_exports_exact_float_budgets(self):
    expected = {
        "CM_VERSION_TIMEOUT_SEC": 30.0,
        "CM_INIT_TIMEOUT_SEC": 60.0,
        "CM_REPORT_TIMEOUT_SEC": 60.0,
        "FIND_DIFF_TIMEOUT_SEC": 1800.0,
        "FIX_TIMEOUT_SEC": 3000.0,
        "VERIFY_TIMEOUT_SEC": 3000.0,
    }
    for name, expected_val in expected.items():
      with self.subTest(constant=name):
        self.assertTrue(
            hasattr(timeouts, name),
            f"codemender.timeouts must export {name}",
        )
        actual = getattr(timeouts, name)
        self.assertIsInstance(
            actual,
            float,
            f"codemender.timeouts.{name} must be a float, got {type(actual).__name__}",
        )
        self.assertEqual(
            actual,
            expected_val,
            f"codemender.timeouts.{name} expected {expected_val}, got {actual}",
        )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  def test_package_boundary_purity_adr_0005(self):
    public_symbols = {
        name for name in vars(timeouts) if not name.startswith("_")
    }
    expected_symbols = {
        "CM_VERSION_TIMEOUT_SEC",
        "CM_INIT_TIMEOUT_SEC",
        "CM_REPORT_TIMEOUT_SEC",
        "CM_STATS_TIMEOUT_SEC",
        "FIND_DIFF_TIMEOUT_SEC",
        "FIX_TIMEOUT_SEC",
        "VERIFY_TIMEOUT_SEC",
    }
    self.assertEqual(
        public_symbols,
        expected_symbols,
        "codemender.timeouts must export exclusively Layer 1 `cm` CLI budgets",
    )

    forbidden_substrings = (
        "CONTAINER",
        "CLOUD_RUN",
        "SANDBOX",
        "JOB",
        "WORKFLOW",
    )
    all_non_dunder = [
        name for name in vars(timeouts) if not name.startswith("__")
    ]
    for name in all_non_dunder:
      upper_name = name.upper()
      for token in forbidden_substrings:
        self.assertNotIn(
            token,
            upper_name,
            f"Host/container/workflow symbol {name!r} leaked into codemender.timeouts",
        )
    self.assertFalse(hasattr(timeouts, "default_container_timeout"))

    tree = _parse_module_ast(timeouts)
    imported = _imported_module_names(tree)
    for mod_name in imported:
      self.assertFalse(
          mod_name == "launcher" or mod_name.startswith("launcher."),
          f"codemender.timeouts must not import launcher ({mod_name!r})",
      )
      self.assertFalse(
          mod_name == "repohost" or mod_name.startswith("repohost."),
          f"codemender.timeouts must not import repohost ({mod_name!r})",
      )
      self.assertFalse(
          mod_name == "codemender.runner.config"
          or mod_name.startswith("codemender.runner"),
          f"codemender.timeouts must not import codemender.runner ({mod_name!r})",
      )

    # Confirm all exported budgets are strictly positive finite Layer 1 floats.
    for name in expected_symbols:
      val = getattr(timeouts, name)
      self.assertGreater(val, 0.0, f"{name} must be > 0.0")


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
class TestLayer1CallerWiringAndDeduplication(unittest.TestCase):
  """Verifies `cm.py` and runner commands wire budgets from `codemender.timeouts` without duplicates."""

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  def test_no_duplicate_timeout_constants_or_cross_command_private_coupling(self):
    forbidden_module_constants = (
        "_VERSION_TIMEOUT_SEC",
        "_REPORT_TIMEOUT_SEC",
        "_CM_REPORT_TIMEOUT_SEC",
        "CM_TIMEOUT_SEC",
        "_FIND_DIFF_TIMEOUT_SEC",
        "_FIX_TIMEOUT_SEC",
        "_VERIFY_TIMEOUT_SEC",
    )
    target_modules = {
        "codemender.cm": cm,
        "codemender.runner.commands.init": init,
        "codemender.runner.commands.find_diff": find_diff,
        "codemender.runner.commands.fix": fix,
        "codemender.runner.commands.verify": verify,
    }
    for mod_label, mod in target_modules.items():
      tree = _parse_module_ast(mod)
      imported = _imported_module_names(tree)
      imports_timeouts = any(
          entry == "codemender.timeouts"
          or entry.startswith("codemender.timeouts.")
          for entry in imported
      )
      self.assertTrue(
          imports_timeouts,
          f"{mod_label} must import timeout budgets from codemender.timeouts",
      )

      assigned_names = set()
      for node in tree.body:
        if isinstance(node, ast.Assign):
          for target in node.targets:
            if isinstance(target, ast.Name):
              assigned_names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(
            node.target, ast.Name
        ):
          assigned_names.add(node.target.id)

      for dup in forbidden_module_constants:
        self.assertNotIn(
            dup,
            assigned_names,
            f"{mod_label} must not define duplicate timeout literal {dup!r}",
        )
        self.assertFalse(
            hasattr(mod, dup),
            f"{mod_label} still exposes duplicate timeout attribute {dup!r}",
        )

    verify_tree = _parse_module_ast(verify)
    for node in ast.walk(verify_tree):
      if (
          isinstance(node, ast.Attribute)
          and isinstance(node.value, ast.Name)
          and node.value.id == "fix"
      ):
        self.assertNotEqual(
            node.attr,
            "_CM_REPORT_TIMEOUT_SEC",
            "verify.py must not reference private fix._CM_REPORT_TIMEOUT_SEC",
        )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  @patch("codemender.cm.subprocess.run")
  def test_cm_adapter_and_detect_cm_wire_default_timeouts_from_codemender_timeouts(
      self, mock_subproc_run
  ):
    version_sig = inspect.signature(CmAdapter.version)
    detect_sig = inspect.signature(detect_cm)
    list_sig = inspect.signature(CmAdapter.list_findings)
    import_sig = inspect.signature(CmAdapter.import_finding)
    get_sig = inspect.signature(CmAdapter.get_finding)

    for label, sig in (
        ("CmAdapter.version", version_sig),
        ("detect_cm", detect_sig),
    ):
      default_val = sig.parameters["timeout_sec"].default
      self.assertIsInstance(
          default_val, float, f"{label} default timeout_sec must be float"
      )
      self.assertEqual(default_val, 30.0)
      self.assertEqual(default_val, timeouts.CM_VERSION_TIMEOUT_SEC)

    for label, sig in (
        ("CmAdapter.list_findings", list_sig),
        ("CmAdapter.import_finding", import_sig),
        ("CmAdapter.get_finding", get_sig),
    ):
      default_val = sig.parameters["timeout_sec"].default
      self.assertIsInstance(
          default_val, float, f"{label} default timeout_sec must be float"
      )
      self.assertEqual(default_val, 60.0)
      self.assertEqual(default_val, timeouts.CM_REPORT_TIMEOUT_SEC)

    mock_subproc_run.side_effect = [
        MagicMock(returncode=0, stdout="cm version 0.11.0\n", stderr=""),
        MagicMock(returncode=0, stdout="cm version 0.11.0\n", stderr=""),
        MagicMock(returncode=0, stdout="[]\n", stderr=""),
        MagicMock(returncode=0, stdout="imported\n", stderr=""),
        MagicMock(
            returncode=0,
            stdout=json.dumps([{"finding_id": "f-1", "status": "OPEN"}]),
            stderr="",
        ),
        MagicMock(
            returncode=0,
            stdout=json.dumps([{"finding_id": "f-1", "status": "FIXED"}]),
            stderr="",
        ),
    ]

    self.assertEqual(CmAdapter("/bin/cm").version(), "0.11.0")
    self.assertEqual(detect_cm(CmAdapter("/bin/cm"))["version"], "0.11.0")

    adapter = CmAdapter("/bin/cm")
    imported = adapter.import_finding("/tmp/f.sarif", "/tmp/repo")
    self.assertIsNotNone(imported)
    fetched = adapter.get_finding("f-1")
    self.assertIsNotNone(fetched)

    observed_timeouts = [
        call.kwargs["timeout"] for call in mock_subproc_run.call_args_list
    ]
    self.assertEqual(
        observed_timeouts,
        [30.0, 30.0, 60.0, 60.0, 60.0, 60.0],
    )
    for t in observed_timeouts:
      self.assertIsInstance(t, float)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  def test_init_find_diff_fix_and_verify_pass_layer1_timeouts_to_adapter(self):
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="cm_timeouts_wiring_"))
    self.addCleanup(shutil.rmtree, tmp, True)
    home_dir = os.path.join(tmp, "home")
    os.makedirs(home_dir, exist_ok=True)
    repo = _init_git_repo(tmp)
    finding_path = Path(tmp, "finding.sarif")
    finding_path.write_text(_SINGLE_FINDING_SARIF, encoding="utf-8")
    out_dir = Path(tmp, "out")

    class _RecordingCm(CmAdapter):

      def __init__(self, target_status: str = "FIXED"):
        super().__init__(binary="/fake/bin/cm")
        self._version = "0.11.0"
        self.calls: List[Dict[str, object]] = []
        self._findings: Dict[str, str] = {}
        self._target_status = target_status

      def run(
          self,
          args: Sequence[str],
          cwd: Optional[str] = None,
          env: Optional[Dict[str, str]] = None,
          timeout_sec: Optional[float] = None,
      ) -> CmResult:
        argv = list(args)
        self.calls.append({"args": argv, "timeout_sec": timeout_sec})
        if argv == ["init"]:
          cfg_file = Path(home_dir, ".codemender", "config.yaml")
          cfg_file.parent.mkdir(parents=True, exist_ok=True)
          cfg_file.write_text("stock: true\n", encoding="utf-8")
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="",
              stderr="",
              tokens=TokenUsage(),
          )
        if argv == ["init", "--verify"]:
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="  Results: 4 passed, 0 failed\n",
              stderr="",
              tokens=TokenUsage(),
          )
        if argv[:1] == ["find"]:
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="",
              stderr="",
              tokens=TokenUsage(),
          )
        if argv == ["report", "--format", "sarif"]:
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout=_EMPTY_SARIF,
              stderr="",
              tokens=TokenUsage(),
          )
        if argv == ["report", "--format", "md"]:
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="# Clean\n",
              stderr="",
              tokens=TokenUsage(),
          )
        if argv == ["report", "--format", "json"]:
          rows = [
              {"finding_id": fid, "status": st}
              for fid, st in self._findings.items()
          ]
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout=json.dumps(rows),
              stderr="",
              tokens=TokenUsage(),
          )
        if argv[:2] == ["report", "import"]:
          self._findings["finding-uuid-1"] = "OPEN"
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="imported 1\n",
              stderr="",
              tokens=TokenUsage(),
          )
        if argv[:1] == ["fix"]:
          Path(repo, "app.py").write_text(_PATCHED_APP_PY, encoding="utf-8")
          self._findings[argv[-1]] = self._target_status
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="patched\n",
              stderr="",
              tokens=TokenUsage(),
          )
        if argv[:1] == ["verify"]:
          self._findings[argv[-1]] = self._target_status
          return CmResult(
              args=("/fake/bin/cm", *argv),
              exit_code=0,
              stdout="verified\n",
              stderr="",
              tokens=TokenUsage(),
          )
        raise AssertionError(f"Unexpected cm args: {argv!r}")

    # 1. `init`
    init_cm = _RecordingCm()
    with patch.dict(os.environ, {"HOME": home_dir}):
      rc_init = init.run(
          init.InitConfig(repo=Path(repo)),
          init_cm,
          emitter=EventEmitter(stream=io.StringIO()),
      )
    self.assertEqual(rc_init, exit_codes.OK)
    self.assertEqual(len(init_cm.calls), 2)
    for call_entry in init_cm.calls:
      self.assertIsInstance(call_entry["timeout_sec"], float)
      self.assertEqual(call_entry["timeout_sec"], timeouts.CM_INIT_TIMEOUT_SEC)
      self.assertEqual(call_entry["timeout_sec"], 60.0)

    # 2. `find-diff` (with `--out` to exercise both SARIF and Markdown reports)
    fd_cm = _RecordingCm()
    rc_fd = find_diff.run(
        find_diff.FindDiffConfig(repo=Path(repo), base="HEAD", out=out_dir),
        fd_cm,
        EventEmitter(stream=io.StringIO()),
    )
    self.assertEqual(rc_fd, exit_codes.OK)
    self.assertEqual(
        [(c["args"][0], c["timeout_sec"]) for c in fd_cm.calls],
        [
            ("find", timeouts.FIND_DIFF_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
        ],
    )
    self.assertEqual(fd_cm.calls[0]["timeout_sec"], 1800.0)
    self.assertEqual(fd_cm.calls[1]["timeout_sec"], 60.0)
    self.assertEqual(fd_cm.calls[2]["timeout_sec"], 60.0)

    # 3. `fix`
    fix_cm = _RecordingCm(target_status="FIXED")
    fix_result = fix.run(
        fix.FixConfig(finding=finding_path, repo=Path(repo), out=out_dir),
        fix_cm,
        EventEmitter(stream=io.StringIO()),
    )
    self.assertEqual(fix_result.exit_code, exit_codes.OK)
    fix_timeouts = [(c["args"][0], c["timeout_sec"]) for c in fix_cm.calls]
    self.assertEqual(
        fix_timeouts,
        [
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("fix", timeouts.FIX_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
        ],
    )
    self.assertEqual(fix_cm.calls[3]["timeout_sec"], 3000.0)
    _git(repo, "checkout", "HEAD", "--", ".")

    # 4. `verify`
    verify_cm = _RecordingCm(target_status="VERIFIED")
    rc_verify = verify.run(
        verify.VerifyConfig(finding=finding_path, repo=Path(repo), out=out_dir),
        verify_cm,
        EventEmitter(stream=io.StringIO()),
    )
    self.assertEqual(rc_verify, exit_codes.OK)
    verify_timeouts = [
        (c["args"][0], c["timeout_sec"]) for c in verify_cm.calls
    ]
    self.assertEqual(
        verify_timeouts,
        [
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
            ("verify", timeouts.VERIFY_TIMEOUT_SEC),
            ("report", timeouts.CM_REPORT_TIMEOUT_SEC),
        ],
    )
    self.assertEqual(verify_cm.calls[3]["timeout_sec"], 3000.0)


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
class TestLayer1TimeoutScenarios(unittest.TestCase):
  """Covers REQ-0001 timeout expiration scenarios across `fix`, `verify`, `init`, and `version`."""

  def setUp(self):
    super().setUp()
    self._real_subproc_run = subprocess.run
    self.addCleanup(cli_main.configure_logging, "info")
    self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cm_timeouts_scen_"))
    self.addCleanup(shutil.rmtree, self.tmp, True)
    self.repo = _init_git_repo(self.tmp)
    self.finding_file = Path(self.tmp, "finding-001.sarif")
    self.finding_file.write_text(_SINGLE_FINDING_SARIF, encoding="utf-8")

  @patch("codemender.cm.subprocess.run")
  def test_stats_timeout_discards_partial_usage(self, run):
    run.side_effect = subprocess.TimeoutExpired(
        cmd=["cm", "stats", "--json"], timeout=3, output=b'{"total_tokens":9}'
    )
    with self.assertLogs("codemender.cm", level="WARNING"):
      self.assertIsNone(CmAdapter("cm").stats(cwd=Path(self.repo)))
    self.assertEqual(run.call_args.kwargs["timeout"], 3.0)

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  @patch("codemender.cm.subprocess.run")
  def test_scenario_inner_cm_fix_timeout_exits_cleanly_before_container_termination(
      self, mock_subproc_run
  ):
    """Scenario: Inner `cm fix` Timeout Exits Cleanly Before Container Termination."""
    layer2_fix_container_ceiling_sec = 3300.0
    self.assertEqual(timeouts.FIX_TIMEOUT_SEC, 3000.0)
    self.assertGreaterEqual(
        layer2_fix_container_ceiling_sec - timeouts.FIX_TIMEOUT_SEC,
        300.0,
        "At least 300s must remain between `cm fix` Layer 1 budget and Layer 2 container ceiling",
    )

    report_calls = 0

    def _side_effect(cmd, **kwargs):
      nonlocal report_calls
      if cmd[0] == "git":
        return self._real_subproc_run(cmd, **kwargs)
      if cmd[1:3] == ["report", "--format"]:
        report_calls += 1
        if report_calls == 1:
          return MagicMock(returncode=0, stdout="[]\n", stderr="")
        return MagicMock(
            returncode=0,
            stdout=json.dumps([{"finding_id": "fid-001", "status": "OPEN"}]),
            stderr="",
        )
      if cmd[1:3] == ["report", "import"]:
        return MagicMock(returncode=0, stdout="imported\n", stderr="")
      if cmd[1] == "fix":
        raise subprocess.TimeoutExpired(
            cmd=cmd,
            timeout=kwargs["timeout"],
            output=b"partial fix stdout",
            stderr=b"agent stalled on synthesis",
        )
      raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    mock_subproc_run.side_effect = _side_effect

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    adapter = CmAdapter("/usr/local/bin/cm")
    adapter._version = "0.11.0"  # pylint: disable=protected-access

    with patch.object(sys, "stderr", stderr_buf):
      cli_main.configure_logging("info")
      result = fix.run(
          fix.FixConfig(finding=self.finding_file, repo=Path(self.repo)),
          adapter,
          EventEmitter(stream=stdout_buf),
      )

    fix_call = [
        c
        for c in mock_subproc_run.call_args_list
        if c.args[0][0] != "git" and c.args[0][1] == "fix"
    ]
    self.assertEqual(len(fix_call), 1)
    self.assertEqual(fix_call[0].kwargs["timeout"], timeouts.FIX_TIMEOUT_SEC)
    self.assertEqual(fix_call[0].kwargs["timeout"], 3000.0)

    self.assertEqual(result.exit_code, exit_codes.FAILED)
    self.assertEqual(result.error_code, "CM_FAILED")
    self.assertEqual(
        stdout_buf.getvalue(),
        "",
        "`cm-runner fix` must emit zero bytes on stdout when `cm fix` times out",
    )
    self.assertIn("timed out after 3000.0 s", stderr_buf.getvalue())

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  @patch("codemender.cm.subprocess.run")
  def test_verify_timeout_resets_dirty_working_tree_emits_zero_stdout_and_exits_3(
      self, mock_subproc_run
  ):
    """`cm-runner verify` timeout logs to stderr, resets dirty working tree, writes 0 stdout bytes, and exits 3."""
    self.assertEqual(timeouts.VERIFY_TIMEOUT_SEC, 3000.0)
    report_calls = 0

    def _side_effect(cmd, **kwargs):
      nonlocal report_calls
      if cmd[0] == "git":
        return self._real_subproc_run(cmd, **kwargs)
      if cmd[1:3] == ["report", "--format"]:
        report_calls += 1
        if report_calls == 1:
          return MagicMock(returncode=0, stdout="[]\n", stderr="")
        return MagicMock(
            returncode=0,
            stdout=json.dumps([{"finding_id": "fid-002", "status": "OPEN"}]),
            stderr="",
        )
      if cmd[1:3] == ["report", "import"]:
        return MagicMock(returncode=0, stdout="imported\n", stderr="")
      if cmd[1] == "verify":
        Path(self.repo, "app.py").write_text("CORRUPTED\n", encoding="utf-8")
        Path(self.repo, "untracked_poc.txt").write_text(
            "poc", encoding="utf-8"
        )
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs["timeout"])
      raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    mock_subproc_run.side_effect = _side_effect
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    adapter = CmAdapter("/usr/local/bin/cm")
    adapter._version = "0.11.0"  # pylint: disable=protected-access

    with patch.object(sys, "stderr", stderr_buf):
      cli_main.configure_logging("info")
      rc = verify.run(
          verify.VerifyConfig(finding=self.finding_file, repo=Path(self.repo)),
          adapter,
          EventEmitter(stream=stdout_buf),
      )

    verify_call = [
        c
        for c in mock_subproc_run.call_args_list
        if c.args[0][0] != "git" and c.args[0][1] == "verify"
    ]
    self.assertEqual(len(verify_call), 1)
    self.assertEqual(
        verify_call[0].kwargs["timeout"], timeouts.VERIFY_TIMEOUT_SEC
    )
    self.assertEqual(verify_call[0].kwargs["timeout"], 3000.0)

    self.assertEqual(rc, 3)
    self.assertEqual(stdout_buf.getvalue(), "")
    self.assertIn("timed out after 3000.0 s", stderr_buf.getvalue())
    self.assertEqual(
        Path(self.repo, "app.py").read_text(encoding="utf-8"), _APP_PY
    )
    self.assertFalse(Path(self.repo, "untracked_poc.txt").exists())

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  @patch("codemender.cm.subprocess.run")
  def test_scenario_explicit_init_timeout_emits_failing_ndjson_check_event(
      self, mock_subproc_run
  ):
    """Scenario: Explicit `cm-runner init` Timeout Emits Failing NDJSON Check Event."""
    self.assertEqual(timeouts.CM_INIT_TIMEOUT_SEC, 60.0)
    home_dir = os.path.join(self.tmp, "home")
    os.makedirs(home_dir, exist_ok=True)

    def _side_effect(cmd, **kwargs):
      if cmd[1:] == ["init"]:
        cfg_file = Path(home_dir, ".codemender", "config.yaml")
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text("stock: true\n", encoding="utf-8")
        return MagicMock(returncode=0, stdout="", stderr="")
      if cmd[1:] == ["init", "--verify"]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs["timeout"])
      raise AssertionError(f"Unexpected subprocess command: {cmd!r}")

    mock_subproc_run.side_effect = _side_effect
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    adapter = CmAdapter("/usr/local/bin/cm")
    adapter._version = "0.11.0"  # pylint: disable=protected-access

    with (
        patch.dict(os.environ, {"HOME": home_dir}),
        patch.object(sys, "stderr", stderr_buf),
        contextlib.redirect_stdout(stderr_buf),
    ):
      cli_main.configure_logging("info")
      rc = init.run(
          init.InitConfig(repo=Path(self.repo)),
          adapter,
          emitter=EventEmitter(stream=stdout_buf),
      )

    verify_init_calls = [
        c
        for c in mock_subproc_run.call_args_list
        if c.args[0][1:] == ["init", "--verify"]
    ]
    self.assertEqual(len(verify_init_calls), 1)
    self.assertIsInstance(verify_init_calls[0].kwargs["timeout"], float)
    self.assertEqual(
        verify_init_calls[0].kwargs["timeout"], timeouts.CM_INIT_TIMEOUT_SEC
    )
    self.assertEqual(verify_init_calls[0].kwargs["timeout"], 60.0)

    self.assertEqual(rc, 3)
    events = [
        json.loads(line)
        for line in stdout_buf.getvalue().splitlines()
        if line.strip()
    ]
    self.assertGreaterEqual(len(events), 2)
    self.assertEqual(events[0]["event"], "check")
    self.assertEqual(events[0]["name"], "cm_binary")
    self.assertEqual(events[0]["status"], "pass")

    final_event = events[-1]
    self.assertEqual(final_event["event"], "check")
    self.assertEqual(final_event["name"], "cm_verify")
    self.assertEqual(final_event["status"], "fail")
    self.assertIn("timed out", final_event["message"])

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0001
  @patch("codemender.cm.subprocess.run")
  def test_version_inspection_when_cm_version_times_out_emits_null_version_and_exits_0(
      self, mock_subproc_run
  ):
    """`cm-runner version` when `cm --version` times out emits `version: None` and exits 0."""
    self.assertEqual(timeouts.CM_VERSION_TIMEOUT_SEC, 30.0)
    mock_subproc_run.side_effect = subprocess.TimeoutExpired(
        cmd=["/usr/local/bin/cm", "--version"],
        timeout=30.0,
    )

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    adapter = CmAdapter("/usr/local/bin/cm")

    with patch.object(sys, "stderr", stderr_buf):
      cli_main.configure_logging("info")
      rc = version.run(adapter, EventEmitter(stream=stdout_buf))

    self.assertEqual(rc, exit_codes.OK)
    self.assertEqual(rc, 0)
    mock_subproc_run.assert_called_once()
    observed_timeout = mock_subproc_run.call_args.kwargs["timeout"]
    self.assertIsInstance(observed_timeout, float)
    self.assertEqual(observed_timeout, timeouts.CM_VERSION_TIMEOUT_SEC)
    self.assertEqual(observed_timeout, 30.0)

    lines = stdout_buf.getvalue().splitlines()
    self.assertEqual(len(lines), 1)
    payload = json.loads(lines[0])
    self.assertEqual(payload["event"], "version")
    self.assertEqual(
        payload["cm"],
        {"found": True, "version": None, "path": "/usr/local/bin/cm"},
    )


if __name__ == "__main__":
  unittest.main()
