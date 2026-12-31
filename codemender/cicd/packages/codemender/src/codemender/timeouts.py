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
"""Layer 1 inner `cm` CLI subcommand timeout budgets.

Defines the default execution budgets (in seconds) enforced by `CmAdapter` and
`codemender.runner.commands` around invocations of the `cm` binary. Per
ADR-0005, this module remains strictly scoped to `packages/codemender` and
exports zero container, Cloud Run, or CI workflow concepts.
"""

# How long `cm --version` may take before we give up on it (30 seconds).
CM_VERSION_TIMEOUT_SEC: float = 30.0

# Optional usage collection must leave time to publish a preempted task.
CM_STATS_TIMEOUT_SEC: float = 3.0

# Workspace initialization and pre-flight (`cm init`, `cm init --verify`)
# (1 minute). Without a limit, a hung `cm` would hang the CI job.
CM_INIT_TIMEOUT_SEC: float = 60.0

# How long `cm report` and `cm report import` may take (1 minute). Both only
# read or write `cm`'s local database.
CM_REPORT_TIMEOUT_SEC: float = 60.0

# Impact-aware differential vulnerability scan (`cm find --diff`) (30 minutes).
# `cm find --diff` enforces a per-file session timeout (`--diff-job-timeout`,
# default 10m, scaling up to 20m for files >32 KB); 1800s (30m) gives `cm`
# headroom to cancel remote LROs cleanly before terminating the child.
FIND_DIFF_TIMEOUT_SEC: float = 1800.0

# Single-finding patch synthesis (`cm fix`) (50 minutes). A 10-line file took 8
# to 9 minutes on `cm` 0.11.0, so real repositories need a generous limit.
FIX_TIMEOUT_SEC: float = 3000.0

# Single-finding dynamic/agentic verification (`cm verify`) (50 minutes). Runs
# dynamic/agentic verification and needs the same ceiling as `cm fix`.
VERIFY_TIMEOUT_SEC: float = 3000.0
