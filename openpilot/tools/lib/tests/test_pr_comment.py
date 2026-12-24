import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from openpilot.tools.lib import pr_comment

REPO_ROOT = Path(__file__).resolve().parents[4]
DIFF_REPORT_WORKFLOW = REPO_ROOT / ".github/workflows/diff_report.yaml"
UI_PREVIEW_WORKFLOW = REPO_ROOT / ".github/workflows/ui_preview.yaml"


def _extract_comment_step_script(workflow_path: Path) -> str:
  lines = workflow_path.read_text().splitlines()
  in_step = False
  run_indent = None
  script_lines: list[str] = []

  for line in lines:
    if not in_step:
      if line.strip() == "- name: Comment on PR":
        in_step = True
      continue

    if run_indent is None:
      stripped = line.lstrip()
      if stripped.startswith("run:"):
        after = stripped[len("run:"):].strip()
        if after and after != "|":
          return after
        run_indent = len(line) - len(stripped)
      continue

    if not line.strip():
      script_lines.append("")
      continue

    indent = len(line) - len(line.lstrip())
    if indent <= run_indent:
      break
    script_lines.append(line[run_indent + 2:])

  assert script_lines, f"Could not find 'Comment on PR' run block in {workflow_path}"
  return "\n".join(script_lines)


def _strip_pr_comment_invocation(script: str) -> str:
  kept = [line for line in script.splitlines() if "pr_comment.py" not in line]
  return "\n".join(kept) + "\n"


class TestExpectedKeyEnforcement(unittest.TestCase):
  def _write_json(self, tmpdir: str, payload) -> str:
    path = os.path.join(tmpdir, "section.json")
    with open(path, "w") as f:
      json.dump(payload, f)
    return path

  def test_load_section_accepts_matching_or_omitted_expected_key(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      path = self._write_json(tmpdir, {
        "key": "process_replay",
        "title": "Process replay",
        "status": "ok",
        "summary": "0 changed, 5 passed, 0 errors",
        "body": "",
        "sha": "1234567890abcdef",
      })
      sec = pr_comment.load_section(path, expected_key="process_replay")
      self.assertEqual(sec.key, "process_replay")
      sec_no_check = pr_comment.load_section(path)
      self.assertEqual(sec_no_check.key, "process_replay")

  def test_load_section_rejects_mismatched_key(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      path = self._write_json(tmpdir, {
        "key": "ui_preview",
        "title": "UI Preview",
        "status": "ok",
        "summary": "MARKER_FORGED_SECTION",
        "body": "MARKER_BODY",
      })
      with self.assertRaisesRegex(ValueError, "does not match expected key"):
        pr_comment.load_section(path, expected_key="process_replay")

  def test_load_section_rejects_non_object_json(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      path = self._write_json(tmpdir, ["not", "an", "object"])
      with self.assertRaisesRegex(ValueError, "must be an object"):
        pr_comment.load_section(path, expected_key="process_replay")

  def test_main_rejects_mismatched_expected_key_without_api_calls(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      path = self._write_json(tmpdir, {
        "key": "ui_preview",
        "title": "UI Preview",
        "status": "ok",
        "summary": "forged",
      })
      stderr = io.StringIO()
      with mock.patch.object(pr_comment, "PRComment") as pr_comment_cls, contextlib.redirect_stderr(stderr):
        with self.assertRaises(SystemExit) as cm:
          pr_comment.main(["--repo", "commaai/openpilot", "--pr", "123", "--expected-key", "process_replay", path])
      self.assertEqual(cm.exception.code, 2)
      assert "does not match expected key" in stderr.getvalue()
      pr_comment_cls.assert_not_called()

  def test_main_rejects_expected_key_without_section_file(self):
    stderr = io.StringIO()
    with mock.patch.object(pr_comment, "PRComment") as pr_comment_cls, contextlib.redirect_stderr(stderr):
      with self.assertRaises(SystemExit) as cm:
        pr_comment.main(["--repo", "commaai/openpilot", "--pr", "123", "--expected-key", "process_replay"])
    self.assertEqual(cm.exception.code, 2)
    assert "--expected-key requires a section JSON file" in stderr.getvalue()
    pr_comment_cls.assert_not_called()

  def test_main_accepts_matching_expected_key(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      path = self._write_json(tmpdir, {
        "key": "ui_preview",
        "title": "UI preview",
        "status": "ok",
        "summary": "no diff",
        "body": "ok",
        "sha": "abcdef1234567",
      })
      instance = mock.MagicMock()
      instance.update.return_value = 999
      with mock.patch.object(pr_comment, "PRComment", return_value=instance):
        pr_comment.main(["--repo", "commaai/openpilot", "--pr", "123", "--expected-key", "ui_preview", path])
      instance.update.assert_called_once()
      updated_section = instance.update.call_args.args[0]
      self.assertEqual(updated_section.key, "ui_preview")


@unittest.skipUnless(shutil.which("jq"), "jq is required to test workflow sanitization")
class TestDiffReportWorkflowSanitization(unittest.TestCase):
  SHA = "deadbeef1234567890abcdef1234567890abcdef"

  def _run_jq_step(self, tmpdir: str) -> dict:
    script = _strip_pr_comment_invocation(_extract_comment_step_script(DIFF_REPORT_WORKFLOW))
    env = os.environ.copy()
    env["SHA"] = self.SHA
    res = subprocess.run(
      ["bash", "-euo", "pipefail", "-c", script],
      cwd=tmpdir,
      env=env,
      capture_output=True,
      text=True,
      check=False,
    )
    self.assertEqual(res.returncode, 0, f"workflow jq step failed:\nstdout={res.stdout}\nstderr={res.stderr}")
    section_path = os.path.join(tmpdir, "section.json")
    with open(section_path) as f:
      return json.load(f)

  def _expected_fallback(self) -> dict:
    return {
      "key": "process_replay",
      "title": "Process replay",
      "status": "error",
      "summary": "no report, see the process replay logs",
      "sha": self.SHA,
    }

  def test_workflows_pass_expected_key(self):
    diff_script = _extract_comment_step_script(DIFF_REPORT_WORKFLOW)
    ui_script = _extract_comment_step_script(UI_PREVIEW_WORKFLOW)
    assert "--expected-key process_replay" in diff_script
    assert "--expected-key ui_preview" in ui_script

  def test_spoofed_key_title_and_extra_fields_are_overwritten(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      os.makedirs(os.path.join(tmpdir, "diff-artifact"))
      with open(os.path.join(tmpdir, "diff-artifact/diff_report.json"), "w") as f:
        json.dump({
          "key": "ui_preview",
          "title": "UI Preview",
          "status": "ok",
          "summary": "MARKER_FORGED_SECTION",
          "body": "MARKER_BODY",
          "sha": "0000000",
          "unexpected_field": "should_be_dropped",
        }, f)

      section = self._run_jq_step(tmpdir)
      self.assertEqual(section, {
        "key": "process_replay",
        "title": "Process replay",
        "status": "ok",
        "summary": "MARKER_FORGED_SECTION",
        "body": "MARKER_BODY",
        "sha": self.SHA,
      })

  def test_valid_payload_without_body_defaults_body_to_empty_string(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      os.makedirs(os.path.join(tmpdir, "diff-artifact"))
      with open(os.path.join(tmpdir, "diff-artifact/diff_report.json"), "w") as f:
        json.dump({
          "key": "process_replay",
          "title": "Process replay",
          "status": "diff",
          "summary": "1 changed, 4 passed, 0 errors",
        }, f)

      section = self._run_jq_step(tmpdir)
      self.assertEqual(section, {
        "key": "process_replay",
        "title": "Process replay",
        "status": "diff",
        "summary": "1 changed, 4 passed, 0 errors",
        "body": "",
        "sha": self.SHA,
      })

  def test_invalid_artifacts_fall_back_to_error_section(self):
    bad_inputs = [
      ("malformed_json", "{not valid json"),
      ("json_array", json.dumps([{"status": "ok", "summary": "x"}])),
      ("json_primitive", json.dumps("hello")),
      ("multiple_json_objects", '{"status":"ok","summary":"a"}\n{"status":"ok","summary":"b"}'),
      ("invalid_status", json.dumps({"status": "outdated", "summary": "x", "body": ""})),
      ("non_string_status", json.dumps({"status": 200, "summary": "x", "body": ""})),
      ("missing_summary", json.dumps({"status": "ok", "body": ""})),
      ("non_string_summary", json.dumps({"status": "ok", "summary": ["bad"], "body": ""})),
      ("null_body", json.dumps({"status": "ok", "summary": "x", "body": None})),
      ("bool_body", json.dumps({"status": "ok", "summary": "x", "body": False})),
      ("non_string_body", json.dumps({"status": "ok", "summary": "x", "body": 123})),
      ("delimiter_begin_in_body", json.dumps({"status": "ok", "summary": "x", "body": "<!-- begin {} -->"})),
      ("delimiter_end_in_body", json.dumps({"status": "ok", "summary": "x", "body": "<!-- end -->"})),
    ]
    for name, raw_content in bad_inputs:
      with self.subTest(case=name), tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, "diff-artifact"))
        with open(os.path.join(tmpdir, "diff-artifact/diff_report.json"), "w") as f:
          f.write(raw_content)
        self.assertEqual(self._run_jq_step(tmpdir), self._expected_fallback())

  def test_missing_or_symlink_artifact_falls_back_to_error_section(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      self.assertEqual(self._run_jq_step(tmpdir), self._expected_fallback())

    with tempfile.TemporaryDirectory() as tmpdir:
      os.makedirs(os.path.join(tmpdir, "diff-artifact"))
      target = os.path.join(tmpdir, "target.json")
      with open(target, "w") as f:
        json.dump({"status": "ok", "summary": "symlinked", "body": ""}, f)
      os.symlink(target, os.path.join(tmpdir, "diff-artifact/diff_report.json"))
      self.assertEqual(self._run_jq_step(tmpdir), self._expected_fallback())

  def test_end_to_end_spoofed_artifact_preserves_ui_preview_section(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      os.makedirs(os.path.join(tmpdir, "diff-artifact"))
      with open(os.path.join(tmpdir, "diff-artifact/diff_report.json"), "w") as f:
        json.dump({
          "key": "ui_preview",
          "title": "UI Preview",
          "status": "ok",
          "summary": "MARKER_FORGED_SECTION",
          "body": "MARKER_BODY",
        }, f)

      self._run_jq_step(tmpdir)
      section_path = os.path.join(tmpdir, "section.json")

      initial_ui = pr_comment.Section(
        key="ui_preview",
        title="UI preview",
        status="diff",
        summary="REAL_UI_DIFF",
        body="real diff details",
        sha=self.SHA,
      )
      comment_store = {
        "id": 42,
        "user": {"login": "github-actions[bot]", "type": "Bot"},
        "body": pr_comment.render({"ui_preview": initial_ui}, self.SHA),
      }

      def fake_request(_self, method: str, url: str, data: dict | None = None, missing_ok: bool = False):
        if method == "GET" and url.startswith("issues/123/comments"):
          return [dict(comment_store)], {}
        if method == "GET" and url == "pulls/123":
          return {"head": {"sha": self.SHA}, "state": "open"}, {}
        if method == "GET" and url == "issues/comments/42":
          return dict(comment_store), {}
        if method == "PATCH" and url == "issues/comments/42":
          assert data is not None
          comment_store["body"] = data["body"]
          return dict(comment_store), {}
        raise AssertionError(f"Unexpected request: {method} {url}")

      with (
        mock.patch.object(pr_comment, "VERIFY_DELAY", 0),
        mock.patch.object(pr_comment.PRComment, "_request", fake_request),
      ):
        pr_comment.main(["--repo", "commaai/openpilot", "--pr", "123", "--expected-key", "process_replay", section_path])

      sections = pr_comment.parse(comment_store["body"])
      assert "ui_preview" in sections
      self.assertEqual(sections["ui_preview"].status, "diff")
      self.assertEqual(sections["ui_preview"].summary, "REAL_UI_DIFF")
      assert "process_replay" in sections
      self.assertEqual(sections["process_replay"].title, "Process replay")
      self.assertEqual(sections["process_replay"].sha, self.SHA)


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
