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

# Governing: docs/openspec/specs/tech/components/runner-attribution/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/runner-attribution/spec.md#req-0002
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0002
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0008
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0009
"""Global baseline configuration and legacy repo-config deprecation warnings."""

from dataclasses import dataclass
import logging
import os
from pathlib import Path
from typing import Optional

import yaml

logger = logging.getLogger("codemender-orchestrator")

# cm sandbox network profiles (`sandbox` -> `network.profile` in cm's config.yaml).
#   permissive-closed: cm's own default. The sandbox gets its own network
#                      namespace, so the agent's commands have no network.
#   permissive-open:   cm skips the network namespace, so the agent's commands
#                      have full network access. Explicit opt-in only.
# cm treats every value other than `permissive-open` as closed.
SANDBOX_NETWORK_CLOSED = "permissive-closed"
SANDBOX_NETWORK_OPEN = "permissive-open"

LEGACY_REPO_CONFIG_FILENAMES = (
    ".codemender.yaml",
    "codemender.yaml",
    ".codemender.yml",
    "codemender.yml",
)


@dataclass(frozen=True)
class OrchestratorConfig:
  """Centralized immutable configuration for the CodeMender Orchestrator."""

  sandbox_enabled: bool = True
  sandbox_network_profile: str = SANDBOX_NETWORK_CLOSED

  @classmethod
  def from_env(cls) -> "OrchestratorConfig":
    """Loads configuration from environment variables safely in one place."""
    sandbox_env = os.environ.get("CODEMENDER_SANDBOX_ENABLED")
    if sandbox_env is not None and sandbox_env.strip():
      sandbox_enabled = sandbox_env.strip().lower() not in (
          "false",
          "0",
          "no",
          "off",
      )
    else:
      sandbox_enabled = True

    # Closed by default: `permissive-open` gives the agent's commands full
    # network access, so it must be requested explicitly.
    sandbox_network_profile = os.environ.get(
        "CODEMENDER_SANDBOX_NETWORK_PROFILE", SANDBOX_NETWORK_CLOSED
    )

    return cls(
        sandbox_enabled=sandbox_enabled,
        sandbox_network_profile=sandbox_network_profile,
    )


# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0009
def warn_legacy_repo_configs(repo_dir: Path | str) -> list[str]:
  """Logs a deprecation warning for any legacy root `.codemender.y(a)ml` entry."""
  repo_path = Path(repo_dir).expanduser().resolve()
  found: list[str] = []
  for filename in LEGACY_REPO_CONFIG_FILENAMES:
    if os.path.lexists(repo_path / filename):
      found.append(filename)
      logger.warning(
          "Ignoring deprecated repository configuration %s in %s; migrate"
          " project-scoped settings to .codemender/config.yaml.",
          filename,
          repo_path,
      )
  return found


def _read_existing_user_team_id(config_path: str) -> tuple[bool, object]:
  """Returns `(True, value)` when `config_path` defines top-level `team_id`."""
  try:
    with open(config_path, "r", encoding="utf-8") as f:
      existing = yaml.safe_load(f)
  except Exception:  # pylint: disable=broad-exception-caught
    return (False, None)
  if isinstance(existing, dict) and "team_id" in existing:
    return (True, existing["team_id"])
  return (False, None)


def write_codemender_config(
    repo_dir: str,
    config: Optional[OrchestratorConfig] = None,
    *,
    warn_on_overwrite: bool = True,
) -> None:
  """Writes a clean global baseline to ~/.codemender/config.yaml.

  Logs a warning when overwriting an existing config unless
  `warn_on_overwrite` is False (for example, right after `cm init` creates a
  fresh stock file).
  """
  cfg = config or OrchestratorConfig.from_env()
  canon_repo = str(Path(repo_dir).expanduser().resolve())
  home_dir = os.path.expanduser("~")
  global_config_path = os.path.join(home_dir, ".codemender", "config.yaml")

  warn_legacy_repo_configs(canon_repo)
  if warn_on_overwrite and os.path.lexists(global_config_path):
    logger.warning(
        "Overwriting existing global CodeMender configuration at %s with"
        " runner baseline defaults; pass --no-init to repository commands to"
        " preserve an existing config.",
        global_config_path,
    )
  has_user_team_id, user_team_id = _read_existing_user_team_id(
      global_config_path
  )

  config_data = {
      "vcs": {
          "type": "git",
      },
      "project_paths": [canon_repo],
      "sandbox": {
          "enabled": cfg.sandbox_enabled,
          "mounts": {
              "target_dir": canon_repo,
          },
          "network": {
              "profile": cfg.sandbox_network_profile,
          },
      },
      "execution": {
          "interactive_mode": False,
      },
      "tools": {
          "confirm_commands": False,
          "confirm_writes": False,
      },
  }
  if has_user_team_id:
    config_data["team_id"] = user_team_id

  try:
    os.makedirs(os.path.dirname(global_config_path), exist_ok=True)
    tmp_config_path = global_config_path + ".tmp"
    with open(tmp_config_path, "w", encoding="utf-8") as f:
      yaml.safe_dump(config_data, f, default_flow_style=False)
    os.replace(tmp_config_path, global_config_path)
    logger.info(
        "Successfully wrote global baseline configuration to %s",
        global_config_path,
    )
  except Exception as e:  # pylint: disable=broad-exception-caught
    logger.error("Failed to write global config.yaml: %s", e)
