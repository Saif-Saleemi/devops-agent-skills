#!/usr/bin/env python3
"""Work out the times of an incident from cited lines of its material:
UTC times, durations, gaps and the error budget. Standard library only
(3.10+). Part of the postmortem skill; timestamps.py reads the lines.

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
- It fails closed. Whatever a date or a zone comes from (the file, the event,
  the order of the lines), it is compared with everything the event's line
  shows that this script recognises as a date, a weekday, an offset or a
  zone. If they do not fit, the result is unknown or a problem.
- What it cannot work out is "unknown, confirm", with the reason. An event
  whose citation fails is in "problems" and nowhere else. Anything assumed,
  or only said in the conversation, is in "confirm" beside the value.
- Of the material it opens only regular files inside the current folder.
  Absolute paths, ".." and symbolic links that lead outside are refused: a
  planted line in the material must not be able to point it at another file.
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

from timestamps import (
    CitationError,
    Stamp,
    choose_stamp,
    day_signs,
    fixed_offset,
    heading_shows_another_day,
    names_another_zone,
    parse_offset,
    plain,
    real_date,
    states_date,
    states_offset,
    states_zone,
)

UNKNOWN = "unknown, confirm"
SAME_ZONE = "assumes both times are in the same zone; confirm"
SAME_DAY = "assumes both times are on the same day; confirm"
ZONE_ELSEWHERE = "the line names a zone that is not beside this time; give the event its own zone if it is the one"
OFFSET_MISUSED = "offset is for a zone abbreviation on the line or in zone"
FROM_USER = "given in the conversation, not in a file"
GAP_MINUTES = 30
NEXT_DAY_HOURS = 6  # this far back under one date looks like the next day
OTHER_ZONE_HOURS = 12  # the same, for clocks in zones that cannot be compared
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

PERCENT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s?(?:%|percent\b)", re.I)
WINDOW_RE = re.compile(r"(?<![\d.])(\d+)[\s-]?(d|days?|w|weeks?|h|hours?)\b", re.I)
_FAILED = r"(?:fail\w*|error\w*|down|unavailable|reject\w*|tim(?:ed|ing) out|5xx|5\d\d)"
_WHAT = r"(?:requests?|calls?|traffic|users?|customers?|checkouts?|orders?|payments?|transactions?|logins?|sign-?ins?|searches|queries)"
ALL_FAILED_RE = re.compile(
    rf"\b(?:all|every) (?:\w+ ){{0,2}}{_WHAT}\b[^.;]*\b{_FAILED}\b|\beverything (?:\w+ )?{_FAILED}\b|\b(?:total|complete|full) (?:\w+ )?outage\b"
    rf"|\b{_FAILED} for (?:all|every)(?:one|body)?\b|\ball (?:failed|failing|down|rejected)\b",
    re.I,
)
NOT_ALL_RE = re.compile(
    r"\b(?:no|not|none|except|but|again|almost|nearly|some|few|most|half|third|quarter|cleared|gone|normal|healthy|fine|resolved|recovered|\d+ (?:in|of|out of)|every (?:\d+(?:st|nd|rd|th)|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|other)|in (?:all|total))\b", re.I
)
QUOTE_RE = re.compile(r"^(user|pasted):\s+(\S.*)$", re.I)
SOURCE_RE = re.compile(r"^(.+):(\d+)$")
LEAP_EDGE = frozenset({(2, 28), (2, 29), (3, 1)})


class InputError(ValueError):
    """The JSON on stdin cannot be used at all."""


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

    def lines(self, name: str) -> list[str]:
        if name not in self._lines:
            path = self._path(name)
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    raise CitationError("the file is too large to read")
                raw = path.read_bytes()
            except OSError as exc:
                raise CitationError(f"cannot read the file ({exc.strerror})") from exc
            # Only "\n" ends a line, as in `cat -n` and an editor's numbers.
            self._lines[name] = _decode(raw).split("\n")
        return self._lines[name]

    def line(self, name: str, number: int) -> str:
        lines = self.lines(name)
        if not 1 <= number <= len(lines):
            raise CitationError("no such line")
        return lines[number - 1].rstrip("\r")

    def cited(self, source: object, what: str) -> tuple[str, bool]:
        """(text, checked) of a `path:line` citation, or of a fact quoted
        from the user or from pasted text (`user: the notes are in UTC`),
        which cannot be checked against a file."""
        if not isinstance(source, str) or not source.strip():
            raise CitationError(f"{what} needs a source")
        quote = QUOTE_RE.match(source)
        if quote:
            return quote.group(2), False
        try:
            return self.line(*split_source(source)), True
        except CitationError as exc:
            raise CitationError(f"{what} {source}: {exc}") from exc


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")  # an old Windows export


def split_source(source: str) -> tuple[str, int]:
    match = SOURCE_RE.match(source)
    if not match:
        raise CitationError("a source is written path:line")
    return normal_name(match.group(1)), int(match.group(2))


def normal_name(name: str) -> str:
    while name.startswith("./"):
        name = name[2:]
    return name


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
    shows_a_day: bool = False  # the line hints at a day that could not be used
    day_line: int = 0  # the line of this file that states the event's own date
    day_from_user: bool = False  # its own date is a quote
    offset: timedelta | None = None
    label: str | None = None
    doubt: bool = False  # its zone or clock cannot be read, so it equals no other
    day_notes: list[str] = field(default_factory=list)  # inherited by day_after
    notes: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @property
    def confirm(self) -> list[str]:
        return list(dict.fromkeys([*self.notes, *self.day_notes]))

    @property
    def local(self) -> datetime | None:
        return None if self.day is None else datetime(self.day.year, self.day.month, self.day.day) + timedelta(seconds=self.stamp.seconds)

    @property
    def wall(self) -> datetime | None:
        """The clock as written, whatever its zone; UTC for a Unix time."""
        return self.utc if self.stamp.unix else self.local

    @property
    def utc(self) -> datetime | None:
        """Naive UTC, or None. The year is 2000 when has_year is False."""
        if self.stamp.unix:
            return datetime.fromtimestamp(self.stamp.seconds, timezone.utc).replace(tzinfo=None)
        local = self.local
        return None if local is None or self.offset is None or self.doubt else local - self.offset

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
    return {key: item for key, item in value.items() if item is not None}


DATE_KEYS = frozenset({"date", "date_source", "year_source"})
ZONE_KEYS = frozenset({"zone", "zone_source"})
FILE_KEYS = DATE_KEYS | ZONE_KEYS | {"offsets"}
EVENT_KEYS = DATE_KEYS | ZONE_KEYS | {"id", "source", "time", "text", "offset", "offset_source", "day_after", "same_day_as"}


def _check_pairs(settings: dict[str, Any]) -> None:
    for value, source in (("date", "date_source"), ("zone", "zone_source"), ("offset", "offset_source")):
        if source in settings and value not in settings:
            raise CitationError(f"{source} is given without {value}")


class Times:
    """Resolves events in the order of their lines, collecting problems
    instead of stopping."""

    def __init__(self, material: Material, files: dict[str, dict[str, Any]]) -> None:
        self.material = material
        self.files = files
        self.problems: list[str] = []
        self.resolved: dict[tuple[str, int], Moment] = {}  # for day_after
        self.latest: dict[str, Moment] = {}  # per file, for _check_order
        self.past_midnight: set[str] = set()  # files where a clock ran back and the zones allow no comparison

    # ---- the day

    def stated_day(self, settings: dict[str, Any], notes: list[str]) -> tuple[date, bool] | None:
        """(day, has_year) of a `date` with its cited source, or None."""
        if "date" not in settings:
            return None
        given = _text(settings["date"], "date")
        match = re.fullmatch(r"(?:(\d{4})-)?(\d{2})-(\d{2})", given)
        day = real_date(int(match.group(1) or 2000), int(match.group(2)), int(match.group(3))) if match else None
        if not match or day is None:
            raise CitationError(f"date {given!r} is not a date as YYYY-MM-DD (or MM-DD when no year is stated)")
        yearless = match.group(1) is None
        source = settings.get("date_source")
        text, checked = self.material.cited(source, "date_source")
        if yearless and re.search(r"(?<!\d)(?:19|20)\d\d(?!\d)", text):
            raise CitationError(f"{source} states a year: give the date as YYYY-MM-DD")
        how = states_date(text, day)
        if how == "ambiguous":
            raise CitationError(f"the date on {source} can be read as day/month or month/day")
        if how == "no":
            raise CitationError(f"{source} does not state the date {given}")
        if not checked:
            notes.append(f"the date was {FROM_USER}")
        if yearless:
            notes.append("no year is stated")
            return day, False
        if how == "no year":
            if "year_source" not in settings:
                raise CitationError(f"{source} states no year: cite year_source, or write the date as MM-DD")
            if self._year(settings["year_source"], notes) != day.year:
                raise CitationError(f"{settings['year_source']} does not state the year {day.year}")
        return day, True

    def _year(self, source: object, notes: list[str]) -> int:
        text, checked = self.material.cited(source, "year_source")
        years = set(re.findall(r"(?<!\d)(20\d\d|19[7-9]\d)(?!\d)", text))
        if len(years) != 1:
            raise CitationError(f"{source} does not state one year")
        if not checked:
            notes.append(f"the year was {FROM_USER}")
        return int(years.pop())

    def _set_day(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any], line: str) -> None:
        stamp, notes = moment.stamp, moment.day_notes
        relative = [key for key in ("day_after", "same_day_as") if key in event]
        if stamp.unix:
            if relative or "date" in event:
                raise CitationError("a Unix time has its own date")
            return
        if relative:
            if len(relative) > 1 or "date" in event or stamp.day is not None or stamp.day_options:
                raise CitationError(f"{relative[0]} is for a line without a date, and is used alone")
            self._day_by_order(moment, relative[0], _text(event[relative[0]], relative[0]))
            if moment.day is not None:
                self._compare_day(moment, line, "the order of the lines", by_order=True)
            return
        settings = {**defaults, **{key: event[key] for key in DATE_KEYS if key in event}}
        own = "date" in event
        if stamp.day is not None and stamp.has_year and not own:
            moment.day = stamp.day
            return
        if stamp.day is not None and not stamp.has_year and "date" not in settings and "year_source" in settings:
            moment.day = self._in_year(stamp.day, self._year(settings["year_source"], notes))
            return
        stated = self.stated_day(settings, notes)
        if stamp.day is not None:
            self._dated_line(moment, stated, own)
            return
        if stated is None:
            moment.shows_a_day = bool(stamp.day_options) or day_signs(line, stamp, None) == "beside"
            if stamp.day_options:
                moment.unknown.append("the date can be read as day/month or month/day")
            elif moment.shows_a_day:
                moment.unknown.append("the line shows a day that is not beside the time; give the event its own date and date_source")
            else:
                moment.unknown.append("no date is stated")
            return
        day = stated[0]
        if stamp.day_options and day not in stamp.day_options:
            raise CitationError("the date on the line differs from the date given")
        source = settings["date_source"]  # a string: stated_day() has read it
        if own:
            moment.day_from_user = bool(QUOTE_RE.match(source))
            name, number = ("", 0) if moment.day_from_user else split_source(source)
            moment.day_line = number if name == moment.file else 0
        given_here = moment.day_from_user or (own and source == moment.source)
        if not given_here and not stamp.day_options:
            if not own and self._heading_between(moment, settings, day):
                raise CitationError(f"a heading above the line shows another day than {day}; give the event its own date and date_source")
            self._compare_day(moment, line, "its date", day=day)
        moment.day, moment.has_year = stated

    @staticmethod
    def _compare_day(moment: Moment, line: str, origin: str, day: date | None = None, by_order: bool = False) -> None:
        """Refuse a day that the text beside the time contradicts. Another day
        somewhere in the message ("last night's deploy") is only noted."""
        day = day or moment.day
        where = day_signs(line, moment.stamp, day, by_order)
        if where == "beside":
            raise CitationError(f"the line shows another day beside the time than {origin} gives ({day}); cite the line that states the right one")
        if where:
            moment.day_notes.append(f"the message mentions another day; {day} comes from {origin if by_order else 'the date cited for it'}")

    def _dated_line(self, moment: Moment, stated: tuple[date, bool] | None, own: bool) -> None:
        """The line has its own date; `stated` can only agree or add a year."""
        day = moment.stamp.day
        assert day is not None
        if own and stated is not None:
            same_year = not moment.stamp.has_year or not stated[1] or stated[0].year == day.year
            if (stated[0].month, stated[0].day) != (day.month, day.day) or not same_year:
                raise CitationError("the date on the line differs from the date given")
        if moment.stamp.has_year:
            moment.day = day
        elif stated is not None and stated[1]:
            moment.day = self._in_year(day, stated[0].year)
            if abs((moment.day - stated[0]).days) > 180:
                raise CitationError("the date on the line is far from the stated one, so its year is not clear; give the event its own date")
        else:
            moment.day, moment.has_year = day, False
            moment.day_notes[:] = ["no year is stated"]

    @staticmethod
    def _in_year(day: date, year: int) -> date:
        dated = real_date(year, day.month, day.day)
        if dated is None:
            raise CitationError("the date on the line does not exist in the stated year")
        return dated

    def _heading_between(self, moment: Moment, settings: dict[str, Any], day: date) -> bool:
        """True if a line that holds only another day stands between the line
        that states the file's date and this event."""
        source = settings.get("date_source")
        first = 0
        if isinstance(source, str) and not QUOTE_RE.match(source):
            name, number = split_source(source)
            first = number if name == moment.file else 0
        try:
            between = self.material.lines(moment.file)[first : moment.line - 1]
        except CitationError:
            return False  # pasted text: there is no file to look at
        return any(heading_shows_another_day(text, day) for text in between)

    def _day_by_order(self, moment: Moment, key: str, source: str) -> None:
        """The day of, or after, an earlier event of the same file."""
        name, number = split_source(source)
        if name != moment.file or number >= moment.line:
            raise CitationError(f"{key} must name an earlier line of the same file")
        before = self.resolved.get((name, number))
        if before is None:
            raise CitationError(f"{key} must name the source of another event in the list")
        if before.day is None:
            raise CitationError(f"{source} has no usable date to count from")
        if before.doubt:
            raise CitationError(f"the zone or the clock of {source} is not clear, so the order of the clocks says nothing; name a line where both are, or give that event its own zone")
        if before.stamp.offset != moment.stamp.offset or before.stamp.label != moment.stamp.label:
            raise CitationError(f"{source} and this line show different zones, so the order of their clocks says nothing")
        earlier_clock = moment.stamp.seconds < before.stamp.seconds
        if key == "day_after" and not earlier_clock:
            raise CitationError("day_after needs a line with a later time of day than this one")
        if key == "same_day_as" and earlier_clock:
            raise CitationError("same_day_as needs a line with an earlier time of day than this one")
        if key == "day_after" and not before.has_year and (before.day.month, before.day.day) == (2, 28):
            raise CitationError("the day after 28 February depends on the year, which is not stated")
        moment.day = before.day + timedelta(days=1 if key == "day_after" else 0)
        moment.has_year = before.has_year
        relation = "after midnight, after" if key == "day_after" else "same day as"
        moment.day_notes += [*before.day_notes, f"the date comes from the order of the lines ({relation} {source})"]

    # ---- the zone

    def _set_zone(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any], line: str) -> None:
        stamp = moment.stamp
        own = "zone" in event
        if stamp.offset is not None:  # also Unix time
            if "offset" in event or (own and fixed_offset(_text(event["zone"], "zone")) != stamp.offset):
                raise CitationError("the line has its own zone")
            moment.offset = stamp.offset
        if stamp.clock_doubt:
            moment.doubt = True
            moment.unknown.append(stamp.clock_doubt)
            return
        if moment.offset is not None:
            return
        is_word = own and stamp.label is not None and _text(event["zone"], "zone").upper() != stamp.label.upper()
        rule = self._offset_rule(moment, event, defaults, stamp.label) if stamp.label and "/" not in stamp.label and not is_word else None
        if rule is not None:
            moment.label, moment.offset = stamp.label, rule
            return
        if not own and (stamp.label or stamp.zone_doubt):
            if "offset" in event:
                raise CitationError(OFFSET_MISUSED)
            if stamp.zone_doubt:
                moment.doubt = True
                moment.unknown.append(stamp.zone_doubt)
            else:
                self._use_label(moment, event, defaults, stamp.label or "")
            return
        settings = event if own else defaults
        if "zone" not in settings:
            if "offset" in event:
                raise CitationError(OFFSET_MISUSED)
            moment.doubt = stamp.beside_zoned or names_another_zone(plain(line), None)
            moment.unknown.append(ZONE_ELSEWHERE if moment.doubt else "no time zone is stated")
            return
        zone = _text(settings["zone"], "zone")
        source = settings.get("zone_source")
        text, checked = self.material.cited(source, "zone_source")
        if not states_zone(text, zone):
            raise CitationError(f"{source} does not state the zone {zone}")
        if not checked:
            moment.notes.append(f"the time zone was {FROM_USER}")
        elsewhere = stamp.beside_zoned or names_another_zone(plain(line), zone)
        if elsewhere and not own:
            moment.doubt = True
            moment.unknown.append(ZONE_ELSEWHERE)
            return
        if own and source != moment.source and (elsewhere or stamp.zone_doubt or (stamp.label or zone).upper() != zone.upper()):
            moment.notes.append(f"the line shows something that looks like another zone; {zone} was given for this event")
        self._use_label(moment, event, defaults, zone)

    def _use_label(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any], label: str) -> None:
        """Set the offset of a zone by its written name, if it is known."""
        fixed = fixed_offset(label)
        if "offset" in event and (fixed is not None or "/" in label):
            raise CitationError(OFFSET_MISUSED)
        if fixed is not None:
            moment.offset = fixed
            return
        moment.label = label
        if "/" in label:
            self._iana(moment, label)
            return
        moment.offset = self._offset_rule(moment, event, defaults, label)
        if moment.offset is None:
            moment.unknown.append(f"the zone label {label} can stand for more than one offset, and none is cited for it")

    def _offset_rule(self, moment: Moment, event: dict[str, Any], defaults: dict[str, Any], label: str) -> timedelta | None:
        """The offset the material states for `label`: cited by the event, or
        set for this file and stated in this file or by the user."""
        if "offset" in event:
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
        text, checked = self.material.cited(source, "the source of the offset")
        if not states_offset(text, label, offset):
            raise CitationError(f"{source} does not state {given} for {label}")
        if not checked:
            moment.notes.append(f"the offset of {label} was {FROM_USER}")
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

    # ---- one event

    def resolve(self, event: dict[str, Any], event_id: str) -> Moment | None:
        source = _text(event.get("source"), f"event {event_id}: source")
        wanted = _text(event["time"], f"event {event_id}: time") if "time" in event else None
        pasted = _text(event["text"], f"event {event_id}: text") if "text" in event else None
        try:
            _check_pairs(event)
            name, number = split_source(source)
            line = pasted if pasted is not None else self.material.line(name, number)
            stamp = choose_stamp(plain(line), wanted)
            moment = Moment(event_id, f"{name}:{number}", name, number, stamp)
            if pasted is not None:
                moment.notes.append("pasted text, not checked against a file")
            if stamp.approximate:
                moment.notes.append("the time is approximate in the source")
            defaults = self.files.get(name, {})
            self._set_day(moment, event, defaults, plain(line))
            self._set_zone(moment, event, defaults, plain(line))
        except CitationError as exc:
            self.problems.append(f"event {event_id} ({source}): {exc}")
            return None
        if not moment.has_year and moment.offset and moment.day is not None and (moment.day.month, moment.day.day) in LEAP_EDGE:
            moment.unknown.append("the UTC date depends on whether the year has a 29 February, and no year is stated")
            moment.day, moment.shows_a_day = None, True
        self._check_order(moment, "day_after" in event or "same_day_as" in event)
        self.resolved.setdefault((moment.file, moment.line), moment)
        return moment

    def _check_order(self, moment: Moment, by_order: bool) -> None:
        """Times that run backwards under a date that is not on their line: far
        back looks like the next day, a little back is only out of order. Each
        event is compared with the latest clock above it in the file, exactly
        when the zones allow it and by the clocks as written when not."""
        wall, before = moment.wall, self.latest.get(moment.file)
        if wall is None:
            return
        above = None if before is None else before.wall
        if before is None or above is None:
            self.latest[moment.file] = moment
            return
        if before.has_year != moment.has_year:
            wall, above = wall.replace(year=2000), above.replace(year=2000)
        delta = difference(before, moment)[0]
        exact = delta is not None
        back = above - wall if delta is None else -delta
        unclear = moment.doubt or (moment.label is not None and moment.offset is None)  # its UTC time is unknown anyway
        stated_between = before.line < moment.day_line < moment.line
        dated = moment.stamp.unix or moment.stamp.day is not None or by_order or moment.day_line == moment.line
        if back <= timedelta(0) or stated_between or (dated and wall.date() < above.date()):
            self.latest[moment.file] = moment
            self.past_midnight.discard(moment.file)
        elif dated:
            return  # a look back ("2026-11-03 00:05 the job had run") moves nothing
        elif back > timedelta(hours=NEXT_DAY_HOURS if exact else OTHER_ZONE_HOURS) and not moment.day_from_user and (exact or not unclear):
            how = "but would be long before it" if exact else "in another or an unclear zone, with a clock far behind it"
            self._may_be_next_day(moment, before, how)
            self.past_midnight.add(moment.file)
        elif back > timedelta(hours=NEXT_DAY_HOURS) or (not exact and moment.file in self.past_midnight):
            zones = "" if exact else ", which is in another or an unclear zone"
            moment.day_notes.append(f"the clock is far behind {before.source} above it{zones}: it may be the next day")
            self.past_midnight.add(moment.file)
        elif exact:
            moment.notes.append(f"earlier than {before.source} above it: out of order, or the next day")
        else:
            self.latest[moment.file] = moment  # the zones can explain it

    def _may_be_next_day(self, moment: Moment, before: Moment, how: str) -> None:
        self.problems.append(
            f"event {moment.id} ({moment.source}): {moment.stamp.text} comes after {before.stamp.text} ({before.source}) "
            f"{how}; if it is the next day, give day_after, same_day_as or its own date"
        )
        moment.unknown.append("the date may be a later day")
        moment.day, moment.shows_a_day = None, True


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


def _crosses_leap_day(first: datetime, second: datetime) -> bool:
    return min(first, second) < datetime(2000, 2, 29) <= max(first, second)


def difference(a: Moment, b: Moment) -> tuple[timedelta | None, list[str], str]:
    """(b - a, what to confirm, why it is unknown)."""
    notes = [*a.confirm, *b.confirm]
    if a.doubt or b.doubt:
        return None, [], "the clock or the zone of at least one of the two times cannot be read"
    if a.utc is not None and b.utc is not None:
        if a.has_year != b.has_year:
            return None, [], "only one of the two times has a year"
        if not a.has_year and _crosses_leap_day(a.utc, b.utc):
            return None, [], "it depends on whether the year has a 29 February, and no year is stated"
        return b.utc - a.utc, notes, ""
    if a.stamp.unix or b.stamp.unix or a.file != b.file:
        return None, [], "the zone or date of at least one of the two times is unknown"
    shift = timedelta(0)
    if a.offset is not None and b.offset is not None:
        shift = a.offset - b.offset
    elif a.offset is not None or b.offset is not None:
        return None, [], "only one of the two times has a known zone"
    elif (a.label or "").upper() != (b.label or "").upper():
        return None, [], "the two times have different zone labels, without offsets"
    else:
        notes = [SAME_ZONE, *notes]
    if a.local is not None and b.local is not None and a.has_year == b.has_year:
        if not a.has_year and _crosses_leap_day(a.local, b.local):
            return None, [], "it depends on whether the year has a 29 February, and no year is stated"
        return b.local - a.local + shift, notes, ""
    if a.day is None and b.day is None and not a.shows_a_day and not b.shows_a_day and b.line > a.line:
        delta = timedelta(seconds=b.stamp.seconds - a.stamp.seconds) + shift
        if delta >= timedelta(0):
            return delta, [SAME_DAY, *notes], ""
    return None, [], "the date of at least one of the two times is unknown"


EARLY = {
    "time_to_detect": "detected is before started. An alert can come before users notice; then there is no time to detect. Otherwise check the marks",
    "time_to_mitigate": "mitigated is before detected. Impact can end before anyone notices; then there is no time to mitigate. Otherwise check the marks",
}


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
        delta, notes, reason = difference(a, b)
        if delta is None:
            entry["reason"] = reason
        elif delta < timedelta(0):
            entry["reason"] = EARLY.get(name, f"{end} is before {start}")
            if name not in EARLY:
                problems.append(f"marks: {end} is before {start}; check both")
        elif order_bad and end != "detected":
            entry["reason"] = "resolved is before mitigated"
        else:
            seconds = int(delta.total_seconds())
            entry["text"] = duration_text(seconds, a.stamp.has_seconds and b.stamp.has_seconds)
            entry["seconds"] = seconds
            if notes:
                entry["confirm"] = list(dict.fromkeys(notes))
    return result


def gaps(moments: list[Moment], marks: dict[str, Moment | None], failed: int) -> dict[str, Any]:
    """Stretches of GAP_MINUTES or more between two listed events, from the
    first of started and detected to mitigated. Events are compared only when
    difference() can: all in UTC, or one file with one unknown zone."""
    total = len(moments) + failed
    mitigated = marks["mitigated"]
    frames: dict[tuple[Any, ...], list[tuple[datetime, Moment]]] = {}
    for moment in moments:
        if moment.utc is not None:
            frames.setdefault(("utc", moment.has_year), []).append((moment.utc, moment))
        elif moment.local is not None and moment.offset is None and not moment.doubt:
            frames.setdefault((moment.file, (moment.label or "").upper(), moment.has_year), []).append((moment.local, moment))
        elif moment.day is None and not moment.doubt and not moment.shows_a_day and not moment.stamp.unix:
            when = datetime(2000, 1, 1) + timedelta(seconds=moment.stamp.seconds)
            frames.setdefault((moment.file, (moment.label or "").upper(), moment.offset, "no date"), []).append((when, moment))
    if mitigated is not None:
        frames = {key: group for key, group in frames.items() if any(m is mitigated for _, m in group)}
    found: list[dict[str, Any]] = []
    for group in frames.values():
        group.sort(key=lambda item: item[0])
        times = {id(moment): when for when, moment in group}
        first = min((times[id(m)] for m in (marks["started"], marks["detected"]) if m is not None and id(m) in times), default=None)
        last = times.get(id(mitigated)) if mitigated is not None else None
        for (when_a, a), (when_b, b) in zip(group, group[1:]):
            if (first is not None and when_a < first) or (last is not None and when_b > last):
                continue
            delta, notes, _ = difference(a, b)
            if delta is None or not timedelta(minutes=GAP_MINUTES) <= delta < timedelta(days=180):
                continue
            entry: dict[str, Any] = {
                "from": a.source,
                "to": b.source,
                "text": duration_text(int(delta.total_seconds()), a.stamp.has_seconds and b.stamp.has_seconds),
                "events_that_cannot_be_placed": total - len(group),
            }
            if notes:
                entry["confirm"] = list(dict.fromkeys(notes))
            found.append(entry)
    result: dict[str, Any] = {"found": found}
    remarks: list[str] = []
    if mitigated is None:
        remarks.append("no usable mitigated mark, so gaps after mitigation may be listed")
    elif mitigated.utc is None and not frames:
        remarks.append("the mitigated event cannot be compared with the others, so no gap could be looked for")
    if failed:
        remarks.append(f"{failed} event(s) with a problem are not part of this check; a gap may be one of them")
    if remarks:
        result["note"] = "; ".join(remarks)
    return result


# ---------------------------------------------------------------- error budget


SLO_KEYS = frozenset(
    {"target", "target_source", "window", "window_source", "source", "failed_share", "failed_share_source"}
)


def _percent(material: Material, value: object, source: object, what: str, notes: list[str]) -> Decimal:
    given = PERCENT_RE.fullmatch(_text(value, what))
    if not given:
        raise CitationError(f"{what} must be a percentage such as 99.9%")
    text, checked = material.cited(source, f"the source of {what}")
    number = Decimal(given.group(1))
    if number not in [Decimal(found) for found in PERCENT_RE.findall(text)]:
        raise CitationError(f"{source} does not state {what} {value}")
    if not checked:
        notes.append(f"the {what.replace('_', ' ')} was {FROM_USER}")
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


def _failed_share(material: Material, slo: dict[str, Any], notes: list[str]) -> Decimal:
    source = slo.get("failed_share_source", slo.get("source"))
    if str(slo["failed_share"]).strip().lower() != "all":
        share = _percent(material, slo["failed_share"], source, "failed_share", notes)
        if not 0 < share <= 100:
            raise CitationError("failed_share must be above 0% and at most 100%")
        return share
    text, checked = material.cited(source, "the source of failed_share")
    if not ALL_FAILED_RE.search(text) or NOT_ALL_RE.search(text) or any(Decimal(n) != 100 for n in PERCENT_RE.findall(text)):
        raise CitationError(f"{source} does not plainly say that all requests failed")
    notes.append("read as: every request failed during the whole impact")
    if not checked:
        notes.append(f"the failed share was {FROM_USER}")
    return Decimal(100)


def error_budget(material: Material, slo: dict[str, Any], impact: dict[str, Any], problems: list[str]) -> dict[str, Any]:
    """The budget of the stated SLO and the share this incident used. Used is
    an estimate: impact duration x failed share, as if traffic were even."""
    notes: list[str] = []
    missing = [key for key in ("target", "window") if key not in slo]
    if missing:
        return {"budget": UNKNOWN, "used": UNKNOWN, "reason": f"the material gives no SLO {' and no '.join(missing)}"}
    try:
        target = _percent(material, slo["target"], slo.get("target_source", slo.get("source")), "target", notes)
        if not 0 < target < 100:
            raise CitationError("the SLO target must be between 0% and 100%")
        window = _window(_text(slo["window"], "window"))
        if not window:
            raise CitationError("the SLO window needs a number of days, weeks or hours")
        source = slo.get("window_source", slo.get("source"))
        text, checked = material.cited(source, "the source of window")
        if window not in [_window(match.group(0)) for match in WINDOW_RE.finditer(text)]:
            raise CitationError(f"{source} does not state the window {slo['window']}")
        if not checked:
            notes.append(f"the window was {FROM_USER}")
    except CitationError as exc:
        problems.append(f"slo: {exc}")
        return {"budget": UNKNOWN, "used": UNKNOWN, "reason": str(exc)}
    budget = window * (100 - target) / 100
    result: dict[str, Any] = {"budget": f"{_round(budget)} min", "used": UNKNOWN}
    if "failed_share" not in slo:
        result["reason"] = "the material does not give the share of requests that failed over the impact"
    else:
        try:
            share = _failed_share(material, slo, notes)
        except CitationError as exc:
            problems.append(f"slo: {exc}")
            result["reason"] = str(exc)
        else:
            if "seconds" in impact:
                minutes = Decimal(impact["seconds"]) / 60 * share / 100
                result["used"] = f"{_round(minutes / budget * 100)}% ({_round(minutes)} of {_round(budget)} min)"
                notes = ["an estimate that assumes even traffic", *notes, *impact.get("confirm", [])]
            else:
                result["reason"] = "the impact duration is unknown"
    if notes:
        result["confirm"] = list(dict.fromkeys(notes))
    return result


# ---------------------------------------------------------------- main


def analyse(data: object, root: Path) -> dict[str, Any]:
    top = _settings(data, "the input", frozenset({"files", "events", "marks", "slo"}))
    material = Material(root)
    files_in = top.get("files", {})
    if not isinstance(files_in, dict):
        raise InputError("files must be an object keyed by path")
    files = {normal_name(name): _settings(value, f"files {name}", FILE_KEYS) for name, value in files_in.items()}
    values = top.get("events")
    if not isinstance(values, list) or not values:
        raise InputError("events must be a non-empty list")
    events: list[tuple[tuple[str, int], int, str, dict[str, Any]]] = []
    ids: set[str] = set()
    for number, value in enumerate(values):
        event = _settings(value, f"events[{number}]", EVENT_KEYS)
        event_id = _text(event.get("id"), f"events[{number}]: id")
        if event_id in ids:
            raise InputError(f"two events have the id {event_id!r}")
        ids.add(event_id)
        source = SOURCE_RE.match(_text(event.get("source"), f"event {event_id}: source"))
        events.append(((normal_name(source.group(1)), int(source.group(2))) if source else ("", 0), number, event_id, event))

    marks_in = _settings(top.get("marks"), "marks", frozenset(MARKS))
    for mark, wanted in marks_in.items():
        if not isinstance(wanted, str) or wanted not in ids:
            raise InputError(f"marks: {mark} must be the id of an event, not {wanted!r}")

    times = Times(material, files)
    for name, settings in files.items():
        try:
            _check_pairs(settings)
        except CitationError as exc:
            times.problems.append(f"files {name}: {exc}")
        if all(where[0] != name for where, _, _, _ in events):
            times.problems.append(f"files {name}: no event cites this file; is the name right?")
    moments: list[Moment] = []
    for _, _, event_id, event in sorted(events, key=lambda item: item[:2]):
        moment = times.resolve(event, event_id)
        if moment is not None:
            moments.append(moment)
    by_id = {moment.id: moment for moment in moments}
    marks = {mark: by_id.get(marks_in.get(mark, "")) for mark in MARKS}
    spans = durations(marks, times.problems)

    known = sorted((m for m in moments if m.utc is not None), key=lambda m: (not m.has_year, m.utc or datetime.min))
    rest = [m for m in moments if m.utc is None]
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
        "gaps": gaps(moments, marks, len(events) - len(moments)),
        "error_budget": budget,
    }


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"the key {key!r} is given twice, so one of the two would be lost")
        result[key] = value
    return result


def main() -> int:
    if len(sys.argv) > 1 or sys.stdin.isatty():
        print(__doc__, file=sys.stderr)
        return 1
    try:
        result = analyse(json.load(sys.stdin, object_pairs_hook=_no_duplicates), Path.cwd())
    except (ValueError, RecursionError) as exc:  # InputError and bad JSON
        print(f"incident_times: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
