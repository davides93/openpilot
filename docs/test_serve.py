import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SERVE_PATH = Path(__file__).resolve().with_name("serve.py")
_SPEC = importlib.util.spec_from_file_location("docs_serve", _SERVE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
serve = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(serve)


class TestDocsServeLang(unittest.TestCase):
  def test_page_lang_mapping_and_default(self) -> None:
    assert serve.page_lang("mobile_observer/PIANO.md") == "it"
    assert serve.page_lang("mobile_observer/LOG_FORMAT.md") == "it"
    assert serve.page_lang("index.md") == "en"
    assert serve.page_lang("concepts/glossary.md") == "en"

  def test_build_emits_per_page_lang_and_english_chrome(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      site_dir = Path(tmpdir) / "_site"
      with mock.patch.object(serve, "SITE_DIR", site_dir):
        serve.build()

      piano_html = (site_dir / "mobile_observer/piano/index.html").read_text()
      log_format_html = (site_dir / "mobile_observer/log_format/index.html").read_text()
      index_html = (site_dir / "index.html").read_text()

      # Italian pages declare lang="it" on <html>; English pages keep lang="en"
      assert '<html lang="it">' in piano_html
      assert '<html lang="it">' in log_format_html
      assert '<html lang="en">' in index_html

      # English UI chrome and copy button script scope English parts with lang="en"
      for page_html in (piano_html, log_format_html, index_html):
        assert '<a class="skip-link" href="#main-content" lang="en">' in page_html
        assert '<header class="site" lang="en">' in page_html
        assert '<nav id="site-nav" class="sidebar" aria-label="Documentation" lang="en">' in page_html
        assert '<div class="edit-link" lang="en">' in page_html
        assert '<div id="copy-status" class="sr-only" role="status" aria-live="polite" aria-atomic="true" lang="en"></div>' in page_html
        assert "btn.lang = 'en';" in page_html

      # Glossary tooltip injected into Italian page carries lang="en"
      assert 'class="glossary-term__tooltip" id="glossary-tooltip-panda" role="tooltip" lang="en"' in piano_html

      # Permalink labels are localized in Italian pages and remain English on English pages
      assert 'title="Link permanente" aria-label="Link permanente a Mobile Observer: piano"' in piano_html
      assert 'title="Link permanente" aria-label="Link permanente a Formato log Mobile Observer (v1)"' in log_format_html
      assert 'title="Permanent link"' not in piano_html
      assert 'title="Permanent link"' not in log_format_html
      assert 'title="Permanent link" aria-label="Permanent link to ' in index_html

      # Test module itself is not copied as a static asset into _site
      assert not (site_dir / "test_serve.py").exists()
      assert not (site_dir / "serve.py").exists()

  def test_fallback_table_label_and_code_block_lang_isolation(self) -> None:
    md_table_only = "| a | b |\n|---|---|\n| 1 | 2 |\n"
    it_table = serve.render_markdown(md_table_only, "mobile_observer/LOG_FORMAT.md")
    en_table = serve.render_markdown(md_table_only, "index.md")
    assert 'aria-label="Tabella scorrevole"' in it_table
    assert 'aria-label="Scrollable table"' in en_table

    # Fenced code block language must not shadow page language for subsequent headings/tables
    md_with_fence = "```python\nx = 1\n```\n\n## Sezione\n"
    rendered = serve.render_markdown(md_with_fence, "mobile_observer/PIANO.md")
    assert '<code class="language-python">' in rendered
    assert 'title="Link permanente" aria-label="Link permanente a Sezione"' in rendered

  def test_admonition_title_carries_english_lang_and_propagates_page_lang(self) -> None:
    md = "> [!NOTE]\n> ## Dettagli\n> Testo italiano.\n"
    rendered = serve.render_markdown(md, "mobile_observer/PIANO.md")
    assert '<p class="admonition-title" lang="en">Note</p>' in rendered
    assert 'title="Link permanente" aria-label="Link permanente a Dettagli"' in rendered


if __name__ == "__main__":
  unittest.main()
