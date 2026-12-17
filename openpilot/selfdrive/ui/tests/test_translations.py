import json
import re
import string
import tempfile
from pathlib import Path


from openpilot.common.basedir import BASEDIR
from openpilot.common.parameterized import parameterized
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.translations.potools import extract_strings, parse_po
from openpilot.selfdrive.ui.translations.update_translations import get_translatable_files
from openpilot.system.ui.lib.multilang import LANGUAGES_FILE, TRANSLATIONS_DIR, load_translations

PERCENT_PLACEHOLDER_RE = re.compile(r"%(?:n|\d+)")
BAD_ENTITY_RE = re.compile(r'@(\w+);')
LINE_NUMBER_REF_RE = re.compile(r'^#:\s+.+:\d+(?:\s|$)')
FORMATTER = string.Formatter()
PO_DIR = Path(str(TRANSLATIONS_DIR))

with LANGUAGES_FILE.open(encoding='utf-8') as f:
  TRANSLATION_LANGUAGES = json.load(f)


def extract_placeholders(text: str) -> list[str]:
  placeholders = PERCENT_PLACEHOLDER_RE.findall(text)

  try:
    parsed = list(FORMATTER.parse(text))
  except ValueError as e:
    raise AssertionError(f"invalid brace formatting in {text!r}: {e}") from e

  for _, field_name, format_spec, conversion in parsed:
    if field_name is None:
      continue

    token = "{"
    token += field_name
    if conversion:
      token += f"!{conversion}"
    if format_spec:
      token += f":{format_spec}"
    token += "}"
    placeholders.append(token)

  return sorted(placeholders)


def load_po_text(po_path: Path) -> str:
  return po_path.read_text(encoding='utf-8')


class TestTranslations(OpenpilotTestCase):
  @parameterized.expand(sorted(TRANSLATION_LANGUAGES.values()))
  def test_translation_file_exists(self, language_code: str):
    po_path = PO_DIR / f"app_{language_code}.po"
    assert po_path.exists(), f"missing translation file: {po_path}"

  @parameterized.expand(sorted(PO_DIR.glob("app_*.po")), ids=lambda p: p.name)
  def test_translation_placeholders_are_preserved(self, po_path: Path):
    _, entries = parse_po(po_path)
    language = po_path.stem.removeprefix("app_")

    for entry in entries:
      source_placeholders = extract_placeholders(entry.msgid)

      if entry.is_plural:
        plural_placeholders = extract_placeholders(entry.msgid_plural)
        message = (
          f"{language}: source plural placeholders do not match singular for "
          + f"{entry.msgid!r}: {source_placeholders} vs {plural_placeholders}"
        )
        assert plural_placeholders == source_placeholders, message

        for idx, msgstr in sorted(entry.msgstr_plural.items()):
          if not msgstr:
            continue

          translated_placeholders = extract_placeholders(msgstr)
          message = (
            f"{language}: plural form {idx} changes placeholders for {entry.msgid!r}: "
            + f"expected {source_placeholders}, got {translated_placeholders}"
          )
          assert translated_placeholders == source_placeholders, message
      else:
        if not entry.msgstr:
          continue

        translated_placeholders = extract_placeholders(entry.msgstr)
        message = (
          f"{language}: translation changes placeholders for {entry.msgid!r}: "
          + f"expected {source_placeholders}, got {translated_placeholders}"
        )
        assert translated_placeholders == source_placeholders, message

  @parameterized.expand(sorted(PO_DIR.glob("app_*.po")), ids=lambda p: p.name)
  def test_translation_refs_do_not_include_line_numbers(self, po_path: Path):
    for line in load_po_text(po_path).splitlines():
      assert not LINE_NUMBER_REF_RE.match(line), (
        f"{po_path.name}: line-number source reference found: {line}"
      )

  @parameterized.expand(sorted(PO_DIR.glob("app_*.po")), ids=lambda p: p.name)
  def test_translation_entities_are_valid(self, po_path: Path):
    matches = BAD_ENTITY_RE.findall(load_po_text(po_path))
    assert not matches, (
      f"{po_path.name}: found '@...;' entity typo(s): {', '.join(sorted(set(matches)))}"
    )

  def test_pot_matches_extracted_strings(self):
    files = get_translatable_files()
    assert any("selfdrive/ui/mici/" in f for f in files), "mici UI files must be included in translation extraction"
    assert not any("selfdrive/ui/mici/tests/" in f for f in files), "mici test files must be excluded from translation extraction"

    extracted = extract_strings(files, BASEDIR)
    _, pot_entries = parse_po(PO_DIR / "app.pot")

    extracted_by_id = {e.msgid: e for e in extracted}
    pot_by_id = {e.msgid: e for e in pot_entries}

    missing = sorted(set(extracted_by_id) - set(pot_by_id))
    stale = sorted(set(pot_by_id) - set(extracted_by_id))
    assert not missing and not stale, (
      "app.pot is out of sync with live extract_strings (run update_translations.py): "
      + f"missing={missing[:10]} ({len(missing)}), stale={stale[:10]} ({len(stale)})"
    )

    for msgid, ext_entry in extracted_by_id.items():
      pot_entry = pot_by_id[msgid]
      assert pot_entry.msgid_plural == ext_entry.msgid_plural, (
        f"app.pot plural mismatch for {msgid!r}: {pot_entry.msgid_plural!r} != {ext_entry.msgid_plural!r}"
      )

  @parameterized.expand(sorted(PO_DIR.glob("app_*.po")), ids=lambda p: p.name)
  def test_translations_are_complete(self, po_path: Path):
    _, pot_entries = parse_po(PO_DIR / "app.pot")
    _, po_entries = parse_po(po_path)

    pot_ids = {e.msgid for e in pot_entries}
    po_by_id = {e.msgid: e for e in po_entries}

    missing = sorted(pot_ids - set(po_by_id))
    assert not missing, f"{po_path.name}: missing {len(missing)} entries from app.pot: {missing[:10]}"

    empty = []
    for entry in po_entries:
      if entry.is_plural:
        if not entry.msgstr_plural or any(not v.strip() for v in entry.msgstr_plural.values()):
          empty.append(entry.msgid)
      elif not entry.msgstr.strip():
        empty.append(entry.msgid)
    assert not empty, f"{po_path.name}: {len(empty)} untranslated entries: {empty[:10]}"

  def test_load_translations_singular_and_plural(self):
    po_content = "\n".join([
      'msgid ""',
      'msgstr "Content-Type: text/plain; charset=UTF-8\\n"',
      '',
      'msgid "Hello"',
      'msgstr "Greeting"',
      '',
      'msgid "Untranslated"',
      'msgstr ""',
      '',
      'msgid "%n minute"',
      'msgid_plural "%n minutes"',
      'msgstr[0] "%n translated minute"',
      'msgstr[1] "%n translated minutes"',
      '',
      'msgid "%n item"',
      'msgid_plural "%n items"',
      'msgstr[0] "%n translated item"',
      'msgstr[2] "%n translated items"',
      '',
    ])
    with tempfile.TemporaryDirectory() as tmpdir:
      po_path = Path(tmpdir) / "sample.po"
      po_path.write_text(po_content, encoding='utf-8')

      for target in (po_path, str(po_path)):
        translations, plurals = load_translations(target)
        assert "" not in translations
        assert translations == {
          "Hello": "Greeting",
          "Untranslated": "",
        }
        assert plurals == {
          "%n minute": ["%n translated minute", "%n translated minutes"],
          "%n item": ["%n translated item", "", "%n translated items"],
        }

  def test_load_translations_multiline_and_escapes(self):
    po_content = "\n".join([
      'msgid ""',
      '"Line 1\\n"',
      '"Line 2\\t\\"quoted\\" \\\\ \\z"',
      'msgstr ""',
      '"Translated 1\\n"',
      '"Translated 2\\t\\"quoted\\" \\\\ \\z"',
      '',
      'msgid ""',
      '"%n day\\n"',
      '"left"',
      'msgid_plural ""',
      '"%n days\\n"',
      '"left"',
      'msgstr[0] ""',
      '"%n translated day\\n"',
      '"remaining"',
      'msgstr[1] ""',
      '"%n translated days\\n"',
      '"remaining"',
      '',
    ])
    with tempfile.TemporaryDirectory() as tmpdir:
      po_path = Path(tmpdir) / "multiline.po"
      po_path.write_text(po_content, encoding='utf-8')

      translations, plurals = load_translations(po_path)
      assert translations == {
        'Line 1\nLine 2\t"quoted" \\ \\z': 'Translated 1\nTranslated 2\t"quoted" \\ \\z',
      }
      assert plurals == {
        "%n day\nleft": ["%n translated day\nremaining", "%n translated days\nremaining"],
      }

  def test_load_translations_missing_file(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      missing_path = Path(tmpdir) / "app_missing.po"
      for target in (missing_path, str(missing_path), TRANSLATIONS_DIR.joinpath("app_nonexistent.po")):
        with self.assertRaises(FileNotFoundError):
          load_translations(target)

  @parameterized.expand(sorted(PO_DIR.glob("app_*.po")), ids=lambda p: p.name)
  def test_load_translations_matches_parse_po(self, po_path: Path):
    traversable_path = TRANSLATIONS_DIR.joinpath(po_path.name)
    _, entries = parse_po(po_path)
    _, traversable_entries = parse_po(traversable_path)
    assert traversable_entries == entries

    expected_translations: dict[str, str] = {}
    expected_plurals: dict[str, list[str]] = {}
    for entry in entries:
      if not entry.msgid:
        continue
      if entry.is_plural:
        max_idx = max(entry.msgstr_plural.keys()) if entry.msgstr_plural else 0
        expected_plurals[entry.msgid] = [entry.msgstr_plural.get(i, '') for i in range(max_idx + 1)]
      else:
        expected_translations[entry.msgid] = entry.msgstr

    for target in (traversable_path, po_path, str(po_path)):
      translations, plurals = load_translations(target)
      assert translations == expected_translations
      assert plurals == expected_plurals
