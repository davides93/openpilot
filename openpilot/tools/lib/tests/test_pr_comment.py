import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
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
      self.assertIn("does not match expected key", stderr.getvalue())
      pr_comment_cls.assert_not_called()

  def test_main_rejects_expected_key_without_section_file(self):
    stderr = io.StringIO()
    with mock.patch.object(pr_comment, "PRComment") as pr_comment_cls, contextlib.redirect_stderr(stderr):
      with self.assertRaises(SystemExit) as cm:
        pr_comment.main(["--repo", "commaai/openpilot", "--pr", "123", "--expected-key", "process_replay"])
    self.assertEqual(cm.exception.code, 2)
    self.assertIn("--expected-key requires a section JSON file", stderr.getvalue())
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
    self.assertIn("--expected-key process_replay", diff_script)
    self.assertIn("--expected-key ui_preview", ui_script)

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
      self.assertIn("ui_preview", sections)
      self.assertEqual(sections["ui_preview"].status, "diff")
      self.assertEqual(sections["ui_preview"].summary, "REAL_UI_DIFF")
      self.assertIn("process_replay", sections)
      self.assertEqual(sections["process_replay"].title, "Process replay")
      self.assertEqual(sections["process_replay"].sha, self.SHA)


if __name__ == "__main__":
  unittest.main()
