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

# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0008
# ADR: ADR-0005

"""GitLab repository hosting platform integration."""

from repohost.gitlab.checkout import (
    CheckoutOutcome,
    prepare_gitlab_mr_checkout,
)
from repohost.gitlab.repo_host import (
    GITLAB_API_URL,
    GitLabRepoHost,
)
from repohost.gitlab.store import GitLabArtifactStore
