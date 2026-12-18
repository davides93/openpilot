#!/usr/bin/env python3
"""Check GitHub Actions workflows for least-privilege permissions.

Enforces:
- Every workflow declares top-level `permissions: {}` or read-only scopes.
- Every job declares an explicit `permissions` block with minimal scopes.
- No job in an `issue_comment` workflow declares write scopes without an explicit `if` guard.
"""
import argparse
import re
from dataclasses import dataclass, field
from pathlib import Path

BLOCK_SCALAR_RE = re.compile(r"^[|>][+-]?\d*$")
READ_ONLY_LEVELS = {"read", "none"}
VALID_LEVELS = {"read", "write", "none"}


@dataclass
class Job:
  permissions: str | dict[str, str] | None = None
  if_expr: str | None = None


@dataclass
class Workflow:
  triggers: set[str] = field(default_factory=set)
  permissions: str | dict[str, str] | None = None
  jobs: dict[str, Job] = field(default_factory=dict)


def strip_comment(line: str) -> str:
  in_single = False
  in_double = False
  i = 0
  while i < len(line):
    c = line[i]
    if c == "\\" and in_double:
      i += 2
      continue
    if c == "'" and not in_double:
      in_single = not in_single
    elif c == '"' and not in_single:
      in_double = not in_double
    elif c == "#" and not in_single and not in_double and (i == 0 or line[i - 1].isspace()):
      return line[:i].rstrip()
    i += 1
  return line.rstrip()


def unquote(value: str) -> str:
  value = value.strip()
  if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
    return value[1:-1]
  return value


def get_indent(line: str) -> int:
  return len(line) - len(line.lstrip(" "))


def split_key_value(content: str) -> tuple[str, str] | None:
  in_single = False
  in_double = False
  i = 0
  while i < len(content):
    c = content[i]
    if c == "\\" and in_double:
      i += 2
      continue
    if c == "'" and not in_double:
      in_single = not in_single
    elif c == '"' and not in_single:
      in_double = not in_double
    elif c == ":" and not in_single and not in_double:
      if i + 1 == len(content) or content[i + 1].isspace():
        return unquote(content[:i]), content[i + 1:].strip()
    i += 1
  return None


def split_flow_items(text: str) -> list[str]:
  items: list[str] = []
  current: list[str] = []
  depth = 0
  in_single = False
  in_double = False
  i = 0
  while i < len(text):
    c = text[i]
    if c == "\\" and in_double:
      current.append(c)
      if i + 1 < len(text):
        current.append(text[i + 1])
      i += 2
      continue
    if c == "'" and not in_double:
      in_single = not in_single
    elif c == '"' and not in_single:
      in_double = not in_double
    elif not in_single and not in_double:
      if c in "{[":
        depth += 1
      elif c in "}]":
        depth -= 1
      elif c == "," and depth == 0:
        item = "".join(current).strip()
        if item:
          items.append(item)
        current = []
        i += 1
        continue
    current.append(c)
    i += 1
  tail = "".join(current).strip()
  if tail:
    items.append(tail)
  return items


def consume_block_scalar(lines: list[str], idx: int, base_indent: int) -> tuple[str, int]:
  parts: list[str] = []
  while idx < len(lines):
    raw = lines[idx]
    if not raw.strip():
      idx += 1
      continue
    if get_indent(raw) <= base_indent:
      break
    parts.append(raw.strip())
    idx += 1
  return " ".join(parts), idx


def parse_flow_mapping(text: str) -> dict[str, str]:
  inner = text[1:-1].strip()
  result: dict[str, str] = {}
  if not inner:
    return result
  for item in split_flow_items(inner):
    kv = split_key_value(item)
    if kv is not None:
      result[kv[0]] = unquote(kv[1])
  return result


def parse_permissions(value: str, lines: list[str], idx: int, base_indent: int) -> tuple[str | dict[str, str], int]:
  if value.startswith("{") and value.endswith("}"):
    return parse_flow_mapping(value), idx
  if value:
    return unquote(value), idx

  perms: dict[str, str] = {}
  while idx < len(lines):
    cleaned = strip_comment(lines[idx])
    if not cleaned.strip():
      idx += 1
      continue
    indent = get_indent(cleaned)
    if indent <= base_indent:
      break
    kv = split_key_value(cleaned.strip())
    if kv is not None:
      perms[kv[0]] = unquote(kv[1])
    idx += 1
  return perms, idx


def parse_triggers(value: str, lines: list[str], idx: int, base_indent: int) -> tuple[set[str], int]:
  if value.startswith("[") and value.endswith("]"):
    return {unquote(item) for item in split_flow_items(value[1:-1])}, idx
  if value.startswith("{") and value.endswith("}"):
    return set(parse_flow_mapping(value).keys()), idx
  if value:
    return {unquote(value)}, idx

  triggers: set[str] = set()
  child_indent: int | None = None
  while idx < len(lines):
    cleaned = strip_comment(lines[idx])
    if not cleaned.strip():
      idx += 1
      continue
    indent = get_indent(cleaned)
    if indent <= base_indent:
      break
    if child_indent is None:
      child_indent = indent
    if indent == child_indent:
      stripped = cleaned.strip()
      if stripped.startswith("- "):
        triggers.add(unquote(stripped[2:]))
      else:
        kv = split_key_value(stripped)
        if kv is not None:
          triggers.add(kv[0])
    idx += 1
  return triggers, idx


def parse_jobs(lines: list[str], idx: int) -> tuple[dict[str, Job], int]:
  jobs: dict[str, Job] = {}
  job_indent: int | None = None

  while idx < len(lines):
    cleaned = strip_comment(lines[idx])
    if not cleaned.strip():
      idx += 1
      continue
    indent = get_indent(cleaned)
    if indent == 0:
      break
    if job_indent is None:
      job_indent = indent
    if indent != job_indent:
      idx += 1
      continue

    kv = split_key_value(cleaned.strip())
    if kv is None:
      idx += 1
      continue
    job_id = kv[0]
    job = Job()
    jobs[job_id] = job
    idx += 1

    prop_indent: int | None = None
    while idx < len(lines):
      prop_line = strip_comment(lines[idx])
      if not prop_line.strip():
        idx += 1
        continue
      p_indent = get_indent(prop_line)
      if p_indent <= job_indent:
        break
      if prop_indent is None:
        prop_indent = p_indent
      if p_indent > prop_indent:
        idx += 1
        continue

      stripped = prop_line.strip()
      if stripped.startswith("-"):
        idx += 1
        continue

      prop_kv = split_key_value(stripped)
      if prop_kv is None:
        idx += 1
        continue
      prop_key, prop_val = prop_kv
      idx += 1

      if prop_key == "permissions":
        job.permissions, idx = parse_permissions(prop_val, lines, idx, prop_indent)
      elif prop_key == "if":
        if BLOCK_SCALAR_RE.fullmatch(prop_val):
          job.if_expr, idx = consume_block_scalar(lines, idx, prop_indent)
        else:
          parts = [prop_val] if prop_val else []
          while idx < len(lines):
            cont = strip_comment(lines[idx])
            if not cont.strip():
              idx += 1
              continue
            if get_indent(cont) <= prop_indent:
              break
            parts.append(cont.strip())
            idx += 1
          job.if_expr = " ".join(parts).strip()
      elif BLOCK_SCALAR_RE.fullmatch(prop_val):
        _, idx = consume_block_scalar(lines, idx, prop_indent)
      elif prop_key == "steps":
        while idx < len(lines):
          step_raw = lines[idx]
          step_clean = strip_comment(step_raw)
          if not step_clean.strip():
            idx += 1
            continue
          s_indent = get_indent(step_clean)
          if s_indent < prop_indent or (s_indent == prop_indent and not step_clean.strip().startswith("-")):
            break
          step_kv = split_key_value(step_clean.strip().lstrip("- ").strip())
          idx += 1
          if step_kv is not None and BLOCK_SCALAR_RE.fullmatch(step_kv[1]):
            _, idx = consume_block_scalar(lines, idx, s_indent)

  return jobs, idx


def parse_workflow(text: str) -> Workflow:
  lines = text.splitlines()
  workflow = Workflow()
  idx = 0

  while idx < len(lines):
    cleaned = strip_comment(lines[idx])
    if not cleaned.strip():
      idx += 1
      continue
    if get_indent(cleaned) != 0:
      idx += 1
      continue
    kv = split_key_value(cleaned.strip())
    if kv is None:
      idx += 1
      continue
    key, value = kv
    idx += 1

    if key == "on":
      workflow.triggers, idx = parse_triggers(value, lines, idx, 0)
    elif key == "permissions":
      workflow.permissions, idx = parse_permissions(value, lines, idx, 0)
    elif key == "jobs":
      workflow.jobs, idx = parse_jobs(lines, idx)
    elif BLOCK_SCALAR_RE.fullmatch(value):
      _, idx = consume_block_scalar(lines, idx, 0)

  return workflow


def has_write_permission(perms: str | dict[str, str] | None) -> bool:
  if perms == "write-all":
    return True
  if isinstance(perms, dict):
    return any(level == "write" for level in perms.values())
  return False


def is_effective_guard(if_expr: str | None) -> bool:
  if not if_expr:
    return False
  normalized = unquote(if_expr).strip()
  if normalized.startswith("${{") and normalized.endswith("}}"):
    normalized = normalized[3:-2].strip()
  return normalized.lower() not in {"", "true"}


def check_workflow(path: Path) -> list[str]:
  errors: list[str] = []
  workflow = parse_workflow(path.read_text())

  if workflow.permissions is None:
    errors.append(f"{path}: missing top-level 'permissions' block (must set 'permissions: {{}}' or read-only scopes)")
  elif isinstance(workflow.permissions, str):
    if workflow.permissions != "read-all":
      errors.append(f"{path}: top-level 'permissions: {workflow.permissions}' is not allowed (must set 'permissions: {{}}' or read-only scopes)")
  else:
    for scope, level in workflow.permissions.items():
      if level not in READ_ONLY_LEVELS:
        errors.append(
          f"{path}: top-level permission '{scope}: {level}' must be read-only (set 'permissions: {{}}' at workflow level and grant write scopes per job)"
        )

  is_issue_comment = "issue_comment" in workflow.triggers
  for job_id, job in workflow.jobs.items():
    if job.permissions is None:
      errors.append(f"{path}: job '{job_id}' must declare an explicit 'permissions' block")
    elif isinstance(job.permissions, str):
      if job.permissions != "read-all":
        errors.append(f"{path}: job '{job_id}' uses disallowed 'permissions: {job.permissions}' (declare explicit minimal scopes)")
    else:
      for scope, level in job.permissions.items():
        if level not in VALID_LEVELS:
          errors.append(f"{path}: job '{job_id}' has invalid permission '{scope}: {level}'")

    if is_issue_comment and has_write_permission(job.permissions) and not is_effective_guard(job.if_expr):
      errors.append(
        f"{path}: job '{job_id}' declares write permissions on an 'issue_comment' workflow without an explicit 'if' guard"
      )

  return errors


def main() -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("filenames", nargs="*", help="Workflow YAML files to check (defaults to .github/workflows/*.y*ml)")
  args = parser.parse_args()

  if args.filenames:
    paths = [Path(f) for f in args.filenames]
  else:
    workflows_dir = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    paths = sorted([*workflows_dir.glob("*.yaml"), *workflows_dir.glob("*.yml")])

  failed = False
  for path in paths:
    for error in check_workflow(path):
      print(error)
      failed = True
  return int(failed)


if __name__ == "__main__":
  raise SystemExit(main())
