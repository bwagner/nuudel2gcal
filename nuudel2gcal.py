#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"  # tomllib, datetime.UTC
# dependencies = []
# ///
"""Import the candidate dates of a nuudel poll into Google Calendar as tentative events.

Reads the poll title and creator from the poll page, the date/time slots from its
CSV export, lists collisions with existing events, then imports the slots via gcalcli.
"""

import argparse
import csv
import html
import io
import os
import re
import subprocess
import tempfile
import tomllib
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

CONFIG_DIR = Path("~/.config/nuudel2gcal").expanduser()
# Optional TOML with `calendar` (gcalcli --calendar, a case-insensitive regex on the
# calendar name) and `timezone` (IANA name of the poll's times, default: local).
CONFIG_FILE = CONFIG_DIR / "config.toml"
DEFAULT_DURATION_MINUTES = 120
DEFAULT_REMINDER_MINUTES = 120
LOCALTIME_LINK = Path("/etc/localtime")
ZONEINFO_MARKER = "zoneinfo/"
FALLBACK_TIMEZONE = "UTC"
TITLE_PREFIX = "[tentative]"
CSV_EXPORT_PATH = "exportcsv.php?poll="
UID_DOMAIN = "nuudel2gcal"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
# Calendars whose events never count as collisions: read from EXCLUDE_FILE if it
# exists, otherwise this default applies.
EXCLUDE_FILE = CONFIG_DIR / "exclude"
COMMENT_PREFIX = "#"
DEFAULT_EXCLUDED_CALENDARS = {"Week Numbers", "Phases of the Moon"}
# All-day events whose title contains one of these (case-insensitive) never count
# as collisions: read from EXCLUDE_TITLES_FILE if it exists, else this default.
EXCLUDE_TITLES_FILE = CONFIG_DIR / "exclude-titles"
DEFAULT_EXCLUDED_ALL_DAY_TITLES = {"birthday"}
GCAL_VIEW_URL = (
    "https://calendar.google.com/calendar/u/0/r/{view}/{d.year}/{d.month}/{d.day}"
)
LINK_VIEWS = ("day", "week")
ICS_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
AGENDA_DATE_FORMAT = "%Y-%m-%d"
AGENDA_DATETIME_FORMAT = "%Y-%m-%d %H:%M"

TITLE_RE = re.compile(r"<h3>\s*([^<]+?)\s*</h3>")
CREATOR_RE = re.compile(
    r'id="name-form".*?<p class="form-control-static">\s*([^<]*?)\s*</p>', re.DOTALL
)


@dataclass
class Poll:
    poll_id: str
    url: str
    title: str
    creator: str
    slots: list[datetime]

    @property
    def summary(self) -> str:
        by = f" (by {self.creator})" if self.creator else ""
        return f"{TITLE_PREFIX} {self.title}{by}"


@dataclass
class AgendaEvent:
    title: str
    calendar: str
    start: datetime
    end: datetime
    all_day: bool


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req) as resp:
        return resp.read().decode("utf-8")


def parse_page(page: str) -> tuple[str, str]:
    title = TITLE_RE.search(page)
    if not title:
        raise ValueError("poll title (<h3>) not found on page")
    creator = CREATOR_RE.search(page)
    return html.unescape(title.group(1)), html.unescape(
        creator.group(1)
    ) if creator else ""


def local_timezone() -> ZoneInfo:
    """The machine's IANA timezone: $TZ, else the /etc/localtime symlink, else UTC."""
    if name := os.environ.get("TZ"):
        return ZoneInfo(name.lstrip(":"))
    target = str(LOCALTIME_LINK.resolve())
    if ZONEINFO_MARKER in target:
        return ZoneInfo(target.split(ZONEINFO_MARKER, 1)[1])
    return ZoneInfo(FALLBACK_TIMEZONE)


def load_config(path: Path = CONFIG_FILE) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def parse_csv(text: str, tz: ZoneInfo) -> list[datetime]:
    """The export has a row of dates and a row of times; the first cell of each is empty."""
    rows = [r for r in csv.reader(io.StringIO(text)) if any(r)]
    dates, times = rows[0][1:], rows[1][1:]
    return [
        datetime.fromisoformat(f"{d} {t}").replace(tzinfo=tz)
        for d, t in zip(dates, times, strict=True)
        if d
    ]


def load_poll(url: str, tz: ZoneInfo) -> Poll:
    url = url.rstrip("/")
    base, poll_id = url.rsplit("/", 1)
    title, creator = parse_page(fetch(url))
    slots = parse_csv(fetch(f"{base}/{CSV_EXPORT_PATH}{poll_id}"), tz)
    return Poll(poll_id, url, title, creator, slots)


def build_ics(poll: Poll, duration: timedelta) -> str:
    stamp = datetime.now(UTC).strftime(ICS_TIME_FORMAT)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{UID_DOMAIN}//EN"]
    for slot in poll.slots:
        start = slot.astimezone(UTC)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{poll.poll_id}-{start.strftime(ICS_TIME_FORMAT)}@{UID_DOMAIN}",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{start.strftime(ICS_TIME_FORMAT)}",
            f"DTEND:{(start + duration).strftime(ICS_TIME_FORMAT)}",
            f"SUMMARY:{ics_escape(poll.summary)}",
            f"DESCRIPTION:{ics_escape(poll.url)}",
            f"URL:{poll.url}",
            "STATUS:TENTATIVE",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def ics_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def parse_agenda_tsv(text: str, tz: ZoneInfo) -> list[AgendaEvent]:
    """Parse `gcalcli agenda --tsv --details end --details calendar` output.

    gcalcli prints times in the machine's local timezone, passed in as `tz`.
    """
    events = []
    for row in list(csv.DictReader(io.StringIO(text), delimiter="\t")):
        all_day = not row["start_time"]
        fmt = AGENDA_DATE_FORMAT if all_day else AGENDA_DATETIME_FORMAT
        start = datetime.strptime(
            f"{row['start_date']} {row['start_time']}".strip(), fmt
        )
        end = datetime.strptime(f"{row['end_date']} {row['end_time']}".strip(), fmt)
        events.append(
            AgendaEvent(
                row["title"],
                row["calendar"],
                start.replace(tzinfo=tz),
                end.replace(tzinfo=tz),
                all_day,
            )
        )
    return events


def fetch_agenda(start: datetime, end: datetime) -> list[AgendaEvent]:
    tz = local_timezone()
    start, end = start.astimezone(tz), end.astimezone(tz)
    cmd = [
        "gcalcli", "--nocolor", "agenda", "--tsv",
        "--details", "end", "--details", "calendar",
        start.strftime(AGENDA_DATETIME_FORMAT), end.strftime(AGENDA_DATETIME_FORMAT),
    ]  # fmt: skip
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    return parse_agenda_tsv(out, tz)


def load_list(path: Path, default: set[str]) -> set[str]:
    """One entry per line; blank lines and '#' comments are skipped.

    Falls back to `default` when the file does not exist.
    """
    if not path.exists():
        return set(default)
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith(COMMENT_PREFIX)}


def is_ignored(e: AgendaEvent, calendars: set[str], all_day_titles: set[str]) -> bool:
    if e.calendar in calendars:
        return True
    title = e.title.casefold()
    return e.all_day and any(t.casefold() in title for t in all_day_titles)


def find_collisions(
    slots: list[datetime],
    duration: timedelta,
    events: list[AgendaEvent],
    excluded_calendars: set[str],
    excluded_all_day_titles: set[str],
    own_title: str,
) -> dict[datetime, list[AgendaEvent]]:
    result = {}
    for slot in slots:
        slot_end = slot + duration
        result[slot] = [
            e
            for e in events
            if e.title != own_title
            and not is_ignored(e, excluded_calendars, excluded_all_day_titles)
            and e.start < slot_end
            and e.end > slot
        ]
    return result


def report_collisions(
    collisions: dict[datetime, list[AgendaEvent]], duration: timedelta
) -> None:
    for slot, events in collisions.items():
        slot_end = slot + duration
        print(f"{slot:%a %Y-%m-%d %H:%M}-{slot_end:%H:%M}")
        if not events:
            print("  no collisions")
        for e in events:
            when = "all-day" if e.all_day else f"{e.start:%H:%M}-{e.end:%H:%M}"
            print(f"  {when:<11} {e.title}  [{e.calendar}]")
        if events:
            for view in LINK_VIEWS:
                print(f"  {view:>4}: {GCAL_VIEW_URL.format(view=view, d=slot)}")
        print()


def main(
    url: str,
    calendar: str,
    tz: ZoneInfo,
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
    reminder_minutes: int = DEFAULT_REMINDER_MINUTES,
    dry: bool = False,
) -> None:
    duration = timedelta(minutes=duration_minutes)
    poll = load_poll(url, tz)
    print(f"{poll.summary}: {len(poll.slots)} slots\n")

    if poll.slots:
        events = fetch_agenda(min(poll.slots), max(poll.slots) + duration)
        collisions = find_collisions(
            poll.slots,
            duration,
            events,
            load_list(EXCLUDE_FILE, DEFAULT_EXCLUDED_CALENDARS),
            load_list(EXCLUDE_TITLES_FILE, DEFAULT_EXCLUDED_ALL_DAY_TITLES),
            own_title=poll.summary,  # events from an earlier run of this poll
        )
        report_collisions(collisions, duration)

    with tempfile.NamedTemporaryFile("w", suffix=".ics", delete=False) as f:
        f.write(build_ics(poll, duration))
        ics_path = Path(f.name)
    try:
        if dry:
            print(f"dry run: not importing into '{calendar}'")
            return
        subprocess.run(
            [
                "gcalcli", "import", str(ics_path),
                "--calendar", calendar, "--reminder", f"{reminder_minutes}m popup",
            ],
            check=True,
        )  # fmt: skip
    finally:
        ics_path.unlink()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "url", help="nuudel poll URL, e.g. https://nuudel.digitalcourage.de/<id>"
    )
    p.add_argument(
        "--calendar", "-c",
        help=f"target calendar, a gcalcli name regex (default: `calendar` in {CONFIG_FILE})",
    )  # fmt: skip
    p.add_argument(
        "--timezone", "-t",
        help=f"IANA timezone of the poll's times (default: `timezone` in {CONFIG_FILE}, "
        "else the local timezone)",
    )  # fmt: skip
    p.add_argument(
        "--duration", "-D", type=int, default=DEFAULT_DURATION_MINUTES, help="minutes"
    )
    p.add_argument(
        "--reminder", "-r", type=int, default=DEFAULT_REMINDER_MINUTES,
        help="minutes before start",
    )  # fmt: skip
    p.add_argument(
        "--dry", "-d", action="store_true", help="show collisions, don't import"
    )
    return p.parse_args(argv)


if __name__ == "__main__":
    a = parse_args()
    config = load_config()
    calendar = a.calendar or config.get("calendar")
    if not calendar:
        raise SystemExit(
            f"no calendar: pass --calendar/-c or set `calendar` in {CONFIG_FILE}"
        )
    tz_name = a.timezone or config.get("timezone")
    tz = ZoneInfo(tz_name) if tz_name else local_timezone()
    main(a.url, calendar, tz, a.duration, a.reminder, a.dry)
