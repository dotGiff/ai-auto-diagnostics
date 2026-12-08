# Releasing

Releases go to PyPI as `ai-auto-diagnostics` through `.github/workflows/release.yml`, using PyPI trusted
publishing. No API token is stored in GitHub or anywhere else. Every real release is the owner's call: a PyPI
release can be yanked but never deleted.

## How the workflow runs

| Trigger | Publishes to | GitHub environment |
|---|---|---|
| Run by hand on `main` (Actions, Release, Run workflow) | Test PyPI, a dry run | `testpypi` |
| Push a tag `vX.Y.Z` | PyPI | `pypi` |

Both paths run the full CI first (`ci.yml`: personal-data check on the tree and the full history, harness-word
check, ruff, `docs_gen --check`, tests on macOS and Linux), then build the sdist and wheel, run
`twine check --strict`, install the wheel and run `autodiag --version`, and check the version with
`scripts/check_release_version.py`. A tag run also checks the tag matches `__version__` and the tagged commit is on
`main`. Nothing publishes unless all of that passes.

## Version

One place: `__version__` in `src/autodiag/__init__.py`. `pyproject.toml` reads it from there (hatch dynamic
version). Use [PEP 440](https://peps.python.org/pep-0440/) versions: `0.1.0`, `0.1.0rc1`, `0.1.0.dev1`.

## One-time setup (owner only)

Do these once, in this order. Until they are done the publish jobs fail at the upload step and nothing is sent.

1. **GitHub environments.** Repo Settings, Environments, create two:
   - `pypi`: add yourself as a required reviewer, and under deployment branches and tags allow only tags
     matching `v*`. Each PyPI publish then waits for your approval in the Actions run.
   - `testpypi`: limit deployment branches to `main`. The workflow also skips the publish on any other branch.

   GitHub plan limits: on Free, environments (with their branch and tag limits) can only be set up on a public
   repo; on Pro and Team, private repos get environments but required reviewers still need a public repo. The
   `v*` tag rule on a private repo needs Pro or Team. While the repo is private on Free, do steps 1 and 2 when it
   goes public; until then, pushing the tag is the yes. Check your plan first.
2. **Tag ruleset.** Repo Settings, Rules, Rulesets, New tag ruleset: target tags matching `v*`, restrict
   creations, updates and deletions, and add yourself (repository admin) to the bypass list. A tag push runs the
   `release.yml` stored in the tagged commit, so only you should be able to make release tags. If your plan does
   not offer rulesets on a private repo, add it when the repo goes public.
3. **Test PyPI pending publisher.** Sign in at https://test.pypi.org, go to Your account, Publishing, and add a
   new pending publisher (GitHub tab):
   - PyPI project name: `ai-auto-diagnostics`
   - Owner: `dotGiff`
   - Repository name: `ai-auto-diagnostics`
   - Workflow name: `release.yml`
   - Environment name: `testpypi`
4. **PyPI pending publisher.** Same form at https://pypi.org, Your account, Publishing:
   - PyPI project name: `ai-auto-diagnostics`
   - Owner: `dotGiff`
   - Repository name: `ai-auto-diagnostics`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

A pending publisher does not reserve the name. The first successful upload creates the project, and the pending
publisher becomes a normal one.

## Dry run on Test PyPI

1. Set `__version__` to a version not yet on Test PyPI (for example `0.1.0rc1`) and merge to `main`. Test PyPI
   refuses a version it already has, so each dry run needs a new one.
2. Actions, Release, Run workflow, on `main`.
3. Check it installed:

   ```sh
   python -m venv /tmp/try && /tmp/try/bin/pip install --no-deps \
     --index-url https://test.pypi.org/simple/ ai-auto-diagnostics==0.1.0rc1
   /tmp/try/bin/autodiag --version
   ```

## Real release on PyPI

1. Set `__version__` to the release version (for example `0.1.0`), merge to `main`.
2. Tag that commit and push the tag:

   ```sh
   git tag -a v0.1.0 -m "0.1.0" && git push origin v0.1.0
   ```
3. Approve the `pypi` environment in the Actions run (if reviewers are set).
4. Set `__version__` to the next dev version (for example `0.1.1.dev0`) on `main`.

## A bad release

Yank it on PyPI (project, Manage, Releases, Options, Yank) and fix forward with a new version. Never delete it.

## Build locally

```sh
python -m pip install build twine
rm -rf dist && python -m build
python -m twine check --strict dist/*
python scripts/check_release_version.py --dist dist
```
