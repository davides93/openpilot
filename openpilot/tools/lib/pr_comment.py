#!/usr/bin/env python3
"""
One CI report comment per PR, which every CI job updates with its own section.

Jobs run on different systems as different GitHub users, at the same time, so:
- the comment is found by its marker and filtered to an allowlist of trusted CI
  authors (DEFAULT_TRUSTED_AUTHORS: github-actions[bot], commaci-public), which
  can be configured via --trusted-authors or PR_COMMENT_TRUSTED_AUTHORS
  (comma-separated GitHub logins)
- each update re-reads the comment right before writing it, then checks after
  VERIFY_DELAY that no concurrent writer dropped its section, and redoes it if so

Stdlib only, so the GitHub Actions workflows can run it without setting up openpilot:
  pr_comment.py --repo commaai/openpilot --pr 123 section.json
"""
import argparse
from collections.abc import Iterable
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, fields

MARKER = "<!-- openpilot-ci-report -->"
DEFAULT_TRUSTED_AUTHORS = ("github-actions[bot]", "commaci-public")
MAX_BODY = 65536
VERIFY_DELAY = 5.  # seconds, longer than any writer's read-to-write gap
ATTEMPTS = 10

# sections are shown in this order, then any others by key
ORDER = ("process_replay", "model_replay_tici", "model_replay_chestnut", "ui_preview")

ICONS = {"ok": "✅", "diff": "⚠️", "error": "❌", "outdated": "⏳"}

SECTION_RE = re.compile(r"<!-- begin (\{.*?\}) -->\n(.*?)\n<!-- end -->", re.DOTALL)


@dataclass
class Section:
  key: str
  title: str
  status: str  # ok, diff, or error
  summary: str  # one line for the summary table
  body: str = ""  # markdown details
  sha: str = ""  # commit these results are for

  def __post_init__(self):
    assert self.status in ("ok", "diff", "error"), self.status
    assert re.fullmatch(r"[a-z0-9_]+", self.key), self.key
    assert "<!-- begin" not in self.body and "<!-- end -->" not in self.body, "body can't contain the section delimiters"


SECTION_META_FIELDS = frozenset(f.name for f in fields(Section) if f.name != "body")


def _parse_trusted_authors(raw: str | None) -> frozenset[str]:
  if raw is not None:
    authors = frozenset(a.strip().lower() for a in raw.split(",") if a.strip())
    if authors:
      return authors
  return frozenset(a.lower() for a in DEFAULT_TRUSTED_AUTHORS)


def _meta(s: Section) -> dict:
  return {k: v for k, v in asdict(s).items() if k != "body"}


def parse(comment: str) -> dict[str, Section]:
  sections = {}
  for meta, body in SECTION_RE.findall(comment):
    try:
      data = json.loads(meta)
      if not isinstance(data, dict):
        raise TypeError(f"expected object, got {type(data).__name__}")
      unexpected = data.keys() - SECTION_META_FIELDS
      if unexpected:
        raise TypeError(f"unexpected section fields: {sorted(unexpected)}")
      non_str = [k for k, v in data.items() if not isinstance(v, str)]
      if non_str:
        raise TypeError(f"non-string section fields: {sorted(non_str)}")
      s = Section(**data, body=body)
    except (json.JSONDecodeError, TypeError, KeyError, AssertionError) as e:
      print(f"warning: skipping malformed section metadata ({e})", file=sys.stderr)
      continue
    sections[s.key] = s
  return sections


def render(sections: dict[str, Section], head_sha: str) -> str:
  ordered = sorted(sections.values(), key=lambda s: (ORDER.index(s.key) if s.key in ORDER else len(ORDER), s.key))
  outdated = {s.key for s in ordered if head_sha and s.sha and s.sha != head_sha}
  state = {s.key: "outdated" if s.key in outdated else s.status for s in ordered}

  # the headline is whether this PR changes anything, then what's missing
  def titles(status):
    return ", ".join(s.title for s in ordered if state[s.key] == status)
  parts = []
  if titles("diff"):
    parts.append(f"{ICONS['diff']} Diff in {titles('diff')}")
  elif titles("ok"):
    parts.append(f"{ICONS['ok']} No diff")
  if titles("error"):
    parts.append(f"{ICONS['error']} {titles('error')} failed")
  if titles("outdated"):
    parts.append(f"{ICONS['outdated']} waiting for {titles('outdated')}")
  headline = ", ".join(parts) or f"{ICONS['outdated']} waiting for results"

  def assemble(bodies):
    lines = [MARKER, f"## {headline}", ""]
    if head_sha:
      lines += [f"for {head_sha[:7]}", ""]
    if ordered:
      lines += ["| | Check | Result |", "|---|---|---|"]
    for s in ordered:
      summary = s.summary + (f" (from {s.sha[:7]})" if s.key in outdated else "")
      lines.append(f"| {ICONS[state[s.key]]} | {s.title} | {summary} |")
    for s in ordered:
      # the sections' data lives in the comment itself, for the next writer to parse
      meta = json.dumps(_meta(s)).replace(">", "\\u003e")
      section = [f"<!-- begin {meta} -->", bodies[s.key], "<!-- end -->"]
      if s.body:
        is_open = " open" if state[s.key] in ("diff", "error") else ""
        section = [f"<details{is_open}><summary><b>{s.title}</b></summary>", "", *section, "", "</details>"]
      lines += ["", *section]
    return "\n".join(lines)

  bodies = {s.key: s.body for s in ordered}
  comment = assemble(bodies)
  # drop the longest bodies until it fits
  while len(comment) > MAX_BODY:
    key = max(bodies, key=lambda k: len(bodies[k]))
    bodies[key] = "Too long to show here, see this check's CI logs."
    comment = assemble(bodies)
  return comment


class PRComment:
  def __init__(self, repo: str, pr: int, token: str, trusted_authors: Iterable[str] | None = None):
    self.repo, self.pr, self.token = repo, pr, token
    if trusted_authors is None:
      self.trusted_authors = _parse_trusted_authors(os.getenv("PR_COMMENT_TRUSTED_AUTHORS"))
    else:
      self.trusted_authors = frozenset(a.strip().lower() for a in trusted_authors if a.strip())

  def _request(self, method: str, url: str, data: dict | None = None, missing_ok: bool = False):
    if not url.startswith("http"):
      url = f"https://api.github.com/repos/{self.repo}/{url}"
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if self.token:
      headers["Authorization"] = f"Bearer {self.token}"
    body = json.dumps(data).encode() if data is not None else None
    for attempt in range(5):
      delay = 2. ** attempt
      try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=30) as r:
          payload = r.read()
          return (json.loads(payload) if payload else None), r.headers
      except urllib.error.HTTPError as e:
        error = e.read().decode(errors="replace")
        if e.code == 404 and missing_ok:
          return None, e.headers
        rate_limited = e.code == 429 or (e.code == 403 and "rate limit" in error.lower())
        if attempt == 4 or not (rate_limited or e.code >= 500):
          raise RuntimeError(f"{method} {url} failed with {e.code}: {error[:500]}") from e
        if rate_limited:
          delay = float(e.headers.get("Retry-After") or 60)
      except urllib.error.URLError:
        if attempt == 4:
          raise
      print(f"{method} {url} failed, retrying in {delay:.0f}s", file=sys.stderr)
      time.sleep(delay)

  def _is_trusted_comment(self, comment: dict) -> bool:
    user = comment.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    body = comment.get("body")
    return isinstance(login, str) and login.lower() in self.trusted_authors and isinstance(body, str) and body.startswith(MARKER)

  def _comments(self) -> list[dict]:
    # oldest first, so the oldest report wins when two jobs create one at once
    comments, url = [], f"issues/{self.pr}/comments?per_page=100"
    while url:
      page, headers = self._request("GET", url)
      comments += [c for c in page if self._is_trusted_comment(c)]
      m = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link", ""))
      url = m.group(1) if m else None
    return comments

  def _pr(self) -> tuple[str, bool]:
    pr = self._request("GET", f"pulls/{self.pr}")[0]
    return pr["head"]["sha"], pr["state"] == "open"

  def update(self, section: Section | None) -> int | None:
    """
    Puts this section in the PR's report comment, returns the comment's id. Without a section, marks
    the others as waiting on the PR's new commit. Only edits are silent, so it only makes one on open PRs.
    """
    name = section.key if section else "refresh"
    for attempt in range(ATTEMPTS):
      if attempt:
        # writers that collided would collide again if they all retried at once
        time.sleep(random.uniform(0, 2 * VERIFY_DELAY))
      comments = self._comments()
      head_sha, is_open = self._pr()
      if not comments:
        if not is_open:
          print(f"#{self.pr} isn't open, not making a new comment", file=sys.stderr)
          return None
        sections = {section.key: section} if section else {}
        cid = self._request("POST", f"issues/{self.pr}/comments", {"body": render(sections, head_sha)})[0]["id"]
      else:
        cid = comments[0]["id"]
        # keep the read right before the write, so a concurrent writer can't land in between unnoticed
        sections = parse(self._request("GET", f"issues/comments/{cid}")[0]["body"])
        if section:
          sections[section.key] = section
        self._request("PATCH", f"issues/comments/{cid}", {"body": render(sections, head_sha)})

      time.sleep(VERIFY_DELAY)
      comments = self._comments()
      if len(comments) > 1:
        # jobs that started at once each made one: fold the newer ones into the oldest, then check again
        newer = {}
        for c in reversed(comments[1:]):
          newer |= parse(c["body"])
        self._merge_into(comments[0]["id"], newer, head_sha)
        for c in comments[1:]:
          self._request("DELETE", f"issues/comments/{c['id']}", missing_ok=True)
        print(f"attempt {attempt}: {name} found {len(comments)} report comments, merged them", file=sys.stderr)
        continue
      if comments and section is None and f"\nfor {head_sha[:7]}\n" in comments[0]["body"]:
        return cid
      # bodies can get shortened to fit, so check the rest
      written = parse(comments[0]["body"]).get(section.key) if comments and section else None
      if written is not None and section and _meta(written) == _meta(section):
        return cid
      print(f"attempt {attempt}: {name} was overwritten by a concurrent update, retrying", file=sys.stderr)
    raise RuntimeError(f"failed to update the report comment on #{self.pr}")

  def _merge_into(self, cid: int, sections: dict[str, Section], head_sha: str):
    existing = parse(self._request("GET", f"issues/comments/{cid}")[0]["body"])
    self._request("PATCH", f"issues/comments/{cid}", {"body": render(sections | existing, head_sha)})


def load_section(path: str, expected_key: str | None = None) -> Section:
  with open(path) as f:
    data = json.load(f)
  if not isinstance(data, dict):
    raise ValueError("section JSON must be an object")
  section = Section(**data)
  if expected_key is not None and section.key != expected_key:
    raise ValueError(f"section key {section.key!r} does not match expected key {expected_key!r}")
  return section


def main(argv: list[str] | None = None):
  parser = argparse.ArgumentParser(description="Update this check's section in a PR's CI report comment")
  parser.add_argument("--repo", default=os.getenv("GITHUB_REPOSITORY", "commaai/openpilot"))
  parser.add_argument("--pr", type=int, required=True)
  parser.add_argument(
    "--trusted-authors",
    default=os.getenv("PR_COMMENT_TRUSTED_AUTHORS"),
    help=f"Comma-separated GitHub logins allowed to own CI report comments (default: {','.join(DEFAULT_TRUSTED_AUTHORS)})",
  )
  parser.add_argument("--expected-key", help="Reject the section JSON unless its key matches this value")
  parser.add_argument("section", nargs="?", help="JSON file with the Section's fields, or none to mark the checks as running on a new commit")
  args = parser.parse_args(argv)

  if args.expected_key is not None and not args.section:
    parser.error("--expected-key requires a section JSON file")

  section = None
  if args.section:
    try:
      section = load_section(args.section, expected_key=args.expected_key)
    except ValueError as e:
      parser.error(str(e))
  token = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN", "")
  trusted_authors = _parse_trusted_authors(args.trusted_authors)
  cid = PRComment(args.repo, args.pr, token, trusted_authors=trusted_authors).update(section)
  if cid is not None:
    print(f"updated https://github.com/{args.repo}/pull/{args.pr}#issuecomment-{cid}")


if __name__ == "__main__":
  sys.exit(main())
