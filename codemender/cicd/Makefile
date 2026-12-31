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

.PHONY: test test-all test-package test-docs test-scripts test-cov check-cm-version build-runner build-cloudrun build-gitlab check-gcp-project deploy-cloudrun init-fork

RUNNER_IMAGE ?= codemender-runner:local
CLOUDRUN_IMAGE ?= codemender-cloudrun:local
GITLAB_IMAGE ?= codemender-gitlab:local

TFVARS_FILE ?= terraform/terraform.tfvars
parse_tfvar = $(strip $(shell [ -f "$(TFVARS_FILE)" ] && awk -F= '/^[[:space:]]*$(1)[[:space:]]*=/ { val = $$2; sub(/[[:space:]]*\043.*/, "", val); gsub(/^[[:space:]"'\'']+|[[:space:]"'\'']+$$/, "", val); print val }' "$(TFVARS_FILE)" | tail -n 1))

GCP_PROJECT_ID ?= $(call parse_tfvar,gcp_project_id)
GCP_REGION ?= $(call parse_tfvar,gcp_region)
RESOURCE_PREFIX ?= $(or $(call parse_tfvar,resource_prefix),codemender)
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0004
CM_VERSION ?=
ifneq ($(origin CM_VERSION),file)
override CM_VERSION := $(value CM_VERSION)
endif
export CM_VERSION
CM_BUILD_ARG = $(if $(CM_VERSION),--build-arg CM_VERSION=$(CM_VERSION),)

IMAGE_TAG ?= $(shell git rev-parse --short HEAD)
AR_REPO = $(RESOURCE_PREFIX)-runner
CLOUDRUN_JOB ?= $(RESOURCE_PREFIX)-runner
CLOUDBUILD_SA ?= projects/$(GCP_PROJECT_ID)/serviceAccounts/$(RESOURCE_PREFIX)-cloudbuild-sa@$(GCP_PROJECT_ID).iam.gserviceaccount.com

empty :=
space := $(empty) $(empty)
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/github/spec.md#req-0005
PACKAGE_SRCS := $(subst $(space),:,$(wildcard packages/*/src))
COV_FLAGS := $(foreach pkg,$(notdir $(patsubst %/__init__.py,%,$(wildcard packages/*/src/*/__init__.py))),--cov=$(pkg))

test: test-all

test-all:
	GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PYTHONPATH="$(PACKAGE_SRCS)" pytest

test-package:
	GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PYTHONPATH="$(PACKAGE_SRCS)" pytest packages

test-docs:
	GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PYTHONPATH="$(PACKAGE_SRCS)" pytest docs

test-scripts:
	GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PYTHONPATH="$(PACKAGE_SRCS)" pytest scripts/tests

# Requires: pip install -e ./packages/artifactstore \
#   -e ./packages/codemender -e ./packages/launcher \
#   -e "./packages/repohost[github,gitlab]" -e ./packages/telemetry \
#   pytest pytest-cov
test-cov:
	GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 PYTHONPATH="$(PACKAGE_SRCS)" pytest $(COV_FLAGS) --cov-report=term-missing

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0004
check-cm-version:
ifneq ($(origin CM_VERSION),file)
	@if [ -n "$$CM_VERSION" ]; then \
		LC_ALL=C; \
		case "$$CM_VERSION" in \
			*[!A-Za-z0-9._-]*) \
				echo "Error: CM_VERSION must be empty or match ^[A-Za-z0-9._-]+$$." >&2; \
				exit 1 ;; \
		esac; \
	fi
endif

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0004
build-runner: check-cm-version
	$(strip docker build -f docker/runner.Dockerfile $(CM_BUILD_ARG) -t $(RUNNER_IMAGE) .)

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0004
build-cloudrun: check-cm-version
	$(strip docker build -f docker/runner.Dockerfile $(CM_BUILD_ARG) -t $(CLOUDRUN_IMAGE) .)

build-gitlab:
	docker build -f docker/gitlab.Dockerfile -t $(GITLAB_IMAGE) .

check-gcp-project:
	@if [ -z "$(GCP_PROJECT_ID)" ] || [ "$(GCP_PROJECT_ID)" = "TODO" ]; then \
		echo "Error: GCP_PROJECT_ID is not set. Configure gcp_project_id in $(TFVARS_FILE) or pass GCP_PROJECT_ID=<project-id>." >&2; \
		exit 1; \
	fi
	@if [ -z "$(GCP_REGION)" ] || [ "$(GCP_REGION)" = "TODO" ]; then \
		echo "Error: GCP_REGION is not set. Configure gcp_region in $(TFVARS_FILE) or pass GCP_REGION=<region>." >&2; \
		exit 1; \
	fi

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0007
deploy-cloudrun: check-cm-version check-gcp-project
	gcloud builds submit --config=cloudbuild.yaml --project=$(GCP_PROJECT_ID) --service-account=$(CLOUDBUILD_SA) --substitutions=_REGION=$(GCP_REGION),_REPO_NAME=$(AR_REPO),_IMAGE_TAG=$(IMAGE_TAG),_JOB_NAME=$(CLOUDRUN_JOB),_CM_VERSION=$(CM_VERSION) .

# Governing: docs/openspec/specs/tech/components/github/spec.md#req-0004
init-fork:
	./scripts/set-fork-owner.sh $(OWNER)
