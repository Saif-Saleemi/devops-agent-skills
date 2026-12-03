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
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UNKNOWN = "unknown, confirm"
SAME_ZONE = "assumes both times are in the same zone; confirm"
SAME_DAY = "assumes both times are on the same day; confirm"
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
    """ACDT ACST ADT AEDT AEST AKDT AKST AMT ART AST AWST BRT BST CAT CDT CEST CET CLT COT CST CT EAT EDT EEST
    EET EST ET HDT HKT HST ICT IDT IRST IST JST KST MDT MET MSK MST MT MYT NDT NPT NST NZDT NZST PDT PET PHT PKT
    PST PT SAST SGT SST TRT UYT WAT WEST WET WIB WIT WITA LOCAL""".split()
)
# Lower-case spellings that are ordinary words in notes ("14:05 met with").
LOWER_WORDS = frozenset({"art", "cat", "ct", "eat", "et", "met", "mt", "pet", "pt", "wat", "west", "wet", "wit"})

TIME_RE = re.compile(r"(?<![\d.])(\d{1,2}):(\d{2})(?::(\d{2})(?:[.,]\d{1,9})?)?(?![\d:])")
AMPM_RE = re.compile(r"\s?([ap])\.?m\b\.?", re.I)
UNIX_RE = re.compile(r"(?<![\d.])(\d{10}|\d{13})(?:\.\d{1,6})?(?![\d.])")
DATE_BEFORE = (
    re.compile(r"(?<!\d)(?P<y>\d{4})[-/](?P<m>\d{2})[-/](?P<d>\d{2})(?P<sep>T|,?\s+(?:at\s+)?)$", re.I),
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})/(?P<mon>{MONTH_RE})/(?P<y>\d{{4}})(?P<sep>:)$", re.I),
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{MONTH_RE})\.?,?(?:\s+(?P<y>\d{{4}}))?(?P<sep>,?\s+(?:at\s+)?)$", re.I),
    re.compile(rf"\b(?P<mon>{MONTH_RE})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{{4}}))?(?P<sep>,?\s+(?:at\s+)?)$", re.I),
)
NUMERIC_DATE_BEFORE = re.compile(r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(\d{4}),?\s+(?:at\s+)?$", re.I)
UTC_RE = re.compile(r"\s?\(?(?:(?:utc|gmt)(?:\s?([+\-\u2212])(\d{1,2})(?::?(\d{2}))?)?|z)(?![A-Za-z0-9])", re.I)
OFFSET_RE = re.compile(r"(\s?)\(?([+\-\u2212])(\d{2})(?:(:?)(\d{2}))?(?![\d:])")
IANA_RE = re.compile(
    r"\s?\(?((?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)"
    r"(?:/[A-Za-z0-9_+\-]+)+)"
)
LABEL_RE = re.compile(r"\s?\(?([A-Za-z]{2,5})(?![A-Za-z0-9/_-])")
# An offset in prose: UTC-8, or +05:30 and -0800 on their own. Not the -03
# of a date, and not "-5 pods".
ANY_OFFSET_RE = (
    r"(?:(?:utc|gmt)\s?([+\-\u2212])(\d{1,2})(?::?(\d{2}))?|(?<!\w)([+\-\u2212])(\d{1,2}):?(\d{2}))(?!\d)"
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
        except (OSError, RuntimeError) as exc:  # a loop of links
            raise CitationError("refused: the path cannot be resolved") from exc
        if not path.is_relative_to(self.root):
            raise CitationError("refused: the path leads outside the folder under review (symbolic link)")
        if not path.is_file():
            raise CitationError("no such file")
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
    doubt: str | None = None  # why the zone beside the time cannot be read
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


def _zone_after(line: str, end: int, separator: str, has_seconds: bool) -> tuple[int, timedelta | None, str | None, str | None]:
    """(end, offset, label, doubt) of the zone written after a time."""
    match = UTC_RE.match(line, end)
    if match:
        if match.group(1) is None:
            return match.end(), timedelta(0), None, None
        offset = make_offset(match.group(1), match.group(2), match.group(3))
        return match.end(), offset, None, None if offset is not None else "the offset is not a real one"
    match = OFFSET_RE.match(line, end)
    if match:
        space, sign, hours, colon, minutes = match.groups()
        offset = make_offset(sign, hours, minutes)
        if offset is None:
            # "14:02-14:31" is a range; "14:39 +05:20" is a broken offset,
            # and must not fall back to the file's own zone.
            if sign == "+" or space and colon:
                return end, None, None, "the offset is not a real one"
        else:
            full = separator.upper() == "T" or has_seconds or sign == "+"
            if not space and not full:
                # 09:00-09:30 is a range far more often than an offset.
                return end, None, None, "it can be read as a range or as an offset"
            closed = match.end() == len(line) or line[match.end()] in "])\"',;" or bool(separator)
            if space and not colon and not (minutes and closed):
                return end, None, None, "the number after the time may be an offset or a figure"
            return match.end(), offset, None, None
    match = IANA_RE.match(line, end)
    if match:
        return match.end(), None, match.group(1), None
    match = LABEL_RE.match(line, end)
    if match:
        word = match.group(1)
        # Not "Met": a capitalised word starts a sentence.
        if word.upper() in ZONE_LABELS and (word.isupper() or word.islower() and word not in LOWER_WORDS):
            return match.end(), None, word, None
    return end, None, None, None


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
    return before.endswith(("-", "\u2212")) and bool(before[:-1].strip()) and not before[-2].isdigit()


def find_stamps(line: str) -> list[Stamp]:
    """Every clock time on the line, with its date and zone if it has them;
    Unix times only when the line has no clock time."""
    found: list[Stamp] = []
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
            hour = hour % 12 + (12 if half.group(1).lower() == "p" else 0)
            end = half.end()
        if hour > 23 or minute > 59 or int(second or 0) > 59:
            continue  # a ratio, a duration, or a leap second
        end, offset, label, doubt = _zone_after(line, end, before.separator, second is not None)
        position = end
        if line.count("(", before.start, end) > line.count(")", before.start, end) and line[end : end + 1] == ")":
            end += 1
        found.append(
            Stamp(
                text=line[before.start : end].strip(),
                seconds=hour * 3600 + minute * 60 + int(second or 0),
                has_seconds=second is not None,
                day=before.day,
                has_year=before.has_year,
                offset=offset,
                label=label,
                doubt=doubt,
                day_options=before.options,
                approximate=bool(APPROX_BEFORE_RE.search(line[: before.start]) or APPROX_AFTER_RE.match(line, end)),
            )
        )
    if found:
        return found
    for match in UNIX_RE.finditer(line):
        value = int(match.group(1)) // (1000 if len(match.group(1)) == 13 else 1)
        if 946_684_800 <= value < 4_102_444_800:  # 2000 to 2099
            found.append(Stamp(match.group(0), value, True, offset=timedelta(0), unix=True))
    return found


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
    return "no"


def states_zone(text: str, zone: str) -> bool:
    """True if `text` names the zone or offset `zone`."""
    if re.fullmatch(r"z|utc|gmt", zone, re.I):
        return bool(re.search(r"\b(?:utc|gmt|zulu)\b(?!\s?[+\-\u2212]\d)", text, re.I) or re.search(r"(?<=\d)Z\b", text))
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
            confirm.append("the date was given in the conversation, not in a file")
        if yearless:
            if re.search(r"(?<!\d)(?:19|20)\d\d(?!\d)", text):
                raise CitationError(f"{settings['date_source']} states a year: give the date as YYYY-MM-DD")
            confirm.append("no year is stated")
            return day, False
        if how == "no year":
            if settings.get("year_source") is None:
                raise CitationError(f"{settings['date_source']} states no year: cite year_source, or write the date as MM-DD")
            year_text, _ = self.material.cited(settings["year_source"])
            if not re.search(rf"(?<!\d){day.year}(?!\d)", year_text):
                raise CitationError(f"{settings['year_source']} does not state the year {day.year}")
        return day, True

    def _set_day(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any]) -> None:
        stamp = moment.stamp
        if stamp.unix:
            return
        if event.get("day_after") is not None:
            moment.day, moment.has_year = self._day_after(moment, _text(event["day_after"], "day_after"), defaults)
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
            moment.day, moment.has_year = stated
        elif stamp.has_year:
            moment.day = stamp.day
            return
        elif stated is not None and stated[1]:
            options = _real_dates((stated[0].year, stamp.day.month, stamp.day.day))
            if not options:
                raise CitationError("the date on the line does not exist in the stated year")
            moment.day = options[0]
        else:
            moment.day, moment.has_year = stamp.day, False
            confirm = ["no year is stated"]
        moment.confirm += confirm

    def _day_after(self, moment: Moment, source: str, defaults: dict[str, Any]) -> tuple[date, bool]:
        name, number = split_source(source)
        if name != moment.file or number >= moment.line:
            raise CitationError("day_after must name an earlier line of the same file")
        before = choose_stamp(self.material.line(name, number), None)
        if moment.stamp.day is not None or before.seconds <= moment.stamp.seconds:
            raise CitationError("day_after needs a line with a later time of day than this one, and no date on this line")
        if before.day is not None and before.has_year:
            return before.day + timedelta(days=1), True
        stated = self.stated_day(defaults, moment.confirm)
        if stated is None:
            raise CitationError(f"{source} has no date to count from")
        return stated[0] + timedelta(days=1), stated[1]

    def _set_zone(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any]) -> None:
        stamp = moment.stamp
        if stamp.unix or stamp.offset is not None:
            moment.offset = stamp.offset
            return
        if stamp.doubt:
            moment.unknown.append(stamp.doubt)
            return
        label = stamp.label
        if label is None:
            settings = event if event.get("zone") is not None else defaults
            if settings.get("zone") is None:
                moment.unknown.append("no time zone is stated")
                return
            label = _text(settings["zone"], "zone")
            text, checked = self.material.cited(settings.get("zone_source"))
            if not states_zone(text, label):
                raise CitationError(f"{settings.get('zone_source')} does not state the zone {label}")
            if not checked:
                moment.confirm.append("the time zone was given in the conversation, not in a file")
            offset = timedelta(0) if re.fullmatch(r"z|utc|gmt", label, re.I) else parse_offset(label)
            if offset is not None:
                moment.offset = offset
                return
        moment.label = label
        if "/" in label:
            self._iana(moment, label)
            return
        rule = self._offset_rule(event, defaults, label, moment.file)
        if rule is None:
            moment.unknown.append(f"the zone label {label} can stand for more than one offset, and none is cited for it")
            return
        moment.offset = rule

    def _offset_rule(self, event: dict[str, Any], defaults: dict[str, Any], label: str, name: str) -> timedelta | None:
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
            if isinstance(source, str) and not QUOTE_RE.match(source) and split_source(source)[0] != name:
                raise CitationError(f"the offset for {label} is stated in another file; cite it on the event with offset_source")
        offset = parse_offset(_text(given, "offset"))
        if offset is None:
            raise CitationError(f"offset {given!r} is not a UTC offset such as -08:00")
        text, _ = self.material.cited(source)
        if not states_offset(text, label, offset):
            raise CitationError(f"{source} does not state {given} for {label}")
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
            self._set_day(moment, event, defaults)
            self._set_zone(moment, event, defaults)
        except CitationError as exc:
            self.problems.append(f"event {event_id} ({source}): {exc}")
            return None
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
    elif a.offset is not None or b.offset is not None or a.stamp.doubt or b.stamp.doubt:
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
        elif moment.local is not None and moment.offset is None and not moment.stamp.doubt:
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


def _percent(material: Material, value: object, source: object, what: str) -> Decimal:
    given = PERCENT_RE.fullmatch(_text(value, what))
    if not given:
        raise CitationError(f"{what} must be a percentage such as 99.9%")
    text, _ = material.cited(source)
    number = Decimal(given.group(1))
    if number not in [Decimal(found) for found in PERCENT_RE.findall(text)]:
        raise CitationError(f"{source} does not state {what} {value}")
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
    missing = [key for key in ("target", "window") if slo.get(key) is None]
    if missing:
        return {"budget": UNKNOWN, "used": UNKNOWN, "reason": f"the material gives no SLO {' and no '.join(missing)}"}
    try:
        target = _percent(material, slo["target"], slo.get("target_source", slo.get("source")), "target")
        if not 0 < target < 100:
            raise CitationError("the SLO target must be between 0% and 100%")
        window = _window(_text(slo["window"], "window"))
        if not window:
            raise CitationError("the SLO window needs a number of days, weeks or hours")
        source = slo.get("window_source", slo.get("source"))
        text, _ = material.cited(source)
        if window not in [_window(match.group(0)) for match in WINDOW_RE.finditer(text)]:
            raise CitationError(f"{source} does not state the window {slo['window']}")
    except CitationError as exc:
        problems.append(f"slo: {exc}")
        return {"budget": UNKNOWN, "used": UNKNOWN, "reason": str(exc)}
    budget = window * (100 - target) / 100
    result: dict[str, Any] = {"budget": f"{_round(budget)} min", "used": UNKNOWN}
    if slo.get("failed_share") is None:
        result["reason"] = "the material does not give the share of requests that failed over the impact"
        return result
    share_source = slo.get("failed_share_source", slo.get("source"))
    try:
        if str(slo["failed_share"]).strip().lower() == "all":
            text, _ = material.cited(share_source)
            if not re.search(r"\b(?:all|every|total|complete|full)\b", text, re.I):
                raise CitationError(f"{share_source} does not say that all requests failed")
            share = Decimal(100)
        else:
            share = _percent(material, slo["failed_share"], share_source, "failed_share")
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
    result["confirm"] = ["an estimate that assumes even traffic", *impact.get("confirm", [])]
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
    for number, value in enumerate(events):
        event = _settings(value, f"events[{number}]", EVENT_KEYS)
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
