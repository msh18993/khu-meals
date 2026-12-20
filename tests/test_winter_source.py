"""Discovery and rollover for the observed short winter menu."""
from datetime import date, datetime
from io import BytesIO
import hashlib
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image


def load(script):
    path = Path(__file__).resolve().parents[1] / "scripts" / script
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def png(size):
    buffer = BytesIO()
    Image.new("1", size, 1).save(buffer, format="PNG")
    return buffer.getvalue()


class WinterSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = load("review-gate.py")
        cls.updater = load("update-menu.py")
        cls.upcoming = "https://cdn.imweb.me/thumbnail/20261218/winter.png"
        cls.logo = "https://cdn.imweb.me/thumbnail/20261219/logo.png"
        cls.landscape = "https://cdn.imweb.me/thumbnail/20261219/banner.png"
        cls.archive = "https://cdn.imweb.me/thumbnail/20261211/current.png"
        cls.pages = {
            cls.gate.SOURCE: " ".join((cls.logo, cls.landscape, cls.upcoming)).encode(),
            cls.upcoming: png((1920, 2161)),
            cls.logo: png((430, 252)),
            cls.landscape: png((1920, 1000)),
            cls.archive: png((1920, 2160)),
        }

    def test_updater_selects_short_winter_menu_not_newer_assets(self):
        class Saturday(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 19, 12, tzinfo=tz)
        with patch.object(self.updater, "fetch", self.pages.__getitem__), patch.object(self.updater, "datetime", Saturday):
            url, uploaded, raw = self.updater.find_official_image()
        self.assertEqual((url, uploaded, raw), (self.upcoming, date(2026, 12, 18), self.pages[self.upcoming]))

    def test_saturday_waits_with_matching_short_archive(self):
        digest = hashlib.sha256(self.pages[self.archive]).hexdigest()
        official = {"weekStart": "2026-12-14", "sourceImage": self.archive, "sha256": digest}
        cards = {"sourceImages": [self.archive], "sourceSha256": digest,
                 "days": {f"2026-12-{day}": [{"period": "lunch", "name": "검증 메뉴", "price": 5500}]
                          for day in range(14, 19)}}
        candidate = self.gate.find_candidate(date(2026, 12, 19), fetcher=self.pages.__getitem__, published=official)
        self.assertEqual(candidate["sourceImage"], self.archive)
        self.assertEqual(candidate["nextSourceImage"], self.upcoming)
        self.assertFalse(self.gate.decide_review(cards, candidate, date(2026, 12, 19), official)["wakeAgent"])

    def test_sunday_wakes_to_review_short_menu(self):
        day = date(2026, 12, 20)
        candidate = self.gate.find_candidate(day, fetcher=self.pages.__getitem__)
        self.assertEqual(candidate["sourceImage"], self.upcoming)
        self.assertEqual(candidate["weekStart"], "2026-12-21")
        self.assertTrue(self.gate.decide_review({}, candidate, day)["wakeAgent"])
