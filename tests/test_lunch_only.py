"""Lunch-only tables and an early upload for the following week."""
from datetime import date, datetime
from io import BytesIO
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / 'scripts' / name)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def image_bytes(draw_grid):
    image = Image.new('RGB', (1920, 1413), 'white')
    draw = ImageDraw.Draw(image)
    if draw_grid:
        bounds = (282, 610, 937, 1264, 1592, 1919)
        for y in (73, 120, 460, 1123):
            draw.line((0, y, 1919, y), fill='black')
        draw.line((170, 792, 1592, 792), fill='black')
        for x in bounds:
            draw.line((x, 74, x, 1122), fill='black')
        for x in bounds[:-1]:
            draw.rectangle((x + 10, 152, x + 20, 200), fill='magenta')
            draw.rectangle((x + 10, 1080, x + 20, 1100), fill='blue')
            draw.rectangle((x + 10, 1140, x + 20, 1160), fill='red')
    out = BytesIO()
    image.save(out, format='PNG')
    return out.getvalue()


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 27, 12, tzinfo=tz)


class LunchOnlyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.u = load('update-menu.py')
        cls.g = load('review-gate.py')
        cls.url = 'https://cdn.imweb.me/thumbnail/20261224/lunch.png'
        cls.other = 'https://cdn.imweb.me/thumbnail/20261225/banner.png'
        cls.raw = image_bytes(True)
        cls.responses = {cls.u.SOURCE: f'{cls.url} {cls.other}'.encode(),
                         cls.url: cls.raw, cls.other: image_bytes(False)}
        cls.sha = hashlib.sha256(cls.raw).hexdigest()

    def test_crops_keep_student_rows_but_not_faculty_or_origin(self):
        parts = [Image.open(BytesIO(b)).convert('RGB') for b in self.u.crop_days(self.raw)]
        self.assertEqual(len(parts), 5)
        for part in parts:
            colors = {color for _, color in part.getcolors(maxcolors=16)}
            self.assertIn((0, 0, 255), colors)
            self.assertNotIn((255, 0, 255), colors)
            self.assertNotIn((255, 0, 0), colors)

    def test_updater_rejects_newer_full_width_banner_without_grid(self):
        with patch.multiple(self.u, fetch=self.responses.__getitem__, datetime=Clock):
            self.assertEqual(self.u.find_official_image()[0], self.url)

    def test_sunday_considers_structured_thursday_upload_for_next_week(self):
        c = self.g.find_candidate(date(2026, 12, 27), fetcher=self.responses.__getitem__)
        self.assertEqual((c['sourceImage'], c['weekStart']), (self.url, '2026-12-28'))
        self.assertTrue(c['weekStartIsUploadHint'])

    def test_unknown_landscape_requires_exact_review_instead_of_ordinary_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            meta, full = p / 'official-menu.json', p / 'official-menu.png'
            outputs = [p / f'official-day-{i}.png' for i in range(5)]
            with patch.multiple(self.u, DATA=p, META=meta, FULL=full, DAY_FILES=outputs,
                                fetch=self.responses.__getitem__, datetime=Clock):
                self.u.main()
                self.assertFalse(meta.exists())
                dates = ['2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31', '2027-01-01']
                cards = {'sourceImages': [self.url], 'sourceSha256': 'wrong',
                         'days': {d: [{'name': 'TEST ONLY'}] for d in dates[:-1]} | {dates[-1]: []},
                         'closures': {dates[-1]: 'TEST closure'}}
                (p / 'menu.json').write_text(json.dumps(cards), encoding='utf-8')
                with self.assertRaises(RuntimeError):
                    self.u.main(publish_reviewed=True)
                self.assertFalse(meta.exists())
                cards['sourceSha256'] = self.sha
                (p / 'menu.json').write_text(json.dumps(cards), encoding='utf-8')
                self.u.main(publish_reviewed=True)
                self.assertEqual(json.loads(meta.read_text(encoding='utf-8'))['weekStart'], '2026-12-28')
                self.assertTrue(all(x.is_file() for x in outputs))
