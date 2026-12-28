"""Catch untranslated labels and texts omitted from the browser catalog."""
import re
from pathlib import Path

import pytest

from app.i18n import SUPPORTED_LOCALES, js_catalog, translate

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('locale', SUPPORTED_LOCALES)
def test_literal_ui_translation_keys_exist(locale):
    keys = set()
    for folder, pattern in [('templates', '*.html'), ('static/js', '*.js')]:
        for path in (ROOT / folder).rglob(pattern):
            source = path.read_text(encoding='utf-8')
            # A comma or closing parenthesis excludes dynamically built keys.
            keys.update(re.findall(r"\bt\(\s*['\"]([\w]+\.[\w.]+)['\"]\s*[,)]", source))
    missing = sorted(key for key in keys if translate(key, locale) == key)
    assert not missing, missing


@pytest.mark.parametrize('locale', SUPPORTED_LOCALES)
def test_browser_receives_translation_keys_used_in_scripts(locale):
    keys = set()
    for folder, pattern in [('templates', '*.html'), ('static/js', '*.js')]:
        for path in (ROOT / folder).rglob(pattern):
            keys.update(re.findall(r"window\.t\(\s*['\"]([\w.]+)['\"]\s*[,)]",
                                   path.read_text(encoding='utf-8')))
    # YouTube builds its keys dynamically with the yt. prefix.
    keys.update({'yt.' + key for key in ['uploading', 'bytes', 'confirmed', 'required']})
    catalog = js_catalog(locale)
    assert not sorted(keys - catalog.keys())
    assert all(catalog[key] != key for key in keys)
