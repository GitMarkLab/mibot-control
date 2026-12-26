"""Lightweight JSON-based i18n helper (DE, EN, FR) with zero external dependencies."""
import json
import os

SUPPORTED_LANGS = ("de", "en", "fr")
DEFAULT_LANG = "de"
FALLBACK_LANG = "en"

_LOCALES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
_CATALOGS = {}


def _load_catalogs():
    if _CATALOGS:
        return
    for lang in SUPPORTED_LANGS:
        path = os.path.join(_LOCALES_DIR, f"{lang}.json")
        with open(path, "r", encoding="utf-8") as f:
            _CATALOGS[lang] = json.load(f)


def normalize_lang(code):
    """Normalize locale codes like 'fr_FR.UTF-8' or 'en-US' to a supported 2-letter code."""
    if not code:
        return None
    short = code.strip().replace("-", "_").split("_")[0].split(".")[0].lower()
    return short if short in SUPPORTED_LANGS else None


def detect_lang(explicit=None):
    """Resolve initial language from explicit arg, MITU_LANG, LC_ALL/LANG, or DEFAULT_LANG."""
    for candidate in (
        explicit,
        os.environ.get("MITU_LANG"),
        os.environ.get("LC_ALL"),
        os.environ.get("LANG"),
    ):
        norm = normalize_lang(candidate)
        if norm:
            return norm
    return DEFAULT_LANG


_ACTIVE_LANG = detect_lang()


def get_lang():
    return _ACTIVE_LANG


def set_lang(lang):
    global _ACTIVE_LANG
    norm = normalize_lang(lang)
    if norm:
        _ACTIVE_LANG = norm
    return _ACTIVE_LANG


def get_catalog(lang=None):
    _load_catalogs()
    code = normalize_lang(lang) or _ACTIVE_LANG
    return _CATALOGS.get(code, _CATALOGS[DEFAULT_LANG])


def get_all_web_catalogs():
    """Return {lang: {'web': ..., 'sound': ...}} for embedding into the web page."""
    _load_catalogs()
    return {
        lang: {"web": cat.get("web", {}), "sound": cat.get("sound", {})}
        for lang, cat in _CATALOGS.items()
    }


def _lookup(cat, key):
    cur = cat
    for part in key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur if isinstance(cur, str) else None


def t(key, lang=None, **kwargs):
    """Translate a dotted key with fallback to FALLBACK_LANG, DEFAULT_LANG, then raw key."""
    _load_catalogs()
    target = normalize_lang(lang) or _ACTIVE_LANG
    for code in (target, FALLBACK_LANG, DEFAULT_LANG):
        val = _lookup(_CATALOGS.get(code, {}), key)
        if val is not None:
            return val.format(**kwargs) if kwargs else val
    return key
