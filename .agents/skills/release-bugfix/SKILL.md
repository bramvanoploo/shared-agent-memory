---
name: release-bugfix
description: Use when the user asks to cut a bugfix release or tag a patch version. Ensures changes are committed and pushed on a feature or bugfix/patch branch, bumps the patch version, then enforces the order branch → docs → merge into development → PR to main → green pipelines → explicit confirmation → tag and release with complete notes. Every release must have full release notes; the body is verified after the pipeline publishes.
---

# Bugfix release flow

Run the steps in order. Never reorder, never skip a gate. Step 5 is mandatory even if the user already said "cut the release" earlier. Code review is done manually by the user, not part of this skill.

## 0. Branch & Version

First check the current branch (`git branch --show-current`). Never commit directly on `development` or `main`. If you are on `development`, `main`, or a detached HEAD, create and switch to the most appropriate branch for the changes made (`feat/<name>` for features, `fix/<name>` or `bugfix/<name>` for patches/bugfixes) before committing.

This is a bugfix release: bump the patch component (X.Y.Z → X.Y.(Z+1)). Propose the next version and confirm it with the user before editing. Bump both spots: `pyproject.toml` (`version = "X.Y.Z"`) and the `memstore` entry in `uv.lock`. Verify with `uv sync --frozen --group dev` (if `uv` is available) and the full pytest suite.

## 1. Docs

Update `README.md` and `documentation/` to match the changes (fixes, API/CLI docs, compose examples, test count). Keep the inlined `docker-compose.example.yml` block in `README.md` in sync (checked by `tests/test_readme_sync.py`). Commit all changes (code, version bump, and docs) on that feature or bugfix/patch branch and push it (`git push -u origin <branch>`).

## 2. Merge into development

Merge the pushed feature or bugfix/patch branch into `development`. If `main` has diverged, merge `origin/main` into `development`, resolve, and run the full test gate (`uv run pytest -q` or `.venv/bin/pytest -q`) before pushing `development`. After the merge, remove the feature/bugfix/patch branch locally and on origin (`git branch -d <branch> && git push origin --delete <branch>`) — the work lives on in `development`.

## 3. PR to main

Open a PR `development` → `main` with the release notes in the body. Wait until the PR checks are green (`gh pr checks`).

## 4. Merge the PR, wait for main

Merge the PR once green, then wait for the `main` pipeline (push event, all tests): `gh run list --branch main --limit 1`.

## 5. Confirm (mandatory)

Ask the user explicitly (using your question tool if available): release vX.Y.Z now? A previous "cut the release" message does NOT count — ask again here. Never tag or release without an explicit yes.

## 6. Tag and release

Tag the `main` tip, not development: `git fetch origin main && git tag vX.Y.Z origin/main && git push origin vX.Y.Z`. Pushing the `v*` tag triggers `.github/workflows/publish.yml`, which verifies the commit is on `main`, runs `pytest`, and publishes `ghcr.io/bramvanoploo/shared-agent-memory:X.Y.Z` and `:latest`. Watch the workflow with `gh run watch` until it succeeds, then create the GitHub release with full notes (`gh release create vX.Y.Z --title vX.Y.Z --notes-file <notes>`). Every release must carry complete release notes — summarize what changed (`git log <prev-tag>..<tag>`), never ship an empty body. Verify the notes survived: `gh release view vX.Y.Z --json body --jq .body`.

## Common mistakes

- Committing directly to `development` or `main` instead of committing and pushing on a feature or bugfix/patch branch first.
- Forgetting to update `uv.lock` alongside `pyproject.toml` (CI runs `uv sync --frozen --group dev` and fails on mismatch).
- Tagging `development` before the PR merge — the tag must land on `main` so the release matches released code (and `publish.yml` rejects tags not on `main`).
- Releasing without the step-5 confirmation question.
- Bumping without confirming the version number with the user.
- Shipping a release with an empty body — always summarize changes from `git log <prev-tag>..<tag>` and verify the published release body.
