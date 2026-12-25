#!/usr/bin/env python3
"""Check that remote GitHub Actions uses: references are pinned to 40-char commit SHAs."""
import argparse
import re
from pathlib import Path

USES_RE = re.compile(r"^\s*(?:-\s+)?uses\s*:\s*(.*)$")
QUOTED_RE = re.compile(r"^(['\"])(.*?)\1(?:\s+#.*)?$")
BLOCK_SCALAR_RE = re.compile(r"(?::|\s-)\s*[|>][+-]?\d*(?:\s+#.*)?$")
PINNED_SHA_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _extract_uses_value(raw: str) -> str:
  raw = raw.strip()
  if not raw or raw.startswith("#"):
    return ""
  if match := QUOTED_RE.match(raw):
    return match.group(2).strip()
  return re.sub(r"\s+#.*$", "", raw).strip()


def check_workflow_file(path: Path, display_path: str | None = None) -> bool:
  failed = False
  label = display_path or str(path)
  block_indent: int | None = None

  for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
    stripped = line.lstrip()
    if not stripped:
      continue

    indent = len(line) - len(stripped)
    if block_indent is not None:
      if indent > block_indent:
        continue
      block_indent = None

    if stripped.startswith("#"):
      continue

    if BLOCK_SCALAR_RE.search(line):
      block_indent = indent
      continue

    if match := USES_RE.match(line):
      uses_value = _extract_uses_value(match.group(1))
      if not uses_value:
        continue
      if uses_value.startswith(("./", "docker://")):
        continue
      if not PINNED_SHA_RE.match(uses_value):
        print(f"{label}:{lineno}: unpinned action '{uses_value}' (must be pinned to a 40-character lowercase commit SHA)")
        failed = True

  return failed


def discover_workflow_and_action_files(repo_root: Path) -> list[Path]:
  paths: list[Path] = []
  workflows_dir = repo_root / ".github" / "workflows"
  if workflows_dir.is_dir():
    paths.extend(p for p in workflows_dir.iterdir() if p.is_file() and p.suffix in {".yaml", ".yml"})

  actions_dir = repo_root / ".github" / "actions"
  if actions_dir.is_dir():
    paths.extend(p for p in actions_dir.rglob("action.*") if p.is_file() and p.name in {"action.yaml", "action.yml"})

  return sorted(paths)


def main() -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument(
    "filenames",
    nargs="*",
    help="Workflow and composite action YAML files to check (defaults to .github/workflows/*.y*ml and .github/actions/**/action.y*ml)",
  )
  args = parser.parse_args()

  repo_root = Path(__file__).resolve().parents[2]
  if args.filenames:
    paths = [Path(f) for f in args.filenames]
  else:
    paths = discover_workflow_and_action_files(repo_root)

  failed = False
  for path in paths:
    try:
      display_path = str(path.resolve().relative_to(repo_root))
    except ValueError:
      display_path = str(path)
    failed |= check_workflow_file(path, display_path)

  return int(failed)


if __name__ == "__main__":
  raise SystemExit(main())
