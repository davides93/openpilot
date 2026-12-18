# AGENTS.md

## Static Analysis and Linting

The `static_analysis` CI job in `.github/workflows/tests.yaml` runs:

```bash
./tools/op.sh setup
scripts/lint/lint.sh
```

`scripts/lint/lint.sh` checks all tracked files in `openpilot/`, `scripts/`, `tools/`, `docs/`, and root Python files (`lfs.py`), while excluding git submodules (`msgq_repo`, `opendbc_repo`, `panda`, `rednose_repo`, `teleoprtc_repo`, `tinygrad_repo`).

### Local Commands (Full CI Parity)

Run the full linter (with `.venv` activated):

```bash
source .venv/bin/activate
scripts/lint/lint.sh
```

Or run through `tools/op.sh` (which verifies the checkout and activates `.venv`):

```bash
tools/op.sh lint
```

### Fast Mode and Selective Checks

Run fast checks only (`ruff`, `check_shell`, `check_dependencies`, `check_indentation`, `check_added_large_files`, `check_shebang_scripts_are_executable`, `check_shebang_format`, `check_nomerge_comments`, `check_workflow_actions`, and `check_workflow_permissions`; skips `ty` and `codespell`, matching `scripts/post-commit`):

```bash
tools/op.sh lint --fast
# or
scripts/lint/lint.sh --fast
```

Run or skip individual checks:

```bash
scripts/lint/lint.sh ruff ty
scripts/lint/lint.sh --skip ty codespell
```
