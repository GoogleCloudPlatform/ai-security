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
"""Opt-in runtime configuration for CI/CD telemetry destinations."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import os
from pathlib import Path
from typing import Any, Self

import attrs
from telemetry import validators
from telemetry.validators import ValidationError


DEFAULT_DATASET = "codemender_telemetry"
DEFAULT_TABLE = "task_runs"
DEFAULT_TIMEOUT_SECONDS = 10.0

ENV_PROJECT_ID = "CODEMENDER_TELEMETRY_PROJECT_ID"
ENV_DATASET = "CODEMENDER_TELEMETRY_DATASET"
ENV_TABLE = "CODEMENDER_TELEMETRY_TABLE"
ENV_TIMEOUT_SECONDS = "CODEMENDER_TELEMETRY_TIMEOUT_SECONDS"
ENV_CREDENTIALS_PATH = "CODEMENDER_TELEMETRY_CREDENTIALS_PATH"


def _default_if_none(default: str) -> Callable[[Any], Any]:
  return lambda v: default if v is None else validators.strip_if_str(v)


def _convert_timeout_seconds(value: Any) -> float:
  if value is None:
    return DEFAULT_TIMEOUT_SECONDS
  return validators.convert_finite_float(
      "timeout_seconds", min_value=0.0, strict_min=True
  )(value)


def _env_optional_str(env: Mapping[str, str], key: str) -> str | None:
  raw = env.get(key)
  return raw.strip() or None if raw is not None else None


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0005
@attrs.define(frozen=True, kw_only=True)
class TelemetryConfig:
  """Runtime configuration for opt-in BigQuery telemetry.

  Activates only when `project_id` is explicitly set; `None` or omitted
  settings apply deterministic defaults.
  """

  project_id: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_if_str),
      validator=validators.as_validator(
          validators.check_gcp_project_id, optional=True
      ),
  )
  dataset: str = attrs.field(
      default=DEFAULT_DATASET,
      converter=_default_if_none(DEFAULT_DATASET),
      validator=validators.as_validator(
          validators.check_charset,
          allowed=validators.DATASET_CHARS,
          max_len=validators.MAX_IDENT_LEN,
          description="a valid BigQuery dataset name",
      ),
  )
  table: str = attrs.field(
      default=DEFAULT_TABLE,
      converter=_default_if_none(DEFAULT_TABLE),
      validator=validators.as_validator(
          validators.check_charset,
          allowed=validators.TABLE_CHARS,
          max_len=validators.MAX_IDENT_LEN,
          description="a valid BigQuery table name",
      ),
  )
  timeout_seconds: float = attrs.field(
      default=DEFAULT_TIMEOUT_SECONDS,
      converter=_convert_timeout_seconds,
  )
  credentials_path: Path | None = attrs.field(
      default=None,
      converter=validators.convert_optional_path,
  )

  @classmethod
  def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
    """Builds a `TelemetryConfig` strictly from dedicated telemetry env vars.

    Never reads `GOOGLE_CLOUD_PROJECT` or `GCP_PROJECT_ID` and never mutates
    `env`.

    Args:
      env: Read-only environment mapping (defaults to `os.environ`).

    Returns:
      Validated `TelemetryConfig` (disabled when
      `CODEMENDER_TELEMETRY_PROJECT_ID` is unset or blank).

    Raises:
      ValidationError: If telemetry is enabled and any setting is invalid.
    """
    source = os.environ if env is None else env
    project_id = _env_optional_str(source, ENV_PROJECT_ID)
    if project_id is None:
      return cls(project_id=None)
    timeout_raw = _env_optional_str(source, ENV_TIMEOUT_SECONDS)
    if timeout_raw is None:
      timeout = None
    else:
      try:
        timeout = float(timeout_raw)
      except ValueError as exc:
        raise ValidationError(
            "timeout_seconds must be a finite number."
        ) from exc
    return cls(
        project_id=project_id,
        dataset=_env_optional_str(source, ENV_DATASET),
        table=_env_optional_str(source, ENV_TABLE),
        timeout_seconds=timeout,
        credentials_path=_env_optional_str(source, ENV_CREDENTIALS_PATH),
    )

  @property
  def enabled(self) -> bool:
    """Returns True when a telemetry destination project is configured."""
    return self.project_id is not None

  @property
  def table_id(self) -> str | None:
    """Returns `project.dataset.table` when enabled, or `None` when disabled."""
    if self.project_id is None:
      return None
    return f"{self.project_id}.{self.dataset}.{self.table}"
