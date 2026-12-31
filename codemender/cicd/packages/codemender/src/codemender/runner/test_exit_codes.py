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

# Governing: docs/openspec/specs/tech/components/fix/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0006
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0007
"""Unit tests for `codemender.runner.exit_codes`."""

import dataclasses
import unittest

from codemender.runner import exit_codes


class TestDispatchResult(unittest.TestCase):
  """Behavioral contract tests for `DispatchResult`."""

  def test_dispatch_result_is_immutable_and_defaults_error_code_to_none(
      self,
  ) -> None:
    result = exit_codes.DispatchResult(exit_codes.OK)
    self.assertIsNone(result.error_code)
    with self.assertRaises(dataclasses.FrozenInstanceError):
      result.exit_code = exit_codes.FAILED  # type: ignore[misc]


if __name__ == "__main__":
  unittest.main()
