"""Publish the official weekly menu image without unverified OCR transcription."""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from io import BytesIO
from pathlib import Path
from urllib.request import Request, urlopen

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SOURCE = "https://khucoop.com/35"
META = DATA / "official-menu.json"
FULL = DATA / "official-menu.png"
DAY_FILES = [DATA / f"official-day-{day}.png" for day in range(5)]
HEADERS = {"User-Agent": "Mozilla/5.0 KHU-meals-bot/1.0"}
IMAGE_RE = re.compile(r"https://cdn\.imweb\.me/thumbnail/(\d{8})/[^\"'<> ]+\.png")
KST = timezone(timedelta(hours=9))
LAYOUT_VERSION = 9
# Keep discovery aligned with review-gate.py, including short winter menus.
MIN_MENU_ASPECT = 1.1
REVIEWED_SOURCE_WEEKS = Path(__file__).with_name("reviewed-source-weeks.json")


def fetch(url):
    return urlopen(Request(url, headers=HEADERS), timeout=30).read()


def verified_source_week(url, digest, official=None):
    """Week read from the printed table, bound to the exact source bytes."""
    if isinstance(official, dict) and official.get("sourceImage") == url and official.get("sha256") == digest:
        value = official.get("weekStart")
    else:
        try:
            entry = json.loads(REVIEWED_SOURCE_WEEKS.read_text(encoding="utf-8")).get(digest, {})
        except FileNotFoundError:
            entry = {}
        value = entry.get("weekStart") if entry.get("sourceImage") == url else None
    if isinstance(value, str):
        week = datetime.strptime(value, "%Y-%m-%d").date()
        if week.weekday() == 0 and week.isoformat() == value:
            return week
    return None


def has_lunch_table(raw):
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format != "PNG" or image.width < 1200 or image.height >= image.width:
                return False
            day_crop_boxes(image.convert("RGB"))
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def find_official_image():
    page = fetch(SOURCE).decode("utf-8", "ignore")
    candidates = list(dict.fromkeys(unescape(m.group(0)) for m in IMAGE_RE.finditer(page)))
    if not candidates:
        raise RuntimeError("공식 페이지에서 식단 이미지 주소를 찾지 못했습니다")

    menus = []
    for url in sorted(candidates, key=lambda item: item.split("/thumbnail/")[1][:8], reverse=True):
        try:
            raw = fetch(url)
            image = Image.open(BytesIO(raw))
            image.verify()
            image = Image.open(BytesIO(raw))
            width, height = image.size
            if (image.format == "PNG" and width >= 1200
                    and (height / width >= MIN_MENU_ASPECT or has_lunch_table(raw))):
                menus.append((url.split("/thumbnail/")[1][:8], width * height, url, raw))
        except Exception:
            continue
    if not menus:
        raise RuntimeError("검증 가능한 학생회관 식단 이미지를 찾지 못했습니다")
    image_date, _, url, raw = max(menus)
    uploaded = datetime.strptime(image_date, "%Y%m%d").date()
    today = datetime.now(KST).date()
    if not 0 <= (today - uploaded).days <= 14:
        raise RuntimeError(f"공식 식단 이미지의 등록일이 현재 주간과 맞지 않습니다: {uploaded}")
    return url, uploaded, raw


def day_crop_boxes(image):
    width, height = image.size
    pixels = image.load()
    assert pixels is not None

    def dark(x, y, threshold):
        rgb = pixels[x, y]
        return isinstance(rgb, tuple) and max(rgb) < threshold

    # Use full-width table rules, not fixed height fractions or a single colored
    # pixel: taller menus move breakfast upward and can have white origin notes.
    sample_x = range(40, width - 40, 12)
    rules = []
    for y in range(int(height * .025), int(height * .95)):
        if sum(dark(x, y, 125) for x in sample_x) > len(sample_x) * .65:
            if rules and y == rules[-1][1] + 1:
                rules[-1][1] = y
            else:
                rules.append([y, y])
    header_rules = [rule for rule in rules if rule[0] < height * .09]
    # Lunch-only tables retain the faculty row but omit breakfast and dinner.
    # The student top moves down relative to the PNG; the first rule after
    # the date header is still required, along with weekday and bottom rules.
    limits = (.20, .43) if height < width else (.10, .30)
    student_starts = [rule for rule in rules if height * limits[0] < rule[0] < height * limits[1]]
    if len(header_rules) < 2 or not student_starts:
        raise RuntimeError("식단표의 날짜·학생식당 경계선을 확인하지 못했습니다")
    top = (header_rules[0][1] + 1, header_rules[1][0])
    body_start = student_starts[0][1] + 1
    # Weekday dividers can be gray or dotted. Require support through both
    # the date header and the student rows, not from text or the sidebar.
    header_y = range(*top)
    body_y = range(body_start, int(height * .70), 7)
    def weekday_columns(*, merged):
        columns = []
        header_fraction = .90 if merged else .50
        for x in range(width):
            if (sum(dark(x, y, 225) for y in header_y) >= len(header_y) * header_fraction
                    and (merged or sum(dark(x, y, 225) for y in body_y) >= len(body_y) * .48)):
                if columns and x == columns[-1][1] + 1:
                    columns[-1][1] = x
                else:
                    columns.append([x, x])
        columns = columns[-6:]  # five weekday cells to the right of the sidebar
        spans = [(first[1] + 1, second[0]) for first, second in zip(columns, columns[1:])]
        widths = [right - left for left, right in spans]
        if len(widths) == 5 and min(widths) >= width * .12 and max(widths) <= min(widths) * 1.08:
            return columns, spans
        return [], []

    columns, spans = weekday_columns(merged=False)
    if not spans:
        # Merged winter/holiday notices interrupt the vertical body rules.
        # Recover columns from nearly continuous rules in the printed dates;
        # the student/origin check below still corroborates them in the body.
        columns, spans = weekday_columns(merged=True)
    if not spans:
        raise RuntimeError("식단표의 요일 열 경계선을 확인하지 못했습니다")

    # The actual student/origin separator can be light gray and shorter than
    # the overall table. Look across the measured weekday area, then verify
    # that the interior weekday dividers end there rather than at an inner
    # meal separator or a footer rule below the origin notes.
    weekday_x = range(spans[0][0], spans[-1][1], 12)
    lower_rules = []
    for y in range(int(height * .70), int(height * .92)):
        if sum(dark(x, y, 170) for x in weekday_x) >= len(weekday_x) * .9:
            if lower_rules and y == lower_rules[-1][1] + 1:
                lower_rules[-1][1] = y
            else:
                lower_rules.append([y, y])

    window = max(8, round(height * .012))

    def divider_coverage(column, ys):
        left, right = column
        return sum(any(dark(x, y, 225) for x in range(left, right + 1))
                   for y in ys) / len(ys)

    ends = []
    for first, last in lower_rules:
        above = range(first - window, first - 2)
        below = range(last + 3, last + window + 1)
        if sum(divider_coverage(col, above) >= .45 and divider_coverage(col, below) < .30
               for col in columns[1:-1]) >= 3:
            ends.append(first)
    if len(ends) != 1:
        raise RuntimeError("학생식당과 원산지 영역의 경계선을 확인하지 못했습니다")
    return top, (body_start, ends[0]), spans


def crop_days(raw):
    image = Image.open(BytesIO(raw)).convert("RGB")
    top, body, spans = day_crop_boxes(image)

    output = []
    for left, right in spans:
        header = image.crop((left, top[0], right, top[1]))
        meals = image.crop((left, body[0], right, body[1]))
        strip = Image.new("RGB", (right - left, header.height + meals.height), "white")
        strip.paste(header, (0, 0))
        strip.paste(meals, (0, header.height))
        buffer = BytesIO()
        strip.save(buffer, format="PNG", optimize=True)
        output.append(buffer.getvalue())
    return output


def current_cards_match(old, current_week, *, require_hash=False):
    """Check all five dates and source binding for the supplied week/image.

    Legacy preserved cards may omit a hash; explicit reviewed publication may not.
    """
    try:
        cards = json.loads((DATA / "menu.json").read_text(encoding="utf-8"))
        days = cards.get("days", {})
        closures = cards.get("closures", {})
        expected = [(current_week + timedelta(days=day)).isoformat() for day in range(5)]
        if not isinstance(days, dict) or not isinstance(closures, dict) or not closures.keys() <= set(expected):
            return False

        def reviewed_day(day):
            meals = days.get(day)
            if not isinstance(meals, list):
                return False
            if day not in closures:
                return bool(meals)
            reason = closures[day]
            return not meals and isinstance(reason, str) and bool(reason.strip())

        return (
            old.get("weekStart") == current_week.isoformat()
            and isinstance(cards.get("sourceImages"), list)
            and old.get("sourceImage") in cards["sourceImages"]
            and (not require_hash or "sourceSha256" in cards)
            and ("sourceSha256" not in cards or cards["sourceSha256"] == old.get("sha256"))
            and all(reviewed_day(day) for day in expected)
        )
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def main(*, publish_reviewed=False):
    url, uploaded, raw = find_official_image()
    # Match the review gate's upload hint: Mon–Thu replacements are for this
    # week; Fri–Sun uploads normally announce next week. Review still checks
    # the dates printed in the image before --publish-reviewed is used.
    image_week = uploaded - timedelta(days=uploaded.weekday())
    if uploaded.weekday() >= 4:
        image_week += timedelta(days=7)
    today = datetime.now(KST).date()
    current_week = today - timedelta(days=today.weekday())
    digest = hashlib.sha256(raw).hexdigest()
    old = json.loads(META.read_text(encoding="utf-8")) if META.exists() else None
    # An early landscape upload must not receive a week from its timestamp.
    if (len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n"
            and int.from_bytes(raw[16:20], "big") > int.from_bytes(raw[20:24], "big")):
        verified = verified_source_week(url, digest, old)
        if verified is not None:
            image_week = verified
        elif not publish_reviewed:
            print("가로형 식단표의 인쇄 날짜 확인 대기: 기존 게시본 유지")
            return
        else:
            allowed = [current_week]
            if today.weekday() == 6:
                allowed.append(current_week + timedelta(days=7))
            matching = [week for week in allowed if current_cards_match(
                {"weekStart": week.isoformat(), "sourceImage": url, "sha256": digest},
                week, require_hash=True)]
            if len(matching) != 1:
                raise RuntimeError("가로형 식단표의 검토된 날짜·출처 URL·SHA-256이 일치하지 않습니다")
            image_week = matching[0]
    if image_week > current_week and not publish_reviewed:
        print(f"다음 주 식단표 대기: {image_week} (이번 주 {current_week} 이미지 유지)")
        return
    metadata = {
        "source": SOURCE,
        "sourceImage": url,
        "imageDate": uploaded.isoformat(),
        "weekStart": image_week.isoformat(),
        "updatedAt": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "sha256": digest,
        "layoutVersion": LAYOUT_VERSION,
    }
    review_week_allowed = image_week == current_week or (
        today.weekday() == 6 and image_week == current_week + timedelta(days=7))
    if publish_reviewed and (not review_week_allowed or not current_cards_match(
            metadata, image_week, require_hash=True)):
        raise RuntimeError("검토된 식단의 주간·출처 URL·SHA-256·월~금 메뉴가 공식 이미지와 일치하지 않습니다")
    if old is not None:
        if (not publish_reviewed and image_week == current_week and current_cards_match(old, current_week)
                and (old.get("sourceImage") != url or old.get("sha256") != digest)):
            metadata["status"] = "review_required"
            pending_path = DATA / "pending-menu.json"
            try:
                pending = json.loads(pending_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pending = {}
            if (isinstance(pending, dict)
                    and {key: value for key, value in pending.items() if key != "updatedAt"}
                    == {key: value for key, value in metadata.items() if key != "updatedAt"}):
                print(f"공식 식단 변경 검토 대기 유지: {uploaded}")
                return
            pending_path.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"공식 식단 변경 검토 대기: {uploaded} (기존 검증 식단 유지)")
            return
        if old.get("sha256") == digest and old.get("sourceImage") == url and old.get("layoutVersion") == LAYOUT_VERSION and FULL.exists() and all(p.exists() for p in DAY_FILES):
            (DATA / "pending-menu.json").unlink(missing_ok=True)
            print(f"변경 없음: {uploaded} 공식 식단 이미지")
            return

    days = crop_days(raw)
    DATA.mkdir(exist_ok=True)
    FULL.write_bytes(raw)
    for path, content in zip(DAY_FILES, days, strict=True):
        path.write_bytes(content)
    metadata.update({
        "fullImage": "./data/official-menu.png",
        "dayImages": [f"./data/{path.name}" for path in DAY_FILES],
    })
    META.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DATA / "pending-menu.json").unlink(missing_ok=True)
    print(f"공식 식단 이미지 갱신: {uploaded}, {len(raw)} bytes, 5일 이미지")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish-reviewed", action="store_true",
                        help="Publish only with matching reviewed URL, SHA-256 and all five weekdays")
    args = parser.parse_args()
    main(publish_reviewed=args.publish_reviewed)
