# AGENTS.md

Guidelines and local verification commands for contributors and coding agents working in `openpilot`.

## Local Setup

Run the managed setup script from the repository root:

```bash
tools/op.sh setup
```

This initializes git submodules, installs Python dependencies into `.venv` via `uv`, pulls LFS files, and (when `CI` is unset) installs the native Git `pre-commit` hook into the Git common hooks directory (`$(git rev-parse --git-common-dir)/hooks/pre-commit`, typically `.git/hooks/pre-commit`).

To activate the virtual environment in your shell:

```bash
source .venv/bin/activate
```

When `CI` is set (for example `CI=1` in GitHub Actions), `tools/op.sh setup` skips installing the `pre-commit` hook.

## Pre-commit Hook

The `scripts/pre-commit` hook runs automatically before `git commit` records a commit and exits non-zero if any check fails.

- **Automatic installation**: Installed by `tools/op.sh setup` on local machines (when `CI` is unset).
- **Manual installation**: Run `tools/op.sh pre-commit` to install or refresh the `pre-commit` hook in the Git common hooks directory (`$(git rev-parse --git-common-dir)/hooks/pre-commit`, working in both standard clones and git worktrees).
- **Custom hook preservation**: If a non-openpilot `pre-commit` script already exists in the Git common hooks directory, `tools/op.sh pre-commit` moves it to `pre-commit.d/pre-commit` in that hooks directory and invokes it before running openpilot's checks. `pre-push` (managed by `lfs.py`) is never modified.
- **What it checks**: Invokes `scripts/lint/lint.sh --staged`, which runs `ruff`, `ty`, `codespell`, `check_shell`, `check_indentation`, `check_added_large_files`, `check_shebang_scripts_are_executable`, `check_shebang_format`, and `check_nomerge_comments` on staged files, plus `check_dependencies` whenever `pyproject.toml` or `uv.lock` is staged, `check_workflow_actions` whenever `.github/workflows/*.y*ml` or `.github/actions/**/action.y*ml` files are staged, and `check_workflow_permissions` whenever `.github/workflows/*.y*ml` files are staged.
- **Legacy `post-commit` hook**: `tools/op.sh post-commit` (`scripts/post-commit`) remains available for backward compatibility but is deprecated in favor of `tools/op.sh pre-commit`, because `post-commit` runs after commit creation and uses `--fast` (which skips `ty` and `codespell`).

## Local Checks (CI Parity)

Run these commands locally before opening or updating a pull request to match the active CI checks in `.github/workflows/tests.yaml`, `.github/workflows/docs.yaml`, and `.github/workflows/mobile-observer.yml`:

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

`tools/op.sh test` runs `tools/test_runner.py` (a `unittest`-based runner, not `pytest`, so arbitrary pytest flags such as `-x`, `-q`, or `--tb=short` are not accepted).

- **Positional targets**: pass files, directories, dotted test IDs, or `path.py::Class::test` (e.g. `tools/op.sh test openpilot/common/tests/test_params.py`).
- **Supported flags**:
  - `-j N`, `--jobs N` — number of worker processes (default: available CPUs)
  - `-k TEXT` — only run test IDs containing `TEXT`
  - `-s`, `--no-capture` — show test output live
  - `-v`, `--verbose` — show every test
  - `--durations N` — show `N` slowest tests (`0` shows all; default `10`)
  - `-W {error,default,always,ignore}`, `--warnings {error,default,always,ignore}` — warning filter (default: `error`)
- **Native test parity (`CI=1`)**: To run native C++ tests after `tools/op.sh build`, run `tools/op.sh test openpilot/test_native.py`. `openpilot/test_native.py` skips missing native test binaries when `CI` is unset, whereas CI sets `CI=1` and fails if any expected binary is unbuilt. For full CI parity, build first with `tools/op.sh build` and run:
  ```bash
  CI=1 RAYLIB_BACKEND=headless tools/op.sh test
  ```

To run only the native C++ tests after `tools/op.sh build`, run `tools/op.sh test openpilot/test_native.py`.

### Docs Build (`docs` job in `.github/workflows/docs.yaml`)

```bash
./tools/op.sh docs --build
```

### Process Replay (`process_replay` job in `.github/workflows/tests.yaml`)

Build openpilot first (`tools/op.sh build` or `scons`), then run:

```bash
openpilot/selfdrive/test/process_replay/test_processes.py -j$(nproc)
```

### UI Diffs (`create_ui_report` job in `.github/workflows/tests.yaml`)

Build openpilot first (`tools/op.sh build` or `scons`), then run:

```bash
RAYLIB_BACKEND=headless python3 openpilot/selfdrive/ui/tests/diff/replay.py
RAYLIB_BACKEND=headless python3 openpilot/selfdrive/ui/tests/diff/replay.py --big
```

### Mobile Observer (`.github/workflows/mobile-observer.yml`)

Triggered on changes under `mobile_observer/**` or `.github/workflows/mobile-observer*.yml`. `mobile_observer/` maintains its own pinned CI requirements file (`mobile_observer/requirements-ci.txt`) so its dependencies stay isolated from root `pyproject.toml` and `uv.lock`.

`mobile_observer/` maintains its own pinned CI requirements file (`mobile_observer/requirements-ci.txt`) so its dependencies stay isolated from root `pyproject.toml` and `uv.lock`.

- **Model tests** (`model` job; requires LFS weights): install into a separate virtual environment, without modifying the root `.venv`:
  ```bash
  python3 -m venv .venv-mobile-observer
  source .venv-mobile-observer/bin/activate
  pip install -r mobile_observer/requirements-ci.txt
  python3 -m playwright install chromium
  CI=1 python3 -m pytest -q -s mobile_observer/tests
  ```
  `mobile_observer/tests/test_web.py` uses Playwright with headless Chromium: it is skipped locally when `playwright` is not installed, and `CI=1` makes it required.
- **Android unit tests and debug APK build** (`android` job; requires Java 17, Gradle 8.7, and `driving_supercombo.onnx` in `mobile_observer/android/app/src/main/assets`):
  ```bash
  cd mobile_observer/android
  gradle --no-daemon testDebugUnitTest assembleDebug
  ```

## Dependency Cap Rules

`openpilot` enforces a strict zero-growth dependency policy (see `pyproject.toml` and `scripts/lint/check_dependencies.py`):

- **Direct dependencies (all extras)**: max `37`
- **Total installed dependencies**: max `65`
- **Virtual environment size**: max `550 MiB`

Do **not** add packages to `pyproject.toml` or `uv.lock`. Any change touching `pyproject.toml` or `uv.lock` is automatically validated by `python3 scripts/lint/check_dependencies.py` in both `scripts/pre-commit` and `scripts/lint/lint.sh`.
