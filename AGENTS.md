# Agent Instructions: `ai-security`

This repository hosts the Google Cloud AI Security suite of toolkits. Although
the toolkits are distributed together in one repository, each toolkit is
developed and maintained independently in its own subdirectory. Read this file
first, then the `AGENTS.md` of the toolkit you are working in.

## Layout

- Each toolkit lives in its own subdirectory (currently
  [`codemender/cicd/`](codemender/cicd/)). It is self-contained: build files,
  tests, docs, and specifications all live inside it.
- Before planning or changing anything in a toolkit, read that toolkit's
  `AGENTS.md` (for example
  [`codemender/cicd/AGENTS.md`](codemender/cicd/AGENTS.md)). For files in that
  toolkit, its rules take precedence over this file.
- Paths used inside a toolkit (specs, doc links, `Governing:` comments, tooling
  configs) are relative to the toolkit directory, not the repository root.

## Working in a Toolkit

- Run tooling from the toolkit directory, for example
  `cd codemender/cicd && make test`.
- Keep each pull request scoped to one toolkit where possible. Root-level files
  (`.github/` and the governance files) are admin-owned per
  [`.github/CODEOWNERS`](.github/CODEOWNERS).

## GitHub Actions

- GitHub only runs workflows from the root `.github/workflows/`. A toolkit's
  root workflows (for example `codemender-cicd-*.yml`) are root-adapted copies
  of the toolkit's own `.github/workflows/`, adding `paths:` filters and a
  `working-directory:`. When you change the logic in one copy, update the other.
- Composite actions stay inside the toolkit (for example
  `codemender/cicd/.github/actions/`) and are referenced by path.

## Public Repository Hygiene

This is a public repository. Never commit internal-only URLs, corporate
shortlinks, internal issue tracker IDs, corporate email addresses or handles, or
local workstation paths.
