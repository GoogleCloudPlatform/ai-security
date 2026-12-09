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

# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
"""Hermetic unit and static parity tests for Layer 3 Cloud Run Job and GitHub Actions workflow ceilings (`Timeouts` REQ-0003)."""

import ast
import importlib
import inspect
from pathlib import Path
import re
import sys
from typing import Mapping, Optional
import unittest

import yaml

_THIS_DIR = Path(__file__).resolve().parent
_TOOLKIT_ROOT = _THIS_DIR.parents[4]
if not (_TOOLKIT_ROOT / "packages").is_dir():
  _TOOLKIT_ROOT = _THIS_DIR.parents[5]
_GIT_ROOT = next(
    (p for p in (_TOOLKIT_ROOT, *_TOOLKIT_ROOT.parents) if (p / ".github" / "workflows").is_dir()),
    _TOOLKIT_ROOT,
)

for _pkg in ("codemender", "launcher", "repohost"):
  _pkg_src = str(_TOOLKIT_ROOT / "packages" / _pkg / "src")
  if _pkg_src not in sys.path:
    sys.path.insert(0, _pkg_src)

from codemender import timeouts as codemender_timeouts  # pylint: disable=g-import-not-at-top
from launcher import timeouts as launcher_timeouts  # pylint: disable=g-import-not-at-top
from repohost.github import gha_runner  # pylint: disable=g-import-not-at-top

_MANIFEST_REL_PATHS = (
    "terraform/variables.tf",
    "terraform/modules/gcp/variables.tf",
    "terraform/modules/gcp/compute.tf",
    "terraform/terraform.tfvars.example",
    ".github/workflows/codemender-cicd-scan.yml",
    ".github/SETUP.md",
)

_FENCED_YAML_RE = re.compile(
    r"```ya?ml\s*\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)


def _extract_hcl_block(hcl_text: str, header_pattern: str) -> Optional[str]:
  """Extracts the balanced `{ ... }` body following `header_pattern` in HCL."""
  match = re.search(header_pattern, hcl_text, re.MULTILINE)
  if not match:
    return None
  brace_start = match.end() - 1
  assert hcl_text[brace_start] == "{"
  depth = 0
  idx = brace_start
  length = len(hcl_text)
  while idx < length:
    ch = hcl_text[idx]
    if ch == "#" or hcl_text[idx : idx + 2] == "//":
      newline = hcl_text.find("\n", idx)
      if newline == -1:
        break
      idx = newline + 1
      continue
    if ch == "{":
      depth += 1
    elif ch == "}":
      depth -= 1
      if depth == 0:
        return hcl_text[brace_start + 1 : idx]
    idx += 1
  return None


def verify_layer3_manifests_parity(
    *,
    sandbox_job_timeout_seconds: int,
    workflow_timeout_minutes: Optional[int],
    max_layer2_container_timeout_seconds: int,
    manifests: Mapping[str, str],
) -> None:
  """Verifies cross-language Layer 3 timeout parity across Terraform and GitHub Actions manifests.

  Args:
    sandbox_job_timeout_seconds: Python Layer 3 sandbox job ceiling in seconds.
    workflow_timeout_minutes: Python Layer 3 GitHub Actions workflow ceiling in
      minutes.
    max_layer2_container_timeout_seconds: Maximum Layer 2 container timeout in
      seconds (must sit at least 300s below `sandbox_job_timeout_seconds`).
    manifests: Mapping of repository-relative manifest path to file text.

  Raises:
    AssertionError: If any manifest is missing or out of sync with the Python
      Layer 3 timeout ceiling, explicitly naming the out-of-sync manifest.
  """
  if sandbox_job_timeout_seconds <= 0:
    raise AssertionError(
        f"SANDBOX_JOB_TIMEOUT_SECONDS must be > 0, got {sandbox_job_timeout_seconds!r}"
    )
  if workflow_timeout_minutes is None or workflow_timeout_minutes <= 0:
    raise AssertionError(
        f"WORKFLOW_TIMEOUT_MINUTES must be > 0, got {workflow_timeout_minutes!r}"
    )
  if workflow_timeout_minutes != sandbox_job_timeout_seconds // 60:
    raise AssertionError(
        f"WORKFLOW_TIMEOUT_MINUTES ({workflow_timeout_minutes}) must equal "
        f"SANDBOX_JOB_TIMEOUT_SECONDS // 60 ({sandbox_job_timeout_seconds // 60})"
    )
  if (
      sandbox_job_timeout_seconds - max_layer2_container_timeout_seconds
      < 300
  ):
    raise AssertionError(
        f"SANDBOX_JOB_TIMEOUT_SECONDS ({sandbox_job_timeout_seconds}s) must exceed "
        f"max Layer 2 container ceiling ({max_layer2_container_timeout_seconds}s) by >= 300s"
    )

  expected_hcl_duration = f"{sandbox_job_timeout_seconds}s"

  for tf_vars_path in (
      "terraform/variables.tf",
      "terraform/modules/gcp/variables.tf",
  ):
    content = manifests.get(tf_vars_path)
    if content is None:
      raise AssertionError(f"Missing manifest {tf_vars_path}")
    block = _extract_hcl_block(
        content, r'^\s*variable\s+"runner_timeout"\s*\{'
    )
    if block is None:
      raise AssertionError(
          f"{tf_vars_path}: missing `variable \"runner_timeout\"` block"
      )
    default_match = re.search(
        r'^\s*default\s*=\s*"([^"]+)"', block, re.MULTILINE
    )
    actual_default = default_match.group(1) if default_match else None
    if actual_default != expected_hcl_duration:
      raise AssertionError(
          f"{tf_vars_path}: runner_timeout default is {actual_default!r}, "
          f"expected {expected_hcl_duration!r}"
      )

  compute_path = "terraform/modules/gcp/compute.tf"
  compute_content = manifests.get(compute_path)
  if compute_content is None:
    raise AssertionError(f"Missing manifest {compute_path}")
  job_block = _extract_hcl_block(
      compute_content,
      r'^\s*resource\s+"google_cloud_run_v2_job"\s+"runner"\s*\{',
  )
  if job_block is None:
    raise AssertionError(
        f"{compute_path}: missing `resource \"google_cloud_run_v2_job\" \"runner\"` block"
    )
  timeout_match = re.search(
      r"^\s*timeout\s*=\s*([^\s#]+)", job_block, re.MULTILINE
  )
  actual_timeout_expr = timeout_match.group(1) if timeout_match else None
  if actual_timeout_expr != "var.runner_timeout":
    raise AssertionError(
        f"{compute_path}: google_cloud_run_v2_job.runner timeout is "
        f"{actual_timeout_expr!r}, expected 'var.runner_timeout'"
    )

  tfvars_path = "terraform/terraform.tfvars.example"
  tfvars_content = manifests.get(tfvars_path)
  if tfvars_content is None:
    raise AssertionError(f"Missing manifest {tfvars_path}")
  tfvars_match = re.search(
      r'^\s*(?:#\s*)?runner_timeout\s*=\s*"([^"]+)"',
      tfvars_content,
      re.MULTILINE,
  )
  actual_tfvars = tfvars_match.group(1) if tfvars_match else None
  if actual_tfvars != expected_hcl_duration:
    raise AssertionError(
        f"{tfvars_path}: runner_timeout example is {actual_tfvars!r}, "
        f"expected {expected_hcl_duration!r}"
    )

  workflow_path = ".github/workflows/codemender-cicd-scan.yml"
  workflow_content = manifests.get(workflow_path)
  if workflow_content is None:
    raise AssertionError(f"Missing manifest {workflow_path}")
  workflow_doc = yaml.safe_load(workflow_content)
  jobs = (workflow_doc or {}).get("jobs") if isinstance(workflow_doc, dict) else None
  if not isinstance(jobs, dict) or not jobs:
    raise AssertionError(f"{workflow_path}: no workflow jobs found")
  step_jobs = {
      name: cfg
      for name, cfg in jobs.items()
      if isinstance(cfg, dict) and "steps" in cfg
  }
  if not step_jobs:
    raise AssertionError(f"{workflow_path}: no step-based jobs found")
  for job_name, job_cfg in step_jobs.items():
    actual_minutes = job_cfg.get("timeout-minutes")
    if actual_minutes != workflow_timeout_minutes:
      raise AssertionError(
          f"{workflow_path}: job {job_name!r} timeout-minutes is "
          f"{actual_minutes!r}, expected {workflow_timeout_minutes}"
      )

  setup_path = ".github/SETUP.md"
  setup_content = manifests.get(setup_path)
  if setup_content is None:
    raise AssertionError(f"Missing manifest {setup_path}")
  composite_jobs_checked = 0
  for yaml_match in _FENCED_YAML_RE.finditer(setup_content):
    parsed = yaml.safe_load(yaml_match.group(1))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("jobs"), dict):
      continue
    for job_name, job_cfg in parsed["jobs"].items():
      if isinstance(job_cfg, dict) and "steps" in job_cfg:
        composite_jobs_checked += 1
        actual_minutes = job_cfg.get("timeout-minutes")
        if actual_minutes != workflow_timeout_minutes:
          raise AssertionError(
              f"{setup_path}: composite-action job {job_name!r} timeout-minutes "
              f"is {actual_minutes!r}, expected {workflow_timeout_minutes}"
          )
  if composite_jobs_checked == 0:
    raise AssertionError(
        f"{setup_path}: no composite-action workflow YAML block with steps found"
    )


def _load_repo_manifests() -> dict[str, str]:
  result: dict[str, str] = {}
  for rel_path in _MANIFEST_REL_PATHS:
    base = _GIT_ROOT if rel_path.startswith(".github/workflows/") else _TOOLKIT_ROOT
    result[rel_path] = (base / rel_path).read_text(encoding="utf-8")
  return result


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
class TestGhaRunnerTimeoutDerivation(unittest.TestCase):
  """Verifies `gha_runner` derives workflow and fix ceilings from `launcher.timeouts`."""

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
  def test_gha_runner_exports_workflow_timeout_minutes_and_uses_launcher_timeouts(
      self,
  ):
    self.assertTrue(
        hasattr(gha_runner, "WORKFLOW_TIMEOUT_MINUTES"),
        "gha_runner must define WORKFLOW_TIMEOUT_MINUTES",
    )
    self.assertEqual(gha_runner.WORKFLOW_TIMEOUT_MINUTES, 60)
    self.assertEqual(
        gha_runner.WORKFLOW_TIMEOUT_MINUTES,
        launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS // 60,
    )

    self.assertEqual(gha_runner.FIX_CONTAINER_TIMEOUT_SECONDS, 3300)
    self.assertEqual(
        gha_runner.FIX_CONTAINER_TIMEOUT_SECONDS,
        launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS,
    )
    self.assertFalse(
        hasattr(gha_runner, "FIX_TIMEOUT_SECONDS"),
        "Standalone FIX_TIMEOUT_SECONDS must be replaced by FIX_CONTAINER_TIMEOUT_SECONDS",
    )

    source_path = inspect.getsourcefile(gha_runner)
    assert source_path is not None
    source_text = Path(source_path).read_text(encoding="utf-8")
    tree = ast.parse(source_text, filename=source_path)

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

    self.assertTrue(
        any(
            m == "launcher.timeouts" or m.startswith("launcher.timeouts.")
            for m in imported
        ),
        "gha_runner.py must import timeout ceilings from launcher.timeouts",
    )

    # Confirm no standalone `55 * 60` literal remains in `gha_runner.py`.
    for node in ast.walk(tree):
      if (
          isinstance(node, ast.BinOp)
          and isinstance(node.op, ast.Mult)
          and isinstance(node.left, ast.Constant)
          and isinstance(node.right, ast.Constant)
      ):
        self.assertNotEqual(
            (node.left.value, node.right.value),
            (55, 60),
            "Standalone hardcoded `55 * 60` literal must be removed from gha_runner.py",
        )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
  def test_reload_propagates_launcher_timeouts_changes_to_gha_runner(self):
    try:
      launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS = 3900
      launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS = 4200
      importlib.reload(gha_runner)

      self.assertEqual(gha_runner.WORKFLOW_TIMEOUT_MINUTES, 70)
      self.assertEqual(gha_runner.FIX_CONTAINER_TIMEOUT_SECONDS, 3900)
    finally:
      importlib.reload(codemender_timeouts)
      importlib.reload(launcher_timeouts)
      importlib.reload(gha_runner)


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
class TestTerraformAndWorkflowCeilingParity(unittest.TestCase):
  """Verifies static parity across `terraform/` and `.github/` manifests and drift rejection."""

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
  def test_repository_manifests_match_python_layer3_ceilings(self):
    manifests = _load_repo_manifests()
    max_layer2 = max(
        launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
        launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS,
        launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS,
    )
    verify_layer3_manifests_parity(
        sandbox_job_timeout_seconds=launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS,
        workflow_timeout_minutes=getattr(
            gha_runner, "WORKFLOW_TIMEOUT_MINUTES", None
        ),
        max_layer2_container_timeout_seconds=max_layer2,
        manifests=manifests,
    )

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
  def test_scenario_drift_between_python_layer3_ceiling_and_manifests_is_rejected(
      self,
  ):
    """Scenario: Drift Between Python Layer 3 Ceiling and Terraform or Workflow Manifests Is Rejected."""
    try:
      codemender_timeouts.FIX_TIMEOUT_SEC = 3600.0
      importlib.reload(launcher_timeouts)
      importlib.reload(gha_runner)

      self.assertEqual(launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS, 4200)
      self.assertEqual(
          getattr(gha_runner, "WORKFLOW_TIMEOUT_MINUTES", None), 70
      )

      synced_4200_manifests = {
          "terraform/variables.tf": (
              'variable "runner_timeout" {\n'
              "  type    = string\n"
              '  default = "4200s"\n'
              "}\n"
          ),
          "terraform/modules/gcp/variables.tf": (
              'variable "runner_timeout" {\n'
              "  type    = string\n"
              '  default = "4200s"\n'
              "}\n"
          ),
          "terraform/modules/gcp/compute.tf": (
              'resource "google_cloud_run_v2_job" "runner" {\n'
              "  template {\n"
              "    template {\n"
              "      timeout = var.runner_timeout\n"
              "    }\n"
              "  }\n"
              "}\n"
          ),
          "terraform/terraform.tfvars.example": '# runner_timeout = "4200s"\n',
          ".github/workflows/codemender-cicd-scan.yml": (
              "name: CodeMender\n"
              "jobs:\n"
              "  codemender:\n"
              "    runs-on: ubuntu-latest\n"
              "    timeout-minutes: 70\n"
              "    steps:\n"
              "      - uses: actions/checkout@v4\n"
          ),
          ".github/SETUP.md": (
              "# Setup\n\n"
              "```yaml\n"
              "name: CodeMender\n"
              "jobs:\n"
              "  codemender:\n"
              "    runs-on: ubuntu-latest\n"
              "    timeout-minutes: 70\n"
              "    steps:\n"
              "      - uses: actions/checkout@v4\n"
              "```\n"
          ),
      }

      max_l2 = max(
          launcher_timeouts.FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
          launcher_timeouts.FIX_CONTAINER_TIMEOUT_SECONDS,
          launcher_timeouts.VERIFY_CONTAINER_TIMEOUT_SECONDS,
      )

      # Sanity check: synchronized synthetic manifests at 4200s / 70m pass cleanly.
      verify_layer3_manifests_parity(
          sandbox_job_timeout_seconds=launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS,
          workflow_timeout_minutes=gha_runner.WORKFLOW_TIMEOUT_MINUTES,
          max_layer2_container_timeout_seconds=max_l2,
          manifests=synced_4200_manifests,
      )

      stale_mutations = {
          "terraform/variables.tf": (
              'variable "runner_timeout" {\n'
              "  type    = string\n"
              '  default = "3600s"\n'
              "}\n"
          ),
          "terraform/modules/gcp/variables.tf": (
              'variable "runner_timeout" {\n'
              "  type    = string\n"
              '  default = "3600s"\n'
              "}\n"
          ),
          "terraform/modules/gcp/compute.tf": (
              'resource "google_cloud_run_v2_job" "runner" {\n'
              "  template {\n"
              "    template {\n"
              '      timeout = "3600s"\n'
              "    }\n"
              "  }\n"
              "}\n"
          ),
          "terraform/terraform.tfvars.example": '# runner_timeout = "3600s"\n',
          ".github/workflows/codemender-cicd-scan.yml": (
              "name: CodeMender\n"
              "jobs:\n"
              "  codemender:\n"
              "    runs-on: ubuntu-latest\n"
              "    timeout-minutes: 60\n"
              "    steps:\n"
              "      - uses: actions/checkout@v4\n"
          ),
          ".github/SETUP.md": (
              "# Setup\n\n"
              "```yaml\n"
              "name: CodeMender\n"
              "jobs:\n"
              "  codemender:\n"
              "    runs-on: ubuntu-latest\n"
              "    timeout-minutes: 60\n"
              "    steps:\n"
              "      - uses: actions/checkout@v4\n"
              "```\n"
          ),
      }

      for stale_manifest, stale_text in stale_mutations.items():
        with self.subTest(manifest=stale_manifest):
          drifted = dict(synced_4200_manifests)
          drifted[stale_manifest] = stale_text
          with self.assertRaises(AssertionError) as ctx:
            verify_layer3_manifests_parity(
                sandbox_job_timeout_seconds=launcher_timeouts.SANDBOX_JOB_TIMEOUT_SECONDS,
                workflow_timeout_minutes=gha_runner.WORKFLOW_TIMEOUT_MINUTES,
                max_layer2_container_timeout_seconds=max_l2,
                manifests=drifted,
            )
          self.assertIn(
              stale_manifest,
              str(ctx.exception),
              f"Parity failure must name out-of-sync manifest {stale_manifest!r}",
          )
    finally:
      importlib.reload(codemender_timeouts)
      importlib.reload(launcher_timeouts)
      importlib.reload(gha_runner)


if __name__ == "__main__":
  unittest.main()
