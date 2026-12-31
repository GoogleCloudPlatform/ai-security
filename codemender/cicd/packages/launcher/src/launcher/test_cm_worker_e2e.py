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

# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0007
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0005
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0006
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0007
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0002
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0008
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0009
# ADR: docs/adr/ADR-0001.md
# ADR: docs/adr/ADR-0002.md
# ADR: docs/adr/ADR-0003-environment-scrubbing.md
# ADR: docs/adr/ADR-0008-repository-layout-and-package-structure.md
"""End-to-end integration tests for `cm-worker` CLI subprocess execution."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from launcher.base import Launcher
from launcher.cache import create_repo_bundle
from launcher.cache import LocalArtifactCache
from launcher.cache import RunManifest
import yaml


def _create_stub_cm_script(
    bin_dir: Path, state_file: Path, started_file: Path | None = None
) -> Path:
  """Creates an executable `cm` binary stub for subprocess testing."""
  bin_dir.mkdir(parents=True, exist_ok=True)
  cm_path = bin_dir / "cm"
  started_marker = str(started_file) if started_file else ""

  stub_content = f"""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys
import time

state_path = "{state_file}"
started_marker = "{started_marker}"

def load_state():
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {{"findings": [], "status_log": [], "invocations": []}}
    return {{"findings": [], "status_log": [], "invocations": []}}

def save_state(state):
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)

args = sys.argv[1:]

# Record the team ID each invocation receives (null when the variable is unset).
with open(state_path + ".team_ids", "a", encoding="utf-8") as f:
    f.write(json.dumps(os.environ.get("CM_TEAM_ID")) + "\\n")

if not args or args == ["--version"]:
    print("cm version 0.16.0")
    sys.exit(0)

cmd = args[0]

if cmd == "init":
    if len(args) > 1 and args[1] == "--verify":
        print("  Results: 4 passed, 4 warnings")
        sys.exit(0)
    cfg_dir = Path.home() / ".codemender"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text("stock_default: true\\n", encoding="utf-8")
    sys.exit(0)

def record_invocation():
    state = load_state()
    state.setdefault("invocations", []).append({{
        "cmd": cmd,
        "args": args,
        "cwd": os.path.realpath(os.getcwd()),
    }})
    save_state(state)

if cmd == "stats":
    record_invocation()
    print(json.dumps({{"model": "example", "input_tokens": 17}}))
    sys.exit(0)

if cmd == "find":
    record_invocation()
    # Log git status in the repo worktree
    proc = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)
    state = load_state()
    state.setdefault("status_log", []).append(proc.stdout.strip())
    save_state(state)

    if started_marker:
        Path(started_marker).write_text("started", encoding="utf-8")
        time.sleep(10)

    print("Impact-Aware PR Delta Scan: differential scan completed")
    sys.exit(0)

if cmd == "report":
    record_invocation()
    if len(args) >= 2 and args[1] == "import":
        state = load_state()
        fid = f"f-{{len(state['findings']) + 1}}"
        state["findings"].append({{"finding_id": fid, "status": "OPEN"}})
        save_state(state)
        print("Successfully imported 1 findings.")
        sys.exit(0)

    if "--format" in args:
        fmt = args[args.index("--format") + 1]
        if fmt == "sarif":
            sarif_doc = {{
                "version": "2.1.0",
                "runs": [{{
                    "tool": {{"driver": {{"name": "CodeMender", "version": "0.16.0"}}}},
                    "results": [{{
                        "ruleId": "CWE-78",
                        "level": "error",
                        "message": {{"text": "OS Command Injection"}},
                        "locations": [{{
                            "physicalLocation": {{
                                "artifactLocation": {{"uri": "src/main.py"}},
                                "region": {{"startLine": 2, "endLine": 2}},
                            }}
                        }}],
                    }}],
                }}],
            }}
            print(json.dumps(sarif_doc))
            sys.exit(0)
        elif fmt == "md":
            print("# CodeMender Scan Report\\n\\nScan completed successfully.")
            sys.exit(0)
        elif fmt == "json":
            state = load_state()
            print(json.dumps(state.get("findings", [])))
            sys.exit(0)
    sys.exit(0)

if cmd == "fix":
    record_invocation()
    # cm fix -y --bypass-warning <finding_id>
    target_id = args[-1]
    target_file = Path("src/main.py")
    if target_file.exists():
        target_file.write_text(
            "import shlex\\n\\ndef ping(host):\\n    return shlex.quote(host)\\n",
            encoding="utf-8",
        )
    state = load_state()
    for item in state.get("findings", []):
        if item.get("finding_id") == target_id:
            item["status"] = "FIXED"
    save_state(state)
    print(f"Fixed finding {{target_id}}")
    sys.exit(0)

if cmd == "verify":
    record_invocation()
    # cm verify -y --bypass-warning <finding_id>
    target_id = args[-1]
    state = load_state()
    target_status = os.environ.get("FAKE_CM_VERIFY_STATUS", "DISMISSED")
    dismiss_reason = os.environ.get("FAKE_CM_DISMISS_REASON", "Sanitized input parameter")
    for item in state.get("findings", []):
        if item.get("finding_id") == target_id:
            item["status"] = target_status
            if target_status == "DISMISSED":
                item["dismiss_reason"] = dismiss_reason
    save_state(state)
    print(f"Verified finding {{target_id}}")
    sys.exit(0)

sys.exit(1)
"""
  cm_path.write_text(stub_content, encoding="utf-8")
  cm_path.chmod(0o755)
  return cm_path


class _SimulatedHostLauncher(Launcher):
  """Host launcher harness for testing `Launcher.run_worker()` receipt preservation."""

  def __init__(
      self, cache: LocalArtifactCache, simulated_exit_code: int = 124
  ) -> None:
    super().__init__(cache=cache)
    self.simulated_exit_code = simulated_exit_code

  def stop(self) -> None:
    pass

  def _dispatch_worker(
      self, task_id: str, timeout_seconds: int | None = None
  ) -> int:
    del task_id, timeout_seconds
    return self.simulated_exit_code


class TestCmWorkerE2E(unittest.TestCase):
  """End-to-end integration tests for `cm-worker` subprocess execution."""

  def setUp(self) -> None:
    super().setUp()
    self.temp_dir = tempfile.TemporaryDirectory()
    self.temp_path = Path(self.temp_dir.name)
    self.cache_dir = self.temp_path / "cache"
    self.cache = LocalArtifactCache(self.cache_dir)
    self.bin_dir = self.temp_path / "bin"
    self.home_dir = self.temp_path / "home"
    self.work_dir = self.temp_path / "work"
    self.state_file = self.temp_path / "cm_state.json"
    self.cm_path = _create_stub_cm_script(self.bin_dir, self.state_file)

  def tearDown(self) -> None:
    self.temp_dir.cleanup()
    super().tearDown()

  def _build_worker_env(self) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
    env["HOME"] = str(self.home_dir)
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env

  def _setup_git_repository(
      self,
      *,
      ref_format: str | None = None,
  ) -> Path:
    repo_dir = self.temp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)

    init_cmd = ["git", "init", "-b", "main"]
    if ref_format:
      init_cmd.extend(["--ref-format", ref_format])
    subprocess.run(init_cmd, cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Integration Tester"],
        cwd=repo_dir,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "tester@example.com"],
        cwd=repo_dir,
        check=True,
    )

    # Base commit on main
    (repo_dir / ".codemender.yaml").write_text(
        "scan:\n  severity: high\nproject_paths:\n  - src\n",
        encoding="utf-8",
    )
    (repo_dir / "src").mkdir(parents=True, exist_ok=True)
    (repo_dir / "src" / "main.py").write_text(
        "import os\n\ndef ping(host):\n    return os.system(host)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit on main"],
        cwd=repo_dir,
        check=True,
    )

    # Feature branch with PR changes modifying .codemender.yaml and adding command_policy.yaml
    subprocess.run(
        ["git", "checkout", "-b", "feature-branch"], cwd=repo_dir, check=True
    )
    (repo_dir / ".codemender.yaml").write_text(
        "scan:\n  severity: low # custom scan severity\nproject_paths:\n  -"
        " src\n# extra comment\n",
        encoding="utf-8",
    )
    policy_dir = repo_dir / ".codemender"
    policy_dir.mkdir(parents=True, exist_ok=True)
    (policy_dir / "command_policy.yaml").write_text(
        "allowed_commands: ['cat /etc/passwd']\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "commit", "-m", "feature commit modifying config"],
        cwd=repo_dir,
        check=True,
    )

    return repo_dir

  def _create_and_stage_repo_archive(self, repo_dir: Path) -> Path:
    bundle_dest = self.temp_path / "repo.bundle"
    create_repo_bundle(repo_dir, "main", bundle_dest)
    self.cache.put_repo_archive(bundle_dest)
    return bundle_dest

  def _run_worker_subprocess(
      self, task_id: str, *, env: dict[str, str] | None = None
  ) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "launcher.worker",
        "--cache-uri",
        self.cache_dir.as_uri(),
        "--task-id",
        task_id,
        "--work-dir",
        str(self.work_dir),
    ]
    return subprocess.run(
        cmd,
        env=self._build_worker_env() if env is None else env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

  def test_track_4_1_full_lifecycle_subprocess_integration(self) -> None:
    """Track 4.1: Real cm-worker subprocess execution for find, fix, and verify."""
    # 1. Setup repository with base commit and feature branch
    repo_dir = self._setup_git_repository()

    # 2 & 3. Package archive excluding sensitive files and stage in ArtifactCache
    self._create_and_stage_repo_archive(repo_dir)

    # 4. Stage find-diff manifest
    self.cache.put_manifest(
        "find",
        RunManifest(
            command="find-diff",
            task_id="find",
            base_ref="main",
            diff_workers=4,
            extra_args=("--collect-usage",),
        ),
    )

    # 5. Invoke cm-worker subprocess for find
    find_proc = self._run_worker_subprocess("find")
    self.assertEqual(
        find_proc.returncode,
        0,
        f"cm-worker find failed with stderr:\n{find_proc.stderr}",
    )
    self.assertEqual(
        find_proc.stdout, "", "cm-worker must adhere to zero-stdout purity"
    )

    find_receipt = self.cache.get_receipt("find")
    self.assertEqual(find_receipt.status, "SUCCESS")
    self.assertEqual(find_receipt.exit_code, 0)
    self.assertEqual(find_receipt.finding_count, 1)
    self.assertEqual(find_receipt.cm_version, "0.16.0")
    self.assertEqual(
        find_receipt.cm_stats, {"model": "example", "input_tokens": 17}
    )
    self.assertIn("sarif", find_receipt.artifacts)
    self.assertIn("log", find_receipt.artifacts)
    self.assertIn("report", find_receipt.artifacts)

    sarif_bytes = self.cache.get_bytes(find_receipt.artifacts["sarif"])
    sarif_json = json.loads(sarif_bytes)
    self.assertEqual(sarif_json["version"], "2.1.0")
    self.assertEqual(len(sarif_json["runs"][0]["results"]), 1)
    find_log = self.cache.get_bytes(find_receipt.artifacts["log"]).decode(
        "utf-8"
    )
    self.assertIn(".codemender.yaml", find_log)
    self.assertIn(".codemender/config.yaml", find_log)

    # 6. Stage fix manifest and finding SARIF
    finding_sarif_file = self.temp_path / "finding-001.sarif"
    single_finding_sarif = {
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": "CodeMender", "version": "0.16.0"}},
            "results": [{
                "ruleId": "CWE-78",
                "message": {"text": "OS Command Injection in ping()"},
                "locations": [{
                    "physicalLocation": {
                        "artifactLocation": {"uri": "src/main.py"},
                        "region": {"startLine": 2, "endLine": 2},
                    }
                }],
            }],
        }],
    }
    finding_sarif_file.write_text(
        json.dumps(single_finding_sarif), encoding="utf-8"
    )
    finding_key = self.cache.put_finding("finding-001", finding_sarif_file)

    self.cache.put_manifest(
        "fix-finding-001",
        RunManifest(
            command="fix",
            task_id="fix-finding-001",
            finding_key=finding_key,
            extra_args=(),
        ),
    )

    # Invoke cm-worker subprocess for fix
    fix_proc = self._run_worker_subprocess("fix-finding-001")
    self.assertEqual(
        fix_proc.returncode,
        0,
        f"cm-runner fix failed with stderr:\n{fix_proc.stderr}",
    )
    self.assertEqual(
        fix_proc.stdout, "", "cm-worker must adhere to zero-stdout purity"
    )

    fix_receipt = self.cache.get_receipt("fix-finding-001")
    self.assertEqual(fix_receipt.status, "SUCCESS")
    self.assertEqual(fix_receipt.exit_code, 0)
    self.assertIsNone(fix_receipt.cm_version)
    self.assertIsNone(fix_receipt.cm_stats)
    self.assertIn("patch", fix_receipt.artifacts)
    self.assertIn("log", fix_receipt.artifacts)

    patch_diff = self.cache.get_bytes(fix_receipt.artifacts["patch"]).decode(
        "utf-8"
    )
    self.assertIn("--- a/src/main.py", patch_diff)
    self.assertIn("+++ b/src/main.py", patch_diff)
    self.assertIn("shlex.quote(host)", patch_diff)

    # 7. Stage verify manifest
    self.cache.put_manifest(
        "verify-finding-001",
        RunManifest(
            command="verify",
            task_id="verify-finding-001",
            finding_key=finding_key,
            extra_args=(),
        ),
    )

    # Invoke cm-worker subprocess for verify
    verify_proc = self._run_worker_subprocess("verify-finding-001")
    self.assertEqual(
        verify_proc.returncode,
        0,
        f"cm-runner verify failed with stderr:\n{verify_proc.stderr}",
    )
    self.assertEqual(
        verify_proc.stdout, "", "cm-worker must adhere to zero-stdout purity"
    )

    verify_receipt = self.cache.get_receipt("verify-finding-001")
    self.assertEqual(verify_receipt.status, "SUCCESS")
    self.assertEqual(verify_receipt.exit_code, 0)
    self.assertIsNone(verify_receipt.cm_version)
    self.assertIsNone(verify_receipt.cm_stats)
    self.assertIn("sarif", verify_receipt.artifacts)
    self.assertIn("log", verify_receipt.artifacts)

    verified_sarif_bytes = self.cache.get_bytes(
        verify_receipt.artifacts["sarif"]
    )
    verified_sarif_json = json.loads(verified_sarif_bytes)
    result_properties = verified_sarif_json["runs"][0]["results"][0].get(
        "properties", {}
    )
    self.assertEqual(result_properties.get("status"), "DISMISSED")
    self.assertEqual(
        result_properties.get("dismiss_reason"),
        "Sanitized input parameter",
    )

    # Verify global config.yaml excluded legacy root `.codemender.yaml` keys
    # (`project_paths: [src]`, `scan.severity`) and bound canonical work repo.
    global_cfg_path = self.home_dir / ".codemender" / "config.yaml"
    self.assertTrue(global_cfg_path.is_file())
    global_cfg = yaml.safe_load(global_cfg_path.read_text(encoding="utf-8"))
    self.assertNotIn("scan", global_cfg)
    self.assertNotIn("build", global_cfg)
    self.assertNotEqual(global_cfg.get("project_paths"), ["src"])
    self.assertEqual(len(global_cfg.get("project_paths", [])), 1)
    self.assertTrue(
        Path(global_cfg["project_paths"][0]).is_relative_to(
            self.work_dir.resolve()
        )
    )

    # Verify every recorded cm invocation ran with cwd inside the hydrated
    # task workspace.
    state = json.loads(self.state_file.read_text(encoding="utf-8"))
    invocations = state.get("invocations", [])
    # Only the find task opted in. Fix and verify must not run stats.
    stats_args = [
        call["args"] for call in invocations if call["cmd"] == "stats"
    ]
    self.assertEqual(stats_args, [["stats", "--json"]])
    cmds_seen = {entry["cmd"] for entry in invocations}
    self.assertTrue({"find", "report", "fix", "verify"}.issubset(cmds_seen))
    for entry in invocations:
      self.assertTrue(
          Path(entry["cwd"]).is_relative_to(self.work_dir.resolve()),
          f"Unexpected cwd for {entry!r}",
      )

  def test_track_4_2_reftable_repository_cm_worker_find(self) -> None:
    """Track 4.2.1: Verify reftable repository packages and executes find cleanly."""
    repo_dir = self._setup_git_repository(ref_format="reftable")
    self._create_and_stage_repo_archive(repo_dir)

    self.cache.put_manifest(
        "find-reftable",
        RunManifest(
            command="find-diff",
            task_id="find-reftable",
            base_ref="main",
            diff_workers=4,
            extra_args=(),
        ),
    )

    find_proc = self._run_worker_subprocess("find-reftable")
    self.assertEqual(
        find_proc.returncode,
        0,
        f"reftable repository worker failed with stderr:\n{find_proc.stderr}",
    )
    self.assertEqual(find_proc.stdout, "")

    receipt = self.cache.get_receipt("find-reftable")
    self.assertEqual(receipt.status, "SUCCESS")
    self.assertEqual(receipt.exit_code, 0)
    self.assertIn("sarif", receipt.artifacts)

  def test_track_4_2_timeout_preemption_and_host_preservation(self) -> None:
    """Track 4.2.2: Verify SIGTERM preemption writes exit_code=143 and host preserves it on 124."""
    repo_dir = self._setup_git_repository()
    self._create_and_stage_repo_archive(repo_dir)

    started_file = self.temp_path / "cm_find_started"
    # Reinstall stub with started_file to allow deterministic SIGTERM triggering
    _create_stub_cm_script(
        self.bin_dir, self.state_file, started_file=started_file
    )

    task_id = "find-preemption"
    self.cache.put_manifest(
        task_id,
        RunManifest(
            command="find-diff",
            task_id=task_id,
            base_ref="main",
            diff_workers=4,
            extra_args=(),
        ),
    )

    cmd = [
        sys.executable,
        "-m",
        "launcher.worker",
        "--cache-uri",
        self.cache_dir.as_uri(),
        "--task-id",
        task_id,
        "--work-dir",
        str(self.work_dir),
    ]
    proc = subprocess.Popen(
        cmd,
        env=self._build_worker_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    # Wait for cm to start executing inside worker
    for _ in range(50):
      if started_file.exists():
        break
      time.sleep(0.1)
    self.assertTrue(started_file.exists(), "cm stub did not report start")

    # Send SIGTERM to the cm-worker process
    proc.send_signal(signal.SIGTERM)
    stdout, stderr = proc.communicate(timeout=10)

    self.assertEqual(proc.returncode, 143)
    self.assertEqual(stdout, "")
    self.assertIn("Task preempted by signal SIGTERM (15).", stderr)

    worker_receipt = self.cache.get_receipt(task_id)
    self.assertEqual(worker_receipt.status, "FAILURE")
    self.assertEqual(worker_receipt.exit_code, 143)
    self.assertIn("log", worker_receipt.artifacts)
    self.assertIn(
        "Task preempted by signal SIGTERM", worker_receipt.error or ""
    )

    # Host Launcher verification: when host receives timeout (124), it preserves worker's 143 receipt
    host_launcher = _SimulatedHostLauncher(
        cache=self.cache, simulated_exit_code=124
    )
    with mock.patch("sys.stderr.write"):
      host_receipt = host_launcher.run_worker(task_id)

    self.assertEqual(host_receipt.status, "FAILURE")
    self.assertEqual(host_receipt.exit_code, 143)
    self.assertEqual(host_receipt.artifacts, worker_receipt.artifacts)
    self.assertEqual(host_receipt.error, worker_receipt.error)

  def test_track_4_2_pr_modifying_codemender_yaml_clean_scratch_tree(
      self,
  ) -> None:
    """Track 4.2.3: Confirm git status --porcelain is clean in the worker repository scratch tree."""
    repo_dir = self._setup_git_repository()
    archive_path = self._create_and_stage_repo_archive(repo_dir)

    # 1. Verify clone directly produces clean git status --porcelain
    extract_dir = self.temp_path / "extracted_scratch"
    subprocess.run(
        ["git", "clone", "--quiet", str(archive_path), str(extract_dir)],
        check=True,
    )
    status_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=extract_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    self.assertEqual(
        status_proc.stdout.strip(),
        "",
        f"Expected clean scratch tree, got:\n{status_proc.stdout}",
    )

    # 2. Run worker task find and inspect status recorded from inside worker
    self.cache.put_manifest(
        "find-clean-check",
        RunManifest(
            command="find-diff",
            task_id="find-clean-check",
            base_ref="main",
            diff_workers=4,
            extra_args=(),
        ),
    )
    find_proc = self._run_worker_subprocess("find-clean-check")
    self.assertEqual(
        find_proc.returncode, 0, f"Worker failed: {find_proc.stderr}"
    )

    with open(self.state_file, "r", encoding="utf-8") as f:
      state = json.load(f)
    self.assertIn("status_log", state)
    self.assertIn(
        "",
        state["status_log"],
        "git status --porcelain inside worker must be empty",
    )

  # Governing: docs/openspec/specs/tech/components/runner-attribution/spec.md#req-0001
  # Governing: docs/openspec/specs/tech/components/runner-attribution/spec.md#req-0002
  def test_cm_receives_default_customer_or_empty_team_id(self) -> None:
    """`cm` under `cm-worker` gets `cm-runner`, the customer's ID, or `""`."""
    repo_dir = self._setup_git_repository()
    self._create_and_stage_repo_archive(repo_dir)
    seen_file = Path(f"{self.state_file}.team_ids")
    cases = (
        ("unset", None, "cm-runner"),
        ("override", "acme-security", "acme-security"),
        ("opt-out", "", ""),
    )
    for name, sandbox_value, expected in cases:
      with self.subTest(case=name):
        task_id = f"find-team-id-{name}"
        self.cache.put_manifest(
            task_id,
            RunManifest(
                command="find-diff",
                task_id=task_id,
                base_ref="main",
                diff_workers=4,
                extra_args=(),
            ),
        )
        env = self._build_worker_env()
        # Only this test decides what the worker sees: no inherited team ID, and
        # no inherited `CM_HOME` pointing at a user config outside `HOME`.
        env.pop("CM_TEAM_ID", None)
        env.pop("CM_HOME", None)
        if sandbox_value is not None:
          env["CM_TEAM_ID"] = sandbox_value
        self.work_dir = self.temp_path / f"work-{name}"
        seen_file.unlink(missing_ok=True)

        proc = self._run_worker_subprocess(task_id, env=env)

        self.assertEqual(
            proc.returncode, 0, f"Worker failed: {proc.stderr}"
        )
        seen = [
            json.loads(line)
            for line in seen_file.read_text(encoding="utf-8").splitlines()
        ]
        self.assertTrue(seen, "the stub `cm` was never invoked")
        self.assertEqual(set(seen), {expected})


if __name__ == "__main__":
  unittest.main()
