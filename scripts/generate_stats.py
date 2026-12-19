import json
import os
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

SCRIPT_DIRECTORY = Path(__file__).resolve().parent
REPOSITORY_ROOT = SCRIPT_DIRECTORY.parent
ASSETS_DIRECTORY = REPOSITORY_ROOT / "assets"
FONTS_DIRECTORY = SCRIPT_DIRECTORY / "fonts"
GRAPHQL_ENDPOINT = "https://api.github.com/graphql"

CREAM = "#F6F4EE"
INK = "#0B0B0B"
BORDER = "#262626"
MUTED = "#A1A1AA"
GREEN_LIGHT = "#9BE9A8"
GREEN_BRIGHT = "#40C463"
GREEN_MAIN = "#26A641"
GREEN_DEEP = "#006D32"
GREEN_DARKEST = "#0E4429"
LANGUAGE_COLORS = [GREEN_MAIN, GREEN_LIGHT, GREEN_DEEP, GREEN_BRIGHT, GREEN_DARKEST]
LEVEL_COLORS = {
    "NONE": "#101F12",
    "FIRST_QUARTILE": "#18431F",
    "SECOND_QUARTILE": "#226F2F",
    "THIRD_QUARTILE": "#2EA141",
    "FOURTH_QUARTILE": "#39D353",
}
MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

CALENDAR_FRAGMENT = """
contributionsCollection(from: $%(name)sFrom, to: $%(name)sTo) {
  contributionCalendar {
    weeks { contributionDays { date contributionCount contributionLevel } }
  }
}
"""

CONTRIBUTIONS_QUERY = """
query ($login: String!, $yearFrom: DateTime!, $yearTo: DateTime!, $recentFrom: DateTime!, $recentTo: DateTime!) {
  user(login: $login) {
    year: %s
    recent: %s
  }
}
""" % (CALENDAR_FRAGMENT % {"name": "year"}, CALENDAR_FRAGMENT % {"name": "recent"})

REPOSITORIES_QUERY = """
query ($login: String!, $cursor: String) {
  user(login: $login) {
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER, isFork: false) {
      pageInfo { hasNextPage endCursor }
      nodes {
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name } }
        }
      }
    }
  }
}
"""

VIEWER_QUERY = "query { viewer { login } }"


class GlyphFont:
    def __init__(self, path):
        self.font = TTFont(path)
        self.glyph_set = self.font.getGlyphSet()
        self.character_map = self.font.getBestCmap()
        self.metrics = self.font["hmtx"]
        self.cache = {}

    def glyph(self, character):
        if character not in self.cache:
            glyph_name = self.character_map.get(ord(character))
            if glyph_name is None:
                raise ValueError(f"Font {self.font.reader.file.name} has no glyph for {character!r}")
            pen = SVGPathPen(self.glyph_set)
            self.glyph_set[glyph_name].draw(pen)
            self.cache[character] = (pen.getCommands(), self.metrics[glyph_name][0])
        return self.cache[character]

    def measure(self, text, scale_x, tracking):
        if not text:
            return 0.0
        total = sum(self.glyph(character)[1] * scale_x for character in text)
        return total + tracking * (len(text) - 1)


@dataclass(frozen=True)
class TextStyle:
    font: GlyphFont
    scale_x: float
    scale_y: float
    tracking: float


def render_text(style, text, x, y, fill, opacity=None, anchor="start", max_width=None):
    scale_x = style.scale_x
    scale_y = style.scale_y
    tracking = style.tracking
    width = style.font.measure(text, scale_x, tracking)
    if max_width is not None and width > max_width:
        shrink = max_width / width
        scale_x *= shrink
        scale_y *= shrink
        tracking *= shrink
        width = max_width
    cursor = x - width if anchor == "end" else x
    paths = []
    for character in text:
        path_data, advance = style.font.glyph(character)
        if path_data:
            paths.append(
                f'<path d="{path_data}" transform="translate({cursor:.2f},{y:.2f}) '
                f'scale({scale_x:.5f},{-scale_y:.5f})"/>'
            )
        cursor += advance * scale_x + tracking
    opacity_attribute = f' opacity="{opacity}"' if opacity is not None else ""
    return f'<g fill="{fill}"{opacity_attribute}>{"".join(paths)}</g>', x - width if anchor == "end" else x + width


def graphql(token, query, variables):
    request = urllib.request.Request(
        GRAPHQL_ENDPOINT,
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "profile-stats-generator",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.load(response)
    if payload.get("errors"):
        raise RuntimeError(json.dumps(payload["errors"]))
    return payload["data"]


def calendar_days(collection):
    days = {}
    for week in collection["contributionCalendar"]["weeks"]:
        for day in week["contributionDays"]:
            days[date.fromisoformat(day["date"])] = (day["contributionCount"], day["contributionLevel"])
    return days


def fetch_contributions(token, login, today, local_timezone):
    year_start = datetime.combine(date(today.year, 1, 1), time.min, local_timezone)
    recent_start = datetime.combine(today - timedelta(days=364), time.min, local_timezone)
    now = datetime.combine(today, time.max, local_timezone)
    data = graphql(
        token,
        CONTRIBUTIONS_QUERY,
        {
            "login": login,
            "yearFrom": year_start.isoformat(),
            "yearTo": now.isoformat(),
            "recentFrom": recent_start.isoformat(),
            "recentTo": now.isoformat(),
        },
    )
    user = data["user"]
    return calendar_days(user["year"]), calendar_days(user["recent"])


def fetch_languages(token, login, excluded):
    totals = {}
    cursor = None
    while True:
        data = graphql(token, REPOSITORIES_QUERY, {"login": login, "cursor": cursor})
        repositories = data["user"]["repositories"]
        for repository in repositories["nodes"]:
            for edge in repository["languages"]["edges"]:
                name = edge["node"]["name"]
                if name.lower() in excluded:
                    continue
                totals[name] = totals.get(name, 0) + edge["size"]
        if not repositories["pageInfo"]["hasNextPage"]:
            break
        cursor = repositories["pageInfo"]["endCursor"]
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)[:5]
    grand_total = sum(size for _, size in ranked)
    if grand_total == 0:
        return []
    shares = [(name, size / grand_total) for name, size in ranked]
    percents = largest_remainder_percents([share for _, share in shares])
    return [(name, share, percent) for (name, share), percent in zip(shares, percents)]


def largest_remainder_percents(shares):
    raw = [share * 100 for share in shares]
    floors = [int(value) for value in raw]
    remaining = 100 - sum(floors)
    order = sorted(range(len(raw)), key=lambda index: raw[index] - floors[index], reverse=True)
    for index in order[:remaining]:
        floors[index] += 1
    return floors


def current_streak(days, today):
    cursor = today
    if days.get(cursor, (0, "NONE"))[0] == 0:
        cursor -= timedelta(days=1)
    streak = 0
    while days.get(cursor, (0, "NONE"))[0] > 0:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def summarize(year_days, recent_days, today):
    elapsed = {day: value for day, value in year_days.items() if day.year == today.year and day <= today}
    monthly = [0] * 12
    weekday_totals = [0] * 7
    for day, (count, _) in elapsed.items():
        monthly[day.month - 1] += count
        weekday_totals[day.weekday()] += count
    total = sum(monthly)
    best_month = MONTH_NAMES[monthly.index(max(monthly))] if total else "-"
    best_day = WEEKDAY_NAMES[weekday_totals.index(max(weekday_totals))] if total else "-"
    last_seven = [recent_days.get(today - timedelta(days=offset), (0, "NONE"))[0] > 0 for offset in range(6, -1, -1)]
    return {
        "total": total,
        "monthly": monthly,
        "best_month": best_month,
        "best_day": best_day,
        "active_days": sum(1 for count, _ in elapsed.values() if count > 0),
        "streak": current_streak(recent_days, today),
        "last_seven": last_seven,
    }


def build_wrapped(summary, languages, fonts, fragments):
    mono = fonts["mono"]
    heavy = fonts["heavy"]
    label_large = TextStyle(mono, 0.00659, 0.00659, 1.8)
    label_small = TextStyle(mono, 0.00635, 0.00635, 1.6)
    label_languages = TextStyle(mono, 0.00659, 0.00659, 1.6)
    legend = TextStyle(mono, 0.00635, 0.00635, 0.2)
    contributions_number = TextStyle(heavy, 0.06588, 0.05400, -1.0)
    streak_number = TextStyle(heavy, 0.07168, 0.05600, -1.0)
    month_value = TextStyle(heavy, 0.03304, 0.02800, -0.4)
    day_value = TextStyle(heavy, 0.05544, 0.04400, -0.5)
    active_value = TextStyle(heavy, 0.04960, 0.04000, -0.6)
    language_value = TextStyle(heavy, 0.02640, 0.02200, 0.0)

    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="840" height="472" viewBox="0 0 840 472" fill="none">']

    parts.append(f'<rect x="0" y="0" width="414" height="192" rx="22" fill="{GREEN_MAIN}"/>')
    parts.append(render_text(label_large, "CONTRIBUTIONS", 24, 38, CREAM, opacity="0.92")[0])
    parts.append(render_text(contributions_number, f"{summary['total']:,}", 24, 118, CREAM, max_width=366)[0])
    monthly = summary["monthly"]
    peak = max(monthly)
    peak_index = monthly.index(peak) if peak else -1
    for index, count in enumerate(monthly):
        bar_x = 24 + index * 31
        if count == 0:
            parts.append(f'<rect x="{bar_x}" y="168" width="24" height="4" rx="2" fill="{GREEN_LIGHT}" opacity="0.42"/>')
            continue
        height = max(10, round(52 * count / peak))
        fill, opacity = (CREAM, "1.0") if index == peak_index else (GREEN_LIGHT, "0.62")
        parts.append(f'<rect x="{bar_x}" y="{172 - height}" width="24" height="{height}" rx="5" fill="{fill}" opacity="{opacity}"/>')

    parts.append(f'<rect x="426" y="0" width="414" height="192" rx="22" fill="{GREEN_LIGHT}"/>')
    parts.append(render_text(label_large, "STREAK", 450, 38, INK, opacity="0.88")[0])
    parts.append(render_text(streak_number, str(summary["streak"]), 450, 108, INK, max_width=366)[0])
    parts.append(fragments["streak_caption"])
    for index, active in enumerate(summary["last_seven"]):
        opacity_attribute = "" if active else ' opacity="0.22"'
        parts.append(f'<rect x="{450 + index * 26}" y="150" width="20" height="20" rx="5" fill="{INK}"{opacity_attribute}/>')

    parts.append(f'<rect x="0" y="204" width="272" height="144" rx="22" fill="{GREEN_DEEP}"/>')
    parts.append(render_text(label_small, "BEST MONTH", 24, 240, CREAM, opacity="0.9")[0])
    parts.append(render_text(month_value, summary["best_month"], 24, 318, CREAM, max_width=224)[0])

    parts.append(f'<rect x="284" y="204" width="272" height="144" rx="22" fill="{GREEN_BRIGHT}"/>')
    parts.append(render_text(label_small, "BEST DAY", 308, 240, INK, opacity="0.88")[0])
    parts.append(render_text(day_value, summary["best_day"], 308, 320, INK, max_width=224)[0])

    parts.append(f'<rect x="568" y="204" width="272" height="144" rx="22" fill="{GREEN_DARKEST}"/>')
    parts.append(render_text(label_small, "ACTIVE", 592, 240, CREAM, opacity="0.9")[0])
    icon_opacities = [["1.0", "0.35", "0.9"], ["0.35", "0.9", "1.0"], ["0.9", "1.0", "0.35"]]
    for row, opacities in enumerate(icon_opacities):
        for column, opacity in enumerate(opacities):
            parts.append(
                f'<rect x="{786 + column * 11}" y="{222 + row * 11}" width="8" height="8" rx="2" fill="{CREAM}" opacity="{opacity}"/>'
            )
    parts.append(render_text(active_value, str(summary["active_days"]), 592, 304, CREAM, max_width=224)[0])
    parts.append(fragments["active_caption"])

    parts.append(f'<rect x="0.75" y="360.75" width="838.5" height="110.5" rx="22" fill="{INK}" stroke="{BORDER}" stroke-width="1.5"/>')
    parts.append(render_text(label_languages, "LANGUAGES", 24, 396, CREAM)[0])
    top_language = languages[0][0] if languages else "-"
    parts.append(render_text(language_value, top_language, 816, 398, CREAM, anchor="end", max_width=560)[0])
    parts.append('<defs><clipPath id="langBarClip"><rect x="24" y="412" width="792" height="18" rx="9"/></clipPath></defs>')
    segments = []
    segment_x = 24.0
    for index, (_, share, _) in enumerate(languages):
        width = share * 792 + 0.5
        segments.append(f'<rect x="{segment_x:.2f}" y="412" width="{width:.2f}" height="18" fill="{LANGUAGE_COLORS[index]}"/>')
        segment_x += width - 0.5
    if not segments:
        segments.append(f'<rect x="24" y="412" width="792" height="18" fill="{GREEN_DARKEST}"/>')
    parts.append(f'<g clip-path="url(#langBarClip)">{"".join(segments)}</g>')
    legend_x = 24.0
    for index, (name, _, percent) in enumerate(languages):
        parts.append(f'<rect x="{legend_x:.1f}" y="444" width="11" height="11" rx="3" fill="{LANGUAGE_COLORS[index]}"/>')
        group, text_end = render_text(legend, f"{name} {percent}%", legend_x + 17, 454, CREAM)
        parts.append(group)
        legend_x = text_end + 22

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def build_activity(year_days, total, login, fonts, today):
    mono = fonts["mono"]
    left_header = TextStyle(mono, 0.00610, 0.00610, 1.5)
    right_header = TextStyle(mono, 0.00610, 0.00610, 1.0)
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="840" height="170" viewBox="0 0 840 170" fill="none">']
    parts.append(f'<rect x="0.75" y="0.75" width="838.5" height="168.5" rx="22" fill="{INK}" stroke="{BORDER}" stroke-width="1.5"/>')
    parts.append(render_text(left_header, f"{today.year} GITHUB ACTIVITY MATRIX", 24, 36, MUTED)[0])
    right_text = f"{total:,} CONTRIBUTIONS • @{login.upper()}"
    parts.append(render_text(right_header, right_text, 816, 36, GREEN_LIGHT, anchor="end", max_width=440)[0])

    first_day = date(today.year, 1, 1)
    last_day = date(today.year, 12, 31)
    grid_start = first_day - timedelta(days=(first_day.weekday() + 1) % 7)
    columns = ((last_day - grid_start).days // 7) + 1
    step = min(15.0, 796 / columns)
    cell = step - 4
    for column in range(columns):
        for row in range(7):
            day = grid_start + timedelta(days=column * 7 + row)
            level = "NONE"
            if first_day <= day <= today:
                level = year_days.get(day, (0, "NONE"))[1]
            parts.append(
                f'<rect x="{24.5 + column * step:.1f}" y="{52 + row * 15:.1f}" width="{cell:.1f}" height="11.0" '
                f'rx="2.6" fill="{LEVEL_COLORS.get(level, LEVEL_COLORS["NONE"])}"/>'
            )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def write_if_changed(path, content):
    if path.exists() and path.read_text(encoding="utf-8") == content:
        print(f"unchanged {path.relative_to(REPOSITORY_ROOT)}")
        return
    path.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {path.relative_to(REPOSITORY_ROOT)}")


def main():
    token = os.environ.get("GH_STATS_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("Set GH_STATS_TOKEN (or GITHUB_TOKEN) to a GitHub token.")
    offset_hours = float(os.environ.get("STATS_UTC_OFFSET_HOURS", "7"))
    local_timezone = timezone(timedelta(hours=offset_hours))
    today = datetime.now(local_timezone).date()
    login = os.environ.get("GITHUB_LOGIN") or graphql(token, VIEWER_QUERY, {})["viewer"]["login"]
    excluded = {name.strip().lower() for name in os.environ.get("EXCLUDED_LANGUAGES", "").split(",") if name.strip()}

    fonts = {
        "mono": GlyphFont(FONTS_DIRECTORY / "DejaVuSansMono.ttf"),
        "heavy": GlyphFont(FONTS_DIRECTORY / "NotoSans-Black.ttf"),
    }
    fragments = json.loads((SCRIPT_DIRECTORY / "fragments.json").read_text(encoding="utf-8"))

    year_days, recent_days = fetch_contributions(token, login, today, local_timezone)
    languages = fetch_languages(token, login, excluded)
    summary = summarize(year_days, recent_days, today)

    write_if_changed(ASSETS_DIRECTORY / "wrapped.svg", build_wrapped(summary, languages, fonts, fragments))
    write_if_changed(ASSETS_DIRECTORY / "activity.svg", build_activity(year_days, summary["total"], login, fonts, today))
    print(
        f"{login}: {summary['total']} contributions, streak {summary['streak']}, "
        f"active {summary['active_days']} days, best {summary['best_month']}/{summary['best_day']}, "
        f"languages {', '.join(f'{name} {percent}%' for name, _, percent in languages)}"
    )


if __name__ == "__main__":
    main()
