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

# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001
"""cm-runner: the command-line interface of the CodeMender sandbox runner.

Wraps the native `cm` binary with pre-flight checks (`init`) and structured
NDJSON event emission on `stdout` (ADR-0002).
"""

__version__ = "0.1.0"
