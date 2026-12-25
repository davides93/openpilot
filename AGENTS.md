# AGENTS.md

Guidelines and local verification commands for contributors and coding agents working in `openpilot`.

## Local Setup

Run the managed setup script from the repository root:

```bash
tools/op.sh setup
```

This initializes git submodules, installs Python dependencies into `.venv` via `uv`, pulls LFS files, and (when `CI` is unset) installs the native Git `pre-commit` hook at `.git/hooks/pre-commit`.

To activate the virtual environment in your shell:

```bash
source .venv/bin/activate
```

When `CI` is set (for example `CI=1` in GitHub Actions), `tools/op.sh setup` skips installing `.git/hooks/pre-commit`.

## Pre-commit Hook

The `scripts/pre-commit` hook runs automatically before `git commit` records a commit and exits non-zero if any check fails.

- **Automatic installation**: Installed by `tools/op.sh setup` on local machines (when `CI` is unset).
- **Manual installation**: Run `tools/op.sh pre-commit` to install or refresh `.git/hooks/pre-commit`.
- **Custom hook preservation**: If a non-openpilot `.git/hooks/pre-commit` script already exists, `tools/op.sh pre-commit` moves it to `.git/hooks/pre-commit.d/pre-commit` and invokes it before running openpilot's checks. `.git/hooks/pre-push` (managed by `lfs.py`) is never modified.
- **What it checks**: Invokes `scripts/lint/lint.sh --staged`, which runs `ruff`, `ty`, `codespell`, `check_shell`, `check_indentation`, `check_added_large_files`, `check_shebang_scripts_are_executable`, `check_shebang_format`, and `check_nomerge_comments` on staged files, plus `check_dependencies` whenever `pyproject.toml` or `uv.lock` is staged, `check_workflow_actions` whenever `.github/workflows/*.y*ml` or `.github/actions/**/action.y*ml` files are staged, and `check_workflow_permissions` whenever `.github/workflows/*.y*ml` files are staged.
- **Legacy `post-commit` hook**: `tools/op.sh post-commit` (`scripts/post-commit`) remains available for backward compatibility but is deprecated in favor of `tools/op.sh pre-commit`, because `post-commit` runs after commit creation and uses `--fast` (which skips `ty` and `codespell`).

## Local Checks (CI Parity)

Run these commands locally before opening or updating a pull request to match the checks in `.github/workflows/tests.yaml`:

### Static Analysis (`static_analysis` job)

`scripts/lint/lint.sh` checks all tracked files in `openpilot/`, `scripts/`, `tools/`, `docs/`, `mobile_observer/`, and root Python files (`lfs.py`), while excluding git submodules (`msgq_repo`, `opendbc_repo`, `panda`, `rednose_repo`, `teleoprtc_repo`, `tinygrad_repo`).

```bash
tools/op.sh lint
```

Or run the underlying script directly (with `.venv` activated):

```bash
scripts/lint/lint.sh
```

Useful `lint` options:
- `tools/op.sh lint --staged` — lint only staged files (same checks as `scripts/pre-commit`)
- `tools/op.sh lint ruff ty codespell` — run specific checks only
- `tools/op.sh lint --skip ty` — skip specific checks
- `tools/op.sh lint --fast` — skip slower checks (`ty`, `codespell`; runs `ruff`, `check_shell`, `check_dependencies`, `check_indentation`, `check_added_large_files`, `check_shebang_scripts_are_executable`, `check_shebang_format`, `check_nomerge_comments`, `check_workflow_actions`, and `check_workflow_permissions`)

### Build (`unit_tests` / `build_mac` jobs)

```bash
tools/op.sh build
```

You can pass `scons` flags through, e.g. `tools/op.sh build -j$(nproc)`.

### Unit Tests (`unit_tests` job)

```bash
RAYLIB_BACKEND=headless tools/op.sh test
```

You can also pass specific test paths or pytest arguments to `tools/op.sh test`. To run native C++ tests after `tools/op.sh build`, run `tools/op.sh test openpilot/test_native.py`.

### Mobile Observer Tests (`mobile-observer` workflow)

`mobile_observer/` maintains its own pinned CI requirements file (`mobile_observer/requirements-ci.txt`) so its dependencies stay isolated from root `pyproject.toml` and `uv.lock`. To match the `model` job in `.github/workflows/mobile-observer.yml` locally without modifying the root `.venv`, install into a separate virtual environment and run `pytest`:

```bash
python3 -m venv .venv-mobile-observer
source .venv-mobile-observer/bin/activate
pip install -r mobile_observer/requirements-ci.txt
python3 -m pytest -q -s mobile_observer/tests
```

### Mobile Observer Tests (`mobile-observer` workflow)

`mobile_observer/tests/test_web.py` uses Playwright with headless Chromium (and skips locally if `playwright` is not installed, while failing when `CI` is set). To run the Mobile Observer suite locally with CI parity (without modifying `pyproject.toml` or `uv.lock`), install `playwright` and Chromium into your local Python environment:

```bash
pip install playwright
python3 -m playwright install chromium
python3 -m pytest -q -s mobile_observer/tests
```

Set `CI=1` (for example `CI=1 python3 -m pytest -q -s mobile_observer/tests`) to ensure Playwright is required and not skipped.

## Dependency Cap Rules

`openpilot` enforces a strict zero-growth dependency policy (see `pyproject.toml` and `scripts/lint/check_dependencies.py`):

- **Direct dependencies (all extras)**: max `37`
- **Total installed dependencies**: max `65`
- **Virtual environment size**: max `550 MiB`

Do **not** add packages to `pyproject.toml` or `uv.lock`. Any change touching `pyproject.toml` or `uv.lock` is automatically validated by `python3 scripts/lint/check_dependencies.py` in both `scripts/pre-commit` and `scripts/lint/lint.sh`.
