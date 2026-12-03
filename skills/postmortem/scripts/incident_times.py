#!/usr/bin/env python3
"""Work out the times of an incident from cited lines of its material:
UTC times, durations, gaps and the error budget. Standard library only
(3.10+). Part of the postmortem skill.

    python3 incident_times.py <<'INCIDENT_TIMES_INPUT'
    {"events": [{"id": "fired", "source": "alerts.log:2"}],
     "marks": {"detected": "fired"}}
    INCIDENT_TIMES_INPUT

Reads JSON on stdin and prints JSON. references/times-and-budget.md
describes both. Run it from the folder that holds the material.

What it guarantees:

- It reads each time from the cited line itself, so a mistyped or shortened
  time cannot get in. A date or zone that is not on that line must be stated
  on its own cited line.
- It converts to UTC only when the offset is known: UTC, GMT, Z, a numeric
  offset, Unix time, or an IANA name such as Europe/London. Any other
  abbreviation (IST, CST, PST) needs an offset the material states, because
  most of them stand for more than one.
- It fails closed. A date or zone stated for the whole file is used only for
  a line that shows none of its own. When a line holds something like a
  date, a zone or an offset that this script cannot place, the result is
  unknown or a problem, never the file's default.
- What it cannot work out is "unknown, confirm", with the reason. Anything
  it assumed is listed in "confirm" beside the value.
- It opens only regular files inside the current folder. Absolute paths,
  ".." and symbolic links that lead outside are refused: a planted line in
  the material must not be able to point it at another file.
- It prints timestamps and status text, never other text from the files. It
  runs no command, writes no file and uses no network.

Exit status: 0 when it printed a result (read "problems" first), 1 when the
input is not usable.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

UNKNOWN = "unknown, confirm"
SAME_ZONE = "assumes both times are in the same zone; confirm"
SAME_DAY = "assumes both times are on the same day; confirm"
FROM_USER = "given in the conversation, not in a file"
GAP_MINUTES = 30
MAX_FILE_BYTES = 50_000_000

MARKS = ("started", "detected", "mitigated", "resolved")
# name: (from mark, to mark). Keep in step with references/times-and-budget.md
# (a test compares them).
DURATIONS = {
    "time_to_detect": ("started", "detected"),
    "time_to_mitigate": ("detected", "mitigated"),
    "time_to_resolve": ("detected", "resolved"),
    "impact_duration": ("started", "mitigated"),
}

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)  # fmt: skip
MONTH_RE = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

# Zone abbreviations, only so that one after a time is recognised as a zone
# label. None of them is converted without a stated offset.
ZONE_LABELS = frozenset(
    """ACDT ACST ADT AEDT AEST AFT AKDT AKST AMT ART AST AWST AZT BDT BRT BST CAT CDT CEST CET CLT COT CST CT EAT
    ECT EDT EEST EET EST ET GST HDT HKST HKT HST ICT IDT IRDT IRST IST JST KGT KST MDT MESZ MET MEZ MMT MSK MST MT
    MYT NDT NPT NST NZDT NZST PDT PET PHT PKT PST PT PYT SAST SGT SST TJT TMT TRT UYT UZT VET WAST WAT WEST WET WIB
    WIT WITA LOCAL""".split()
)
# Spellings that are ordinary words in notes: "14:05 met with", "14:06 POST".
LOWER_WORDS = frozenset({"art", "cat", "ct", "eat", "ect", "et", "met", "mt", "pet", "pt", "vet", "wat", "west", "wet", "wit"})
UPPER_WORDS = frozenset({"BEST", "COST", "DUST", "EAST", "FAST", "HOST", "JUST", "LAST", "LIST", "MOST", "MUST", "PAST", "POST", "REST", "TEST"})
# Labels short or common enough to appear in a sentence without being a zone.
IN_TEXT_WORDS = frozenset({"ART", "CAT", "CT", "EAT", "ECT", "ET", "LOCAL", "MET", "MT", "PET", "PT", "VET", "WAT", "WET", "WIT"})

TIME_RE = re.compile(r"(?<![\d.])(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,]\d{1,9})?)?(?![\d:])")
AMPM_RE = re.compile(r"[ \t]{0,3}([ap])[. ]?m\b\.?|([ap])\b", re.I)
UNIX_RE = re.compile(r"(?<![\d.])(\d{10}|\d{13})(?:\.\d{1,6})?(?![\d.])")
DATE_BEFORE = (
    re.compile(r"(?<!\d)(?P<y>\d{4})[-/](?P<m>\d{2})[-/](?P<d>\d{2})(?P<sep>T|,?\s+(?:at\s+)?)$", re.I),
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})/(?P<mon>{MONTH_RE})/(?P<y>\d{{4}})(?P<sep>:)$", re.I),
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{MONTH_RE})\.?,?(?:\s+(?P<y>\d{{4}}))?(?P<sep>,?\s+(?:at\s+)?)$", re.I),
    re.compile(rf"\b(?P<mon>{MONTH_RE})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{{4}}))?(?P<sep>,?\s+(?:at\s+)?)$", re.I),
)
NUMERIC_DATE_BEFORE = re.compile(r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(\d{4}),?\s+(?:at\s+)?$", re.I)
# What may stand between a time and its zone: "14:02, PST", "14:02  (PST".
LEAD = r"[ \t]{0,3}(?:,[ \t]?)?[(\[]?"
SIGN = r"[+\-−–]"  # plus, hyphen, minus sign, en dash
UTC_RE = re.compile(LEAD + r"(utc|gmt|z)(?![A-Za-z0-9])", re.I)
AFTER_UTC_RE = re.compile(rf"([ \t]*)({SIGN})([ \t]*)(?=\d)")
HOURS_RE = re.compile(r"(?:(\d{1,2}):(\d{2})|(\d{2})(\d{2})|(\d{1,2}))(?![\d:]|\.\d)(?![A-Za-z])")
OFFSET_RE = re.compile(rf"([ \t]{{0,3}})[(\[]?({SIGN})(\d{{2}})(?:(:?)(\d{{2}}))?(?![\d:])")
IANA_RE = re.compile(
    LEAD + r"((?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Brazil|Canada|Chile|Europe|Indian|Mexico|Pacific|US|Etc)"
    r"(?:/[A-Za-z0-9_+\-]+)+)"
)
LABEL_RE = re.compile(LEAD + r"([A-Za-z]{2,5})(?![A-Za-z0-9/_-])")
BEFORE_RE = re.compile(rf"(?<![\w/])(?:([A-Za-z]{{2,5}})|((?:(?:utc|gmt)[ \t]?)?{SIGN}\d{{1,2}}(?::?\d{{2}})?))[\])]?[ \t:,]{{0,3}}$", re.I)
# Text that reads as a date, anywhere on a line. "may" is a month only with a
# capital or a year: "10 may fail".
MONTH_TEXT_RE = MONTH_RE.replace("may", r"(?-i:May)|may(?=,?\s+\d{4})")
DATE_LIKE_RE = re.compile(
    r"(?<![\d.])(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/](?:\d{4}|\d{2})|\d{1,2}\.\d{1,2}\.\d{4}|20\d{2}[01]\d[0-3]\d)(?![\d.]\d|\d)"
    rf"|(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?[\s/-]+(?:of\s+)?{MONTH_TEXT_RE}\b(?:,?[\s/-]+\d{{4}})?"
    rf"|\b{MONTH_TEXT_RE}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?![\d:])(?:,?\s+\d{{4}})?",
    re.I,
)
OTHER_DAY_RE = re.compile(r"\b(?:next|following|previous|day after|day before)\s+(?:day|morning|that)\b|\b(?:yesterday|tomorrow)\b", re.I)
WEEKDAY_RE = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day|sday|nesday|rsday|urday)?\b")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# An offset in prose: UTC-8, or +05:30 and -0800 on their own. Not the -03
# of a date, and not "-5 pods".
ANY_OFFSET_RE = (
    r"(?:(?:utc|gmt)\s?([+\-\u2212\u2013])(\d{1,2})(?::?(\d{2}))?|(?<!\w)([+\-\u2212\u2013])(\d{1,2}):?(\d{2}))(?![\d:]|\.\d)"
)
APPROX_BEFORE_RE = re.compile(r"(?:~|\u2248|\b(?:c\.|ca\.?|circa|about|around|approx\.?|approximately|roughly|maybe))\s*\W?$", re.I)
APPROX_AFTER_RE = re.compile(r"\s?-?(?:ish\b|or so\b|approx)", re.I)
PERCENT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s?(?:%|percent\b)", re.I)
WINDOW_RE = re.compile(r"(?<![\d.])(\d+)[\s-]?(d|days?|w|weeks?|h|hours?)\b", re.I)
QUOTE_RE = re.compile(r"^(user|pasted):\s+(\S.*)$", re.I)
SOURCE_RE = re.compile(r"^(.+):(\d+)$")


class InputError(ValueError):
    """The JSON on stdin cannot be used at all."""


class CitationError(ValueError):
    """One cited line does not exist, may not be read, or does not say it."""


# ---------------------------------------------------------------- reading


class Material:
    """The files under review: one line at a time, inside `root` only."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._lines: dict[str, list[str]] = {}

    def _path(self, name: str) -> Path:
        windows = PureWindowsPath(name)
        if (
            "\0" in name
            or PurePosixPath(name).is_absolute()
            or windows.drive
            or windows.root
            or ".." in re.split(r"[/\\]", name)
        ):
            raise CitationError("refused: the path must stay inside the folder under review (no absolute path, no '..')")
        try:
            path = (self.root / name).resolve()
            if not path.is_relative_to(self.root):
                raise CitationError("refused: the path leads outside the folder under review (symbolic link)")
            if not path.is_file():
                raise CitationError("no such file")
        except (OSError, RuntimeError) as exc:  # a loop of links, a name too long
            raise CitationError("refused: the path cannot be resolved") from exc
        return path

    def line(self, name: str, number: int) -> str:
        if name not in self._lines:
            path = self._path(name)
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    raise CitationError("the file is too large to read")
                raw = path.read_bytes()
            except OSError as exc:
                raise CitationError(f"cannot read the file ({exc.strerror})") from exc
            encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            # Only "\n" ends a line, as in `cat -n` and an editor's numbers.
            self._lines[name] = raw.decode(encoding, errors="replace").split("\n")
        lines = self._lines[name]
        if not 1 <= number <= len(lines):
            raise CitationError("no such line")
        return lines[number - 1].rstrip("\r")

    def cited(self, source: object) -> tuple[str, bool]:
        """(text, checked) of a `path:line` citation, or of a fact quoted
        from the user or from pasted text (`user: the notes are in UTC`),
        which cannot be checked against a file."""
        if not isinstance(source, str):
            raise CitationError("needs a source")
        quote = QUOTE_RE.match(source)
        if quote:
            return quote.group(2), False
        name, number = split_source(source)
        return self.line(name, number), True


def split_source(source: str) -> tuple[str, int]:
    match = SOURCE_RE.match(source)
    if not match:
        raise CitationError("a source is written path:line")
    return match.group(1), int(match.group(2))


# ---------------------------------------------------------------- one time


@dataclass(frozen=True)
class Stamp:
    """One timestamp as found on a line."""

    text: str
    seconds: int  # since midnight, or since 1970 for Unix time
    has_seconds: bool
    day: date | None = None  # year 2000 when has_year is False
    has_year: bool = True
    offset: timedelta | None = None
    label: str | None = None  # a zone label or IANA name without an offset yet
    doubt: str | None = None  # why the zone or the half day cannot be read
    beside_zoned: bool = False  # no zone, but another time on the line has one
    day_options: tuple[date, ...] = ()  # 03/11/2026: both readings
    approximate: bool = False
    unix: bool = False


def make_offset(sign: str, hours: str, minutes: str | None) -> timedelta | None:
    """The offset, or None when no place uses it (-12:00 to +14:00, in
    quarter hours), so the text is something else."""
    total = int(hours) * 60 + int(minutes or 0)
    if int(minutes or 0) % 15 or int(minutes or 0) > 59:
        return None
    if total > (14 * 60 if sign == "+" else 12 * 60):
        return None
    return timedelta(minutes=total if sign == "+" else -total)


@dataclass(frozen=True)
class _Zone:
    """The zone written beside a time. `doubt` says why it cannot be read;
    then the time is unknown, whatever the file says about its zone."""

    end: int
    offset: timedelta | None = None
    label: str | None = None
    doubt: str | None = None

    @property
    def found(self) -> bool:
        return self.offset is not None or self.label is not None or self.doubt is not None


@lru_cache(maxsize=1)
def zone_names() -> frozenset[str]:
    """IANA names this machine knows; empty without time zone data."""
    return frozenset(available_timezones())


def _is_label(word: str) -> bool:
    """True for a zone abbreviation, or an unknown one that ends like one
    (GST, WAST). Not for "Met": a capitalised word starts a sentence."""
    if word.isupper():
        return word not in UPPER_WORDS and (word in ZONE_LABELS or bool(re.fullmatch(r"[A-Z]{1,3}[SD]T", word)))
    return word.islower() and word.upper() in ZONE_LABELS and word not in LOWER_WORDS


def _after_utc(line: str, end: int) -> _Zone:
    """What follows "UTC": nothing, an offset (UTC-8), or a figure."""
    utc = _Zone(end, timedelta(0))
    sign = AFTER_UTC_RE.match(line, end)
    if not sign:
        return utc
    before, mark, after = sign.group(1), sign.group(2), sign.group(3)
    if before and after and mark != "+":
        return utc  # "14:02 UTC - 3 pods restarted"
    hours = HOURS_RE.match(line, sign.end())
    if before or after or not hours:
        return _Zone(end, doubt="the number after UTC may be an offset or a figure")
    offset = make_offset(mark, hours.group(1) or hours.group(3) or hours.group(5), hours.group(2) or hours.group(4))
    if offset is None:
        return _Zone(end, doubt="the offset is not a real one")
    return _Zone(hours.end(), offset)


def _numeric_zone(line: str, end: int, start_minutes: int, has_date: bool, exact: bool) -> _Zone | None:
    """An offset without "UTC". `exact` is True for a time with seconds or
    after a T, which is how logs write one. Otherwise "-HH:MM" may be the end
    of a range, and a bare number may be a figure."""
    match = OFFSET_RE.match(line, end)
    if not match:
        return None
    space, mark, hours, colon, minutes = match.groups()
    offset = make_offset(mark, hours, minutes)
    second_time = int(hours) * 60 + int(minutes or 0)
    later = int(hours) < 24 and second_time > start_minutes
    if offset is None:
        if mark == "+" or (colon and not later):
            return _Zone(end, doubt="the offset is not a real one")
        return None  # a range such as 14:02-14:31, or a figure
    closed = match.end() == len(line) or line[match.end()] in "])\""
    sure = _Zone(match.end(), offset)
    range_or_offset = _Zone(end, doubt="it can be read as a range or as an offset")
    figure = _Zone(end, doubt="the number after the time may be an offset or a figure")
    if mark == "+":
        if colon or (exact and (minutes or not space)) or (minutes and (has_date or closed or not space)):
            return sure
        return figure
    if not minutes:
        return sure if exact and not space else figure
    if exact and mark != "\u2013":
        return sure
    if space and ((has_date and closed) or (colon and not later)):
        return sure
    return range_or_offset


def _zone_after(line: str, end: int, start_minutes: int, has_date: bool, exact: bool) -> _Zone:
    match = UTC_RE.match(line, end)
    if match:
        return _Zone(match.end(), timedelta(0)) if match.group(1).lower() == "z" else _after_utc(line, match.end())
    numeric = _numeric_zone(line, end, start_minutes, has_date, exact)
    if numeric is not None:
        return numeric
    match = IANA_RE.match(line, end)
    if match:
        # Only a name from the zone data leaves this script; anything else
        # there is text from the file.
        if match.group(1) in zone_names():
            return _Zone(match.end(), label=match.group(1))
        return _Zone(end, doubt="the zone name beside the time is not in this machine's time zone data")
    match = LABEL_RE.match(line, end)
    if match and _is_label(match.group(1)):
        return _Zone(match.end(), label=match.group(1))
    return _Zone(end)


def _zone_before(line: str, start: int, position: int, end: int) -> _Zone:
    """The zone in "PST 06:14" or "[UTC+05:30] 19:41"; nothing that belongs
    to an earlier time on the line."""
    match = BEFORE_RE.search(line[position:start])
    if not match:
        return _Zone(end)
    word, number = match.groups()
    if number:
        if number[0] in "+-\u2212\u2013":
            return _Zone(end, doubt="the number before the time may be an offset or a figure") if len(number) > 3 else _Zone(end)
        offset = parse_offset(number)
        return _Zone(end, offset) if offset is not None else _Zone(end, doubt="the offset before the time cannot be read")
    if word.upper() in ("UTC", "GMT"):
        return _Zone(end, timedelta(0))
    return _Zone(end, label=word) if word.isupper() and _is_label(word) and word not in IN_TEXT_WORDS else _Zone(end)


@dataclass(frozen=True)
class _Day:
    """The date written just before a time, if any."""

    start: int
    day: date | None = None
    has_year: bool = True
    separator: str = ""
    options: tuple[date, ...] = ()


def _real_dates(*parts: tuple[int, int, int]) -> tuple[date, ...]:
    found: list[date] = []
    for year, month, day in parts:
        try:
            found.append(date(year, month, day))
        except ValueError:
            continue
    return tuple(dict.fromkeys(found))


def _date_before(line: str, start: int) -> _Day:
    """Raises CitationError for a date that does not exist."""
    before = line[:start]
    for pattern in DATE_BEFORE:
        match = pattern.search(before)
        if not match:
            continue
        parts = match.groupdict()
        month = int(parts["m"]) if parts.get("m") else MONTHS.index(parts["mon"][:3].lower()) + 1
        options = _real_dates((int(parts["y"] or 2000), month, int(parts["d"])))
        if not options:
            raise CitationError("the date on the line does not exist")
        return _Day(match.start(), options[0], parts["y"] is not None, match.group("sep"))
    match = NUMERIC_DATE_BEFORE.search(before)
    if match:
        a, b, year = int(match.group(1)), int(match.group(3)), int(match.group(4))
        options = _real_dates((year, b, a), (year, a, b))
        if not options:
            raise CitationError("the date on the line does not exist")
        return _Day(match.start(), options[0] if len(options) == 1 else None, True, " ", options if len(options) > 1 else ())
    return _Day(start)


def _is_offset(line: str, match: re.Match[str]) -> bool:
    """True for the 05:30 of "UTC+05:30" or "PST -08:00", which is no time.
    A dash at the start of the line is a bullet."""
    before = line[: match.start()]
    if before.endswith("+"):
        return True
    return before.endswith(("-", "\u2212", "\u2013")) and bool(before[:-1].strip()) and not before[-2].isdigit()


def find_stamps(line: str) -> list[Stamp]:
    """Every clock time on the line, with its date and zone if it has them;
    Unix times only when the line has no clock time."""
    found: list[Stamp] = []
    halves: list[bool] = []
    position = 0
    for match in TIME_RE.finditer(line):
        if match.start() < position or _is_offset(line, match):
            continue
        hour, minute, second = int(match.group(1)), int(match.group(2)), match.group(3)
        before = _date_before(line, match.start())
        if line[: match.start()].endswith(":") and before.separator != ":":
            continue  # part of a longer number, such as a MAC address
        end = match.end()
        half = AMPM_RE.match(line, end)
        if half:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if (half.group(1) or half.group(2)).lower() == "p" else 0)
            end = half.end()
        if hour > 23 or minute > 59 or int(second or 0) > 59:
            continue  # a ratio, a duration, or a leap second
        exact = before.separator.upper() == "T" or second is not None
        zone = _zone_after(line, end, hour * 60 + minute, bool(before.separator), exact)
        if not zone.found:
            zone = _zone_before(line, before.start, position, end)
        position = end = zone.end
        for opening, closing in ("()", "[]"):
            if line.count(opening, before.start, end) > line.count(closing, before.start, end) and line[end : end + 1] == closing:
                end += 1
        halves.append(half is not None)
        found.append(
            Stamp(
                text=line[before.start : end].strip(),
                seconds=hour * 3600 + minute * 60 + int(second or 0),
                has_seconds=second is not None,
                day=before.day,
                has_year=before.has_year,
                offset=zone.offset,
                label=zone.label,
                doubt=zone.doubt,
                day_options=before.options,
                approximate=bool(APPROX_BEFORE_RE.search(line[: before.start]) or APPROX_AFTER_RE.match(line, end)),
            )
        )
    if found:
        return _cross_check(found, halves)
    for match in UNIX_RE.finditer(line):
        value = int(match.group(1)) // (1000 if len(match.group(1)) == 13 else 1)
        if 946_684_800 <= value < 4_102_444_800:  # 2000 to 2099
            found.append(Stamp(match.group(0), value, True, offset=timedelta(0), unix=True))
    return found


def _cross_check(found: list[Stamp], halves: list[bool]) -> list[Stamp]:
    """Doubt a time that lacks what another time on its line has: in "2:05-2:30
    PM" the first is PM too, and in "09:00 to 10:00 PST" both are PST, but
    nothing on the line says so."""
    zoned = any(s.offset is not None or s.label or s.doubt for s in found)
    out: list[Stamp] = []
    for stamp, half in zip(found, halves):
        doubt = stamp.doubt
        if any(halves) and not half and 1 <= stamp.seconds // 3600 <= 12:
            doubt = "another time on the line has AM or PM; whether this one is AM or PM is not clear"
        bare = doubt is None and stamp.offset is None and not stamp.label
        out.append(replace(stamp, doubt=doubt, beside_zoned=bare and zoned))
    return out


def choose_stamp(line: str, wanted: object) -> Stamp:
    """The line's timestamp, or the one `wanted` picks when it has several."""
    stamps = find_stamps(line)
    if not stamps:
        raise CitationError("no time on that line")
    if wanted is None:
        if len(stamps) > 1:
            raise CitationError(f"{len(stamps)} times on that line; pick one with \"time\": {[s.text for s in stamps]}")
        return stamps[0]
    if not isinstance(wanted, str) or not wanted.strip():
        raise CitationError("time must be text copied from the line")
    exact = [s for s in stamps if s.text == wanted.strip()]
    if len(exact) == 1:
        return exact[0]
    clock = TIME_RE.search(wanted)
    if clock:
        short = [s for s in stamps if not s.unix and _same_clock(s.text, clock)]
    else:
        short = [s for s in stamps if s.unix and s.text.startswith(wanted.strip())]
    if len(short) != 1:
        raise CitationError(f"that time is not on the line, or not only once; it has {[s.text for s in stamps]}")
    return short[0]


def _same_clock(text: str, wanted: re.Match[str]) -> bool:
    written = TIME_RE.search(text)
    return (
        written is not None
        and int(written.group(1)) == int(wanted.group(1))
        and written.group(2) == wanted.group(2)
        and (wanted.group(3) is None or wanted.group(3) == written.group(3))
    )


# ---------------------------------------------------------------- dates and zones stated elsewhere


def states_date(text: str, day: date) -> str:
    """How `text` states `day`: "yes", "no year", "ambiguous" or "no"."""
    text = text.lower()
    y, m, d = day.year, day.month, day.day
    if re.search(rf"(?<!\d){y}(?P<sep>[-/.]){m:02d}(?P=sep){d:02d}(?!\d)", text) or re.search(rf"(?<!\d){y}{m:02d}{d:02d}(?!\d)", text):
        return "yes"
    name = rf"(?:{MONTH_NAMES[m - 1]}|{'sept|' if m == 9 else ''}{MONTHS[m - 1]})\b\.?"
    number = rf"(?<!\d)0?{d}(?:st|nd|rd|th)?(?!\d)"
    if re.search(rf"{number}(?:\s+of)?[\s/-]+{name}", text) or re.search(rf"\b{name}\s+{number}", text):
        return "yes" if re.search(rf"(?<!\d){y}(?!\d)", text) else "no year"
    for first, second, year in re.findall(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", text):
        if int(year) == y and {int(first), int(second)} == {m, d}:
            return "yes" if max(m, d) > 12 or m == d else "ambiguous"
    for parts in re.findall(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](\d{2})(?!\d)", text):
        if sorted(int(part) for part in parts) == sorted((y % 100, m, d)):
            return "ambiguous"  # 04/11/26 has at least two readings
    return "no"


def shows_another_day(line: str, stamp: Stamp, day: date) -> bool:
    """True if the line holds a date, a weekday or a phrase such as "next
    day" that does not fit `day`, so a default date must not be used."""
    for match in DATE_LIKE_RE.finditer(line):
        if match.group(0) not in stamp.text and states_date(match.group(0), day) not in ("yes", "no year"):
            return True
    if OTHER_DAY_RE.search(line):
        return True
    return day.year != 2000 and any(WEEKDAYS.index(name) != day.weekday() for name in WEEKDAY_RE.findall(line))


def names_another_zone(line: str, zone: str | None) -> bool:
    """True if the line names a zone or an offset other than `zone`."""
    own = (zone or "").upper()
    offset = timedelta(0) if own in ("Z", "UTC", "GMT") else parse_offset(own) if own else None
    if any(found != offset for found in offsets_in(line)):
        return True
    words = set(re.findall(r"(?<![\w/-])[A-Z]{2,5}(?![\w/-])", line))
    if words & {"UTC", "GMT"} and offset != timedelta(0) and not offsets_in(line):
        return True
    return any(_is_label(word) and word not in IN_TEXT_WORDS and word != own for word in words)


def states_zone(text: str, zone: str) -> bool:
    """True if `text` names the zone or offset `zone`."""
    if re.fullmatch(r"z|utc|gmt", zone, re.I):
        return bool(re.search(r"\b(?:utc|gmt|zulu)\b(?!\s?[+\-\u2212\u2013]\s?\d)", text, re.I) or re.search(r"(?<=\d)Z\b", text))
    offset = parse_offset(zone)
    if offset is not None:
        return offset in offsets_in(text)
    return bool(re.search(rf"(?<![A-Za-z/]){re.escape(zone)}(?![A-Za-z/])", text, re.I))


def _offset_of(match: re.Match[str]) -> timedelta | None:
    """The offset an ANY_OFFSET_RE match stands for."""
    sign, hours, minutes = match.groups()[:3] if match.group(1) else match.groups()[3:]
    return make_offset(sign, hours, minutes)


def parse_offset(text: str) -> timedelta | None:
    match = re.fullmatch(ANY_OFFSET_RE, text.strip(), re.I)
    return _offset_of(match) if match else None


def offsets_in(text: str) -> list[timedelta]:
    found = (_offset_of(match) for match in re.finditer(ANY_OFFSET_RE, text, re.I))
    return [offset for offset in found if offset is not None]


def states_offset(text: str, label: str, offset: timedelta) -> bool:
    """True if `text` gives `offset` right beside `label`: "PST (UTC-08:00)",
    "IST = +05:30", "UTC-8 (PST)". An offset beside another label on the same
    line does not count."""
    name = rf"(?<![A-Za-z]){re.escape(label)}(?![A-Za-z])"
    for pattern in (rf"{name}[\s(=:]*(?:(?:is|means)\s+)?{ANY_OFFSET_RE}", rf"{ANY_OFFSET_RE}[\s(=]*{name}"):
        for match in re.finditer(pattern, text, re.I):
            if _offset_of(match) == offset:
                return True
    return False


# ---------------------------------------------------------------- events


@dataclass
class Moment:
    """One event with everything known about its time."""

    id: str
    source: str
    file: str
    line: int
    stamp: Stamp
    day: date | None = None
    has_year: bool = True
    offset: timedelta | None = None
    label: str | None = None
    doubt: bool = False  # its zone or clock cannot be read, so it equals no other
    confirm: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @property
    def local(self) -> datetime | None:
        return None if self.day is None else datetime(self.day.year, self.day.month, self.day.day) + timedelta(seconds=self.stamp.seconds)

    @property
    def utc(self) -> datetime | None:
        """Naive UTC, or None. The year is 2000 when has_year is False."""
        if self.stamp.unix:
            return datetime.fromtimestamp(self.stamp.seconds, timezone.utc).replace(tzinfo=None)
        local = self.local
        return None if local is None or self.offset is None else local - self.offset

    @property
    def utc_text(self) -> str:
        moment = self.utc
        if moment is None:
            return UNKNOWN
        day = "%Y-%m-%d" if self.has_year else "%m-%d"
        return moment.strftime(f"{day} %H:%M:%S" if self.stamp.has_seconds else f"{day} %H:%M")


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\n" in value:
        raise InputError(f"{what} must be one line of text")
    return value.strip()


def _settings(value: object, what: str, allowed: frozenset[str]) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f"{what} must be an object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise InputError(f"{what} has unknown keys {unknown}; known keys: {sorted(allowed)}")
    return value


DATE_KEYS = frozenset({"date", "date_source", "year_source"})
ZONE_KEYS = frozenset({"zone", "zone_source"})
FILE_KEYS = DATE_KEYS | ZONE_KEYS | {"offsets"}
EVENT_KEYS = DATE_KEYS | ZONE_KEYS | {"id", "source", "time", "text", "offset", "offset_source", "day_after"}


class Times:
    """Resolves every event, collecting problems instead of stopping."""

    def __init__(self, material: Material, files: dict[str, dict[str, Any]]) -> None:
        self.material = material
        self.files = files
        self.problems: list[str] = []
        self.resolved: dict[str, Moment] = {}  # by source, for day_after

    def stated_day(self, settings: dict[str, Any], confirm: list[str]) -> tuple[date, bool] | None:
        """(day, has_year) of a `date` with its cited source, or None."""
        given = settings.get("date")
        if given is None:
            return None
        given = _text(given, "date")
        match = re.fullmatch(r"(?:(\d{4})-)?(\d{2})-(\d{2})", given)
        options = _real_dates((int(match.group(1) or 2000), int(match.group(2)), int(match.group(3)))) if match else ()
        if not match or not options:
            raise CitationError(f"date {given!r} is not a date as YYYY-MM-DD (or MM-DD when no year is stated)")
        day, yearless = options[0], match.group(1) is None
        text, checked = self.material.cited(settings.get("date_source"))
        how = states_date(text, day)
        if how == "ambiguous":
            raise CitationError(f"the date on {settings['date_source']} can be read as day/month or month/day")
        if how == "no":
            raise CitationError(f"{settings['date_source']} does not state the date {given}")
        if not checked:
            confirm.append(f"the date was {FROM_USER}")
        if yearless:
            if re.search(r"(?<!\d)(?:19|20)\d\d(?!\d)", text):
                raise CitationError(f"{settings['date_source']} states a year: give the date as YYYY-MM-DD")
            confirm.append("no year is stated")
            return day, False
        if how == "no year":
            if settings.get("year_source") is None:
                raise CitationError(f"{settings['date_source']} states no year: cite year_source, or write the date as MM-DD")
            year_text, year_checked = self.material.cited(settings["year_source"])
            if not re.search(rf"(?<!\d){day.year}(?!\d)", year_text):
                raise CitationError(f"{settings['year_source']} does not state the year {day.year}")
            if not year_checked:
                confirm.append(f"the year was {FROM_USER}")
        return day, True

    def _set_day(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any], line: str) -> None:
        stamp = moment.stamp
        if stamp.unix:
            return
        if event.get("day_after") is not None:
            moment.day, moment.has_year = self._day_after(moment, _text(event["day_after"], "day_after"))
            moment.confirm.append(f"the date comes from the order of the lines (after midnight, after {event['day_after']})")
            return
        own = event.get("date") is not None
        if stamp.day is not None and stamp.has_year and not own:
            moment.day = stamp.day
            return
        confirm: list[str] = []
        stated = self.stated_day({**defaults, **{key: event[key] for key in DATE_KEYS if key in event}}, confirm)
        if stamp.day is not None and own and stated is not None:
            if (stated[0].month, stated[0].day) != (stamp.day.month, stamp.day.day) or (
                stamp.has_year and stated[1] and stated[0].year != stamp.day.year
            ):
                raise CitationError("the date on the line differs from the date given")
        if stamp.day_options:
            if stated is None:
                moment.unknown.append("the date can be read as day/month or month/day")
                return
            if stated[0] not in stamp.day_options:
                raise CitationError("the date on the line differs from the date given")
        if stamp.day is None:
            if stated is None:
                moment.unknown.append("no date is stated")
                return
            if not own and shows_another_day(line, stamp, stated[0]):
                raise CitationError("the line shows another date than the file's; give the event its own date and date_source")
            moment.day, moment.has_year = stated
        elif stamp.has_year:
            moment.day = stamp.day
            return
        elif stated is not None and stated[1]:
            options = _real_dates((stated[0].year, stamp.day.month, stamp.day.day))
            if not options:
                raise CitationError("the date on the line does not exist in the stated year")
            if abs((options[0] - stated[0]).days) > 180:
                raise CitationError("the date on the line is far from the stated one, so its year is not clear; give the event its own date")
            moment.day = options[0]
        else:
            moment.day, moment.has_year = stamp.day, False
            confirm = ["no year is stated"]
        moment.confirm += confirm

    def _day_after(self, moment: Moment, source: str) -> tuple[date, bool]:
        name, number = split_source(source)
        if name != moment.file or number >= moment.line:
            raise CitationError("day_after must name an earlier line of the same file")
        before = self.resolved.get(source)
        if before is None:
            raise CitationError("day_after must name a line that is an event with a date")
        if moment.stamp.day is not None or before.stamp.seconds <= moment.stamp.seconds:
            raise CitationError("day_after needs a line with a later time of day than this one, and no date on this line")
        if before.day is None:
            raise CitationError(f"{source} has no date to count from")
        return before.day + timedelta(days=1), before.has_year

    def _set_zone(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any], line: str) -> None:
        stamp = moment.stamp
        if stamp.unix or stamp.offset is not None:
            moment.offset = stamp.offset
            return
        if stamp.doubt:
            moment.doubt = True
            moment.unknown.append(stamp.doubt)
            return
        label = stamp.label
        if label is None:
            own = event.get("zone") is not None
            settings = event if own else defaults
            given = settings.get("zone")
            if not own and (stamp.beside_zoned or names_another_zone(line, given if isinstance(given, str) else None)):
                moment.doubt = True
                moment.unknown.append("the line names a zone that is not beside this time; give the event its own zone if it is the one")
                return
            if settings.get("zone") is None:
                moment.unknown.append("no time zone is stated")
                return
            label = _text(settings["zone"], "zone")
            text, checked = self.material.cited(settings.get("zone_source"))
            if not states_zone(text, label):
                raise CitationError(f"{settings.get('zone_source')} does not state the zone {label}")
            if not checked:
                moment.confirm.append(f"the time zone was {FROM_USER}")
            offset = timedelta(0) if re.fullmatch(r"z|utc|gmt", label, re.I) else parse_offset(label)
            if offset is not None:
                moment.offset = offset
                return
        moment.label = label
        if "/" in label:
            self._iana(moment, label)
            return
        rule = self._offset_rule(event, defaults, label, moment)
        if rule is None:
            moment.unknown.append(f"the zone label {label} can stand for more than one offset, and none is cited for it")
            return
        moment.offset = rule

    def _offset_rule(self, event: dict[str, Any], defaults: dict[str, Any], label: str, moment: Moment) -> timedelta | None:
        """The offset the material states for `label`: cited by the event, or
        set for this file and stated in this file or by the user."""
        if event.get("offset") is not None:
            given, source = event["offset"], event.get("offset_source")
        else:
            rules = defaults.get("offsets") or {}
            if not isinstance(rules, dict):
                raise InputError("offsets must be an object keyed by zone label")
            match = next((rules[key] for key in rules if key.upper() == label.upper()), None)
            if match is None:
                return None
            rule = _settings(match, f"offsets {label}", frozenset({"offset", "source"}))
            given, source = rule.get("offset"), rule.get("source")
            if isinstance(source, str) and not QUOTE_RE.match(source) and split_source(source)[0] != moment.file:
                raise CitationError(f"the offset for {label} is stated in another file; cite it on the event with offset_source")
        offset = parse_offset(_text(given, "offset"))
        if offset is None:
            raise CitationError(f"offset {given!r} is not a UTC offset such as -08:00")
        text, checked = self.material.cited(source)
        if not states_offset(text, label, offset):
            raise CitationError(f"{source} does not state {given} for {label}")
        if not checked:
            moment.confirm.append(f"the offset of {label} was {FROM_USER}")
        return offset

    def _iana(self, moment: Moment, name: str) -> None:
        local = moment.local
        if local is None:
            return  # already unknown: no date
        if not moment.has_year:
            moment.unknown.append(f"the offset of {name} depends on the year, which is not stated")
            return
        try:
            zone = ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            moment.unknown.append(f"this machine has no time zone data for {name}")
            return
        first = local.replace(tzinfo=zone, fold=0).utcoffset()
        if first is None or first != local.replace(tzinfo=zone, fold=1).utcoffset():
            moment.unknown.append(f"the time falls in a clock change of {name}")
            return
        moment.offset = first

    def resolve(self, event: dict[str, Any], event_id: str) -> Moment | None:
        source = _text(event.get("source"), f"event {event_id}: source")
        try:
            name, number = split_source(source)
            if event.get("text") is not None:
                text, pasted = _text(event["text"], f"event {event_id}: text"), True
            else:
                text, pasted = self.material.line(name, number), False
            stamp = choose_stamp(text, event.get("time"))
            moment = Moment(event_id, source, name, number, stamp)
            if pasted:
                moment.confirm.append("pasted text, not checked against a file")
            if stamp.approximate:
                moment.confirm.append("the time is approximate in the source")
            defaults = self.files.get(name, {})
            self._set_day(moment, event, defaults, text)
            self._set_zone(moment, event, defaults, text)
        except CitationError as exc:
            self.problems.append(f"event {event_id} ({source}): {exc}")
            return None
        self.resolved.setdefault(source, moment)
        return moment

    def check_order(self, moments: list[Moment], own_day: set[str]) -> None:
        """Times that run backwards under a file's one stated date: hours
        back looks like the next day, a little back is only out of order."""
        by_file: dict[str, list[Moment]] = {}
        for moment in moments:
            if moment.id not in own_day and moment.stamp.day is None and moment.day is not None:
                by_file.setdefault(moment.file, []).append(moment)
        for group in by_file.values():
            latest: Moment | None = None
            for moment in sorted(group, key=lambda m: m.line):
                if latest is not None and moment.stamp.seconds < latest.stamp.seconds:
                    if latest.stamp.seconds - moment.stamp.seconds > 12 * 3600:
                        self.problems.append(
                            f"event {moment.id} ({moment.source}): {moment.stamp.text} comes after {latest.stamp.text} "
                            f"({latest.source}) under the same date; if it is the next day, give day_after or its own date"
                        )
                        moment.unknown.append("the date may be the next day")
                        moment.day = None
                        continue
                    moment.confirm.append(f"out of order: earlier than {latest.source} above it")
                if latest is None or moment.stamp.seconds >= latest.stamp.seconds:
                    latest = moment


# ---------------------------------------------------------------- durations


def duration_text(seconds: int, exact: bool) -> str:
    """`1 h 11 min`, `28 min 30 s`. Without seconds in both times the result
    is in whole minutes, with "about" when that rounded it."""
    prefix = ""
    if not exact:
        prefix = "about " if seconds % 60 else ""
        seconds = (seconds + 30) // 60 * 60
    parts = [(seconds // 86400, "d"), (seconds % 86400 // 3600, "h"), (seconds % 3600 // 60, "min"), (seconds % 60, "s")]
    shown = [f"{value} {unit}" for value, unit in parts if value]
    return prefix + (" ".join(shown) or ("0 s" if exact else "0 min"))


def difference(a: Moment, b: Moment) -> tuple[timedelta | None, list[str], str]:
    """(b - a, what it assumes, why it is unknown)."""
    if a.utc is not None and b.utc is not None and a.has_year == b.has_year:
        return b.utc - a.utc, [], ""
    if a.stamp.unix or b.stamp.unix or a.file != b.file:
        return None, [], "the zone or date of at least one of the two times is unknown"
    assumes: list[str] = []
    shift = timedelta(0)
    if a.offset is not None and b.offset is not None:
        shift = a.offset - b.offset
    elif a.offset is not None or b.offset is not None or a.doubt or b.doubt:
        return None, [], "only one of the two times has a known zone"
    elif (a.label or "").upper() != (b.label or "").upper():
        return None, [], "the two times have different zone labels, without offsets"
    else:
        assumes.append(SAME_ZONE)
    if a.local is not None and b.local is not None and a.has_year == b.has_year:
        return b.local - a.local + shift, assumes, ""
    if a.day is None and b.day is None and b.line > a.line:
        delta = timedelta(seconds=b.stamp.seconds - a.stamp.seconds) + shift
        if delta >= timedelta(0):
            return delta, [*assumes, SAME_DAY], ""
    return None, [], "the date of at least one of the two times is unknown"


def durations(marks: dict[str, Moment | None], problems: list[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    order_bad = False
    first, last = marks["mitigated"], marks["resolved"]
    if first is not None and last is not None:
        delta, _, _ = difference(first, last)
        if delta is not None and delta < timedelta(0):
            order_bad = True
            problems.append("marks: resolved is before mitigated; check both")
    for name, (start, end) in DURATIONS.items():
        a, b = marks[start], marks[end]
        entry: dict[str, Any] = {"from": start, "to": end, "text": UNKNOWN}
        result[name] = entry
        if a is None or b is None:
            missing = [mark for mark, moment in ((start, a), (end, b)) if moment is None]
            entry["reason"] = f"no usable time for {' and '.join(missing)}"
            continue
        delta, assumes, reason = difference(a, b)
        if delta is None:
            entry["reason"] = reason
            continue
        if delta < timedelta(0):
            problems.append(f"marks: {end} is before {start}; check both")
            entry["reason"] = f"{end} is before {start}"
            continue
        if order_bad and end != "detected":
            entry["reason"] = "resolved is before mitigated"
            continue
        seconds = int(delta.total_seconds())
        entry["text"] = duration_text(seconds, a.stamp.has_seconds and b.stamp.has_seconds)
        entry["seconds"] = seconds
        confirm = list(dict.fromkeys([*assumes, *a.confirm, *b.confirm]))
        if confirm:
            entry["confirm"] = confirm
    return result


def gaps(moments: list[Moment], mitigated: Moment | None) -> list[dict[str, Any]]:
    """Stretches of GAP_MINUTES or more between two listed events, up to
    mitigation. Events are compared within one frame: UTC, or one file whose
    times share an unknown zone."""
    frames: dict[tuple[str, ...], list[tuple[datetime, Moment]]] = {}
    for moment in moments:
        if moment.utc is not None:
            frames.setdefault(("utc", str(moment.has_year)), []).append((moment.utc, moment))
        elif moment.local is not None and moment.offset is None and not moment.doubt:
            frames.setdefault((moment.file, (moment.label or "").upper(), str(moment.has_year)), []).append((moment.local, moment))
    found: list[dict[str, Any]] = []
    for group in frames.values():
        group.sort(key=lambda item: item[0])
        end = next((when for when, moment in group if moment is mitigated), None)
        for (when_a, a), (when_b, b) in zip(group, group[1:]):
            minutes = int((when_b - when_a).total_seconds() // 60)
            if minutes >= GAP_MINUTES and (end is None or when_b <= end):
                found.append(
                    {
                        "from": a.source,
                        "to": b.source,
                        "text": duration_text(minutes * 60, False),
                        "events_that_cannot_be_placed": len(moments) - len(group),
                    }
                )
    return found


# ---------------------------------------------------------------- error budget


SLO_KEYS = frozenset(
    {"target", "target_source", "window", "window_source", "source", "failed_share", "failed_share_source"}
)


def _percent(material: Material, value: object, source: object, what: str, confirm: list[str]) -> Decimal:
    given = PERCENT_RE.fullmatch(_text(value, what))
    if not given:
        raise CitationError(f"{what} must be a percentage such as 99.9%")
    text, checked = material.cited(source)
    number = Decimal(given.group(1))
    if number not in [Decimal(found) for found in PERCENT_RE.findall(text)]:
        raise CitationError(f"{source} does not state {what} {value}")
    if not checked:
        confirm.append(f"the {what.replace('_', ' ')} was {FROM_USER}")
    return number


def _window(value: str) -> Decimal | None:
    """Minutes in a window such as "30 days" or "4w"."""
    match = WINDOW_RE.fullmatch(value.strip())
    if not match:
        return None
    unit = {"d": 1440, "w": 10080, "h": 60}[match.group(2)[0].lower()]
    return Decimal(int(match.group(1)) * unit)


def _round(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def error_budget(material: Material, slo: dict[str, Any], impact: dict[str, Any], problems: list[str]) -> dict[str, Any]:
    """The budget of the stated SLO and the share this incident used. Used is
    an estimate: impact duration x failed share, as if traffic were even."""
    confirm: list[str] = []
    missing = [key for key in ("target", "window") if slo.get(key) is None]
    if missing:
        return {"budget": UNKNOWN, "used": UNKNOWN, "reason": f"the material gives no SLO {' and no '.join(missing)}"}
    try:
        target = _percent(material, slo["target"], slo.get("target_source", slo.get("source")), "target", confirm)
        if not 0 < target < 100:
            raise CitationError("the SLO target must be between 0% and 100%")
        window = _window(_text(slo["window"], "window"))
        if not window:
            raise CitationError("the SLO window needs a number of days, weeks or hours")
        source = slo.get("window_source", slo.get("source"))
        text, checked = material.cited(source)
        if window not in [_window(match.group(0)) for match in WINDOW_RE.finditer(text)]:
            raise CitationError(f"{source} does not state the window {slo['window']}")
        if not checked:
            confirm.append(f"the window was {FROM_USER}")
    except CitationError as exc:
        problems.append(f"slo: {exc}")
        return {"budget": UNKNOWN, "used": UNKNOWN, "reason": str(exc)}
    budget = window * (100 - target) / 100
    result: dict[str, Any] = {"budget": f"{_round(budget)} min", "used": UNKNOWN}
    if confirm:
        result["confirm"] = confirm
    if slo.get("failed_share") is None:
        result["reason"] = "the material does not give the share of requests that failed over the impact"
        return result
    share_source = slo.get("failed_share_source", slo.get("source"))
    try:
        if str(slo["failed_share"]).strip().lower() == "all":
            text, checked = material.cited(share_source)
            if not re.search(r"\b(?:all|every|total|complete|full)\b", text, re.I) or any(Decimal(n) != 100 for n in PERCENT_RE.findall(text)):
                raise CitationError(f"{share_source} does not say that all requests failed")
            if not checked:
                confirm.append(f"the failed share was {FROM_USER}")
            share = Decimal(100)
        else:
            share = _percent(material, slo["failed_share"], share_source, "failed_share", confirm)
        if not 0 < share <= 100:
            raise CitationError("failed_share must be above 0% and at most 100%")
    except CitationError as exc:
        problems.append(f"slo: {exc}")
        result["reason"] = str(exc)
        return result
    if "seconds" not in impact:
        result["reason"] = "the impact duration is unknown"
        return result
    minutes = Decimal(impact["seconds"]) / 60 * share / 100
    result["used"] = f"{_round(minutes / budget * 100)}% ({_round(minutes)} of {_round(budget)} min)"
    result["confirm"] = ["an estimate that assumes even traffic", *confirm, *impact.get("confirm", [])]
    return result


# ---------------------------------------------------------------- main


def analyse(data: object, root: Path) -> dict[str, Any]:
    top = _settings(data, "the input", frozenset({"files", "events", "marks", "slo"}))
    material = Material(root)
    files_in = top.get("files") or {}
    if not isinstance(files_in, dict):
        raise InputError("files must be an object keyed by path")
    files = {name: _settings(value, f"files {name}", FILE_KEYS) for name, value in files_in.items()}
    events = top.get("events")
    if not isinstance(events, list) or not events:
        raise InputError("events must be a non-empty list")
    times = Times(material, files)
    moments: list[Moment] = []
    ids: set[str] = set()
    own_day: set[str] = set()
    checked = [_settings(value, f"events[{number}]", EVENT_KEYS) for number, value in enumerate(events)]
    # An event with day_after needs the one it counts from to be resolved.
    for number, event in sorted(enumerate(checked), key=lambda item: item[1].get("day_after") is not None):
        event_id = _text(event.get("id"), f"events[{number}]: id")
        if event_id in ids:
            raise InputError(f"two events have the id {event_id!r}")
        ids.add(event_id)
        if event.get("date") is not None or event.get("day_after") is not None:
            own_day.add(event_id)
        moment = times.resolve(event, event_id)
        if moment is not None:
            moments.append(moment)
    times.check_order(moments, own_day)

    marks_in = _settings(top.get("marks"), "marks", frozenset(MARKS))
    by_id = {moment.id: moment for moment in moments}
    marks: dict[str, Moment | None] = {}
    for mark in MARKS:
        wanted = marks_in.get(mark)
        if wanted is not None and wanted not in ids:
            raise InputError(f"marks: {mark} names {wanted!r}, which is not an event id")
        marks[mark] = by_id.get(wanted) if isinstance(wanted, str) else None
    spans = durations(marks, times.problems)

    known = sorted((m for m in moments if m.utc is not None), key=lambda m: (not m.has_year, m.utc or datetime.min))
    rest = sorted((m for m in moments if m.utc is None), key=lambda m: (m.file, m.line))
    timeline = []
    for moment in known + rest:
        row: dict[str, Any] = {"id": moment.id, "time_utc": moment.utc_text, "as_written": moment.stamp.text, "source": moment.source}
        if moment.utc is None:
            row["reason"] = "; ".join(moment.unknown)
        if moment.confirm:
            row["confirm"] = moment.confirm
        timeline.append(row)
    budget = error_budget(material, _settings(top.get("slo"), "slo", SLO_KEYS), spans["impact_duration"], times.problems)
    return {
        "problems": times.problems,
        "timeline": timeline,
        "durations": spans,
        "gaps": gaps(moments, marks["mitigated"]),
        "error_budget": budget,
    }


def main() -> int:
    if len(sys.argv) > 1 or sys.stdin.isatty():
        print(__doc__, file=sys.stderr)
        return 1
    try:
        result = analyse(json.load(sys.stdin), Path.cwd())
    except (InputError, ValueError, RecursionError) as exc:
        print(f"incident_times: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
