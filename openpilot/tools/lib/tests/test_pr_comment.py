import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from openpilot.tools.lib import pr_comment


class MockGitHubAPI:
  def __init__(self, comments: list[dict], *, actor: str = "github-actions[bot]", head_sha: str = "abcdef1234567890", pr_state: str = "open"):
    self.comments: dict[int, dict] = {c["id"]: dict(c) for c in comments}
    self.actor = actor
    self.head_sha = head_sha
    self.pr_state = pr_state
    self.next_id = max(self.comments, default=1000) + 1
    self.deleted_ids: list[int] = []
    self.patched_ids: list[int] = []
    self.created_ids: list[int] = []

  def request(self, method: str, url: str, data: dict | None = None, missing_ok: bool = False):
    if method == "GET" and url.startswith("issues/") and "/comments" in url and not url.startswith("issues/comments/"):
      return [dict(c) for _, c in sorted(self.comments.items())], {}
    if method == "GET" and url.startswith("pulls/"):
      return {"head": {"sha": self.head_sha}, "state": self.pr_state}, {}
    if method == "GET" and url.startswith("issues/comments/"):
      cid = int(url.rsplit("/", 1)[-1])
      return dict(self.comments[cid]), {}
    if method == "POST" and url.startswith("issues/") and url.endswith("/comments"):
      assert data is not None
      cid = self.next_id
      self.next_id += 1
      comment = {"id": cid, "user": {"login": self.actor, "type": "Bot"}, "body": data["body"]}
      self.comments[cid] = comment
      self.created_ids.append(cid)
      return dict(comment), {}
    if method == "PATCH" and url.startswith("issues/comments/"):
      assert data is not None
      cid = int(url.rsplit("/", 1)[-1])
      self.comments[cid]["body"] = data["body"]
      self.patched_ids.append(cid)
      return dict(self.comments[cid]), {}
    if method == "DELETE" and url.startswith("issues/comments/"):
      cid = int(url.rsplit("/", 1)[-1])
      self.comments.pop(cid, None)
      self.deleted_ids.append(cid)
      return None, {}
    raise AssertionError(f"unexpected request: {method} {url}")


class TestParse(unittest.TestCase):
  def test_round_trip_valid_section(self):
    sec = pr_comment.Section(
      key="process_replay",
      title="Process replay",
      status="ok",
      summary="no diff",
      body="all good",
      sha="abcdef1234567890",
    )
    rendered = pr_comment.render({sec.key: sec}, sec.sha)
    parsed = pr_comment.parse(rendered)
    self.assertEqual(parsed, {sec.key: sec})

  def test_skips_malformed_sections_and_preserves_valid_ones(self):
    valid = pr_comment.Section(key="process_replay", title="Process replay", status="ok", summary="no diff", body="ok", sha="1234567")
    valid_meta = json.dumps(pr_comment._meta(valid))
    cases = [
      ("invalid_json", '<!-- begin {not valid json} -->\nbody\n<!-- end -->'),
      ("unexpected_key", '<!-- begin {"unexpected_key": 1} -->\ntest\n<!-- end -->'),
      (
        "duplicate_body_key",
        '<!-- begin {"key": "ui_preview", "title": "UI", "status": "ok", "summary": "ok", "body": "injected"} -->\nbody\n<!-- end -->',
      ),
      (
        "non_string_field",
        '<!-- begin {"key": "ui_preview", "title": "UI", "status": "ok", "summary": "ok", "sha": 123} -->\nbody\n<!-- end -->',
      ),
      ("missing_required", '<!-- begin {"key": "ui_preview"} -->\nbody\n<!-- end -->'),
      (
        "invalid_status",
        '<!-- begin {"key": "ui_preview", "title": "UI", "status": "bogus", "summary": "ok"} -->\nbody\n<!-- end -->',
      ),
      (
        "invalid_key",
        '<!-- begin {"key": "Bad-Key!", "title": "UI", "status": "ok", "summary": "ok"} -->\nbody\n<!-- end -->',
      ),
    ]

    for name, bad_block in cases:
      with self.subTest(case=name):
        body = f"{pr_comment.MARKER}\n{bad_block}\n<!-- begin {valid_meta} -->\nok\n<!-- end -->"
        stderr = io.StringIO()
        with redirect_stderr(stderr):
          parsed = pr_comment.parse(body)
        self.assertEqual(parsed, {valid.key: valid})
        self.assertTrue("warning: skipping malformed section metadata" in stderr.getvalue())


class TestPRCommentTrustedAuthors(unittest.TestCase):
  def _make_section(self, key: str = "process_replay", title: str = "Process replay", summary: str = "no diff", body: str = "ok") -> pr_comment.Section:
    return pr_comment.Section(key=key, title=title, status="ok", summary=summary, body=body, sha="abcdef1234567890")

  def test_ignores_untrusted_second_marker_comment(self):
    legit_section = self._make_section()
    untrusted_section = self._make_section(key="ui_preview", title="UI preview", summary="INERT_UNTRUSTED_MARKER", body="INERT_UNTRUSTED_MARKER")
    bot_body = pr_comment.render({legit_section.key: legit_section}, legit_section.sha)
    untrusted_body = pr_comment.render({untrusted_section.key: untrusted_section}, untrusted_section.sha)

    api = MockGitHubAPI([
      {"id": 100, "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": bot_body},
      {"id": 101, "user": {"login": "external-user", "type": "User"}, "body": untrusted_body},
    ])

    client = pr_comment.PRComment("davides93/openpilot", 42, "dummy-token")
    with (
      mock.patch.object(client, "_request", side_effect=api.request),
      mock.patch.object(pr_comment.time, "sleep"),
    ):
      cid = client.update(legit_section)

    self.assertEqual(cid, 100)
    self.assertFalse("INERT_UNTRUSTED_MARKER" in api.comments[100]["body"])
    self.assertFalse(101 in api.deleted_ids)
    self.assertFalse(101 in api.patched_ids)

  def test_creates_new_comment_instead_of_editing_untrusted_first_comment(self):
    legit_section = self._make_section()
    api = MockGitHubAPI([
      {"id": 200, "user": {"login": "external-user", "type": "User"}, "body": pr_comment.MARKER},
    ])

    client = pr_comment.PRComment("davides93/openpilot", 43, "dummy-token")
    with (
      mock.patch.object(client, "_request", side_effect=api.request),
      mock.patch.object(pr_comment.time, "sleep"),
    ):
      cid = client.update(legit_section)

    self.assertIsNotNone(cid)
    self.assertNotEqual(cid, 200)
    self.assertEqual(api.comments[200]["body"], pr_comment.MARKER)
    self.assertFalse(200 in api.patched_ids)
    self.assertFalse(200 in api.deleted_ids)

  def test_ignores_comments_with_missing_or_none_user(self):
    legit_section = self._make_section()
    api = MockGitHubAPI([
      {"id": 300, "user": None, "body": pr_comment.MARKER},
      {"id": 301, "body": pr_comment.MARKER},
      {"id": 302, "user": {}, "body": pr_comment.MARKER},
      {"id": 303, "user": {"login": None}, "body": pr_comment.MARKER},
    ])

    client = pr_comment.PRComment("davides93/openpilot", 44, "dummy-token")
    with (
      mock.patch.object(client, "_request", side_effect=api.request),
      mock.patch.object(pr_comment.time, "sleep"),
    ):
      cid = client.update(legit_section)

    self.assertIsNotNone(cid)
    self.assertFalse(cid in {300, 301, 302, 303})
    self.assertEqual(api.patched_ids, [])
    self.assertEqual(api.deleted_ids, [])

  def test_merges_multiple_trusted_comments_across_ci_accounts(self):
    proc_section = self._make_section(key="process_replay", title="Process replay")
    model_section = self._make_section(key="model_replay_tici", title="Model replay (small model)")
    ui_section = self._make_section(key="ui_preview", title="UI preview")

    api = MockGitHubAPI([
      {"id": 400, "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": pr_comment.render({proc_section.key: proc_section}, proc_section.sha)},
      {"id": 401, "user": {"login": "CommaCI-Public", "type": "User"}, "body": pr_comment.render({model_section.key: model_section}, model_section.sha)},
    ])

    client = pr_comment.PRComment("davides93/openpilot", 45, "dummy-token")
    with (
      mock.patch.object(client, "_request", side_effect=api.request),
      mock.patch.object(pr_comment.time, "sleep"),
    ):
      cid = client.update(ui_section)

    self.assertEqual(cid, 400)
    self.assertEqual(api.deleted_ids, [401])
    parsed = pr_comment.parse(api.comments[400]["body"])
    self.assertEqual(set(parsed.keys()), {"process_replay", "model_replay_tici", "ui_preview"})

  def test_update_survives_malformed_metadata_in_trusted_comment(self):
    legit_section = self._make_section()
    malformed_body = f'{pr_comment.MARKER}\n<!-- begin {{"unexpected_key": 1}} -->\ntest\n<!-- end -->'
    api = MockGitHubAPI([
      {"id": 500, "user": {"login": "github-actions[bot]", "type": "Bot"}, "body": malformed_body},
    ])

    client = pr_comment.PRComment("davides93/openpilot", 46, "dummy-token")
    stderr = io.StringIO()
    with (
      mock.patch.object(client, "_request", side_effect=api.request),
      mock.patch.object(pr_comment.time, "sleep"),
      redirect_stderr(stderr),
    ):
      cid = client.update(legit_section)

    self.assertEqual(cid, 500)
    self.assertEqual(pr_comment.parse(api.comments[500]["body"]), {legit_section.key: legit_section})
    self.assertTrue("warning: skipping malformed section metadata" in stderr.getvalue())

  def test_custom_trusted_authors_via_env_and_cli(self):
    with mock.patch.dict(os.environ, {"PR_COMMENT_TRUSTED_AUTHORS": "custom-ci-bot, another-bot"}):
      client = pr_comment.PRComment("davides93/openpilot", 47, "dummy-token")
    self.assertEqual(client.trusted_authors, frozenset({"custom-ci-bot", "another-bot"}))

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
      json.dump(
        {"key": "process_replay", "title": "Process replay", "status": "ok", "summary": "no diff", "sha": "abcdef1234567890"},
        f,
      )
      section_path = f.name
    self.addCleanup(os.unlink, section_path)

    captured: list[tuple[str, int, str, frozenset[str] | None]] = []

    class FakePRComment:
      def __init__(self, repo, pr, token, trusted_authors=None):
        captured.append((repo, pr, token, frozenset(trusted_authors) if trusted_authors is not None else None))

      def update(self, section):
        return 999

    argv = ["pr_comment.py", "--repo", "davides93/openpilot", "--pr", "48", "--trusted-authors", "Custom-Bot", section_path]
    with (
      mock.patch.object(pr_comment, "PRComment", FakePRComment),
      mock.patch.object(pr_comment.sys, "argv", argv),
      mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}, clear=False),
    ):
      pr_comment.main()

    self.assertEqual(captured, [("davides93/openpilot", 48, "tok", frozenset({"custom-bot"}))])


if __name__ == "__main__":
  unittest.main()
