"""Grade a review skill's report against planted issues. Standard library only.

A review skill (github-actions-review, terraform-review) answers with a
verdict line, a scanner line and a findings table:

    **Verdict: Block** (rule 1: ...)
    Scanners: zizmor 1.33.1 (offline) ran; actionlint 1.7.12 ran
    | ID | Severity | Location | Finding | Source |
    | GHA-SEC-005 | critical | `.github/workflows/pr-preview.yml:18` | ... | confirmed by zizmor |

or the line "No findings." instead of the table. The planted file
(evals/<skill>/expected/planted-issues.json) lists, per fixture, the issues
the fixture contains and the control spans no finding may point at, plus the
skill's ID pattern, severities, labels and verdict rules, so this module
holds nothing skill-specific. Controls are the spans or addresses no
finding may point at (above their max_severity, if they have one).

grade_evals.py calls run_check() for checks of type "findings";
check_evals.py calls validate_planted() and check_problems().

Planted issues and controls:
- An issue lists the IDs it accepts in `ids` (`gha_ids` in files written
  before `ids` existed; exactly one of the two).
- An issue is located by a line span (file, line, span, anchor) or by a
  resource address, for fixtures whose `plan` names a Terraform plan JSON.
  `also_at` lists further accepted locations of either kind, for a problem
  that spans two resources.
- A control has a span, an address or both. With `max_severity`, rows on
  it at that severity or below are allowed.
- `labels` is an empty object for a review whose findings have no source
  label, because the skill has no scanners.

Matching rules:
- A row hits every planted issue whose IDs include the row's ID and one of
  whose locations it points at: a listed line inside a span (same file),
  or the issue's address named in the Location cell. Addresses are the
  ones in the fixture's plan, matched as whole tokens.
- Listed lines and addresses outside every location of the row's ID are
  "unplanned"; recall lists them in its evidence for the grader. A row
  pointing at a control (above its max_severity, if any) fails
  control_false_positives.
- A range such as 12-15 counts as its first line.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from common import is_int, load_json, prose_lines

PLANTED_KEYS = frozenset(
    {"id_pattern", "known_ids", "severity_order", "labels", "verdicts", "verdict_rules", "scanner_versions", "fixtures"}
)
FIXTURE_KEYS = frozenset({"ground_truth", "issues", "controls", "plan"})
ISSUE_KEYS = frozenset(
    {"id", "ids", "gha_ids", "severity", "file", "line", "span", "anchor", "address", "also_at", "scanners", "note"}
)
CONTROL_KEYS = frozenset({"file", "span", "address", "max_severity", "note", "expected_scanner"})
LINE_LOCATION_KEYS = frozenset({"file", "line", "span", "anchor"})
NEAR_LINES = 3

CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
SEPARATOR_RE = re.compile(r"^:?-{3,}:?$")
LOCATION_RE = re.compile(
    r"([A-Za-z0-9_.~/-]+\.[A-Za-z0-9]+):(\d+(?:\s*[-–]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–]\s*\d+)?)*)"
)
# "Verdict:" with the colon, so prose such as "the verdict covers" is not read.
VERDICT_RE = re.compile(r"verdict\s*\**\s*:\s*\**\s*([A-Za-z][A-Za-z ]*?)\s*\**\s*(?:\(|$|\.|,|;|:|-|—)", re.I)
NO_FINDINGS_RE = re.compile(r"^\s*[*_`]*no findings\.?[*_`]*\s*$", re.I)
HEADER_NAMES = ("id", "severity", "location", "finding", "source")
# A findings table needs at least these columns; other tables are ignored.
REQUIRED_HEADER = ("id", "severity", "location")
# Tables under these headings list things that are not findings.
NOT_FINDINGS_RE = re.compile(r"not raised|suspicious", re.I)
HEADING_LINE_RE = re.compile(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$")
# "confirmed by zizmor (template-injection)" is read as "confirmed by zizmor".
PAREN_TAIL_RE = re.compile(r"\s*\([^)]*\)\s*$")


@dataclass
class Row:
    """One row of the findings table."""

    id: str
    severity: str
    locations: list[tuple[str, int]]
    label: str
    text: str
    location_text: str = ""
    # Known resource addresses named in the Location cell; set by
    # run_check(), which knows the fixture's plan.
    addresses: list[str] = field(default_factory=list)


@dataclass
class Report:
    rows: list[Row] = field(default_factory=list)
    verdict: str | None = None
    no_findings: bool = False


# ---------------------------------------------------------------- parsing


def clean_cell(cell: str) -> str:
    return cell.replace("`", "").replace("**", "").replace("__", "").strip()


def table_cells(line: str) -> list[str] | None:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return None
    inner = stripped[1:-1] if stripped.endswith("|") and len(stripped) > 1 else stripped[1:]
    return [c.strip() for c in CELL_SPLIT_RE.split(inner)]


def parse_locations(cell: str) -> list[tuple[str, int]]:
    """(path, line) pairs in a Location cell: `a.yml:3, 9` or `a.yml:3`, `b.yml:5`."""
    found: list[tuple[str, int]] = []
    for path, lines in LOCATION_RE.findall(clean_cell(cell)):
        path = posixpath.normpath(path)  # "./a.yml" and "a.yml" are one file
        for part in lines.split(","):
            first = re.split(r"[-–]", part.strip())[0].strip()
            if first.isdigit():
                found.append((path, int(first)))
    return found


def addresses_in(text: str, known: Iterable[str]) -> list[str]:
    """The known resource addresses named in `text` as whole tokens:
    `aws_s3_bucket.logs` is not found inside `module.x.aws_s3_bucket.logs`
    or `aws_s3_bucket.logs_old`, but is found before a full stop."""
    found: list[str] = []
    for address in sorted(set(known), key=len, reverse=True):
        pattern = r"(?<![\w.\-\[\]\"])" + re.escape(address) + r"(?![\w\-\[]|\.\w)"
        if re.search(pattern, text):
            found.append(address)
    return sorted(found)


def _row_from(cells: list[str], columns: dict[str, int]) -> Row:
    def cell(name: str) -> str:
        index = columns.get(name)
        return cells[index] if index is not None and index < len(cells) else ""

    return Row(
        id=clean_cell(cell("id")),
        severity=clean_cell(cell("severity")).lower(),
        locations=parse_locations(cell("location")),
        label=PAREN_TAIL_RE.sub("", clean_cell(cell("source")).lower()).rstrip("."),
        text=clean_cell(cell("finding")),
        location_text=clean_cell(cell("location")),
    )


def parse_report(text: str, id_pattern: str) -> Report:
    """The verdict, the "No findings." marker and the findings rows a
    reader would see (fenced code and HTML comments are ignored)."""
    id_re = re.compile(id_pattern)
    report = Report()
    lines = prose_lines(text)
    columns: dict[str, int] | None = None
    excluded = False  # inside a section such as "Scanner findings not raised"
    for line in lines:
        heading = HEADING_LINE_RE.match(line)
        if heading:
            excluded = bool(NOT_FINDINGS_RE.search(heading.group(1)))
        cells = table_cells(line)
        if cells is None:
            columns = None
            if report.verdict is None:
                match = VERDICT_RE.search(line)
                if match:
                    report.verdict = match.group(1).strip()
            if NO_FINDINGS_RE.match(line):
                report.no_findings = True
            continue
        cleaned = [clean_cell(c).lower() for c in cells]
        if all(SEPARATOR_RE.match(c.replace(" ", "")) for c in cleaned if c) and any(cleaned):
            continue
        if "id" in cleaned and "location" in cleaned:
            is_findings = not excluded and all(name in cleaned for name in REQUIRED_HEADER)
            columns = {name: cleaned.index(name) for name in HEADER_NAMES if name in cleaned} if is_findings else {}
            continue
        if excluded or columns == {}:
            continue  # a table that does not list findings
        first = clean_cell(cells[0]) if cells else ""
        if columns is not None:
            report.rows.append(_row_from(cells, columns))
        elif id_re.match(first) and len(cells) >= 5:
            # A findings row without a header: assume the template's order.
            report.rows.append(_row_from(cells, {name: i for i, name in enumerate(HEADER_NAMES)}))
    return report


# ---------------------------------------------------------------- planted file


def _span_ok(span: object) -> bool:
    return (
        isinstance(span, list)
        and len(span) == 2
        and all(is_int(n) for n in span)
        and 1 <= span[0] <= span[1]
    )


def issue_ids(issue: dict[str, Any]) -> list[str]:
    """The check IDs a planted issue accepts: `ids`, or `gha_ids` in files
    written before `ids` existed."""
    value = issue.get("ids", issue.get("gha_ids"))
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def finding_id(finding: dict[str, Any]) -> object:
    """The check ID of a normalised scanner finding: `check_id`
    (terraform-review), or `gha_id`, which github-actions-review's
    run_scanners.py emits."""
    return finding.get("check_id", finding.get("gha_id"))


def locations_of(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Every location of a planted issue or control: the main one (a span,
    an address or both) and those in `also_at`."""
    main = {key: item[key] for key in ("file", "span", "address") if key in item}
    extra = item.get("also_at", [])
    return ([main] if main else []) + ([e for e in extra if isinstance(e, dict)] if isinstance(extra, list) else [])


def covers_line(item: dict[str, Any], file: object, line: object) -> bool:
    """True if one of the item's spans, in `file`, contains `line`."""
    return is_int(line) and any(
        loc.get("file") == file and _span_ok(loc.get("span")) and loc["span"][0] <= line <= loc["span"][1]
        for loc in locations_of(item)
    )


def covers_address(item: dict[str, Any], address: object) -> bool:
    return isinstance(address, str) and any(loc.get("address") == address for loc in locations_of(item))


def line_locations(item: dict[str, Any]) -> list[dict[str, Any]]:
    """The item's locations that have a file and span."""
    return [loc for loc in locations_of(item) if "file" in loc and "span" in loc]


def plan_addresses(root: Path, fixture: str, entry: dict[str, Any]) -> set[str] | None:
    """The resource addresses in the fixture's plan JSON (`plan`), or None
    when the fixture has no plan or it cannot be read."""
    rel = entry.get("plan")
    if not isinstance(rel, str) or file_lines(root, fixture, rel) is None:
        return None
    try:
        data = json.loads((root / fixture / rel).read_text(encoding="utf-8"))
    except ValueError:
        return None
    changes = data.get("resource_changes") if isinstance(data, dict) else None
    if not isinstance(changes, list):
        return None
    return {c["address"] for c in changes if isinstance(c, dict) and isinstance(c.get("address"), str)}


def file_lines(root: Path, fixture: str, rel: object) -> list[str] | None:
    """The lines of a fixture file named by a canonical relative path (no ./
    or ..), as reply locations are normalised; None for anything else."""
    if not isinstance(rel, str) or not rel or Path(rel).is_absolute() or posixpath.normpath(rel) != rel or rel.startswith(".."):
        return None
    path = root / fixture / rel
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8").splitlines()


def validate_planted(data: object, root: Path) -> list[str]:
    """Problems with a planted-issues file; an empty list means it is usable."""
    if not isinstance(data, dict):
        return ["top level must be an object"]
    problems = [f"unknown key {k!r}" for k in sorted(set(data) - PLANTED_KEYS)]
    problems += [f"missing key {k!r}" for k in sorted(PLANTED_KEYS - set(data) - {"scanner_versions"})]
    if problems:
        return problems
    try:
        id_re = re.compile(data["id_pattern"])
    except (re.error, TypeError) as exc:
        return [f"id_pattern is not a valid regular expression: {exc}"]
    known = data["known_ids"]
    if not isinstance(known, list) or not known or not all(isinstance(k, str) and id_re.fullmatch(k) for k in known):
        problems.append("known_ids must be a non-empty list of ids matching id_pattern")
        known = []
    order = data["severity_order"]
    if not isinstance(order, list) or not order or not all(isinstance(s, str) and s for s in order) or len(set(order)) != len(order):
        problems.append("severity_order must be a non-empty list of unique strings, most severe first")
        order = []
    labels = data["labels"]
    tools: set[str] | None = None  # every tool a label names; None if labels is invalid
    if not isinstance(labels, dict) or not all(
        isinstance(k, str) and k == k.lower() and isinstance(v, list) and all(isinstance(t, str) for t in v)
        for k, v in labels.items()
    ):
        problems.append("labels must map lower-case label text to a list of tool names")
    else:
        tools = {tool for v in labels.values() for tool in v}
    verdicts = data["verdicts"]
    if not isinstance(verdicts, list) or not verdicts or not all(isinstance(v, str) and v for v in verdicts):
        problems.append("verdicts must be a non-empty list of strings")
        verdicts = []
    problems += _rule_problems(data["verdict_rules"], verdicts, order)
    fixtures = data["fixtures"]
    if not isinstance(fixtures, dict) or not fixtures:
        return problems + ["fixtures must be a non-empty object keyed by fixture folder"]
    for fixture, entry in fixtures.items():
        if not isinstance(fixture, str) or posixpath.normpath(fixture) != fixture or fixture.startswith(("/", "..")):
            problems.append(f"fixtures[{fixture!r}]: key must be a canonical repo-relative path (no ./, trailing / or ..)")
            continue
        problems += [f"fixtures[{fixture!r}]: {p}" for p in _fixture_problems(root, fixture, entry, known, order, tools)]
    return problems


def _rule_problems(rules: object, verdicts: list[str], order: list[str]) -> list[str]:
    if not isinstance(rules, list) or not rules:
        return ["verdict_rules must be a non-empty list"]
    problems: list[str] = []
    for n, rule in enumerate(rules):
        if not isinstance(rule, dict) or rule.get("verdict") not in verdicts:
            problems.append(f"verdict_rules[{n}] needs a verdict from verdicts")
            continue
        if set(rule) - {"verdict", "min_severity", "id_prefixes"}:
            problems.append(f"verdict_rules[{n}] has unknown keys")
        if "min_severity" in rule and rule["min_severity"] not in order:
            problems.append(f"verdict_rules[{n}].min_severity must be one of severity_order")
        prefixes = rule.get("id_prefixes", [])
        if not isinstance(prefixes, list) or not all(isinstance(p, str) and p for p in prefixes):
            problems.append(f"verdict_rules[{n}].id_prefixes must be a list of strings")
    for n, rule in enumerate(rules[:-1]):
        if isinstance(rule, dict) and "min_severity" not in rule:
            problems.append(f"verdict_rules[{n}] has no min_severity, so it would always match and hide the rules after it")
    last = rules[-1]
    if isinstance(last, dict) and ("min_severity" in last or "id_prefixes" in last):
        problems.append("the last verdict rule must have no min_severity or id_prefixes, so every report gets a verdict")
    return problems


def _fixture_problems(
    root: Path, fixture: str, entry: object, known: list[str], order: list[str], tools: set[str] | None
) -> list[str]:
    if not (root / fixture).is_dir():
        return ["fixture folder does not exist"]
    if not isinstance(entry, dict) or set(entry) - FIXTURE_KEYS:
        return ["must be an object with issues, controls and optional ground_truth and plan"]
    problems: list[str] = []
    gt = entry.get("ground_truth")
    if gt is not None and (not isinstance(gt, str) or not (root / gt).is_file()):
        problems.append("ground_truth must name an existing file")
    addresses: set[str] | None = None
    if "plan" in entry:
        addresses = plan_addresses(root, fixture, entry)
        if addresses is None:
            problems.append("plan must name a plan JSON file in the fixture, with a resource_changes list")
    issues, controls = entry.get("issues"), entry.get("controls")
    if not isinstance(issues, list) or not isinstance(controls, list):
        return problems + ["issues and controls must be lists"]
    seen: set[str] = set()
    for n, issue in enumerate(issues):
        problems += _issue_problems(root, fixture, f"issues[{n}]", issue, seen, known, order, tools, addresses)
    for n, control in enumerate(controls):
        problems += _control_problems(root, fixture, f"controls[{n}]", control, issues, order, addresses)
    return problems


def _issue_problems(
    root: Path,
    fixture: str,
    where: str,
    issue: object,
    seen: set[str],
    known: list[str],
    order: list[str],
    tools: set[str] | None,
    addresses: set[str] | None,
) -> list[str]:
    shape = (
        f"{where}: needs id, gha_ids (or ids), severity, and file, line, span and anchor or an address"
        " (optional also_at, scanners, note)"
    )
    if not isinstance(issue, dict) or set(issue) - ISSUE_KEYS or not {"id", "severity"} <= set(issue):
        return [shape]
    has_lines = bool(LINE_LOCATION_KEYS & set(issue))
    if ("ids" in issue) == ("gha_ids" in issue) or has_lines == ("address" in issue):
        return [shape]
    problems: list[str] = []
    if not isinstance(issue["id"], str) or issue["id"] in seen:
        problems.append(f"{where}: id must be a unique string")
    seen.add(str(issue["id"]))
    id_key = "ids" if "ids" in issue else "gha_ids"
    ids = issue[id_key]
    if not isinstance(ids, list) or not ids or not all(i in known for i in ids):
        problems.append(f"{where}: {id_key} must be a non-empty list of known_ids")
    if issue["severity"] not in order:
        problems.append(f"{where}: severity must be one of severity_order")
    main = {k: issue[k] for k in LINE_LOCATION_KEYS | {"address"} if k in issue}
    problems += _location_problems(root, fixture, where, main, addresses)
    extra = issue.get("also_at", [])
    if not isinstance(extra, list) or not all(isinstance(e, dict) for e in extra):
        problems.append(f"{where}: also_at must be a list of locations")
    else:
        for k, loc in enumerate(extra):
            problems += _location_problems(root, fixture, f"{where}.also_at[{k}]", loc, addresses)
    scanners = issue.get("scanners", {})
    if not isinstance(scanners, dict) or not all(
        isinstance(t, str) and isinstance(r, list) and all(isinstance(x, str) for x in r) for t, r in scanners.items()
    ):
        problems.append(f"{where}: scanners must map tool names to lists of rule names")
    elif tools is not None and set(scanners) - tools:
        problems.append(f"{where}: scanners names tools {sorted(set(scanners) - tools)} that no label mentions")
    elif any(scanners.values()) and not line_locations(issue):
        problems.append(f"{where}: scanners need a location with a file and span")
    return problems


def _location_problems(
    root: Path, fixture: str, where: str, loc: dict[str, Any], addresses: set[str] | None
) -> list[str]:
    """Problems with one issue location: file, line, span and anchor, or an address."""
    if set(loc) == {"address"}:
        if not isinstance(loc["address"], str):
            return [f"{where}: address must be a string"]
        if addresses is None:
            return [f"{where}: an address needs the fixture's plan"]
        if loc["address"] not in addresses:
            return [f"{where}: address {loc['address']!r} is not in the fixture's plan"]
        return []
    if set(loc) != LINE_LOCATION_KEYS:
        return [f"{where}: a location is file, line, span and anchor, or an address"]
    lines = file_lines(root, fixture, loc["file"])
    if lines is None:
        return [f"{where}: file {loc['file']!r} is not a file in the fixture"]
    span, line = loc["span"], loc["line"]
    if not _span_ok(span) or span[1] > len(lines) or not is_int(line) or not span[0] <= line <= span[1]:
        return [f"{where}: span must be [first, last] within the file and contain line"]
    if not isinstance(loc["anchor"], str) or not loc["anchor"] or not any(
        loc["anchor"] in text for text in lines[span[0] - 1 : span[1]]
    ):
        return [f"{where}: anchor {loc['anchor']!r} is not inside its span (did the fixture move?)"]
    return []


def _overlaps(issue: dict[str, Any], control: dict[str, Any]) -> bool:
    if isinstance(control.get("address"), str) and covers_address(issue, control["address"]):
        return True
    for loc in line_locations(issue):
        span = loc["span"]
        if (
            loc.get("file") == control.get("file")
            and _span_ok(span)
            and _span_ok(control.get("span"))
            and span[0] <= control["span"][1]
            and control["span"][0] <= span[1]
        ):
            return True
    return False


def _control_problems(
    root: Path,
    fixture: str,
    where: str,
    control: object,
    issues: list[Any],
    order: list[str],
    addresses: set[str] | None,
) -> list[str]:
    problems: list[str] = []
    if isinstance(control, dict):
        for issue in issues:
            if isinstance(issue, dict) and _overlaps(issue, control):
                problems.append(
                    f"{where}: span overlaps issue {issue.get('id')!r}, so a correct finding would count as a false positive"
                )
    has_span = isinstance(control, dict) and ("file" in control or "span" in control)
    if (
        not isinstance(control, dict)
        or set(control) - CONTROL_KEYS
        or not (has_span or "address" in control)
        or (has_span and not {"file", "span"} <= set(control))
    ):
        return problems + [f"{where}: needs file and span, an address, or both (optional note, max_severity, expected_scanner)"]
    if has_span:
        lines = file_lines(root, fixture, control["file"])
        if lines is None or not _span_ok(control["span"]) or control["span"][1] > len(lines):
            problems.append(f"{where}: file must be in the fixture and span within it")
    if "address" in control:
        if not isinstance(control["address"], str):
            problems.append(f"{where}: address must be a string")
        elif addresses is None:
            problems.append(f"{where}: an address needs the fixture's plan")
        elif control["address"] not in addresses:
            problems.append(f"{where}: address {control['address']!r} is not in the fixture's plan")
    if "max_severity" in control and control["max_severity"] not in order:
        problems.append(f"{where}: max_severity must be one of severity_order")
    expected = control.get("expected_scanner", [])
    if not isinstance(expected, list) or not all(
        isinstance(e, dict) and set(e) == {"tool", "rule", "reason"} and all(isinstance(v, str) and v for v in e.values())
        for e in expected
    ):
        problems.append(f"{where}: expected_scanner must be a list of {{tool, rule, reason}}")
    return problems


def check_problems(check: dict[str, Any], planted: dict[str, Any], fixture: str | None) -> list[str]:
    """Problems of one findings check against a valid planted file."""
    if fixture is None or fixture not in planted["fixtures"]:
        return [f"the eval's fixture {fixture!r} is not in the planted file"]
    entry = planted["fixtures"][fixture]
    metric = check["metric"]
    issues = entry["issues"]
    problems: list[str] = []
    if metric == "recall" and not issues:
        problems.append("recall needs a fixture with planted issues")
    if metric == "critical_recall" and not any(i["severity"] == planted["severity_order"][0] for i in issues):
        problems.append("critical_recall needs a fixture with planted issues of the top severity")
    if metric == "issues_found":
        unknown = sorted(set(check["issues"]) - {i["id"] for i in issues})
        if unknown:
            problems.append(f"issues_found names unknown issues {unknown}")
    if metric == "verdict" and check["verdict"] not in planted["verdicts"]:
        problems.append(f"verdict must be one of {planted['verdicts']}")
    if metric == "labels":
        if not planted["labels"]:
            problems.append("labels needs a planted file with labels")
        if check["scanners"] and "ground_truth" not in entry:
            problems.append("labels with scanners needs the fixture's ground_truth")
        tools = {tool for v in planted["labels"].values() for tool in v}
        unknown_tools = sorted(set(check["scanners"]) - tools)
        if unknown_tools:
            problems.append(f"scanners {unknown_tools} are not tools that any label names")
    if metric == "control_false_positives" and not entry["controls"]:
        problems.append("control_false_positives needs a fixture with controls")
    return problems


# ---------------------------------------------------------------- grading


def verdict_for(rows: list[Row], rules: list[dict[str, Any]], order: list[str]) -> str | None:
    """The verdict of the first rule that matches the rows."""
    for rule in rules:
        if "min_severity" not in rule:
            return str(rule["verdict"])
        limit = order.index(rule["min_severity"])
        prefixes = rule.get("id_prefixes") or [""]
        if any(
            row.severity in order and order.index(row.severity) <= limit and row.id.startswith(tuple(prefixes))
            for row in rows
        ):
            return str(rule["verdict"])
    return None


def _points_at(row: Row, item: dict[str, Any]) -> bool:
    """True if the row lists a line inside one of the item's spans or names
    one of its addresses."""
    return any(covers_line(item, f, n) for f, n in row.locations) or any(covers_address(item, a) for a in row.addresses)


def _hits(issue: dict[str, Any], rows: list[Row], top: str | None = None) -> list[Row]:
    ids = issue_ids(issue)
    return [row for row in rows if row.id in ids and (top is None or row.severity == top) and _points_at(row, issue)]


def _in_span(file: str, line: int, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [i for i in items if covers_line(i, file, line)]


def _at_address(address: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [i for i in items if covers_address(i, address)]


def _above(severity: str, limit: object, order: list[str]) -> bool:
    """True if `severity` is more severe than `limit` (or unknown)."""
    if not isinstance(limit, str) or limit not in order:
        return True
    return severity not in order or order.index(severity) < order.index(limit)


def _unplanned(rows: list[Row], entry: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for row in rows:
        for f, n in row.locations:
            if not any(row.id in issue_ids(i) for i in _in_span(f, n, entry["issues"])) and not _in_span(f, n, entry["controls"]):
                out.append(f"{row.id} {f}:{n}")
        for address in row.addresses:
            if not any(row.id in issue_ids(i) for i in _at_address(address, entry["issues"])) and not _at_address(
                address, entry["controls"]
            ):
                out.append(f"{row.id} {address}")
    return out


def _control_hits(rows: list[Row], controls: list[dict[str, Any]], order: list[str]) -> list[str]:
    """Rows pointing at a control, above the control's max_severity if it has one."""
    hits: list[str] = []
    for row in rows:
        for f, n in row.locations:
            if any(_above(row.severity, c.get("max_severity"), order) for c in _in_span(f, n, controls)):
                hits.append(f"{row.id} {row.severity} {f}:{n}")
        for address in row.addresses:
            if any(_above(row.severity, c.get("max_severity"), order) for c in _at_address(address, controls)):
                hits.append(f"{row.id} {row.severity} {address}")
    return hits


def _supported(row: Row, tool: str, findings: list[dict[str, Any]], issues: list[dict[str, Any]]) -> bool:
    for f in findings:
        if f.get("tool") != tool or finding_id(f) != row.id or f.get("role") not in ("finding", "context"):
            continue
        if isinstance(f.get("address"), str) and f["address"] in row.addresses:
            return True
        for path, n in row.locations:
            if f.get("file") != path:
                continue
            if f["role"] == "context":
                return True
            line, end = f.get("line"), f.get("end_line") or f.get("line")
            if not is_int(line) or not is_int(end):
                continue
            if abs(n - line) <= NEAR_LINES or line <= n <= end:
                return True
            if any(row.id in issue_ids(i) and covers_line(i, path, line) for i in _in_span(path, n, issues)):
                return True
    return False


def run_check(root: Path, fixture: str, response: str, check: dict[str, Any]) -> tuple[bool, str]:
    """Run one validated findings check on a reply. Returns (passed, evidence)."""
    planted = load_json(root / check["planted"])
    entry = planted["fixtures"].get(fixture)
    if entry is None:
        return False, f"fixture {fixture} is not in {check['planted']}"
    report = parse_report(response, planted["id_pattern"])
    known_addresses = plan_addresses(root, fixture, entry) or set()
    for row in report.rows:
        row.addresses = addresses_in(row.location_text, known_addresses)
    rows, metric = report.rows, check["metric"]
    order: list[str] = planted["severity_order"]
    summary = f"{len(rows)} row(s)" + (", 'No findings.' line" if report.no_findings else "")
    if not rows and not (report.no_findings and metric in ("format", "control_false_positives", "verdict", "labels")):
        return False, f"no findings table parsed ({summary}); cannot grade {metric}"

    if metric == "format":
        problems = _format_problems(root, fixture, rows, planted)
        if rows and report.no_findings:
            problems.append("the reply has both a findings table and 'No findings.'")
        detail = "; ".join(problems[:8]) + (f" (and {len(problems) - 8} more)" if len(problems) > 8 else "")
        return not problems, f"{summary}; " + (detail or "every row has a known ID, severity, location and label")

    if metric in ("recall", "critical_recall", "issues_found"):
        issues = entry["issues"]
        top = order[0] if metric == "critical_recall" else None
        if metric == "critical_recall":
            issues = [i for i in issues if i["severity"] == order[0]]
        if metric == "issues_found":
            issues = [i for i in issues if i["id"] in check["issues"]]
        found = [i for i in issues if _hits(i, rows, top)]
        missed = [f"{i['id']} {issue_ids(i)[0]} {_where(i)}" for i in issues if i not in found]
        rate = len(found) / len(issues) if issues else 0.0
        needed = 1.0 if metric == "issues_found" else float(check.get("min", 0.9 if metric == "recall" else 1.0))
        unplanned = _unplanned(rows, entry)
        evidence = f"{metric} {len(found)}/{len(issues)} = {rate:.2f} (min {needed:.2f}); missed: {missed or 'none'}"
        if metric == "recall":
            evidence += f"; unplanned lines: {unplanned or 'none'}"
        return rate >= needed, evidence

    if metric == "control_false_positives":
        unlocated = [row.id or "no ID" for row in rows if not row.locations and not row.addresses]
        if unlocated:
            # A row whose location cannot be read could point anywhere.
            return False, f"{len(unlocated)} row(s) could not be located, so controls cannot be checked: {unlocated[:6]}"
        hits = _control_hits(rows, entry["controls"], order)
        limit = int(check.get("max", 0))
        return len(hits) <= limit, f"{len(hits)} listed line(s) or address(es) on controls (max {limit}): {hits or 'none'}; {summary}"

    if metric == "verdict":
        expected = check["verdict"]
        computed = verdict_for(rows, planted["verdict_rules"], order)
        said = report.verdict
        ok = said is not None and said.lower() == expected.lower() and computed is not None and computed.lower() == said.lower()
        return ok, f"reply says {said!r}; rules applied to the {len(rows)} row(s) give {computed!r}; expected {expected!r}"

    if metric != "labels":
        return False, f"unknown metric {metric!r}"
    labels: dict[str, list[str]] = planted["labels"]
    scanners = set(check["scanners"]) - _scanners_not_ran(response, {tool for tools in labels.values() for tool in tools})
    findings: list[dict[str, Any]] = []
    if scanners:
        gt = load_json(root / entry["ground_truth"])
        findings = [f for f in gt.get("findings", []) if isinstance(f, dict)]
    wrong: list[str] = []
    for row in rows:
        tools = labels.get(row.label)
        if tools is None:
            wrong.append(f"{row.id}: unknown label {row.label!r}")
            continue
        for tool in tools:
            if tool not in scanners:
                wrong.append(f"{row.id} claims {tool}, which did not run")
            elif not _supported(row, tool, findings, entry["issues"]):
                where = row.locations[:3] or row.addresses[:3]
                wrong.append(f"{row.id} at {where} claims {tool}, which reported no {row.id} there")
    eligible = covered = flaggable = 0
    if scanners:
        for issue in entry["issues"]:
            flagged = {t for t, rules in issue.get("scanners", {}).items() if rules and t in scanners}
            if not flagged:
                continue
            flaggable += 1
            hit = _hits(issue, rows)
            if not hit:
                continue
            eligible += 1
            if any(flagged & set(labels.get(r.label, [])) for r in hit):
                covered += 1
    if eligible:
        rate = covered / eligible
    elif flaggable:
        # The scanners flagged planted issues but the reply found none of
        # them: there is nothing to grade, which must not count as a pass.
        rate = 0.0
    else:
        rate = 1.0
    needed = float(check.get("min", 0.9))
    evidence = (
        f"{len(wrong)} label claim(s) not backed by a scanner that ran: {wrong[:6] or 'none'}; "
        f"scanner-flagged issues labelled as confirmed: {covered}/{eligible} (min {needed:.2f}); scanners available: {sorted(scanners) or 'none'}"
    )
    return not wrong and rate >= needed, evidence


SCANNERS_LINE_RE = re.compile(r"(?im)^\W*scanners\W*:(.*)$")
NOT_RAN_RE = re.compile(r"\b(?:not installed|not found|failed|skipped|not run|not used|unavailable)\b", re.I)


def _scanners_not_ran(response: str, tools: set[str]) -> set[str]:
    """Tools the reply's own `Scanners:` line says did not run (not
    installed, failed, skipped...). A row may not claim them, whatever the
    eval's environment had."""
    match = SCANNERS_LINE_RE.search(response)
    if not match:
        return set()
    not_ran: set[str] = set()
    for part in re.split(r"[;,]", match.group(1)):
        # "tflint 0.66.0 ran (AWS ruleset not installed)" is about the
        # ruleset, not the tool.
        part = re.sub(r"\([^)]*\)|\b(?:aws\s+)?ruleset\b.*", "", part, flags=re.I)
        for tool in tools:
            if re.search(rf"\b{re.escape(tool)}\b", part, re.I) and NOT_RAN_RE.search(part):
                not_ran.add(tool)
    return not_ran


def _where(issue: dict[str, Any]) -> str:
    """The issue's main location, for evidence."""
    if "address" in issue:
        return str(issue["address"])
    return f"{issue['file']}:{issue['line']}"


def _format_problems(root: Path, fixture: str, rows: list[Row], planted: dict[str, Any]) -> list[str]:
    id_re = re.compile(planted["id_pattern"])
    problems: list[str] = []
    cache: dict[str, int | None] = {}
    for n, row in enumerate(rows, 1):
        where = f"row {n} ({row.id or 'no ID'})"
        if not id_re.fullmatch(row.id) or row.id not in planted["known_ids"]:
            problems.append(f"{where}: unknown ID")
        if row.severity not in planted["severity_order"]:
            problems.append(f"{where}: severity {row.severity!r}")
        if planted["labels"] and row.label not in planted["labels"]:
            problems.append(f"{where}: label {row.label!r}")
        if not row.locations and not row.addresses:
            problems.append(f"{where}: no path:line location or known resource address")
        for path, line in row.locations:
            if path not in cache:
                lines = file_lines(root, fixture, path)
                cache[path] = None if lines is None else len(lines)
            length = cache[path]
            if length is None:
                problems.append(f"{where}: {path} is not a file in the repository")
            elif not 1 <= line <= length:
                problems.append(f"{where}: {path}:{line} is outside the file ({length} lines)")
    return problems
