# Proposal: Git Bundle Repository Transit

**Change ID:** `git-bundle-repo-transit`  
**Status:** Archived (Implemented in PR #105)  
**Archived Date:** 2026-11-12  
**Target Spec:** `docs/openspec/specs/tech/components/launcher/spec.md`  
**Governing Specs:**  
- `docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md` (`REQ-0003`, `REQ-0006`)  
- `docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md` (`REQ-0003`)  
- `docs/openspec/specs/tech/components/worker/spec.md` (`REQ-0004`)  

---

## Why

The current repository archiving implementation (`create_repo_archive_excluding_sensitive_files` in `packages/launcher/src/launcher/cache/archive.py`) has grown to over 700 lines of complex, maintenance-heavy filesystem and metadata plumbing. To sanitize Git worktrees before uploading them to the untrusted sandbox container (Zone 2), it currently performs recursive directory copies/hardlinks, recursive filesystem symlink loop and escape checks, custom INI-level `.git/config` allowlisting and parsing, AST-level YAML parsing and validation of `.codemender.yaml`, and synthetic Git commit generation on detached HEADs before creating a tarball (`shared/code.tar.gz`).

Under the security model established by `REQ-0006: Pre-Execution Caller Authorization`, external triggers and PR authors are authorized and verified prior to container launch, meaning authorized PR owners and their repository configuration files (`.codemender.yaml`) are trusted. By adopting Git's native `git bundle` transport mechanism, we can replace the entire custom staging and archive-filtering layer with native Git primitives (`git bundle create` on the host, `git clone <bundle>` in the sandbox container). This eliminates hundreds of lines of fragile custom code while relying on Git's native packfile validation, automatic hook/config exclusion, and clean worktree instantiation.

---

## What Changes

1. **Replace Custom Staging Tarball with Native Git Bundle**:
   - Replace `create_repo_archive_excluding_sensitive_files` with `create_repo_bundle(repo_path, base_ref, out_bundle_path)`.
   - Execute `git bundle create <bundle_path> HEAD <base_ref>` using the hermetic `safe_git_run` environment.
   - Bundle both `HEAD` and `<base_ref>` to guarantee that CodeMender's differential analysis engine (`cm find ... --diff=<base>`) has the necessary commit graph available inside the sandbox container.

2. **Native Git Security Boundary**:
   - **Hook Isolation**: Git bundles transport only commit objects, trees, blobs, tags, and ref tips. They never contain `.git/config`, `.git/hooks`, remotes, or credentials.
   - **Clean Configuration**: When the worker executes `git clone <bundle>`, Git automatically instantiates a pristine `.git/config` and default inactive sample hooks, completely eliminating the need for manual INI parsing, regex allowlists, or hook deletion scripts.
   - **Symlink Containment**: Git tree blobs store symlinks as path text. Git's native checkout handles symlink materialization safely within the repository root without requiring custom recursive Python `os.stat` or resolution loop detectors.

3. **Retire Base-Commit `.codemender.yaml` Synthesizer**:
   - Authorized PR authors are trusted per `REQ-0006`. Remove the base-commit extraction, AST filtering, `command_policy.yaml` deletion, and synthetic snapshot commit generation. The candidate PR's committed configuration is bundled and used directly.

4. **Transit Artifact & Worker Hydration Update**:
   - Transition the canonical transit key in `ArtifactCache` from `shared/code.tar.gz` to `shared/repo.bundle`.
   - Update `Worker._prepare_workspace` to replace `tar -xz` / `unpack_tar_gz_preserving_permissions` and `flatten_repo_if_nested` with a single command:
     `git clone <bundle_path> <repo_dir>` followed by `git checkout --detach HEAD`.

5. **(Optional) Local Uncommitted Changes Handling**:
   - For CI workflows (GitHub Actions, GitLab CI), checkouts are clean and committed to the PR head commit.
   - For local developer CLI execution (`cm-runner find-diff`) on dirty working trees, optionally capture uncommitted changes into an ephemeral snapshot commit via `git stash create` or require a clean working tree.

---

## Capabilities (The Core Contract)

### New Capabilities
- `repo-bundle-transit`: Packaging repository commit objects and required ref tips (`HEAD`, `base_ref`) into a single self-contained Git bundle via `git bundle create`, without intermediate filesystem worktree copying or manual tar filtering. Maps to `docs/openspec/specs/tech/components/launcher/spec.md`.

### Modified Capabilities
- `launcher-snapshot-archiving` (`launcher/spec.md#req-0002`): Update `Launcher.ensure_repo_snapshot` (or `ensure_repo_bundle`) to produce, cache, and validate `shared/repo.bundle` instead of `shared/code.tar.gz`.
- `worker-workspace-hydration` (`worker/spec.md#req-0004`): Update worker input preparation to rehydrate the workspace by executing `git clone` against the downloaded bundle artifact instead of unpacking a tarball.
- `security-checkout-sanitization` (`security-and-trust-zones/spec.md#req-0003`): Clarify that transport isolation and hook neutralization are guaranteed by Git bundle mechanics, and align configuration policy with authorized PR author trust under `REQ-0006`.

---

## Impact

- **`packages/launcher/src/launcher/cache/archive.py`**:
  - Deprecate or remove `create_repo_archive_excluding_sensitive_files`, `unpack_tar_gz_preserving_permissions`, `flatten_repo_if_nested`, and `_generate_git_config_allowlist`.
  - Add `create_repo_bundle(repo_path, base_ref, out_path)`.
- **`packages/launcher/src/launcher/base.py`**:
  - Update `ensure_repo_snapshot` key from `shared/code.tar.gz` to `shared/repo.bundle`.
- **`packages/launcher/src/launcher/worker.py`**:
  - Update `_prepare_workspace` to clone from `repo.bundle`.
- **`packages/launcher/src/launcher/cache/test_archive.py`**:
  - Replace staging and tarball tests with bundle generation and clone tests.
- **Specifications & Documentation**:
  - Update `docs/openspec/specs/tech/components/launcher/{spec,design}.md`.
  - Update `docs/openspec/specs/tech/systems/security-and-trust-zones/{spec,design}.md`.
  - Update `docs/openspec/specs/tech/components/worker/{spec,design}.md`.
