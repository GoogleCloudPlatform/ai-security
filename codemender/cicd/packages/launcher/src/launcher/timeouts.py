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
"""Layer 2 container and Layer 3 sandbox job timeout budgets.

Derives outer per-command container ceilings and the single-task sandbox job
ceiling directly from `codemender.timeouts` so `0 < Layer 1 < Layer 2 < Layer 3`
overhead buffers remain automatically synchronized whenever a Layer 1 budget is
adjusted.
"""

from codemender import timeouts as _cm_timeouts

# Minimum overhead buffer between an inner `cm` subcommand timeout (Layer 1)
# and the enclosing task container ceiling (Layer 2) for workspace staging,
# finding import, working-tree reset, and artifact upload (5 minutes).
CONTAINER_OVERHEAD_BUFFER_SEC: int = 5 * 60

# Ceiling for `cm find --diff` container: 30m + 5m buffer (35 minutes / 2100s).
FIND_DIFF_CONTAINER_TIMEOUT_SECONDS: int = (
    int(_cm_timeouts.FIND_DIFF_TIMEOUT_SEC) + CONTAINER_OVERHEAD_BUFFER_SEC
)

# Ceiling for `cm fix` container: 50m + 5m buffer (55 minutes / 3300s).
FIX_CONTAINER_TIMEOUT_SECONDS: int = (
    int(_cm_timeouts.FIX_TIMEOUT_SEC) + CONTAINER_OVERHEAD_BUFFER_SEC
)

# Ceiling for `cm verify` container: 50m + 5m buffer (55 minutes / 3300s).
VERIFY_CONTAINER_TIMEOUT_SECONDS: int = (
    int(_cm_timeouts.VERIFY_TIMEOUT_SEC) + CONTAINER_OVERHEAD_BUFFER_SEC
)

# Minimum overhead buffer between the maximum Layer 2 container ceiling and the
# enclosing single-task sandbox job ceiling (Layer 3) (5 minutes).
JOB_OVERHEAD_BUFFER_SEC: int = 5 * 60

# Layer 3 Cloud Run / single-task sandbox job ceiling: max Layer 2 + 5m buffer
# (60 minutes / 1 hour / 3600s).
SANDBOX_JOB_TIMEOUT_SECONDS: int = (
    max(
        FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
        FIX_CONTAINER_TIMEOUT_SECONDS,
        VERIFY_CONTAINER_TIMEOUT_SECONDS,
    )
    + JOB_OVERHEAD_BUFFER_SEC
)

_COMMAND_CONTAINER_TIMEOUTS = {
    "find-diff": FIND_DIFF_CONTAINER_TIMEOUT_SECONDS,
    "fix": FIX_CONTAINER_TIMEOUT_SECONDS,
    "verify": VERIFY_CONTAINER_TIMEOUT_SECONDS,
}


# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0002
def default_container_timeout(command: str) -> int:
  """Returns the default Layer 2 container timeout in seconds for `command`."""
  return _COMMAND_CONTAINER_TIMEOUTS.get(command, SANDBOX_JOB_TIMEOUT_SECONDS)
