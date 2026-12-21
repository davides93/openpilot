from html.parser import HTMLParser
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
  sys.path.insert(0, str(ROOT))

from docs import serve


class _MainHTMLInspector(HTMLParser):
  def __init__(self) -> None:
    super().__init__()
    self.in_main = False
    self.p_depth = 0
    self.current_p: list[str] = []
    self.paragraphs: list[str] = []
    self.tag_stack: list[str] = []
    self.list_counts: dict[str, int] = {"ul": 0, "ol": 0}
    self.nested_lists: list[tuple[str, str]] = []

  def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
    if tag == "main":
      self.in_main = True
      return
    if not self.in_main:
      return
    if tag == "p":
      self.p_depth += 1
      if self.p_depth == 1:
        self.current_p = []
    elif tag in ("ul", "ol"):
      self.list_counts[tag] += 1
      if "li" in self.tag_stack:
        parent_list = next((t for t in reversed(self.tag_stack) if t in ("ul", "ol")), "")
        self.nested_lists.append((parent_list, tag))
    self.tag_stack.append(tag)

  def handle_endtag(self, tag: str) -> None:
    if tag == "main":
      self.in_main = False
      return
    if not self.in_main:
      return
    if tag == "p" and self.p_depth > 0:
      self.p_depth -= 1
      if self.p_depth == 0:
        self.paragraphs.append("".join(self.current_p))
    if self.tag_stack and self.tag_stack[-1] == tag:
      self.tag_stack.pop()

  def handle_data(self, data: str) -> None:
    if self.in_main and self.p_depth > 0:
      self.current_p.append(data)


def _inspect_main(html_text: str) -> _MainHTMLInspector:
  inspector = _MainHTMLInspector()
  inspector.feed(html_text)
  return inspector


class TestServeMarkdownLists(unittest.TestCase):
  def test_paragraph_interrupted_by_unordered_list_markers(self) -> None:
    for marker in ("*", "-", "+"):
      with self.subTest(marker=marker):
        md = f"Intro line:\n{marker} First item\n{marker} Second item\n"
        rendered = serve._render_blocks(md, "index.md")
        self.assertEqual(
          rendered,
          "<p>Intro line:</p>\n<ul>\n<li>First item</li>\n<li>Second item</li>\n</ul>",
        )

  def test_paragraph_interrupted_by_ordered_one_marker(self) -> None:
    md = "Steps:\n1. First step\n2. Second step\n3. Third step\n"
    rendered = serve._render_blocks(md, "index.md")
    self.assertEqual(
      rendered,
      "<p>Steps:</p>\n<ol>\n<li>First step</li>\n<li>Second step</li>\n<li>Third step</li>\n</ol>",
    )

  def test_paragraph_not_interrupted_by_non_one_ordered_markers(self) -> None:
    for marker in ("2.", "2025."):
      with self.subTest(marker=marker):
        md = f"Wrapped sentence ending in\n{marker} Something else.\n"
        rendered = serve._render_blocks(md, "index.md")
        self.assertEqual(rendered, f"<p>Wrapped sentence ending in\n{marker} Something else.</p>")
        self.assertNotIn("<ol>", rendered)

  def test_sublist_nesting_for_two_three_four_spaces_and_tabs(self) -> None:
    for indent in ("  ", "   ", "    ", "\t"):
      with self.subTest(indent=repr(indent)):
        md = f"* Parent\n{indent}* Child A\n{indent}* Child B\n* Sibling\n"
        rendered = serve._render_blocks(md, "index.md")
        expected = "\n".join([
          "<ul>",
          "<li>Parent<ul>",
          "<li>Child A</li>",
          "<li>Child B</li>",
          "</ul>",
          "</li>",
          "<li>Sibling</li>",
          "</ul>",
        ])
        self.assertEqual(rendered, expected)

  def test_multi_level_sublist_nesting(self) -> None:
    md = "* Level 0\n  * Level 1\n    * Level 2\n* Back to 0\n"
    rendered = serve._render_blocks(md, "index.md")
    expected = "\n".join([
      "<ul>",
      "<li>Level 0<ul>",
      "<li>Level 1<ul>",
      "<li>Level 2</li>",
      "</ul>",
      "</li>",
      "</ul>",
      "</li>",
      "<li>Back to 0</li>",
      "</ul>",
    ])
    self.assertEqual(rendered, expected)

  def test_top_level_indented_list(self) -> None:
    md = "Login to the default user with:\n\n  * Username: `comma`\n  * Password: `comma`\n"
    rendered = serve._render_blocks(md, "how-to/connect-to-comma.md")
    expected = "\n".join([
      "<p>Login to the default user with:</p>",
      "<ul>",
      "<li>Username: <code>comma</code></li>",
      "<li>Password: <code>comma</code></li>",
      "</ul>",
    ])
    self.assertEqual(rendered, expected)

  def test_lazy_continuation_inside_list_item(self) -> None:
    md = "Intro:\n1. First\n2. Second\n3. Third\nContinuation line.\n"
    rendered = serve._render_blocks(md, "index.md")
    expected = "\n".join([
      "<p>Intro:</p>",
      "<ol>",
      "<li>First</li>",
      "<li>Second</li>",
      "<li>Third\nContinuation line.</li>",
      "</ol>",
    ])
    self.assertEqual(rendered, expected)


class TestServeBuildRegression(unittest.TestCase):
  def test_build_emits_semantic_lists_across_all_pages(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      site_dir = Path(tmpdir) / "_site"
      with mock.patch.object(serve, "SITE_DIR", site_dir):
        serve.build()

      self.assertFalse((site_dir / "test_serve.py").exists())
      self.assertFalse((site_dir / "serve.py").exists())

      list_line_re = re.compile(r"^\s*([*+-]|\d+\.)\s+")
      built_pages = [p for p in sorted(site_dir.rglob("index.html")) if "<main " in p.read_text()]
      self.assertGreaterEqual(len(built_pages), 19)

      for page_path in built_pages:
        inspector = _inspect_main(page_path.read_text())
        for para in inspector.paragraphs:
          for line in para.splitlines():
            self.assertIsNone(
              list_line_re.match(line),
              f"Found literal list item inside <p> in {page_path.relative_to(site_dir)}: {line!r}",
            )

      integration = _inspect_main((site_dir / "integration/index.html").read_text())
      self.assertEqual(integration.list_counts["ul"], 2)

      contributing_html = (site_dir / "contributing/index.html").read_text()
      contributing = _inspect_main(contributing_html)
      self.assertGreaterEqual(contributing.list_counts["ul"], 8)
      self.assertEqual(contributing.nested_lists, [("ul", "ul"), ("ul", "ul")])
      self.assertIn("<li>justification<ul>", contributing_html)
      self.assertIn("<li>passes the CI tests", contributing_html)

      piano_html = (site_dir / "mobile_observer/piano/index.html").read_text()
      piano = _inspect_main(piano_html)
      self.assertEqual(piano.list_counts["ol"], 1)
      self.assertIn("<ol>\n<li><strong>OBD-II con ELM327 BLE</strong>", piano_html)

      for safety_rel in ("concepts/safety/index.html", "safety/index.html"):
        safety_html = (site_dir / safety_rel).read_text()
        safety = _inspect_main(safety_html)
        self.assertEqual(safety.nested_lists, [("ul", "ul")])
        self.assertIn("<li>If your fork modifies any of the code in <code>opendbc/safety/</code>:<ul>", safety_html)

      connect_html = (site_dir / "how-to/connect-to-comma/index.html").read_text()
      connect = _inspect_main(connect_html)
      self.assertEqual(connect.nested_lists, [("ul", "ul"), ("ul", "ul")])
      self.assertIn("<ul>\n<li>Username: <code>comma</code></li>\n<li>Password: <code>comma</code></li>\n</ul>", connect_html)


if __name__ == "__main__":
  unittest.main()
