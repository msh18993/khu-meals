"""Read-only, retry-safe wake gate for the existing Hermes meal-review job.

No checkpoint is advanced here. Until verified cards reference the latest source
bytes, every scheduled check requests another semantic review. The common
portrait path uses stdlib; landscape candidates share the updater's grid check.
"""
import hashlib
from html import unescape
import json
import math
import re
import runpy
import struct
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.request import Request, urlopen

SOURCE = "https://khucoop.com/35"
CARDS = "https://raw.githubusercontent.com/msh18993/khu-meals/main/data/menu.json"
OFFICIAL = "https://raw.githubusercontent.com/msh18993/khu-meals/main/data/official-menu.json"
IMAGE_RE = re.compile(r"https://cdn\.imweb\.me/thumbnail/(\d{8})/[^\"'<> ]+\.png")
KST = timezone(timedelta(hours=9))
# Keep the discovery rule aligned with update-menu.py. Winter schedules can
# omit evening rows (e.g. 1920×2161), but small assets are still excluded.
MIN_MENU_ASPECT = 1.1


def fetch(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 KHU-meals-review/1.0", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=25) as response:
        return response.read()


def target_week(today):
    monday = today - timedelta(days=today.weekday())
    return monday + timedelta(days=7) if today.weekday() == 6 else monday


def upload_week(uploaded):
    # Upload date is a candidate-selection hint only. The reviewing agent must
    # validate the dates PRINTED in the image before publishing any data.
    monday = uploaded - timedelta(days=uploaded.weekday())
    return monday + timedelta(days=7) if uploaded.weekday() >= 4 else monday


@lru_cache(maxsize=1)
def landscape_policy():
    return runpy.run_path(str(Path(__file__).with_name("update-menu.py")))


def menu_shape(raw):
    if len(raw) < 24 or raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", raw[16:24])
    if width >= 1200 and (height / width >= MIN_MENU_ASPECT or (
            height < width and landscape_policy()["has_lunch_table"](raw))):
        return width, height
    return None


def find_candidate(today, fetcher=fetch, published=None):
    page = fetcher(SOURCE).decode("utf-8", "replace")
    urls = list(dict.fromkeys(unescape(m.group(0)) for m in IMAGE_RE.finditer(page)))
    target = target_week(today)
    candidates = []
    upcoming = {}  # Assets with a future week, plus whether their grid was already checked.
    listing = {}
    for url in urls:
        stamp = url.split("/thumbnail/", 1)[1][:8]
        uploaded = datetime.strptime(stamp, "%Y%m%d").date()
        if not 0 <= (today - uploaded).days <= 14:
            continue
        week_hint = upload_week(uploaded)
        early = uploaded == target - timedelta(days=4)
        if week_hint == target + timedelta(days=7):
            upcoming[url] = False
        if week_hint != target and not early:
            continue
        raw = fetcher(url)
        shape = menu_shape(raw)
        if shape is None:
            continue
        width, height = shape
        verified = None
        if height < width:
            verified = landscape_policy()["verified_source_week"](url, hashlib.sha256(raw).hexdigest(), published)
            # A Thursday upload can be the next week's table; allow it to
            # reach semantic review without calling its inferred week verified.
            if verified is None and early:
                week_hint = target
        if (verified or week_hint) == target + timedelta(days=7):
            upcoming[url] = True
        if (verified or week_hint) == target:
            candidates.append((stamp, width * height, url, raw, verified is not None))
    if (not candidates and upcoming and isinstance(published, dict)
            and target == today - timedelta(days=today.weekday())
            and published.get("weekStart") == target.isoformat()
            and isinstance(published.get("sourceImage"), str)
            and IMAGE_RE.fullmatch(published["sourceImage"])):
        # The source normally removes this week's link when next week is posted.
        # Re-read the already-reviewed source, rather than trusting stale metadata
        # or adopting next week's unreviewed image early. decide_review still
        # requires all dates and both published source hashes to match these bytes.
        for next_url, checked in sorted(upcoming.items(), reverse=True):
            if not checked and menu_shape(fetcher(next_url)) is None:
                continue
            old_url = published["sourceImage"]
            old_raw = fetcher(old_url)
            if len(old_raw) < 24 or old_raw[:8] != b"\x89PNG\r\n\x1a\n" or old_raw[12:16] != b"IHDR":
                raise RuntimeError("Previously reviewed source is not a valid PNG")
            old_shape = menu_shape(old_raw)
            if old_shape is None:
                raise RuntimeError("Previously reviewed source is not a recognized menu")
            old_width, old_height = old_shape
            candidates.append((old_url.split("/thumbnail/", 1)[1][:8],
                               old_width * old_height, old_url, old_raw, True))
            listing = {"sourceListingStatus": "advanced_to_next_week", "nextSourceImage": next_url,
                       "nextWeekStart": (target + timedelta(days=7)).isoformat()}
            break
    if not candidates:
        raise RuntimeError("No relevant menu image; verify the source's printed dates")
    stamp, _, url, raw, verified = max(candidates)
    return {"source": SOURCE, "sourceImage": url, "sha256": hashlib.sha256(raw).hexdigest(),
            "imageDate": datetime.strptime(stamp, "%Y%m%d").date().isoformat(),
            "weekStart": target.isoformat(), "weekStartIsUploadHint": not verified, **listing}


def decide_review(cards, candidate, today, official=None):
    monday = target_week(today)
    expected = [(monday + timedelta(days=i)).isoformat() for i in range(5)]
    reasons = []
    days = cards.get("days", {})
    closures = cards.get("closures", {})
    valid_days = (isinstance(days, dict) and sorted(days) == expected
                  and isinstance(closures, dict) and closures.keys() <= days.keys())
    for day in expected:
        meals = days.get(day) if isinstance(days, dict) else None
        closed = isinstance(closures, dict) and day in closures
        if not isinstance(meals, list):
            valid_days = False
            continue
        if closed:
            reason = closures[day]
            valid_days = valid_days and not meals and isinstance(reason, str) and bool(reason.strip())
            continue
        if not meals:
            valid_days = False
        for meal in meals:
            if (
                not isinstance(meal, dict)
                or not isinstance(meal.get("name"), str)
                or not meal["name"].strip()
                or meal.get("period") not in {"breakfast", "lunch", "dinner"}
                or not isinstance(meal.get("price"), (int, float))
                or isinstance(meal.get("price"), bool)
                or not math.isfinite(meal["price"])
                or meal["price"] <= 0
            ):
                valid_days = False
    if not valid_days:
        reasons.append("week_or_days_incomplete")
    source_images = cards.get("sourceImages")
    if (
        not isinstance(source_images, list)
        or not all(isinstance(image, str) for image in source_images)
        or candidate["sourceImage"] not in source_images
    ):
        reasons.append("source_image_changed")
    if cards.get("sourceSha256") != candidate["sha256"]:
        reasons.append("source_bytes_changed_or_unverified")
    if not isinstance(official, dict) or any(
        key not in official or official[key] != candidate.get(key)
        for key in ("sourceImage", "sha256", "weekStart")
    ):
        reasons.append("official_bundle_out_of_sync")
    return {"wakeAgent": bool(reasons), "reasons": reasons, "candidate": candidate,
            "expectedDates": expected}


def main():
    try:
        today = datetime.now(KST).date()
        cards = json.loads(fetch(CARDS))
        official = json.loads(fetch(OFFICIAL))
        candidate = find_candidate(today, fetcher=fetch, published=official)
        result = decide_review(cards, candidate, today, official=official)
    except Exception as exc:
        # Wake for a failed read rather than treating an unperformed check as
        # unchanged. No published data or review receipts are modified here.
        result = {"wakeAgent": True, "reasons": ["probe_error"],
                  "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
