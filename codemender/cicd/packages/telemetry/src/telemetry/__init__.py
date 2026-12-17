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
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0004
"""Opt-in, zero-code CI/CD telemetry models, validation, and sinks."""

from __future__ import annotations

from telemetry.base import NoOpTelemetrySink
from telemetry.base import TelemetrySink
from telemetry.models import BigQueryFieldSpec
from telemetry.models import CmStats
from telemetry.models import DEFAULT_BQ_DATASET
from telemetry.models import DEFAULT_BQ_TABLE
from telemetry.models import DEFAULT_TIMEOUT_SECONDS
from telemetry.models import ENV_BQ_DATASET
from telemetry.models import ENV_BQ_PROJECT
from telemetry.models import ENV_BQ_TABLE
from telemetry.models import ENV_CREDENTIALS_PATH
from telemetry.models import ENV_TIMEOUT_SECONDS
from telemetry.models import SCHEMA_VERSION
from telemetry.models import TaskStatus
from telemetry.models import TelemetryConfig
from telemetry.models import TelemetryRecord
from telemetry.models import VerifyVerdict
from telemetry.validators import ValidationError
