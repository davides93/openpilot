#!/usr/bin/env bash
set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
UNDERLINE='\033[4m'
BOLD='\033[1m'
NC='\033[0m'

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null && pwd )"
ROOT="$DIR/../../"
cd "$ROOT"

FAILED=0

function run() {
  shopt -s extglob
  case $1 in
    $SKIP | $RUN ) return 0 ;;
  esac

  echo -en "$1"

  for ((i=0; i<$((50 - ${#1})); i++)); do
    echo -n "."
  done

  shift 1;
  CMD=("$@")

  set +e
  log="$("${CMD[@]}" 2>&1)"

  if [[ $? -eq 0 ]]; then
    echo -e "[${GREEN}✔${NC}]"
  else
    echo -e "[${RED}✗${NC}]"
    echo "$log"
    FAILED=1
  fi
  set -e
}

function run_tests() {
  if [[ -n "$STAGED" ]]; then
    if [[ ${#PYTHON_FILES[@]} -gt 0 ]]; then
      run "ruff" ruff check --quiet "${PYTHON_FILES[@]}"
    fi
    if [[ ${#SHELL_FILES[@]} -gt 0 ]]; then
      run "check_shell" python3 "$DIR/check_shell.py" "${SHELL_FILES[@]}"
    fi
    if [[ -n "$CHECK_DEPS" ]]; then
      run "check_dependencies" python3 "$DIR/check_dependencies.py"
    fi
    if [[ ${#PYTHON_FILES[@]} -gt 0 ]]; then
      run "check_indentation" "$DIR/check_indentation.py" "${PYTHON_FILES[@]}"
    fi
    if [[ ${#ALL_FILES[@]} -gt 0 ]]; then
      run "check_added_large_files" "$DIR/check_added_large_files.py" --maxkb=120 --exclude docs/CARS.md "${TRANSLATION_EXCLUDES[@]}" "${ALL_FILES[@]}"
      run "check_shebang_scripts_are_executable" "$DIR/check_shebang_scripts_are_executable.py" "${ALL_FILES[@]}"
      run "check_shebang_format" "$DIR/check_shebang_format.sh" "${ALL_FILES[@]}"
      run "check_nomerge_comments" "$DIR/check_nomerge_comments.sh" "${ALL_FILES[@]}"
    fi
    WORKFLOW_ACTION_FILES=("${WORKFLOW_FILES[@]}" "${ACTION_FILES[@]}")
    if [[ ${#WORKFLOW_ACTION_FILES[@]} -gt 0 ]]; then
      run "check_workflow_actions" python3 "$DIR/check_workflow_actions.py" "${WORKFLOW_ACTION_FILES[@]}"
    fi
    if [[ ${#WORKFLOW_FILES[@]} -gt 0 ]]; then
      run "check_workflow_permissions" python3 "$DIR/check_workflow_permissions.py" "${WORKFLOW_FILES[@]}"
    fi

    if [[ -z "$FAST" ]]; then
      if [[ ${#PYTHON_FILES[@]} -gt 0 ]]; then
        run "ty" ty check "${PYTHON_FILES[@]}"
      fi
      if [[ ${#ALL_FILES[@]} -gt 0 ]]; then
        run "codespell" codespell "${ALL_FILES[@]}"
      fi
    fi

    return "$FAILED"
  fi

  run "ruff" ruff check "${LINT_TARGETS[@]}" --quiet
  run "check_shell" python3 "$DIR/check_shell.py" "${SHELL_FILES[@]}"
  run "check_dependencies" python3 "$DIR/check_dependencies.py"
  run "check_indentation" "$DIR/check_indentation.py" "${PYTHON_FILES[@]}"
  run "check_added_large_files" "$DIR/check_added_large_files.py" --maxkb=120 --exclude docs/CARS.md "${TRANSLATION_EXCLUDES[@]}" "${ALL_FILES[@]}"
  run "check_shebang_scripts_are_executable" "$DIR/check_shebang_scripts_are_executable.py" "${ALL_FILES[@]}"
  run "check_shebang_format" "$DIR/check_shebang_format.sh" "${ALL_FILES[@]}"
  run "check_nomerge_comments" "$DIR/check_nomerge_comments.sh" "${ALL_FILES[@]}"
  run "check_workflow_actions" python3 "$DIR/check_workflow_actions.py"
  run "check_workflow_permissions" python3 "$DIR/check_workflow_permissions.py" "${WORKFLOW_FILES[@]}"

  if [[ -z "$FAST" ]]; then
    run "ty" ty check "${LINT_TARGETS[@]}"
    run "codespell" codespell "${ALL_FILES[@]}"
  fi

  return "$FAILED"
}

function help() {
  echo "A fast linter covering openpilot/, scripts/, tools/, docs/, mobile_observer/, and root Python files"
  echo ""
  echo -e "${BOLD}${UNDERLINE}Usage:${NC} scripts/lint/lint.sh [TESTS] [OPTIONS]"
  echo "       tools/op.sh lint [TESTS] [OPTIONS]"
  echo ""
  echo -e "${BOLD}${UNDERLINE}Tests:${NC}"
  echo -e "  ${BOLD}ruff${NC}"
  echo -e "  ${BOLD}check_shell${NC}"
  echo -e "  ${BOLD}check_dependencies${NC}"
  echo -e "  ${BOLD}check_indentation${NC}"
  echo -e "  ${BOLD}check_added_large_files${NC}"
  echo -e "  ${BOLD}check_shebang_scripts_are_executable${NC}"
  echo -e "  ${BOLD}check_shebang_format${NC}"
  echo -e "  ${BOLD}check_nomerge_comments${NC}"
  echo -e "  ${BOLD}check_workflow_actions${NC}"
  echo -e "  ${BOLD}check_workflow_permissions${NC}"
  echo -e "  ${BOLD}ty${NC}"
  echo -e "  ${BOLD}codespell${NC}"
  echo ""
  echo -e "${BOLD}${UNDERLINE}Options:${NC}"
  echo -e "  ${BOLD}-f, --fast${NC}"
  echo "          Skip slow tests (ty and codespell)"
  echo -e "  ${BOLD}-s, --skip${NC}"
  echo "          Specify tests to skip separated by spaces"
  echo -e "  ${BOLD}--staged${NC}"
  echo "          Only check staged files"
  echo ""
  echo -e "${BOLD}${UNDERLINE}Examples:${NC}"
  echo "  scripts/lint/lint.sh"
  echo "          Run all checks (matches the CI static_analysis job)"
  echo ""
  echo "  tools/op.sh lint"
  echo "          Activate .venv and run all checks"
  echo ""
  echo "  tools/op.sh lint --fast"
  echo "          Run fast checks only (used by scripts/post-commit)"
  echo ""
  echo "  tools/op.sh lint ty ruff"
  echo "          Only run the ty and ruff tests"
  echo ""
  echo "  tools/op.sh lint check_workflow_permissions"
  echo "          Only run the GitHub Actions workflow permissions check"
  echo ""
  echo "  tools/op.sh lint --skip ty ruff"
  echo "          Skip the ty and ruff tests"
  echo ""
  echo "  tools/op.sh lint --staged"
  echo "          Run lint checks on staged files (used by scripts/pre-commit)"
}

SKIP=""
RUN=""
STAGED=""
CHECK_DEPS=""
while [[ $# -gt 0 ]]; do
  case $1 in
    -f | --fast ) shift 1; FAST="1" ;;
    -s | --skip ) shift 1; SKIP=" " ;;
    --staged ) shift 1; STAGED="1" ;;
    -h | --help | -help | --h ) help; exit 0 ;;
    * ) if [[ -n $SKIP ]]; then SKIP+="$1 "; else RUN+="$1 "; fi; shift 1 ;;
  esac
done

RUN=$([ -z "$RUN" ] && echo "" || echo "!($(echo "$RUN" | sed 's/ /|/g'))")
SKIP="@($(echo "$SKIP" | sed 's/ /|/g'))"

ROOT_PYTHON_FILES=()
while IFS= read -r -d '' f; do
  if [[ -f $f ]]; then
    ROOT_PYTHON_FILES+=("$f")
  fi
done < <(git ls-files -z ':(glob)*.py')

LINT_TARGETS=(openpilot scripts tools docs mobile_observer "${ROOT_PYTHON_FILES[@]}")

# translation catalogs are generated and grow with every new string
TRANSLATION_EXCLUDES=()
for f in openpilot/selfdrive/ui/translations/app_*.po; do
  TRANSLATION_EXCLUDES+=(--exclude "$f")
done

ALL_FILES=()
PYTHON_FILES=()
SHELL_FILES=()
WORKFLOW_FILES=()
ACTION_FILES=()

if [[ -n "$STAGED" ]]; then
  while IFS= read -r -d '' f; do
    if [[ -f $f ]]; then
      ALL_FILES+=("$f")
      if [[ $f == *.py ]]; then
        PYTHON_FILES+=("$f")
      fi
      if [[ $f == *.sh || $f == *.bash || $f == "scripts/post-commit" || $f == "scripts/pre-commit" ]]; then
        SHELL_FILES+=("$f")
      fi
      if [[ $f == "pyproject.toml" || $f == "uv.lock" ]]; then
        CHECK_DEPS="1"
      fi
      if [[ ($f == .github/workflows/*.yaml || $f == .github/workflows/*.yml) && $f != .github/workflows/*/* ]]; then
        WORKFLOW_FILES+=("$f")
      fi
      if [[ $f == .github/actions/action.yaml || $f == .github/actions/action.yml || $f == .github/actions/*/action.yaml || $f == .github/actions/*/action.yml ]]; then
        ACTION_FILES+=("$f")
      fi
    fi
  done < <(git diff --cached --name-only --diff-filter=ACMR -z)
else
  while IFS= read -r -d '' f; do
    if [[ -f $f ]]; then
      ALL_FILES+=("$f")
      if [[ $f == *.py ]]; then
        PYTHON_FILES+=("$f")
      fi
    fi
  done < <(git ls-files -z "${LINT_TARGETS[@]}")

  # Include tooling, launchers, and extensionless Git hooks.
  while IFS= read -r -d '' f; do
    if [[ -f $f ]]; then
      SHELL_FILES+=("$f")
    fi
  done < <(git ls-files -z '*.sh' '*.bash' scripts/post-commit scripts/pre-commit)

  while IFS= read -r -d '' f; do
    if [[ -f $f ]]; then
      WORKFLOW_FILES+=("$f")
    fi
  done < <(git ls-files -z '.github/workflows/*.yaml' '.github/workflows/*.yml')
fi

run_tests
