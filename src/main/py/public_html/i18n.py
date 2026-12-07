# -*- coding: utf-8 -*-

"""
Texts of the web pages in several languages: one catalogue per language, i18n/<code>.json next to this file (en.json,
fr.json...). English is the reference: a text missing from a catalogue is taken from en.json. To add a language,
copy en.json to <code>.json (an ISO 639 code: nl.json, ko.json...), translate its values and keep the {fields}: no
code to change, it is offered on the home page at once.

The language of a page: the visitor's choice (cookie "lang", set by the home page's customisation), else the site's
(Language in [DEFAULT] of the web server's config, e.g. "Language = fr"), else English. The site's title: Title in
the same section, else the catalogue's site.title.

Dates and times are written with the catalogue's patterns (format.*): {d} / {dd} day, {m} / {mm} month, {mon} its
short name, {yyyy} year, {wd} short name of the weekday, {H} / {HH} hour, {MM} minutes, {SS} seconds (two digits
for the doubled letters). html/graph.js writes them in the same way, with the texts measures.json sends it.
"""

import json
import logging
import math
import os
import re
import time

FOLDER = os.path.join(os.path.dirname(os.path.realpath(__file__)), "i18n")
DEFAULT_LANGUAGE = "en"
COOKIE = "lang"
# A language's code, also the name of its file: never a path
CODE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{1,8})?$")
COOKIE_PATTERN = re.compile(r"(?:^|[;,]\s*)" + COOKIE + r"=([^;,\s]*)")
FIELD = re.compile(r"\{(\w+)\}")
MAX_TITLE = 100

log = logging.getLogger("i18n")


def read_catalogue(code):
    """The texts of a language as written in its file; None without a file, or with one that cannot be read."""
    if not CODE.match(code or ""):
        return None
    try:
        with open(os.path.join(FOLDER, code + ".json"), encoding="utf-8") as source:
            catalogue = json.load(source)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        log.warning("Catalogue %s.json unreadable: %s", code, error)
        return None
    return catalogue if isinstance(catalogue, dict) else None


def merged(reference, translation):
    """The reference's texts, replaced by the translation's of the same shape (a list of the same length: the days,
    months, compass points); anything else in the translation is ignored."""
    result = dict(reference)
    for key, value in translation.items():
        expected = reference.get(key)
        if isinstance(expected, dict):
            if isinstance(value, dict):
                result[key] = merged(expected, value)
        elif isinstance(expected, list):
            if isinstance(value, list) and len(value) == len(expected) and all(isinstance(v, str) for v in value):
                result[key] = value
        elif isinstance(expected, str) and isinstance(value, str):
            result[key] = value
    return result


def has_catalogue(code):
    return bool(CODE.match(code or "")) and os.path.isfile(os.path.join(FOLDER, code + ".json"))


def languages():
    """Codes of the catalogues found, for the visitor's choice (html/home.js names them, with the browser's names of
    the languages). Not read: the home page lists them at each request."""
    try:
        names = os.listdir(FOLDER)
    except OSError:
        return []
    return sorted(code for code, extension in map(os.path.splitext, names) if extension == ".json" and CODE.match(code))


def cookie_language(cookie_header):
    """The language chosen by the visitor (cookie), None if none or not a code."""
    found = COOKIE_PATTERN.search(cookie_header or "")
    return found.group(1) if found and CODE.match(found.group(1)) else None


def site_language(config):
    """The site's language (web server's config), English by default or without its catalogue."""
    written = config.get("DEFAULT", "Language", raw=True, fallback=DEFAULT_LANGUAGE).strip()
    code = written if CODE.match(written) else written.lower()  # "FR" as "fr"
    if code != DEFAULT_LANGUAGE and not has_catalogue(code):
        log.warning("No catalogue for the site's language %r (Language of the config): English", written)
        return DEFAULT_LANGUAGE
    return code


def fill(text, fields):
    """The text with its {fields} replaced; an unknown one is left as written (a translation's mistake shows)."""
    return FIELD.sub(lambda found: str(fields[found.group(1)]) if found.group(1) in fields else found.group(0), text)


class Texts:
    """The texts of a language (English for a language without a catalogue), called with a dotted path:
    texts("home.customise"), texts("errors.unknown_sensor", name="x")."""

    def __init__(self, code=DEFAULT_LANGUAGE, site_code=None, title=None):
        """`code`: the language wanted, else the site's (`site_code`), else English when they have no catalogue."""
        self.code, own = DEFAULT_LANGUAGE, {}
        for candidate in (code, site_code):
            if candidate == DEFAULT_LANGUAGE:
                break
            catalogue = read_catalogue(candidate) if candidate else None
            if catalogue is not None:
                self.code, own = candidate, catalogue
                break
        self.catalogue = merged(read_catalogue(DEFAULT_LANGUAGE) or {}, own)
        self.site_code = site_code or self.code  # the site's language, offered first to the visitor
        self.title = title or self("site.title")

    def get(self, path):
        value = self.catalogue
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def __call__(self, path, **fields):
        text = self.get(path)
        return fill(text, fields) if isinstance(text, str) else path  # a missing text shows its path, never fails

    def local(self, pattern, epoch):
        """Local time of `epoch` written with the pattern format.<pattern>, e.g. local("date", epoch) -> '6/12'."""
        moment = time.localtime(epoch)
        days, months = self.get("format.days") or [""] * 7, self.get("format.months") or [""] * 12
        return self("format." + pattern, d=moment.tm_mday, dd="%02d" % moment.tm_mday, m=moment.tm_mon,
                    mm="%02d" % moment.tm_mon, mon=months[moment.tm_mon - 1], yyyy=moment.tm_year,
                    wd=days[(moment.tm_wday + 1) % 7],  # days from Sunday, as JavaScript's getDay()
                    H=moment.tm_hour, HH="%02d" % moment.tm_hour, MM="%02d" % moment.tm_min,
                    SS="%02d" % moment.tm_sec)

    def compass_point(self, degrees):
        """The compass point of a direction, every 22.5° from the north: 'NNW' for 337° in English."""
        return self.get("format.compass")[int(math.floor(degrees % 360.0 / 22.5 + 0.5)) % 16]

    def direction(self, degrees):
        """'NNW (337°)': as the index page and html/graph.js write a direction."""
        return "%s (%d°)" % (self.compass_point(degrees), int(round(degrees)) % 360)

    def for_page(self, *sections):
        """What a page's script needs: its language, the site's title and the catalogue's sections."""
        return {"language": self.code, "title": self.title,
                "texts": {section: self.get(section) for section in sections}}


def for_request(get_config, environ=None):
    """Texts of a request of a CGI script: the visitor's language (cookie), else the site's (config read by
    `get_config`, i.e. db_module.get_config). A config that cannot be read: English, the page is still served."""
    environ = os.environ if environ is None else environ
    try:
        config = get_config()
        site_code = site_language(config)
        title = config.get("DEFAULT", "Title", raw=True, fallback="").strip()[:MAX_TITLE] or None
    except Exception as error:
        log.warning("Language and title of the site unreadable: %s", error)
        site_code, title = DEFAULT_LANGUAGE, None
    return Texts(cookie_language(environ.get("HTTP_COOKIE")) or site_code, site_code, title)


def script_json(value):
    """JSON to write into a page's <script>: never ending it early ('</script>' in a text)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
