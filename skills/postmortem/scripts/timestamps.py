"""Read the timestamps on one line of incident material, with the date and the
zone written beside each. Standard library only (3.10+). Used by
incident_times.py, part of the postmortem skill.

The rule behind every choice here: a wrong time is worse than no time. When
the text beside a time may be a zone, an offset, a date or a half of the day
but cannot be read for certain, the stamp says so (zone_doubt, clock_doubt,
day_options), or the line shows signs of another day or zone (day_signs,
names_another_zone). The caller then must not use a date or zone stated for
the whole file.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import lru_cache
from zoneinfo import available_timezones

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)  # fmt: skip
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Zone abbreviations, only so that one is recognised as a zone label. None is
# converted without an offset that the material states.
ZONE_LABELS = frozenset(
    """ACDT ACST ADT AEDT AEST AFT AKDT AKST AMT AOE ART AST AWST AZT BDT BRT BST CAT CDT CEST CET CLT COT CST CT
    EAT ECT EDT EEST EET EST ET GST HADT HAST HDT HKST HKT HST ICT IDT IRDT IRST IST JST KGT KST MDT MESZ MET MEZ
    MMT MSK MST MT MYT NDT NPT NST NZDT NZST PDT PET PHT PKT PST PT PYT SAST SGT SST TJT TMT TRT UYT UZT VET WAST
    WAT WEST WET WIB WIT WITA LOCAL""".split()
)
# Ordinary words that are spelled like a label ("14:05 met with", "14:06 POST").
LOWER_WORDS = frozenset({"art", "cat", "ct", "eat", "ect", "et", "met", "mt", "pet", "pt", "vet", "wat", "west", "wet", "wit"})
UPPER_WORDS = frozenset({"BEST", "COST", "DUST", "EAST", "FAST", "HOST", "JUST", "LAST", "LIST", "MOST", "MUST", "PAST", "POST", "REST", "TEST"})
# Labels too common in a sentence to count away from a time.
IN_TEXT_WORDS = frozenset({"ART", "CAT", "CT", "EAT", "ECT", "ET", "LOCAL", "MET", "MT", "PET", "PT", "VET", "WAT", "WET", "WIT"})
# Places that people write for a zone right after a time: "6:14 AM Pacific",
# "09:12 London". The cities of the time zone data come on top; the common ones
# here work without it, or are not in it.
REGIONS = frozenset(
    """pacific|eastern|central|mountain|atlantic|alaska|hawaii|east coast|west coast|california|texas|florida|uk|ireland|germany
    |france|spain|italy|netherlands|poland|sweden|israel|india|pakistan|japan|korea|china""".replace("\n    ", "").split("|")
)
COMMON_CITIES = frozenset(
    """new york|nyc|los angeles|chicago|denver|san francisco|san jose|san diego|seattle|portland|boston|washington|philadelphia
    |atlanta|miami|dallas|houston|austin|toronto|ottawa|sao paulo|rio de janeiro|london|manchester|edinburgh|dublin|berlin
    |frankfurt|munich|hamburg|paris|amsterdam|madrid|barcelona|milan|geneva|zurich|warsaw|stockholm|kiev|ankara|tel aviv|dubai
    |abu dhabi|cape town|lahore|islamabad|kolkata|calcutta|mumbai|delhi|new delhi|bangalore|bengaluru|hyderabad|chennai|pune|saigon
    |hong kong|beijing|shanghai|shenzhen|osaka|tokyo|singapore|sydney|melbourne""".replace("\n    ", "").split("|")
)
CITY_AREAS = ("Africa/", "America/", "Asia/", "Atlantic/", "Australia/", "Europe/", "Indian/", "Pacific/")
# Last parts of zone names that are more often an ordinary word than a place
# ("14:02 canary failed"), or a compass point or code of an older name.
NOT_CITIES = frozenset("act canary center christmas easter lhi midway north nsw oral resolute reunion south virgin wake west".split())

# Spaces and hyphens that look like the plain ones: "2:09\u202fPM", "UTC\u20118".
_PLAIN = {ord(c): " " for c in "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000\t"}
_PLAIN |= {ord(c): "-" for c in "\u2010\u2011"}

_SIGN = "[+\\-\u2212\u2013]"  # plus, hyphen, minus sign, en dash
_MINUS = ("-", "\u2212", "\u2013")
TIME_RE = re.compile(
    r"(?<![\d.])(\d{1,2})(?::(\d{2})(?::(\d{2})(?:[.,]\d{1,9})?)?(?![\d:])|(?= ?[ap](?:\. ?| )?m\b))", re.I
)  # 14:02, 14:02:30.5, and 2 in "2pm"
HALF_RE = re.compile(r" {0,3}([ap])(?:\. ?| )?m\b\.?|([ap])\b", re.I)  # pm, p.m., "p. m."
RANGE_RE = re.compile(r" *(?:-|\u2013|\u2014|to|until|till|and|&|/) *", re.I)
COMPACT_TIME_RE = re.compile(r"^\W{0,3}(?:[01]\d|2[0-3])[0-5]\d(?![-/.:\d])")  # "0905 alert"
UNIX_RE = re.compile(r"(?<![\d.])(\d{10}|\d{13})(?:\.\d{1,6})?(?![\d.])")
UNIX_FIELD_RE = re.compile(r"\b(?:ts|time|timestamp|epoch|date|created|start(?:ed)?|end(?:ed)?)\w*\"?\s*[:=]\s*\"?(?=\d{10}(?:\d{3})?(?:\.\d+)?\b)", re.I)

_AT = r",? +(?:at +)?(?:~ ?|\u2248 ?|about +|around +)?"
DATE_BEFORE = (
    re.compile(rf"(?<!\d)(?P<y>\d{{4}})[-/](?P<m>\d{{2}})[-/](?P<d>\d{{2}})(?P<sep>T|{_AT})$", re.I),
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})/(?P<mon>{_MONTH})/(?P<y>\d{{4}})(?P<sep>:)$", re.I),
    re.compile(rf"(?<!\d)(?P<d>\d{{1,2}})(?:st|nd|rd|th)? +(?P<mon>{_MONTH})\.?,?(?: +(?P<y>\d{{4}}))?(?P<sep>{_AT})$", re.I),
    re.compile(rf"\b(?P<mon>{_MONTH})\.? +(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:,? +(?P<y>\d{{4}}))?(?P<sep>{_AT})$", re.I),
    re.compile(r"(?<!\w)[IWEF](?P<m>\d{2})(?P<d>\d{2})(?P<sep> +)$"),  # Kubernetes components: E1104 09:12:30.123456
)
NUMERIC_DATE_BEFORE = re.compile(rf"(?<!\d)(\d{{1,2}})([/.-])(\d{{1,2}})\2(\d{{4}}){_AT}$", re.I)

_LEAD = r" {0,3}(?:, ?)?[(\[]?"  # "14:02, PST", "14:02  (PST"
UTC_RE = re.compile(_LEAD + r"(utc|gmt|z)(?![A-Za-z0-9])", re.I)
_MARK = r"[^\w\s.,;:!?()\[\]{}|<>\"'=]"  # any other character: some dash or plus
AFTER_UTC_RE = re.compile(rf"( *)({_MARK})( *)(?=\d)")
DASHES = ("-", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212")
HOURS_RE = re.compile(r"(?:(\d{1,2}):(\d{2})|(\d{2})(\d{2})|(\d{1,2}))(?![\d:]|\.\d)(?![A-Za-z])")
OFFSET_RE = re.compile(rf"( {{0,3}})[(\[]?({_SIGN})(\d{{2}})(?:(:?)(\d{{2}}))?(?![\d:])")
_IANA = (
    r"((?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Brazil|Canada|Chile|Europe|Indian|Mexico|Pacific|US|Etc)"
    r"(?:/[A-Za-z0-9_+\-]+)+)"
)
IANA_RE = re.compile(_LEAD + _IANA)
LABEL_RE = re.compile(_LEAD + r"([A-Za-z]{2,5})(?![A-Za-z0-9/_-])(?P<next>\.? ?\d?)")
LABEL_PAIR_RE = re.compile(_LEAD + r"([A-Z]{2,5})/[A-Z]{2,5}\b")
REGION_RE = re.compile(_LEAD + r"(?:pacific|eastern|central|mountain)\b(?:(?: standard| daylight)? time\b|(?! (?!standard|daylight)\w))", re.I)
SHORT_LABEL_RE = re.compile(_LEAD + r"(et|ct|mt|pt)\b", re.I)
# The host name in a syslog line: "09:12:01 denver app[12]: ".
SYSLOG_HOST_RE = re.compile(r" +[\w.-]+ +(?:[\w./-]+\[\d+\]|kernel):")
PLACE_DOUBT = "the region or city beside the time may be its time zone"
BEFORE_RE = re.compile(rf"(?<![\w/])(?:([A-Za-z]{{2,5}})|((?:(?:utc|gmt) ?)?{_SIGN}\d{{1,2}}(?::?\d{{2}})?))[\])]?[ :,]{{0,3}}$", re.I)
# An offset in prose: UTC-8, or +05:30 and -0800 on their own. Not the -03 of
# a date, and not "-5 pods".
ANY_OFFSET_RE = (
    rf"(?:(?:utc|gmt) ?({_SIGN})(\d{{1,2}})(?::?(\d{{2}}))?|(?<!\w)({_SIGN})(\d{{1,2}}):?(\d{{2}}))(?![\d:]|\.\d)"
)
ZONE_PHRASE_RE = re.compile(
    r"\b(?:pacific|eastern|central|mountain|london|uk|us|berlin|paris|dublin|india|indian|japan|tokyo|china|singapore|sydney"
    r"|local|my|your|his|her|their) time\b|\b(?:standard|daylight|summer) time\b|\b(?:in|is|are) (?-i:ET|PT|CT|MT)\b",
    re.I,
)

# Signs of a day, anywhere on a line. "may" counts as a month only with a
# capital or a year: "10 may fail".
_MONTH_IN_TEXT = _MONTH.replace("may", r"(?-i:May)|may(?=,? +\d{4})")
DATE_LIKE_RE = re.compile(
    r"(?<![\d.])(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/](?:\d{4}|\d{2})|\d{1,2}\.\d{1,2}\.\d{4}|20\d{2}[01]\d[0-3]\d)(?![\d.]\d|\d)"
    rf"|(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?[ /-]+(?:of +)?{_MONTH_IN_TEXT}\b(?:,?[ /-]+\d{{4}})?"
    rf"|\b{_MONTH_IN_TEXT}\.? +\d{{1,2}}(?:st|nd|rd|th)?(?![\d:])(?:,? +\d{{4}})?",
    re.I,
)
# "11/4 ", "05.11.26, " or "| 11/5 | " just before a time.
SHORT_DATE_RE = re.compile(r"(?:^|[ \[(|,])(\d{1,2})[-/.](\d{1,2})(?:[-/.]\d{2})?\.?[\])]?(?: *(?:[,:|@~\u2013\u2014-]|at) *| +)$")
ORDINAL_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b[, ]*$|\bon the (\d{1,2})(?:st|nd|rd|th)\b", re.I)
OTHER_DAY_RE = re.compile(
    r"\b(?:(?:next|following|previous) (?:day|morning|evening|night)|(?:day|night|morning) (?:after|before)|yesterday|tomorrow|last night|overnight)\b",
    re.I,
)
WEEKDAY_RE = re.compile(
    r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday|urday)\b|\b(tue|wed|thu)(?:s|rs|r)\b|\b(?-i:(Mon|Tue|Wed|Thu|Fri|Sat|Sun|MON|TUE|WED|THU|FRI|SAT|SUN))\b",
    re.I,
)
GAP_BEFORE_RE = re.compile(r"\W*(?:(?:at|around|about)\b\W*)?$", re.I)
GAP_AFTER_RE = re.compile(r"\W*(?:(?:on|of|the|on the)\b\W*)?$", re.I)
HEADING_WORDS_RE = re.compile(r"\b(?:day|date|changed|log|opened|closed|continued|cont|utc|gmt|night|messages?|today|st|nd|rd|th|\d{1,2})\b", re.I)
WEEKDAY_BEFORE_RE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)[, ]*$", re.I)
APPROX_BEFORE_RE = re.compile(r"(?:~|\u2248|\b(?:c\.|ca\.?|circa|about|around|approx\.?|approximately|roughly|maybe)) *\W?$", re.I)
APPROX_AFTER_RE = re.compile(r" ?-?(?:ish\b|or so\b|approx)", re.I)


class CitationError(ValueError):
    """One cited line does not exist, may not be read, or does not say it."""


class PlaceholderError(CitationError):
    """A date far outside any incident, such as the zero time of a Go program
    ("endsAt" of an alert that still fires)."""


NO_DATE = "the date on the line does not exist or is a placeholder"


def plain(line: str) -> str:
    """The line with look-alike spaces and hyphens replaced, same length."""
    return line.translate(_PLAIN)


# ---------------------------------------------------------------- one time


@dataclass(frozen=True)
class Stamp:
    """One timestamp as found on a line. At most one of `offset`, `label` and
    `zone_doubt` is set."""

    text: str
    seconds: int  # since midnight, or since 1970 for Unix time
    has_seconds: bool
    day: date | None = None  # in the year 2000 when has_year is False
    has_year: bool = True
    day_options: tuple[date, ...] = ()  # 03/11/2026: both readings
    offset: timedelta | None = None
    label: str | None = None  # a zone label or IANA name, not yet an offset
    zone_doubt: str | None = None  # why the zone beside the time cannot be read
    clock_doubt: str | None = None  # why the clock time itself is not certain
    beside_zoned: bool = False  # no zone, but another time on the line has one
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
    """The zone written beside a time, or why it cannot be read."""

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


@lru_cache(maxsize=1)
def _place_re() -> re.Pattern[str]:
    """A region or a city right after a time, also after "hrs", "-ish" or a
    Markdown mark. Not the start of a host name (london-web-1), of a path, or
    of "London's"; but "London-time" and "London/Dublin" count. REGION_RE has
    taken Pacific, Eastern, Central and Mountain before a hyphen already."""
    names = {name.rsplit("/", 1)[1].replace("_", " ").lower() for name in zone_names() if name.startswith(CITY_AREAS)}
    places = sorted({*REGIONS, *COMMON_CITIES, *names} - NOT_CITIES, key=len, reverse=True)
    words = "|".join(re.escape(place) for place in places)
    end = r"(?![\w@=]|:\d|-(?!time\b)\w|/(?-i:[a-z0-9_])|\.\w|['\u2019]s\b)"
    lead = r"[*_`]{0,3}(?: ?-?ish\b| or so\b)?(?: ?h(?:(?:ou)?rs?)?\b)? *(?:, ?)?[(\[]?"
    return re.compile(rf"{lead}(?:in +)?(?:the +)?(?:u\.?s\.? +(?:east|west)|(?:u\.?s\.? +)?(?:{words})){end}", re.I)


def _place_after(line: str, end: int) -> bool:
    """True when a region or a city stands right after the time, with or
    without its accents (S\u00e3o Paulo)."""
    letters = unicodedata.normalize("NFKD", line[end : end + 80])
    return bool(_place_re().match("".join(c for c in letters if not unicodedata.combining(c))))


def is_label(word: str) -> bool:
    """True for a zone abbreviation, or an unknown one that ends like one
    (CHST). Not for a word that only looks like one ("Met", "POST")."""
    if word.isupper():
        return word not in UPPER_WORDS and (word in ZONE_LABELS or bool(re.fullmatch(r"[A-Z]{1,2}[SD]T", word)))
    return word.upper() in ZONE_LABELS and word.lower() not in LOWER_WORDS


def _after_utc(line: str, end: int) -> _Zone:
    """What follows "UTC": nothing, an offset (UTC-8), or a figure."""
    if line[end : end + 1] in ("/", "\ufffd"):
        return _Zone(end, doubt="the zone beside the time cannot be read")
    sign = AFTER_UTC_RE.match(line, end)
    if not sign:
        return _Zone(end, timedelta(0))
    before, mark, after = sign.groups()
    if before and after and mark in DASHES:
        return _Zone(end, timedelta(0))  # "14:02 UTC - 3 pods restarted"
    hours = HOURS_RE.match(line, sign.end())
    if before or after or not hours or mark not in ("+", *_MINUS):
        return _Zone(end, doubt="the number after UTC may be an offset or a figure")
    offset = make_offset(mark, hours.group(1) or hours.group(3) or hours.group(5), hours.group(2) or hours.group(4))
    return _Zone(hours.end(), offset) if offset is not None else _Zone(end, doubt="the offset is not a real one")


def _numeric_zone(line: str, end: int, start_minutes: int, has_date: bool, exact: bool) -> _Zone | None:
    """An offset without "UTC". `exact` is True for a time with seconds or
    after a T, which is how logs write one. Otherwise "-HH:MM" may be the end
    of a range, and a bare number may be a figure."""
    match = OFFSET_RE.match(line, end)
    if not match:
        return None
    space, mark, hours, colon, minutes = match.groups()
    offset = make_offset(mark, hours, minutes)
    later = int(hours) < 24 and int(hours) * 60 + int(minutes or 0) > start_minutes
    if offset is None:
        if mark == "+" or (colon and not later):
            return _Zone(end, doubt="the offset is not a real one")
        return None  # a range such as 14:02-14:31, or a figure
    closed = match.end() == len(line) or line[match.end()] in "])\""
    sure = _Zone(match.end(), offset)
    figure = _Zone(end, doubt="the number after the time may be an offset or a figure")
    if mark == "+":
        good = colon or (exact and (minutes or not space)) or (minutes and (has_date or closed or not space))
        return sure if good else figure
    if not minutes:
        return sure if exact and not space else figure
    if exact and mark != "\u2013":
        return sure
    if space and ((has_date and closed) or (colon and not later)):
        return sure
    return _Zone(end, doubt="it can be read as a range or as an offset")


def _zone_after(line: str, end: int, start_minutes: int, has_date: bool, exact: bool, half: bool) -> _Zone:
    match = UTC_RE.match(line, end)
    if match:
        return _Zone(match.end(), timedelta(0)) if match.group(1).lower() == "z" else _after_utc(line, match.end())
    numeric = _numeric_zone(line, end, start_minutes, has_date, exact)
    if numeric is not None:
        return numeric
    match = IANA_RE.match(line, end)
    if match:
        # Only a name from the zone data leaves this module; anything else
        # there is text from the file.
        if match.group(1) in zone_names():
            return _Zone(match.end(), label=match.group(1))
        return _Zone(end, doubt="the zone name beside the time is not in this machine's time zone data")
    pair = LABEL_PAIR_RE.match(line, end)
    if REGION_RE.match(line, end) or (pair and is_label(pair.group(1))) or (half and SHORT_LABEL_RE.match(line, end)):
        return _Zone(end, doubt="the zone beside the time has no single offset")
    match = LABEL_RE.match(line, end)
    if match and is_label(match.group(1)):
        word, following = match.group(1), match.group("next")
        if word == "est" and re.search(r"\d", following):
            return _Zone(end)  # "09:20 est. 2000 users"
        return _Zone(match.end(1), label=word)
    return _Zone(end)


def _zone_before(line: str, start: int, position: int, end: int) -> _Zone:
    """The zone in "PST 06:14" or "[UTC+05:30] 19:41"; nothing that belongs
    to an earlier time on the line."""
    match = BEFORE_RE.search(line[position:start])
    if not match:
        return _Zone(end)
    word, number = match.groups()
    if number:
        if number[0] in ("+", *_MINUS):
            return _Zone(end, doubt="the number before the time may be an offset or a figure")
        offset = parse_offset(number)
        return _Zone(end, offset) if offset is not None else _Zone(end, doubt="the offset before the time cannot be read")
    if word.upper() in ("UTC", "GMT"):
        return _Zone(end, timedelta(0))
    return _Zone(end, label=word) if not word.istitle() and is_label(word) else _Zone(end)


@dataclass(frozen=True)
class _Day:
    """The date written just before a time, if any."""

    start: int
    day: date | None = None
    has_year: bool = True
    separator: str = ""
    options: tuple[date, ...] = ()


def real_date(year: int, month: int, day: int) -> date | None:
    """The date, or None if it does not exist. Years outside 1970 to 2099 are
    placeholders, such as the zero time of a Go program."""
    try:
        return date(year, month, day) if 1970 <= year <= 2099 else None
    except ValueError:
        return None


def _no_date(year: int) -> CitationError:
    return CitationError(NO_DATE) if 1970 <= year <= 2099 else PlaceholderError(NO_DATE)


def _date_before(line: str, start: int) -> _Day:
    """Raises CitationError for a date that does not exist."""
    before = line[:start]
    for pattern in DATE_BEFORE:
        match = pattern.search(before)
        if not match:
            continue
        parts = match.groupdict()
        month = int(parts["m"]) if parts.get("m") else MONTHS.index(parts["mon"][:3].lower()) + 1
        year = int(parts.get("y") or 2000)
        day = real_date(year, month, int(parts["d"]))
        if day is None:
            raise _no_date(year)
        return _Day(match.start(), day, bool(parts.get("y")), match.group("sep"))
    match = NUMERIC_DATE_BEFORE.search(before)
    if match:
        a, b, year = int(match.group(1)), int(match.group(3)), int(match.group(4))
        day_first, month_first = real_date(year, b, a), real_date(year, a, b)
        if day_first is None and month_first is None:
            raise _no_date(year)
        if day_first and month_first and day_first != month_first:
            return _Day(match.start(), separator=" ", options=(day_first, month_first))
        return _Day(match.start(), day_first or month_first, separator=" ")
    return _Day(start)


def _is_offset(line: str, match: re.Match[str]) -> bool:
    """True for the 05:30 of "UTC+05:30" or "PST -08:00", which is no time.
    A dash at the start of the line is a bullet."""
    before = line[: match.start()]
    if before.endswith("+"):
        return True
    return before.endswith(_MINUS) and bool(before[:-1].strip()) and not before[-2].isdigit()


def scan(line: str) -> tuple[list[Stamp], list[str]]:
    """(clock times, unreadable ones) on a line already through plain(). A
    placeholder date is neither: no reader would take it for the event's."""
    found: list[Stamp] = []
    halves: list[bool] = []
    styles: list[bool] = []  # True when the writing can only be a 24-hour clock
    spans: list[tuple[int, int]] = []
    unread: list[str] = [match.group(0).strip() for match in [COMPACT_TIME_RE.match(line)] if match]
    position = 0
    for match in TIME_RE.finditer(line):
        if match.start() < position or _is_offset(line, match):
            continue
        try:
            before = _date_before(line, match.start())
        except PlaceholderError:
            continue
        except CitationError:
            unread.append(match.group(0).strip())
            continue
        if line[: match.start()].endswith(":") and before.separator != ":":
            continue  # part of a longer number, such as a MAC address
        hour, minute, second = int(match.group(1)), int(match.group(2) or 0), match.group(3)
        end = match.end()
        half = HALF_RE.match(line, end)
        if hour > (12 if half else 23) or (half and hour == 0) or minute > 59 or int(second or 0) > 59:
            unread.append(line[match.start() : half.end() if half else end].strip())
            continue
        if half:
            hour = hour % 12 + (12 if (half.group(1) or half.group(2)).lower() == "p" else 0)
            end = half.end()
        exact = before.separator.upper() == "T" or second is not None
        zone = _zone_after(line, end, hour * 60 + minute, bool(before.separator), exact, half is not None)
        if not zone.found:
            zone = _zone_before(line, before.start, position, end)
        if not zone.found and _place_after(line, end) and not (second and not half and SYSLOG_HOST_RE.match(line, end)):
            zone = _Zone(end, doubt=PLACE_DOUBT)
        position = end = zone.end
        for opening, closing in ("()", "[]"):
            if line.count(opening, before.start, end) > line.count(closing, before.start, end) and line[end : end + 1] == closing:
                end += 1
        halves.append(half is not None)
        styles.append(exact or len(match.group(1)) == 2 or hour > 12)
        spans.append((before.start, end))
        found.append(
            Stamp(
                text=line[before.start : end].strip(),
                seconds=hour * 3600 + minute * 60 + int(second or 0),
                has_seconds=second is not None,
                day=before.day,
                has_year=before.has_year,
                day_options=before.options,
                offset=zone.offset,
                label=zone.label,
                zone_doubt=zone.doubt,
                approximate=bool(APPROX_BEFORE_RE.search(line[: before.start]) or APPROX_BEFORE_RE.search(before.separator) or APPROX_AFTER_RE.match(line, end)),
            )
        )
    zoned = any(s.offset is not None or s.label or s.zone_doubt for s in found)
    out: list[Stamp] = []
    for i, (stamp, half) in enumerate(zip(found, halves)):
        # In "2:05-2:30 PM" the first is PM too, and in "09:00 to 10:00 PST"
        # both are PST, but nothing on the line says so. "09:12 since the 2pm
        # deploy" is clear: 09:12 is written for a 24-hour clock.
        in_range = i + 1 < len(found) and halves[i + 1] and bool(RANGE_RE.fullmatch(line[spans[i][1] : spans[i + 1][0]]))
        unclear = not half and 1 <= stamp.seconds // 3600 <= 12 and (in_range or (any(halves) and not styles[i]))
        bare = stamp.offset is None and not stamp.label and not stamp.zone_doubt
        reason = "another time on the line has AM or PM; whether this one is AM or PM is not clear" if unclear else None
        out.append(replace(stamp, clock_doubt=reason, beside_zoned=bare and zoned))
    return out, unread


def _once(stamps: list[Stamp]) -> list[Stamp]:
    """Without repeats of one complete timestamp ("startsAt" equal to
    "updatedAt")."""
    return list(dict.fromkeys(stamps)) if all(s.unix or (s.day and s.offset is not None) for s in stamps) else stamps


def unix_stamps(line: str) -> list[Stamp]:
    """Every 10- or 13-digit number that is a Unix time from 2000 to 2099."""
    found: list[Stamp] = []
    for match in UNIX_RE.finditer(line):
        value = int(match.group(1)) // (1000 if len(match.group(1)) == 13 else 1)
        if 946_684_800 <= value < 4_102_444_800:
            found.append(Stamp(match.group(0), value, True, offset=timedelta(0), unix=True))
    return found


def choose_stamp(line: str, wanted: str | None) -> Stamp:
    """The line's timestamp, or the one that `wanted`, copied from the line,
    picks. A bare 10-digit number may be an order or a phone number, so it
    counts by itself only in a field such as "ts"."""
    stamps, unread = scan(line)
    in_field = bool(UNIX_FIELD_RE.search(line))
    if wanted is not None:
        text = " ".join(plain(wanted).split())
        if re.fullmatch(r"\d{10}(?:\d{3})?(?:\.\d+)?", text):
            stamps = unix_stamps(line)
        edge = re.compile(rf"(?<![\w.:]){re.escape(text)}(?!\d)")
        chosen = _once([s for s in stamps if " ".join(s.text.split()) == text] or [s for s in stamps if edge.search(" ".join(s.text.split()))])
        if len(chosen) != 1:
            raise CitationError(f"time {wanted!r} is not on the line, or not only once; it has {[s.text for s in stamps]}")
        return chosen[0]
    if in_field:
        stamps = [*stamps, *unix_stamps(line)]
    stamps = _once(stamps)
    if unread and stamps:
        raise CitationError(f"the line also holds a time that cannot be read ({', '.join(unread)}); pick one with \"time\": {[s.text for s in stamps]}")
    if not stamps:
        raise CitationError("no time on that line that can be read (one whose date does not exist or is a placeholder does not count)")
    if len(stamps) > 1:
        raise CitationError(f"{len(stamps)} times on that line; pick one with \"time\": {[s.text for s in stamps]}")
    return stamps[0]


# ---------------------------------------------------------------- what a line says about days and zones


def states_date(text: str, day: date) -> str:
    """How `text` states `day`: "yes", "no year", "ambiguous" or "no"."""
    text = plain(text).lower()
    y, m, d = day.year, day.month, day.day
    if re.search(rf"(?<!\d){y}(?P<sep>[-/.]){m:02d}(?P=sep){d:02d}(?!\d)", text) or re.search(rf"(?<!\d){y}{m:02d}{d:02d}(?!\d)", text):
        return "yes"
    name = rf"(?:{MONTH_NAMES[m - 1]}|{'sept|' if m == 9 else ''}{MONTHS[m - 1]})\b\.?"
    number = rf"(?<!\d)0?{d}(?:st|nd|rd|th)?(?!\d)"
    for match in re.finditer(rf"(?:{number}(?: +of)?[ /-]+{name}|\b{name} +{number})(?:,?[ /-]+(\d{{4}})(?!\d))?", text):
        if match.group(1) in (None, str(y)):
            return "yes" if re.search(rf"(?<!\d){y}(?!\d)", text) else "no year"
    for first, second, year in re.findall(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)", text):
        if int(year) == y and {int(first), int(second)} == {m, d}:
            return "yes" if max(m, d) > 12 or m == d else "ambiguous"
    for parts in re.findall(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](\d{2})(?!\d)", text):
        if sorted(int(part) for part in parts) == sorted((y % 100, m, d)):
            return "ambiguous"  # 04/11/26 has at least two readings
    for first, second in re.findall(r"(?:^|[ \[(|,])(\d{1,2})[/.-](\d{1,2})(?![/.\d-])", text):
        if {int(first), int(second)} == {m, d}:
            return "no year" if max(m, d) > 12 or m == d else "ambiguous"
    return "no"


def day_signs(line: str, stamp: Stamp, day: date | None, by_order: bool = False) -> str:
    """Whether the line shows a date, a weekday or a phrase such as "next day"
    that does not fit `day` (with `day` None, any at all): "beside" the time,
    "elsewhere" in the message, or "". With `by_order`, "next day" fits: the
    day was counted from an earlier line."""
    start = max(line.find(stamp.text), 0)
    end = start + len(stamp.text)
    before, after = line[:start], line[end:]
    signs: list[tuple[int, int]] = []
    if not by_order:
        signs += [match.span() for match in OTHER_DAY_RE.finditer(line)]
    for match in DATE_LIKE_RE.finditer(line):
        inside = start <= match.start() < end
        if not inside and (day is None or states_date(match.group(0), day) == "no"):
            signs.append(match.span())
    short = SHORT_DATE_RE.search(before)
    if short and stamp.day is None and (day is None or {int(short.group(1)), int(short.group(2))} != {day.month, day.day}):
        return "beside"
    for match in ORDINAL_RE.finditer(before):
        if day is None or int(match.group(1) or match.group(2)) != day.day:
            return "beside"
    for match in ORDINAL_RE.finditer(line):
        if match.group(2) and (day is None or int(match.group(2)) != day.day):
            signs.append(match.span())
    weekdays = [(next(name for name in match.groups() if name), match.span()) for match in WEEKDAY_RE.finditer(line)]
    weekdays += [(match.group(1), match.span(1)) for match in [WEEKDAY_BEFORE_RE.search(before)] if match]
    signs += [span for name, span in weekdays if day is None or (day.year != 2000 and WEEKDAYS.index(name.lower()) != day.weekday())]
    for first, last in signs:
        if (last <= start and GAP_BEFORE_RE.fullmatch(before[last:])) or (first >= end and GAP_AFTER_RE.fullmatch(after[: first - end])):
            return "beside"
    return "elsewhere" if signs else ""


def heading_shows_another_day(line: str, day: date) -> bool:
    """True for a line that is only a date or a weekday, as chat exports put
    between days, and does not fit `day`."""
    text = plain(line)
    dates = [match.group(0) for match in DATE_LIKE_RE.finditer(text)]
    names = [next(name for name in match.groups() if name) for match in WEEKDAY_RE.finditer(text)]
    rest = HEADING_WORDS_RE.sub("", WEEKDAY_RE.sub("", DATE_LIKE_RE.sub("", text)))
    if not (dates or names) or re.search(r"\w", rest):
        return False
    if dates:
        return all(states_date(found, day) == "no" for found in dates)
    return day.year != 2000 and all(WEEKDAYS.index(name.lower()) != day.weekday() for name in names)


def parse_offset(text: str) -> timedelta | None:
    match = re.fullmatch(ANY_OFFSET_RE, plain(text).strip(), re.I)
    return _offset_of(match) if match else None


def fixed_offset(zone: str) -> timedelta | None:
    """The offset of UTC, GMT, Z or a numeric zone; None for any other name."""
    return timedelta(0) if zone.upper() in ("Z", "UTC", "GMT") else parse_offset(zone)


def _offset_of(match: re.Match[str]) -> timedelta | None:
    """The offset an ANY_OFFSET_RE match stands for."""
    sign, hours, minutes = match.groups()[:3] if match.group(1) else match.groups()[3:]
    return make_offset(sign, hours, minutes)


def offsets_in(text: str) -> list[timedelta]:
    found = (_offset_of(match) for match in re.finditer(ANY_OFFSET_RE, plain(text), re.I))
    return [offset for offset in found if offset is not None]


def states_zone(text: str, zone: str) -> bool:
    """True if `text` names the zone or offset `zone`."""
    text = plain(text)
    if re.fullmatch(r"z|utc|gmt", zone, re.I):
        return bool(re.search(rf"\b(?:utc|gmt|zulu)\b(?! ?{_MARK} ?\d|/|\ufffd)", text, re.I) or re.search(r"(?<=\d)Z\b", text))
    offset = parse_offset(zone)
    if offset is not None:
        return offset in offsets_in(text)
    return bool(re.search(rf"(?<![A-Za-z/]){re.escape(zone)}(?![A-Za-z/])", text, re.I))


def states_offset(text: str, label: str, offset: timedelta) -> bool:
    """True if `text` gives `offset` right beside `label`: "PST (UTC-08:00)",
    "IST = +05:30", "UTC-8 (PST)". An offset beside another label on the same
    line does not count."""
    text = plain(text)
    name = rf"(?<![A-Za-z]){re.escape(label)}(?![A-Za-z])"
    for pattern in (rf"{name}[ (=:]*(?:(?:is|means) +)?{ANY_OFFSET_RE}", rf"{ANY_OFFSET_RE}[ (=]*{name}"):
        for match in re.finditer(pattern, text, re.I):
            if _offset_of(match) == offset:
                return True
    return False


def names_another_zone(line: str, zone: str | None) -> bool:
    """True if the line names a zone or an offset other than `zone`, anywhere."""
    own = (zone or "").upper()
    offset = fixed_offset(own)
    if any(found != offset for found in offsets_in(line)) or ZONE_PHRASE_RE.search(line):
        return True
    if any(name.upper() != own for name in re.findall(_IANA, line)):
        return True
    words = re.findall(r"(?<![\w/-])(?:[A-Z]{2,5}|[a-z]{3,4})(?![\w/-])", line)
    if offset != timedelta(0) and not offsets_in(line) and any(word.upper() in ("UTC", "GMT") for word in words):
        return True
    # Lower case counts for labels that are not also words: "failed over, pst".
    return any(is_label(word) and word.upper() not in IN_TEXT_WORDS and word != "est" and word.upper() != own for word in words)
