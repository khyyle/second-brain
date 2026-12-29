# Contributing to second-brain

## Prerequisites

- an Apple Silicon Mac
- Git
- [uv](https://docs.astral.sh/uv/)
- Xcode with its command-line tools

## First-time setup

Install dependencies into the project virtual environment (`.venv`):

```bash
uv sync
```

Then install the git hooks once per clone, so linting and commit-message checks run automatically:

```bash
make install-hooks
```

Install the pinned Node runtime and packages (for LLM providers):

```bash
make setup-pi
```

## Run locally

Run `make dev` to start both the app GUI and backend, or `make backend` for the API alone. Both read `.env` at the repository root. To keep development separate from the installed app’s `~/second-brain` vault and port `8000`, use:

```dotenv
SECOND_BRAIN_VAULT=~/second-brain-scratch
SECOND_BRAIN_PORT=8001
SECOND_BRAIN_DEBUG=true
```

This serves the API docs at `http://127.0.0.1:8001/v1/docs`. Restart the backend after editing worker code; HTTP auto-reload does not restart workers.

## Daily workflow

Run these from the repo root:

| Command | What it does |
|---|---|
| `make test` | Run the Python test suite (`uv run pytest`) |
| `make lint` | Run the `ruff` linter |
| `make format` | Auto-fix formatting and lint issues |
| `make typecheck` | Run `mypy` over `src` (opt-in) |
| `make check` | Run Python lint and tests |
| `make pi-test` | Test the Pi provider adapter after `make setup-pi` |
| `make gui-test` | Run Swift tests |
| `make gui-smoke` | Test the Swift client against the real backend in a temporary vault |
| `make package-check` | Rebuild and test the standalone app and disk image |
| `make package` | Build `dist/Second Brain.app` without installing it |
| `make package-test` | Test a relocated copy of the built app |
| `make dmg` | Create a compressed disk image from the existing app |
| `make dmg-test` | Mount the image read-only and verify a disposable copy after ejecting |
| `make backend-check` | Validate the Django configuration |

`mypy` is kept out of `make check` on purpose: the strict settings in `pyproject.toml` are not yet satisfied repo-wide, so it runs as a separate opt-in target until the type annotations are clean.

Backend features are located in `src/second_brain/apps/`, with tests beside each feature. Shared Python fixtures are in `conftest.py`. After changing a Django model, run `uv run python manage.py makemigrations --check --dry-run` to check for missing migrations.

## Releases

1. Run `make prepare-release VERSION=X.Y.Z` with the next version. Review and commit `pyproject.toml` and `uv.lock` together. The command increments the Mac build number and leaves both files uncommitted.
2. After merging, wait for CI to pass on the exact `main` commit. Tag that commit with `git tag vX.Y.Z <commit>` and push only that tag with `git push origin vX.Y.Z`.
3. Wait for **Release** to download the draft’s DMG, third-party source archive and `SHA256SUMS` and verify both checksums. If an upload fails, inspect and discard any incomplete draft before re-running the tag workflow.
4. Confirm redistribution rights for the bundled code and data. Keep the matching sources available alongside every prebuilt app, including automatic updates. Review the draft and generated notes before choosing **Publish release**. The tag is public immediately, but the assets stay private until publication.

The app is ad hoc signed and not notarized. The [source installer](README.md#installation) builds it on the user's Mac.

To verify without uploading, run `make package-check` then `make release-sources` on Apple Silicon, or use **Actions -> Release -> Run workflow**. If a binary or download changes, review the [source inputs](packaging/macos/sources/inputs.txt), build instructions and [notices](packaging/macos/notices/README.md) before updating checksums.

## Conventional Commits

All commit messages must follow the [Conventional Commits](https://www.conventionalcommits.org/) spec. This is enforced by a `commit-msg` hook installed via `make install-hooks`.

### Format

```
<type>(<optional scope>): <description>

<optional body>

<optional footer>
```

### Types

| Type | When to use |
|---|---|
| `feat` | New feature |
| `fix` | Bug fix |
| `docs` | Documentation only |
| `style` | Formatting, no logic change |
| `refactor` | Code restructure, no behavior change |
| `test` | Adding or updating tests |
| `chore` | Maintenance, dependency bumps |
| `build` | Build system or tooling changes |
| `ci` | CI/CD pipeline changes |
| `perf` | Performance improvements |
| `revert` | Reverting a previous commit |

### Scopes

Use a scope to clarify which part of the codebase is affected:

`ingestion` `triage` `parsing` `compilation` `clustering` `wiki` `mcp` `cli` `config` `gui`

### Examples

```
feat(mcp): add semantic search over wiki pages
fix(mcp): keep the server alive by running it via __main__
perf(mcp): re-embed only changed pages on sync
test(compilation): mock the API key guard in the cost-cap test
chore: bump ruff to the latest release
docs(contributing): document the uv-based workflow
```

## Pull Requests

### Title

PR titles must follow the same Conventional Commits format as commit messages:

```
<type>(<optional scope>): <description>
```

This matters because squash merges use the PR title as the commit message on the target branch.

### Body

Individual commits already carry granular detail (type, scope, description).
The PR body should provide the higher-level picture:

```markdown
## What
<what this PR accomplishes as a whole>

## Why
<motivation, context, or problem being solved>

## Test Plan
- [ ] how to verify the change works

Closes #<issue>
```

Include a **Breaking Changes** section if applicable:

```markdown
## Breaking Changes
- what breaks and how to migrate
```

### Guidelines

- Keep PRs focused — one logical change per PR.
- Run `make check` and ensure the git hooks pass before opening a PR.

## Branch naming

```
<type>/<short-description>
```

Examples:

```
feat/semantic-search
fix/mcp-startup
perf/incremental-index
chore/repo-hygiene
```
