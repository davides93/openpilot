#!/usr/bin/env python3
from itertools import chain
import os
from openpilot.common.basedir import BASEDIR
from openpilot.system.ui.lib.multilang import SYSTEM_UI_DIR, UI_DIR, TRANSLATIONS_DIR, multilang
from openpilot.selfdrive.ui.translations.potools import extract_strings, generate_pot, merge_po, init_po

LANGUAGES_FILE = os.path.join(str(TRANSLATIONS_DIR), "languages.json")
POT_FILE = os.path.join(str(TRANSLATIONS_DIR), "app.pot")


def get_translatable_files() -> list[str]:
  mici_dir = os.path.normpath(os.path.join(str(UI_DIR), "mici"))
  files = []
  for root, dirs, filenames in chain(os.walk(SYSTEM_UI_DIR),
                                     os.walk(os.path.join(str(UI_DIR), "lib")),
                                     os.walk(os.path.join(str(UI_DIR), "widgets")),
                                     os.walk(os.path.join(str(UI_DIR), "layouts")),
                                     os.walk(os.path.join(str(UI_DIR), "onroad")),
                                     os.walk(mici_dir)):
    dirs[:] = sorted(d for d in dirs if not (os.path.normpath(root) == mici_dir and d == "tests"))
    for filename in sorted(filenames):
      if filename.endswith(".py"):
        files.append(os.path.relpath(os.path.join(root, filename), BASEDIR))
  return files


def update_translations():
  files = get_translatable_files()

  # Extract translatable strings and generate .pot template
  entries = extract_strings(files, BASEDIR)
  generate_pot(entries, POT_FILE)

  # Generate/update translation files for each language
  for name in multilang.languages.values():
    po_file = os.path.join(str(TRANSLATIONS_DIR), f"app_{name}.po")
    if os.path.exists(po_file):
      merge_po(po_file, POT_FILE)
    else:
      init_po(POT_FILE, po_file, name)


if __name__ == "__main__":
  update_translations()
