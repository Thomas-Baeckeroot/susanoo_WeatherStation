"""Tests of the texts of the web pages in several languages (i18n.py, catalogues i18n/<code>.json).

The catalogues are checked against the English one: a language added by copying en.json is checked here too.
Run from the repository root:
    /usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -p test_i18n.py -v
"""
import configparser
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest

PUBLIC_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py", "public_html")
sys.path.insert(0, os.path.abspath(PUBLIC_HTML))

import i18n  # noqa: E402

LANGUAGES = {"en", "fr", "de", "es", "it", "pt", "zh", "ja", "hi"}
# Fields of the date patterns (format.*), as i18n.Texts.local() and html/graph.js local() fill them
DATE_FIELDS = {"d", "dd", "m", "mm", "mon", "yyyy", "wd", "H", "HH", "MM", "SS"}
FIELD = re.compile(r"\{(\w+)\}")


def texts_of(catalogue, path=""):
    """{dotted path: value} of the texts (strings and lists) of a catalogue."""
    found = {}
    for key, value in catalogue.items():
        if isinstance(value, dict):
            found.update(texts_of(value, path + key + "."))
        else:
            found[path + key] = value
    return found


class CataloguesTest(unittest.TestCase):

    def read(self, code):
        with open(os.path.join(i18n.FOLDER, code + ".json"), encoding="utf-8") as source:
            return json.load(source)

    def test_languages_offered(self):
        self.assertTrue(LANGUAGES <= set(i18n.languages()))
        self.assertEqual(sorted(i18n.languages()), i18n.languages())

    def test_each_catalogue_has_the_texts_of_the_english_one(self):
        english = texts_of(self.read("en"))
        for code in i18n.languages():
            with self.subTest(code):
                catalogue = texts_of(self.read(code))
                self.assertEqual(sorted(english), sorted(catalogue))  # none missing, none misspelt
                for path, reference in english.items():
                    value = catalogue[path]
                    if isinstance(reference, list):  # days, months, compass points
                        self.assertEqual(len(reference), len(value), path)
                        self.assertTrue(all(isinstance(item, str) and item for item in value), path)
                    elif path.startswith("format."):
                        self.assertTrue(set(FIELD.findall(value)) <= DATE_FIELDS, (path, value))
                    else:
                        self.assertIsInstance(value, str, path)
                        self.assertTrue(value.strip(), path)
                        # The same {fields} as in English: a translated or missing one would show as written
                        self.assertEqual(sorted(FIELD.findall(reference)), sorted(FIELD.findall(value)), path)

    def test_texts_with_their_fields(self):
        french = i18n.Texts("fr")
        self.assertEqual("fr", french.code)
        self.assertEqual("Capteur inconnu : x", french("errors.unknown_sensor", name="x"))
        self.assertEqual("Station météo", french.title)
        self.assertEqual("home.nothing", french("home.nothing"))  # a missing text shows its path, never fails
        self.assertEqual("a {b} c", i18n.fill("a {b} {c}", {"c": "c"}))

    def test_dates_with_the_patterns_of_each_language(self):
        epoch = time.mktime((2026, 12, 6, 8, 5, 9, 0, 0, -1))  # a Sunday, local time
        self.assertEqual("6/12", i18n.Texts("fr").local("date", epoch))
        self.assertEqual("dim. 6/12/2026", i18n.Texts("fr").local("weekday_date_year", epoch))
        self.assertEqual("6 Dec, 08:05", i18n.Texts()("home.date_time", date=i18n.Texts().local("date", epoch),
                                                      time=i18n.Texts().local("time", epoch)))
        self.assertEqual("12月6日(日)", i18n.Texts("ja").local("weekday_date", epoch))
        self.assertEqual("2026年12月6日 周日", i18n.Texts("zh").local("weekday_date_year", epoch))
        self.assertEqual("So. 6.12.", i18n.Texts("de").local("weekday_date", epoch))
        self.assertEqual("dom 6/12/2026", i18n.Texts("it").local("weekday_date_year", epoch))
        self.assertEqual("8h", i18n.Texts("fr").local("hour", epoch))
        self.assertEqual("08:05:09", i18n.Texts("hi").local("time_seconds", epoch))

    def test_script_json_cannot_end_the_script(self):
        self.assertEqual('{"a":"<\\/script>é"}', i18n.script_json({"a": "</script>é"}))


class LanguageOfRequestTest(unittest.TestCase):

    @staticmethod
    def config(text):
        config = configparser.ConfigParser()
        config.read_string(text)
        return config

    def test_visitor_then_site_then_english(self):
        site = self.config("[DEFAULT]\nLanguage = fr\n")
        self.assertEqual("en", i18n.for_request(configparser.ConfigParser, {}).code)
        self.assertEqual("fr", i18n.for_request(lambda: site, {}).code)
        self.assertEqual("pt", i18n.for_request(lambda: site, {"HTTP_COOKIE": "a=1; lang=pt; b=2"}).code)
        self.assertEqual("fr", i18n.for_request(lambda: site, {"HTTP_COOKIE": "lang=pt"}).site_code)
        # A choice without a catalogue, or not a language's code: the site's
        for cookie in ("lang=ko", "lang=../../etc/passwd", "lang=", "xlang=pt", "lang=pt/x"):
            with self.subTest(cookie):
                self.assertEqual("fr", i18n.for_request(lambda: site, {"HTTP_COOKIE": cookie}).code)
        # The site's language unknown too: English, also offered as the site's
        for written in ("../x", "de-CH"):
            with self.subTest(written), self.assertLogs("i18n", "WARNING"):
                texts = i18n.for_request(lambda: self.config("[DEFAULT]\nLanguage = %s\n" % written), {})
                self.assertEqual(("en", "en"), (texts.code, texts.site_code))
        self.assertEqual("fr", i18n.for_request(lambda: self.config("[DEFAULT]\nLanguage = FR\n"), {}).code)

    def test_title_of_the_site(self):
        self.assertEqual("Weather station", i18n.for_request(configparser.ConfigParser, {}).title)
        site = self.config("[DEFAULT]\nLanguage = fr\nTitle =  Météo 100 %  \n")
        self.assertEqual("Météo 100 %", i18n.for_request(lambda: site, {}).title)
        self.assertEqual(i18n.MAX_TITLE, len(i18n.for_request(lambda: self.config("[DEFAULT]\nTitle = " + "x" * 500),
                                                              {}).title))

    def test_unreadable_config_gives_english_pages(self):
        def broken():
            raise configparser.MissingSectionHeaderError("conf", 1, "Language = fr")
        with self.assertLogs("i18n", "WARNING"):
            texts = i18n.for_request(broken, {"HTTP_COOKIE": "lang=ja"})
        # The default title in the page's language
        self.assertEqual(("ja", "en", "気象観測所"), (texts.code, texts.site_code, texts.title))


class AddedLanguageTest(unittest.TestCase):
    """A language added by copying en.json: partial, or with mistakes, the pages still work."""

    def setUp(self):
        self.saved_folder = i18n.FOLDER
        self.folder = tempfile.mkdtemp(prefix="i18n-test-")
        shutil.copy(os.path.join(self.saved_folder, "en.json"), self.folder)
        i18n.FOLDER = self.folder

    def tearDown(self):
        i18n.FOLDER = self.saved_folder
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, code, content):
        with open(os.path.join(self.folder, code + ".json"), "w", encoding="utf-8") as catalogue:
            catalogue.write(content if isinstance(content, str) else json.dumps(content))

    def test_missing_or_wrong_texts_taken_from_english(self):
        self.write("de", {"home": {"refresh": "Aktualisieren", "customise": ["wrong"]},
                          "format": {"days": ["So", "Mo"], "months": "wrong"}, "extra": "ignored"})
        german = i18n.Texts("de")
        self.assertEqual("de", german.code)
        self.assertEqual("Aktualisieren", german("home.refresh"))
        self.assertEqual("Customise", german("home.customise"))  # not a text: English
        self.assertEqual("Sun", german.get("format.days")[0])  # 2 days instead of 7: English
        self.assertEqual("Jan", german.get("format.months")[0])
        self.assertIsNone(german.get("extra"))
        self.assertEqual(["de", "en"], i18n.languages())

    def test_broken_catalogue_gives_english(self):
        self.write("it", '{"home": {')
        self.assertEqual(["en", "it"], i18n.languages())  # offered: its file is not read for the list
        with self.assertLogs("i18n", "WARNING"):
            self.assertEqual("en", i18n.Texts("it").code)


if __name__ == "__main__":
    unittest.main()
