from importlib.resources import files
from importlib.resources.abc import Traversable
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING
from openpilot.common.basedir import BASEDIR
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.translations.potools import parse_po

if TYPE_CHECKING:
  from openpilot.common.params import Params
else:
  try:
    from openpilot.common.params import Params
  except (ImportError, OSError):
    Params = None

SYSTEM_UI_DIR = os.path.join(BASEDIR, "openpilot/system", "ui")
UI_DIR = files("openpilot.selfdrive.ui")
TRANSLATIONS_DIR = UI_DIR.joinpath("translations")
LANGUAGES_FILE = TRANSLATIONS_DIR.joinpath("languages.json")

FONT_FALLBACK_LANGUAGES = [
  "th",
  "zh-CHT",
  "zh-CHS",
  "ko",
  "ja",
]

# Plural form selectors for supported languages
PLURAL_SELECTORS = {
  'en': lambda n: 0 if n == 1 else 1,
  'de': lambda n: 0 if n == 1 else 1,
  'fr': lambda n: 0 if n <= 1 else 1,
  'pt-BR': lambda n: 0 if n <= 1 else 1,
  'es': lambda n: 0 if n == 1 else 1,
  'tr': lambda n: 0 if n == 1 else 1,
  'uk': lambda n: 0 if n % 10 == 1 and n % 100 != 11 else (1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2),
  'ro': lambda n: 0 if n == 1 else (1 if n == 0 or 0 < n % 100 < 20 else 2),
  'th': lambda n: 0,
  'zh-CHT': lambda n: 0,
  'zh-CHS': lambda n: 0,
  'ko': lambda n: 0,
  'ja': lambda n: 0,
}


def load_translations(path: str | Path | Traversable) -> tuple[dict[str, str], dict[str, list[str]]]:
  """Parse a .po file and return (translations, plurals) dicts.

  translations: msgid -> msgstr
  plurals: msgid -> [msgstr[0], msgstr[1], ...]
  """
  _, entries = parse_po(path)
  translations: dict[str, str] = {}
  plurals: dict[str, list[str]] = {}

  for entry in entries:
    if not entry.msgid:
      continue
    if entry.is_plural:
      max_idx = max(entry.msgstr_plural.keys()) if entry.msgstr_plural else 0
      plurals[entry.msgid] = [entry.msgstr_plural.get(i, '') for i in range(max_idx + 1)]
    else:
      translations[entry.msgid] = entry.msgstr

  return translations, plurals


class Multilang:
  def __init__(self):
    self._params = None
    if Params is not None:
      try:
        self._params = Params()
      except Exception:
        cloudlog.exception("Failed to initialize Params in Multilang, falling back to English")
    self._language: str = "en"
    self.languages: dict[str, str] = {}
    self.codes: dict[str, str] = {}
    self._translations: dict[str, str] = {}
    self._plurals: dict[str, list[str]] = {}
    self._plural_selector = PLURAL_SELECTORS.get('en', lambda n: 0)
    self._load_languages()

  @property
  def language(self) -> str:
    return self._language

  def requires_font_fallback(self) -> bool:
    return self._language in FONT_FALLBACK_LANGUAGES

  def setup(self):
    try:
      po_path = TRANSLATIONS_DIR.joinpath(f'app_{self._language}.po')
      self._translations, self._plurals = load_translations(po_path)
      self._plural_selector = PLURAL_SELECTORS.get(self._language, lambda n: 0)
      cloudlog.debug(f"Loaded translations for language: {self._language}")
    except FileNotFoundError:
      cloudlog.error(f"No translation file found for language: {self._language}, using default.")
      self._translations = {}
      self._plurals = {}

  def change_language(self, language_code: str) -> None:
    if self._params is not None:
      self._params.put("LanguageSetting", language_code, block=True)
    self._language = language_code
    self.setup()

  def tr(self, text: str) -> str:
    return self._translations.get(text, text) or text

  def trn(self, singular: str, plural: str, n: int) -> str:
    if singular in self._plurals:
      idx = self._plural_selector(n)
      forms = self._plurals[singular]
      if idx < len(forms) and forms[idx]:
        return forms[idx]
    return singular if n == 1 else plural

  def _load_languages(self):
    with LANGUAGES_FILE.open(encoding='utf-8') as f:
      self.languages = json.load(f)
    self.codes = {v: k for k, v in self.languages.items()}

    if self._params is not None:
      try:
        lang = str(self._params.get("LanguageSetting")).removeprefix("main_")
        if lang in self.codes:
          self._language = lang
      except Exception:
        cloudlog.exception("Failed to read LanguageSetting in Multilang, falling back to English")


multilang = Multilang()
multilang.setup()

tr, trn = multilang.tr, multilang.trn


# no-op marker for static strings translated later
def tr_noop(s: str) -> str:
  return s
