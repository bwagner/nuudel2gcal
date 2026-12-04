# nuudel2gcal

Put the candidate dates of a [nuudel](https://nuudel.digitalcourage.de) poll
(a non-tracking [Doodle](https://doodle.com)-like scheduling tool by
Digitalcourage) into Google Calendar as tentative events, and show which of
them collide with what is already there.

```
$ ./nuudel2gcal.py https://nuudel.digitalcourage.de/<poll-id>
[tentative] Dinner in January (by Alex): 3 slots

Wed 2027-01-20 19:30-21:30
  no collisions

Fri 2027-01-22 19:30-21:30
  19:00-22:00 Concert  [Work]
   day: https://calendar.google.com/calendar/u/0/r/day/2027/1/22
  week: https://calendar.google.com/calendar/u/0/r/week/2027/1/22

Sun 2027-01-24 18:30-20:30
  no collisions

Added 3 events to calendar ...
```

## What it does

1. Reads the poll title and its creator from the poll page, and the date/time
   slots from the poll's CSV export.
2. Lists, per slot, the existing events that overlap it, with links to that day
   and week in Google Calendar.
3. Imports one event per slot, titled `[tentative] <poll title> (by <creator>)`,
   2 hours long, with a popup reminder 2 hours before.

Re-running is safe: each event has a stable UID (poll id + slot), and
`gcalcli import` skips events whose UID already exists. The flip side is that
changed times for an already imported slot are **not** updated; delete the old
events first.

## Requirements

- [uv](https://docs.astral.sh/uv/) (the script runs via its `uv run --script`
  shebang; standard library only, Python 3.11+ for `tomllib`)
- [gcalcli](https://github.com/insanum/gcalcli), authenticated against your
  Google account

## Usage

```
nuudel2gcal.py [-c CALENDAR] [-t TIMEZONE] [-D MINUTES] [-r MINUTES] [-d] URL
```

| Option | Default | Meaning |
|---|---|---|
| `-c`, `--calendar` | `calendar` in config | Target calendar, a gcalcli calendar name (case-insensitive regex) |
| `-t`, `--timezone` | `timezone` in config, else local | IANA timezone the poll's times are in |
| `-D`, `--duration` | 120 | Event length in minutes |
| `-r`, `--reminder` | 120 | Popup reminder, minutes before start |
| `-d`, `--dry` | off | Show collisions only, import nothing |

## Configuration

All files live in `~/.config/nuudel2gcal/` and are optional.

`config.toml`:

```toml
calendar = "my calendar"   # used when -c is not given; one of the two is required
timezone = "Europe/Zurich" # used when -t is not given
```

`exclude`: calendars whose events never count as collisions, one name per line
(blank lines and `#` comments are ignored). Replaces the built-in default,
`Week Numbers` and
[`Phases of the Moon`](https://support.google.com/calendar/answer/13748650).

`exclude-titles`: all-day events whose title contains one of these lines
(case-insensitive) never count as collisions. Replaces the built-in default,
`birthday`. Timed events are never excluded.

Events from an earlier run for the same poll are never reported as collisions.
