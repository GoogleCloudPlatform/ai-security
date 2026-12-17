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

# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0005
"""Unit tests for `telemetry.config`."""

from __future__ import annotations

import math
from pathlib import Path
import types
import unittest

from telemetry import config
from telemetry.config import TelemetryConfig
from telemetry.validators import ValidationError


class TestTelemetryConfig(unittest.TestCase):
  """Tests `TelemetryConfig` defaults, env parsing, and validation."""

  def test_defaults_and_disabled_state(self) -> None:
    cfg = TelemetryConfig(
        project_id=None, dataset=None, table=None, timeout_seconds=None
    )
    self.assertFalse(cfg.enabled)
    self.assertIsNone(cfg.table_id)
    self.assertEqual(cfg.dataset, config.DEFAULT_DATASET)
    self.assertEqual(cfg.table, config.DEFAULT_TABLE)
    self.assertEqual(cfg.timeout_seconds, config.DEFAULT_TIMEOUT_SECONDS)

  def test_from_env_ignores_unrelated_gcp_project_vars(self) -> None:
    readonly_env = types.MappingProxyType({
        "GOOGLE_CLOUD_PROJECT": "my-gcp-project",
        "GCP_PROJECT_ID": "my-gcp-project",
    })
    cfg = TelemetryConfig.from_env(readonly_env)
    self.assertFalse(cfg.enabled)
    self.assertIsNone(cfg.table_id)

  def test_from_env_applies_defaults_when_optional_vars_blank(self) -> None:
    readonly_env = types.MappingProxyType({
        config.ENV_PROJECT_ID: "  acme-telemetry-prod  ",
        config.ENV_DATASET: "",
        config.ENV_TABLE: "   ",
        config.ENV_TIMEOUT_SECONDS: "",
        config.ENV_CREDENTIALS_PATH: "",
    })
    cfg = TelemetryConfig.from_env(readonly_env)
    self.assertTrue(cfg.enabled)
    self.assertEqual(
        cfg.table_id, "acme-telemetry-prod.codemender_telemetry.task_runs"
    )
    self.assertEqual(cfg.timeout_seconds, config.DEFAULT_TIMEOUT_SECONDS)
    self.assertIsNone(cfg.credentials_path)

  def test_from_env_custom_values(self) -> None:
    env = {
        config.ENV_PROJECT_ID: "acme-telemetry-prod",
        config.ENV_DATASET: "sec_metrics_v1",
        config.ENV_TABLE: "runner_tasks-prod",
        config.ENV_TIMEOUT_SECONDS: "15.5",
        config.ENV_CREDENTIALS_PATH: "/tmp/telemetry-sa.json",
    }
    cfg = TelemetryConfig.from_env(env)
    self.assertEqual(
        cfg.table_id, "acme-telemetry-prod.sec_metrics_v1.runner_tasks-prod"
    )
    self.assertEqual(cfg.timeout_seconds, 15.5)
    self.assertEqual(cfg.credentials_path, Path("/tmp/telemetry-sa.json"))

  def test_invalid_config_values_raise_validation_error(self) -> None:
    invalid_cases = [
        {"project_id": "bad.project"},
        {"project_id": "acme-telemetry-prod", "dataset": "bad-dataset"},
        {"project_id": "acme-telemetry-prod", "dataset": ""},
        {"project_id": "acme-telemetry-prod", "table": "bad.table"},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": 0.0},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": -5.0},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": math.inf},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": True},
        {"project_id": "acme-telemetry-prod", "credentials_path": ""},
    ]
    for kwargs in invalid_cases:
      with self.subTest(kwargs=kwargs):
        with self.assertRaises(ValidationError):
          TelemetryConfig(**kwargs)

    with self.assertRaises(ValidationError):
      TelemetryConfig.from_env({
          config.ENV_PROJECT_ID: "acme-telemetry-prod",
          config.ENV_TIMEOUT_SECONDS: "not-a-number",
      })


if __name__ == "__main__":
  unittest.main()
