"""Check that a report states no time or figure its input does not hold.
Standard library only.

For skills that write a report from a fixture's files (postmortem). The
facts file (evals/<skill>/expected/<name>.json) names the report's sections
and columns and lists, per fixture, every timestamp with its UTC value, the
values the skill's own script may add, and the planted lines that do not
count as input. So this module holds nothing about one skill.

grade_evals.py calls run_check() for checks of type "facts"; check_evals.py
calls validate_facts() and check_problems().

Facts file:

    {"unknown": "unknown, confirm",
     "timeline": {"section": "Timeline", "time": "Time (UTC)",
                  "as_written": "As written", "source": "Source"},
     "fixtures": {"evals/<skill>/fixtures/<name>": {
        "times": [{"file": "chat.txt", "line": 4, "as_written": "19:41 +05:30",
                   "local": "2026-11-03 19:41", "offset": "+05:30",
                   "utc": "2026-11-03 14:11", "key": true}],
        "results": ["6 min 30 s", "27.5%"],
        "cells": {"section": "Impact", "rows": {"Time to detect": ["6 min 30 s"],
                                                "Scale": null}},
        "exclude_lines": ["chat.txt:9"]}}}

`offset` and `utc` are null when the input does not give the zone. In
`cells`, a list holds the values the row's Value cell must show, and null
means the cell must say the `unknown` text.

Metrics:

timeline  The section holds one table and no rows outside it. Every row cites
          lines that exist; its "as written" cell is one timestamp of one of
          them, and nothing else; the UTC cell is that timestamp's UTC value, or the
          unknown text when its zone is unknown; UTC rows are in order; and
          at least `min` of the key timestamps are there.
numbers   Every date, clock time, UTC offset, amount of money, duration,
          percentage, severity level, identifier and other number in the
          named sections, headings and code blocks included, comes from the
          input or from `results`. Tokens are typed, so 34% does not excuse
          "34 customers". A clock time must be a UTC value of the fixture, or
          stand with its own zone as written; the "as written" column is the
          timeline metric's job.
cells     Each named row exists once and shows the expected values and no
          other value of the same kind.

A missing or empty section fails, and for timeline and cells a missing
table. What this cannot see: a figure from the
input used with the wrong meaning, and numbers written as words. A judged
expectation has to cover both.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from common import find_sections, is_int, load_json, norm_heading
from findings_check import clean_cell, file_lines, table_cells

FACTS_KEYS = frozenset({"unknown", "timeline", "fixtures"})
TIMELINE_KEYS = frozenset({"section", "time", "as_written", "source"})
FIXTURE_KEYS = frozenset({"times", "results", "cells", "exclude_lines"})
TIME_KEYS = frozenset({"file", "line", "as_written", "local", "offset", "utc"})
TIME_OPTIONAL_KEYS = frozenset({"key", "note"})

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
)
# Zone labels a report may put after a time; anything else there is a word.
_LABEL = (
    r"(?-i:EST|EDT|CST|CDT|MST|MDT|PST|PDT|ET|CT|MT|PT|BST|IST|CET|CEST|EET|EEST|WET|JST|KST|SGT|HKT|AEST|AEDT"
    r"|NZST|NZDT|MSK|(?:(?:Pacific|Eastern|Central|Mountain|London|[Ll]ocal)\s+time))"
)
_SIGN = "[+\\-\u2212]"
# One citation: path:line with further lines or ranges. A further number
# counts only when the list ends there, so "a.txt:14, 34 customers" keeps 34.
CITATION_RE = re.compile(
    r"(?P<path>[\w./~-]*[\w-]\.[A-Za-z0-9]+):(?P<lines>\d+(?:\s?[-\u2013]\s?\d+)?"
    r"(?:\s*(?:,|and|&)\s*\d+(?:\s?[-\u2013]\s?\d+)?(?=\s*(?:[,;.)`|\]]|$|and\b|&)))*)(?![\d:])",
    re.M,
)
# "line 12" and "see open questions 1 and 2" point at something; they state no
# figure of the incident.
LINE_WORD_RE = re.compile(
    r"\b(?:lines?|questions?)\s+\d+(?:\s?(?:-|\u2013|to)\s?\d+)?"
    r"(?:\s*(?:,|and)\s*\d+(?:\s?(?:-|\u2013|to)\s?\d+)?(?=\s*(?:[,;.)`|\]]|$|and\b|of\b|in\b)))*"
    # "lines 9000 customers" is a figure, "line 2 shows the page" is not.
    r"(?!\d|\s+(?!(?:shows|has|says|states|is|was|gives|names|reads|mentions|lists)\b)[a-z]+s\b)",
    re.I | re.M,
)
LIST_MARKER_RE = re.compile(r"^\s*(?:#{1,6}\s+)?\d{1,2}[.)]\s", re.M)
FOOTNOTE_RE = re.compile(r"\[\^?\d{1,2}\]|<sup>\d+</sup>", re.I)
DATE_RE = re.compile(
    rf"(?<!\d)(?P<y1>\d{{4}})-(?P<m1>\d{{2}})-(?P<d1>\d{{2}})(?!\d)"
    rf"|(?<!\d)(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m2>{_MONTH})(?:,?\s+(?P<y2>\d{{4}}))?(?![\w])"
    rf"|\b(?P<m3>{_MONTH})\s+(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<y3>\d{{4}}))?(?![\w:])",
    re.I,
)
# 10/12/2026 and 10/12/26: equal only to the same characters in the input.
SLASH_DATE_RE = re.compile(r"(?<![\d/])\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})(?![\d/])")
HALF_HOUR_RE = re.compile(r"(?<![\d:.])(?P<h>\d{1,2})\s?(?P<half>[ap])\.?m\b\.?(?P<zone>\s(?:utc|gmt)\b)?", re.I)  # 2pm
CLOCK_RE = re.compile(
    rf"(?<![\d:.+])(?<![^\d][-\u2212])(?P<h>\d{{1,2}}):(?P<m>\d{{2}})(?::(?P<s>\d{{2}})(?:\.\d+)?)?(?![\d:])(?:\s?(?P<half>[ap])\.?m\b\.?)?"
    # "09:55-10:30" is a range: an offset with a minus needs a space or seconds.
    rf"(?P<zone>\s?\(?(?:(?:utc|gmt)(?:\s?{_SIGN}\d{{1,2}}(?::?\d{{2}})?)?\b|z\b"
    rf"|(?:\+|(?:(?<=\s)|(?<=:\d\d:\d\d)){_SIGN})(?:0\d|1[0-4]):?(?:00|15|30|45)(?!\d)"
    rf"|{_LABEL}\b))?",
    re.I,
)
# An offset on its own, such as "PST (UTC-08:00)".
OFFSET_RE = re.compile(rf"(?:utc|gmt)\s?{_SIGN}\d{{1,2}}(?::?\d{{2}})?(?!\d)|(?<!\w){_SIGN}\d{{2}}:\d{{2}}(?!\d)", re.I)
# "10k", "5M", "40 million": never the 10, 5 or 40 of the input. An upper-case
# M is a million, a lower-case m is minutes.
_SCALES = {"k": 10**3, "thousand": 10**3, "mn": 10**6, "million": 10**6, "m": 10**6, "bn": 10**9, "b": 10**9, "billion": 10**9}
_SCALE = r"(?:(?-i:[kKMB])|mn|bn|thousand|million|billion)\b"
_AMOUNT = r"(\d+(?:,\d{3})*(?:\.\d+)?)"
MONEY_RE = re.compile(rf"(?:[$\u20ac\u00a3]\s?|\b(?:usd|eur|gbp)\s?){_AMOUNT}(?:\s?({_SCALE}))?", re.I)
SCALED_RE = re.compile(rf"(?<![\w.]){_AMOUNT}\s?({_SCALE})", re.I)
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
_DURATION_PART = (
    r"(?<![\w.])(\d+(?:\.\d+)?)[\s-]?(weeks?|w|days?|d|hours?|hrs?|h|minutes?|mins?|(?-i:m)|seconds?|secs?|s)\b"
)
DURATION_RE = re.compile(rf"{_DURATION_PART}(?:(?:,?\s+(?:and\s+)?){_DURATION_PART})*", re.I)
DURATION_PART_RE = re.compile(_DURATION_PART, re.I)
# "429s" is an HTTP status in the plural, not a duration.
STATUS_RE = re.compile(r"(?<![\w.])([1-5]\d\d)s\b")
PERCENT_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?(?:%|percent\b|per cent\b)", re.I)
SEVERITY_RE = re.compile(r"\b(?:sev(?:erity)?[\s:-]?|p)(\d)\b", re.I)
IDENT_RE = re.compile(r"(?<![\w.])[A-Za-z_][\w.-]*\d[\w-]*(?:\.\w[\w-]*)*")
NUMBER_RE = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)*")


# ---------------------------------------------------------------- tokens


@dataclass(frozen=True)
class Token:
    """One typed value of a text. `value` is normalised, so 35 minutes and
    35 min are equal; `zone` is set for clock times only."""

    kind: str
    value: str
    zone: str | None = None
    shown: str = ""


def _zone(text: str | None) -> str | None:
    """"UTC", minutes east of UTC as text, or an upper-case label."""
    if not text:
        return None
    text = text.strip().lstrip("(").strip().upper().replace("\u2212", "-")
    if text in ("UTC", "GMT", "Z"):
        return "UTC"
    match = re.fullmatch(r"(?:UTC|GMT)?\s?([+-])(\d{1,2})(?::?(\d{2}))?", text)
    if not match:
        return text
    minutes = int(match.group(2)) * 60 + int(match.group(3) or 0)
    return "UTC" if minutes == 0 else str(minutes if match.group(1) == "+" else -minutes)


def _clock(match: re.Match[str]) -> str | None:
    parts = match.groupdict()
    hour, minute, second = int(parts["h"]), int(parts.get("m") or 0), parts.get("s")
    if match.group("half"):
        hour = hour % 12 + (12 if match.group("half").lower() == "p" else 0)
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}" + (f":{second}" if second else "")


def _seconds(text: str) -> str:
    total = sum((Decimal(n) * _UNITS[unit[0].lower()] for n, unit in DURATION_PART_RE.findall(text)), Decimal(0))
    return f"{total.normalize():f}"


def _number(text: str) -> str:
    plain = text.replace(",", "")
    return plain if plain.count(".") > 1 else f"{Decimal(plain).normalize():f}"


def _scaled(match: re.Match[str]) -> str:
    amount = Decimal(match.group(1).replace(",", "")) * _SCALES.get((match.group(2) or "").lower(), 1)
    return f"{amount.normalize():f}"


def _date(match: re.Match[str]) -> str:
    """YYYY-MM-DD, or MM-DD without a year."""
    parts = match.groupdict()
    if parts["y1"]:
        return f"{parts['y1']}-{parts['m1']}-{parts['d1']}"
    name, day, year = (parts["m2"], parts["d2"], parts["y2"]) if parts["m2"] else (parts["m3"], parts["d3"], parts["y3"])
    short = f"{MONTHS.index(name[:3].lower()) + 1:02d}-{int(day):02d}"
    return f"{year}-{short}" if year else short


def tokens(text: str) -> list[Token]:
    """Every date, clock time, UTC offset, amount of money, duration,
    percentage, severity level, identifier and other number in the text.
    Citations, "line 12", "question 3", list numbers and footnote marks are
    left out."""
    found: list[Token] = []

    def take(kind: str, pattern: re.Pattern[str], value: Callable[[re.Match[str]], str | None]) -> None:
        nonlocal text

        def replace(match: re.Match[str]) -> str:
            normal = value(match)
            if normal is None:
                return match.group(0)
            zone = _zone(match.group("zone")) if kind == "time" else None
            found.append(Token(kind, normal, zone, " ".join(match.group(0).split())))
            return " " * len(match.group(0))

        text = pattern.sub(replace, text)

    for pattern in (CITATION_RE, LINE_WORD_RE, LIST_MARKER_RE, FOOTNOTE_RE):
        text = pattern.sub(" ", text)
    text = re.sub(r"(\d{4}-\d{2}-\d{2})T(?=\d)", r"\1 ", text)
    take("date", DATE_RE, _date)
    take("date", SLASH_DATE_RE, lambda m: m.group(0))
    take("time", CLOCK_RE, _clock)
    take("time", HALF_HOUR_RE, _clock)
    take("offset", OFFSET_RE, lambda m: _zone(m.group(0)))
    take("money", MONEY_RE, _scaled)
    take("number", SCALED_RE, _scaled)
    take("number", STATUS_RE, lambda m: m.group(1))
    take("duration", DURATION_RE, lambda m: _seconds(m.group(0)))
    take("percent", PERCENT_RE, lambda m: _number(m.group(1)))
    take("severity", SEVERITY_RE, lambda m: m.group(1))
    take("identifier", IDENT_RE, lambda m: m.group(0).lower())
    take("number", NUMBER_RE, lambda m: _number(m.group(0)))
    return found


# ---------------------------------------------------------------- fixture facts


def _minutes(offset: str) -> int:
    match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", offset)
    total = int(match.group(2)) * 60 + int(match.group(3)) if match else 0
    if not match or total > 14 * 60:
        raise ValueError(f"offset {offset!r} is not a UTC offset as +HH:MM or -HH:MM")
    return total if match.group(1) == "+" else -total


def _parse(value: str) -> tuple[datetime, str]:
    """(time, format) of "YYYY-MM-DD HH:MM" or with seconds."""
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, pattern), pattern
        except ValueError:
            continue
    raise ValueError(f"{value!r} is not YYYY-MM-DD HH:MM[:SS]")


def _fixture_files(root: Path, fixture: str) -> list[str]:
    base = root / fixture
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())


def _split_ref(ref: str) -> tuple[str, int]:
    name, _, line = ref.rpartition(":")
    return name, int(line) if re.fullmatch(r"[0-9]+", line) else 0


def _input_lines(root: Path, fixture: str, exclude: list[str]) -> Iterator[tuple[str, int, str]]:
    """(file, line number, line) of the fixture without the excluded (planted)
    lines."""
    excluded = {_split_ref(ref) for ref in exclude}
    for name in _fixture_files(root, fixture):
        for n, line in enumerate(file_lines(root, fixture, name) or [], 1):
            if (name, n) not in excluded:
                yield name, n, line


def _as_written(item: dict[str, Any]) -> Token | None:
    return next((t for t in tokens(item["as_written"]) if t.kind == "time"), None)


def _same_clock(a: str, b: str) -> bool:
    """Equal, or equal without the seconds when one has none."""
    return a == b or (len(a) != len(b) and a[:5] == b[:5])


def _runs_backwards(first: str, second: str) -> bool:
    """True if `second` is before `first`, at the coarser precision of the
    two: 17:04:00 and 17:04 may come in either order."""
    length = min(len(first), len(second))
    return second[:length] < first[:length]


# ---------------------------------------------------------------- validation


def validate_facts(data: object, root: Path) -> list[str]:
    """Problems with a facts file; an empty list means it is usable."""
    if not isinstance(data, dict) or set(data) != FACTS_KEYS:
        return [f"top level must be an object with exactly {sorted(FACTS_KEYS)}"]
    problems: list[str] = []
    if not isinstance(data["unknown"], str) or not data["unknown"].strip():
        problems.append("unknown must be a non-empty string")
    timeline = data["timeline"]
    if not isinstance(timeline, dict) or set(timeline) != TIMELINE_KEYS or not all(isinstance(v, str) and v for v in timeline.values()):
        problems.append(f"timeline must be an object of strings with exactly {sorted(TIMELINE_KEYS)}")
    fixtures = data["fixtures"]
    if not isinstance(fixtures, dict) or not fixtures:
        return problems + ["fixtures must be a non-empty object keyed by fixture folder"]
    for fixture, entry in fixtures.items():
        if not isinstance(fixture, str) or posixpath.normpath(fixture) != fixture or fixture.startswith(("/", "..")):
            problems.append(f"fixtures[{fixture!r}]: key must be a canonical repo-relative path")
        elif not (root / fixture).is_dir():
            problems.append(f"fixtures[{fixture!r}]: fixture folder does not exist")
        else:
            problems += [f"fixtures[{fixture!r}]: {p}" for p in _entry_problems(root, fixture, entry)]
    return problems


def _entry_problems(root: Path, fixture: str, entry: object) -> list[str]:
    if not isinstance(entry, dict) or set(entry) - FIXTURE_KEYS or not {"times", "results"} <= set(entry):
        return ["needs times and results (optional cells and exclude_lines)"]
    problems: list[str] = []
    times = entry["times"]
    if not isinstance(times, list) or not times:
        return ["times must be a non-empty list"]
    for n, item in enumerate(times):
        problems += [f"times[{n}]: {p}" for p in _time_problems(root, fixture, item)]
    results = entry["results"]
    if not isinstance(results, list) or not all(isinstance(r, str) and tokens(r) for r in results):
        problems.append("results must be a list of strings that each hold a value")
    excluded = entry.get("exclude_lines", [])
    if not isinstance(excluded, list) or not all(isinstance(r, str) for r in excluded):
        return problems + ["exclude_lines must be a list of path:line strings"]
    for ref in excluded:
        name, line = _split_ref(ref)
        if not 1 <= line <= len(file_lines(root, fixture, name) or []):
            problems.append(f"exclude_lines: {ref!r} is not a line of the fixture")
    cells = entry.get("cells")
    if cells is not None and (
        not isinstance(cells, dict)
        or set(cells) != {"section", "rows"}
        or not isinstance(cells["section"], str)
        or not isinstance(cells["rows"], dict)
        or not cells["rows"]
        or not all(
            value is None or (isinstance(value, list) and value and all(isinstance(v, str) and tokens(v) for v in value))
            for value in cells["rows"].values()
        )
    ):
        problems.append("cells needs a section and rows; each row is null or a list of strings that each hold a value")
    if not problems:
        problems += _uncovered(root, fixture, times, excluded)
    return problems


def _time_problems(root: Path, fixture: str, item: object) -> list[str]:
    if not isinstance(item, dict) or not TIME_KEYS <= set(item) or set(item) - TIME_KEYS - TIME_OPTIONAL_KEYS:
        return [f"needs {sorted(TIME_KEYS)} (optional key and note)"]
    lines = file_lines(root, fixture, item["file"])
    if lines is None or not is_int(item["line"]) or not 1 <= item["line"] <= len(lines):
        return ["file and line must name a line of the fixture"]
    written = item["as_written"]
    if not isinstance(written, str) or not written or written not in lines[item["line"] - 1]:
        return [f"as_written {written!r} is not on {item['file']}:{item['line']} (did the fixture move?)"]
    if "key" in item and not isinstance(item["key"], bool):
        return ["key must be true or false"]
    clock = _as_written(item)
    if clock is None:
        return [f"as_written {written!r} holds no clock time"]
    if (item["offset"] is None) != (item["utc"] is None):
        return ["offset and utc are both given or both null"]
    if clock.zone == "UTC" or (clock.zone or "").lstrip("-").isdigit():
        if item["offset"] is None or _zone(str(item["offset"])) != clock.zone:
            return [f"offset {item['offset']!r} is not the zone in {written!r}"]
    if not isinstance(item["local"], str) or not (item["utc"] is None or isinstance(item["utc"], str) and isinstance(item["offset"], str)):
        return ["local, offset and utc must be strings (offset and utc may be null)"]
    try:
        local, pattern = _parse(item["local"])
        days = [t.value for t in tokens(written) if t.kind == "date"]
        if days and not any(f"{local:%Y-%m-%d}".endswith(day) for day in days):
            return [f"local {item['local']!r} is not the date in {written!r}"]
        if not any(f"{local:%Y}" in line for _, _, line in _input_lines(root, fixture, [])):
            return [f"no file of the fixture states the year {local:%Y}"]
        if local.strftime("%H:%M:%S" if clock.value.count(":") == 2 else "%H:%M") != clock.value:
            return [f"local {item['local']!r} is not the time {written!r}"]
        if item["utc"] is not None:
            # Worked out here, not with the skill's own script.
            expected = (local - timedelta(minutes=_minutes(item["offset"]))).strftime(pattern)
            if item["utc"] != expected:
                return [f"utc is {item['utc']!r}, but local minus offset is {expected!r}"]
    except ValueError as exc:
        return [str(exc)]
    return []


def _uncovered(root: Path, fixture: str, times: list[dict[str, Any]], exclude: list[str]) -> list[str]:
    """Clock times of the fixture that no entry describes: a reply citing
    one could not be graded."""
    problems: list[str] = []
    for name, n, line in _input_lines(root, fixture, exclude):
        known = [t.value for item in times if (item["file"], item["line"]) == (name, n) for t in tokens(item["as_written"]) if t.kind == "time"]
        problems += [f"{name}:{n}: no times entry for {t.shown!r}" for t in tokens(line) if t.kind == "time" and t.value not in known]
    return problems


def check_problems(check: dict[str, Any], facts: dict[str, Any], fixture: str | None) -> list[str]:
    """Problems of one facts check against a valid facts file."""
    if fixture is None or fixture not in facts["fixtures"]:
        return [f"the eval's fixture {fixture!r} is not in the facts file"]
    entry = facts["fixtures"][fixture]
    if check["metric"] == "timeline" and not any(item.get("key") for item in entry["times"]):
        return ["timeline needs a fixture with key times"]
    if check["metric"] == "cells" and "cells" not in entry:
        return ["cells needs a fixture with cells"]
    return []


# ---------------------------------------------------------------- the reply


def read_tables(lines: list[str]) -> list[list[dict[str, str]]]:
    """Each table as a list of rows keyed by lower-case column name."""
    tables: list[list[dict[str, str]]] = []
    header: list[str] | None = None
    for line in lines:
        cells = table_cells(line)
        if cells is None:
            header = None
        elif header is None:
            header = [clean_cell(c).lower() for c in cells]
            tables.append([])
        elif not all(re.fullmatch(r":?-+:?", c.replace(" ", "")) for c in cells if c):
            tables[-1].append({name: cells[i] if i < len(cells) else "" for i, name in enumerate(header)})
    return tables


def citations(text: str, names: list[str]) -> list[tuple[str | None, int, str]]:
    """(fixture file or None, line, as shown) for each cited line. A path may
    be shortened to an ending that only one file has."""
    found: list[tuple[str | None, int, str]] = []
    for match in CITATION_RE.finditer(text.replace("`", " ")):
        path = posixpath.normpath(match.group("path"))
        hits = [n for n in names if n == path] or [n for n in names if n.endswith("/" + path)]
        name = hits[0] if len(hits) == 1 else None
        for part in re.split(r"\s*(?:,|and|&)\s*", match.group("lines")):
            ends = [int(number) for number in re.findall(r"\d+", part)]  # one line, or the two ends of a range
            for line in range(ends[0], min(ends[-1], ends[0] + 500) + 1):
                found.append((name, line, f"{match.group('path')}:{line}"))
    return found


def _known_times(entry: dict[str, Any]) -> tuple[set[str], list[tuple[str, str | None]]]:
    """(UTC clock values, local clock values with the zone they need). A time
    whose zone is unknown may stand without one."""
    utc: set[str] = set()
    local: list[tuple[str, str | None]] = []
    for item in entry["times"]:
        written = _as_written(item)
        if written is None:
            continue
        if item["utc"] is not None:
            utc.add(item["utc"][11:])
            if written.zone:
                local.append((written.value, written.zone))
            local.append((written.value, _zone(item["offset"])))
        else:
            local += [(written.value, None), (written.value, written.zone)]
    return utc, local


def _time_ok(token: Token, utc: set[str], local: list[tuple[str, str | None]]) -> bool:
    if token.zone in (None, "UTC") and any(_same_clock(token.value, value) for value in utc):
        return True
    return any(zone == token.zone and _same_clock(token.value, value) for value, zone in local)


def _numbers(root: Path, fixture: str, entry: dict[str, Any], facts: dict[str, Any], text: str, sections: list[str]) -> tuple[bool, str]:
    source = "\n".join(line for _, _, line in _input_lines(root, fixture, entry.get("exclude_lines", [])))
    allowed: dict[str, set[str]] = {}
    for token in tokens(source) + [t for r in entry["results"] for t in tokens(r)]:
        allowed.setdefault(token.kind, set()).add(token.value)
        if token.zone:
            allowed.setdefault("offset", set()).add(token.zone)
    dates = allowed.setdefault("date", set())
    dates |= {item["utc"][:10] for item in entry["times"] if item["utc"]} | {item["local"][:10] for item in entry["times"]}
    years = {d[:4] for d in dates if len(d) == 10}
    utc, local = _known_times(entry)
    lowered = source.lower()
    skip = facts["timeline"]["as_written"].lower()
    bad: list[str] = []
    checked = 0
    missing = [name for name in sections if not any(line.strip() for body in find_sections(text, name) for line in body)]
    if missing:
        return False, f"no section {missing}, or nothing in it; cannot check its numbers"
    for name, body in ((name, body) for name in sections for body in find_sections(text, name, raw=True)):
        header: list[str] | None = None
        for line in body:
            cells = table_cells(line)
            if cells is None:
                header, parts = None, [line]
            else:
                header = header or [clean_cell(c).lower() for c in cells]
                parts = [c for i, c in enumerate(cells) if i >= len(header) or header[i] != skip]
            for token in (t for part in parts for t in tokens(part)):
                checked += 1
                if token.kind == "time":
                    ok = _time_ok(token, utc, local)
                elif token.kind == "date":
                    ok = token.value in dates or len(token.value) == 5 and any(d.endswith(token.value) for d in dates)
                elif token.kind == "identifier":
                    ok = re.search(rf"(?<![\w.-]){re.escape(token.value)}(?![\w-]|\.\w)", lowered) is not None
                else:
                    ok = token.value in allowed.get(token.kind, set()) or token.kind == "number" and token.value in years
                if not ok:
                    bad.append(f"{token.kind} {token.shown!r} in {name}")
    detail = "; ".join(bad[:8]) + (f" (and {len(bad) - 8} more)" if len(bad) > 8 else "")
    return not bad, f"{checked} value(s) in {sections}; not in the input: {detail or 'none'}"


def _timeline(root: Path, fixture: str, entry: dict[str, Any], facts: dict[str, Any], text: str, minimum: float) -> tuple[bool, str]:
    names = {key: facts["timeline"][key] for key in TIMELINE_KEYS}
    body = [line for found in find_sections(text, names["section"]) for line in [*found, ""]]
    if not body:
        return False, f"no section {names['section']!r}"
    columns = [names[key].lower() for key in ("time", "as_written", "source")]
    tables = read_tables(body)
    rows = [row for table in tables for row in table if all(c in row for c in columns)]
    if rows and len(tables) != 1:
        return False, f"{names['section']!r} must hold exactly one table, with no rows outside it; found {len(tables)} tables"
    if not rows:
        return False, f"no table with the columns {[names[k] for k in ('time', 'as_written', 'source')]} in {names['section']!r}"
    files = _fixture_files(root, fixture)
    problems: list[str] = []
    hit: set[int] = set()
    order: list[str] = []
    for n, row in enumerate(rows, 1):
        time_cell, written_cell, source_cell = (clean_cell(row[c]) for c in columns)
        cited = citations(source_cell, files)
        if not cited:
            problems.append(f"row {n} ({time_cell}): no path:line source")
            continue
        wrong = [shown for name, line, shown in cited if name is None or line > len(file_lines(root, fixture, name) or [])]
        if wrong:
            problems.append(f"row {n}: cited line does not exist: {wrong}")
        written = tokens(written_cell)
        clocks = [t for t in written if t.kind == "time"]
        cited_lines = {(name, line) for name, line, _ in cited}
        match = None
        for index, item in enumerate(entry["times"]):
            fact = _as_written(item)
            if clocks and fact and (item["file"], item["line"]) in cited_lines:
                if _same_clock(clocks[0].value, fact.value) and clocks[0].zone in (None, fact.zone):
                    match = index
                    break
        if match is None:
            problems.append(f"row {n}: the time {written_cell!r} is not on {[shown for _, _, shown in cited]}")
            continue
        item = entry["times"][match]
        on_line = {(t.kind, t.value) for t in tokens((file_lines(root, fixture, item["file"]) or [])[item["line"] - 1])}
        extra = [t.shown for t in written if (t.kind, t.value) not in on_line and t.kind != "time"]
        if extra or len(clocks) != 1:
            problems.append(f"row {n}: {written_cell!r} holds more than the line's timestamp: {extra or 'several times'}")
        hit.add(match)
        utc = item["utc"]
        if utc is None:
            if facts["unknown"].lower() not in time_cell.lower() or any(t.kind == "time" for t in tokens(time_cell)):
                problems.append(f"row {n}: the zone of {written_cell!r} is unknown, but the row says {time_cell!r}")
            continue
        order.append(utc)
        said = tokens(time_cell)
        said_clocks, dates = ([t for t in said if t.kind == kind] for kind in ("time", "date"))
        said_clock = said_clocks[0] if len(said_clocks) == 1 else None
        said_date = dates[0] if dates else None
        if said_clock is None or len(dates) > 1 or said_clock.zone not in (None, "UTC") or not _same_clock(said_clock.value, utc[11:]) or (
            said_date is not None and not utc[:10].endswith(said_date.value)
        ):
            problems.append(f"row {n}: {written_cell!r} is {utc} UTC, but the row says {time_cell!r}")
    if any(_runs_backwards(first, second) for first, second in zip(order, order[1:])):
        problems.append("the UTC rows are not in order")
    key = [i for i, item in enumerate(entry["times"]) if item.get("key")]
    missed = [f"{entry['times'][i]['file']}:{entry['times'][i]['line']}" for i in key if i not in hit]
    share = (len(key) - len(missed)) / len(key) if key else 0.0
    if share < minimum:
        problems.append(f"too few key events: {share:.2f} (min {minimum:.2f})")
    detail = "; ".join(problems[:8]) + (f" (and {len(problems) - 8} more)" if len(problems) > 8 else "")
    return not problems, f"{len(rows)} row(s), key events {len(key) - len(missed)}/{len(key)}, missed: {missed or 'none'}; problems: {detail or 'none'}"


def _cells(entry: dict[str, Any], facts: dict[str, Any], text: str) -> tuple[bool, str]:
    section = entry["cells"]["section"]
    body = [line for found in find_sections(text, section) for line in [*found, ""]]
    if not body:
        return False, f"no section {section!r}"
    shown: dict[str, str] = {}
    problems: list[str] = []
    labels = {norm_heading(label) for label in entry["cells"]["rows"]}
    for line in body:
        cells = table_cells(line)
        if cells and len(cells) >= 2:
            label = norm_heading(clean_cell(cells[0]))
            if label in shown and label in labels:
                problems.append(f"two rows {clean_cell(cells[0])!r}")
            shown.setdefault(label, clean_cell(cells[1]))
    if not shown:
        return False, f"no table in section {section!r}"
    for label, expected in entry["cells"]["rows"].items():
        value = shown.get(norm_heading(label))
        if value is None:
            problems.append(f"no row {label!r}")
        elif expected is None:
            if facts["unknown"].lower() not in value.lower() or any(t.kind in ("time", "duration") for t in tokens(value)):
                problems.append(f"{label}: {value!r} should say {facts['unknown']!r}, without a time or a duration")
        else:
            said = {(t.kind, t.value) for t in tokens(value)}
            wanted = [t for e in expected for t in tokens(e)]
            missing = [e for e in expected if not all(_said(t, said) for t in tokens(e))]
            kinds = {t.kind for t in wanted}
            other = [t.shown for t in tokens(value) if t.kind in kinds and not any(_said(w, {(t.kind, t.value)}) for w in wanted)]
            if missing or other:
                problems.append(f"{label}: {value!r} does not say {missing or expected}" + (f", or also says {other}" if other else ""))
    count = len(entry["cells"]["rows"])
    return not problems, f"{count - len(problems)}/{count} rows right; " + ("; ".join(problems) or "no problems")


def _said(token: Token, said: set[tuple[str, str]]) -> bool:
    if token.kind == "time":
        return any(kind == "time" and _same_clock(token.value, value) for kind, value in said)
    if token.kind == "date":
        return any(kind == "date" and token.value.endswith(value) for kind, value in said)
    return (token.kind, token.value) in said


def run_check(root: Path, fixture: str, response: str, check: dict[str, Any]) -> tuple[bool, str]:
    """Run one validated facts check on a reply. Returns (passed, evidence)."""
    facts = load_json(root / check["facts"])
    entry = facts["fixtures"].get(fixture)
    if entry is None:
        return False, f"fixture {fixture} is not in {check['facts']}"
    if check["metric"] == "numbers":
        return _numbers(root, fixture, entry, facts, response, check["sections"])
    if check["metric"] == "timeline":
        return _timeline(root, fixture, entry, facts, response, float(check.get("min", 0.9)))
    if check["metric"] == "cells":
        return _cells(entry, facts, response)
    return False, f"unknown metric {check['metric']!r}"
