"""Grade a review skill's report against planted issues. Standard library only.

A review skill (github-actions-review today, terraform-review later) answers
with a verdict line, a scanner line and a findings table:

    **Verdict: Block** (rule 1: ...)
    Scanners: zizmor 1.33.1 (offline) ran; actionlint 1.7.12 ran
    | ID | Severity | Location | Finding | Source |
    | GHA-SEC-005 | critical | `.github/workflows/pr-preview.yml:18` | ... | confirmed by zizmor |

or the line "No findings." instead of the table. The planted file
(evals/<skill>/expected/planted-issues.json) lists, per fixture, the issues
the fixture contains and the control spans no finding may point at, plus the
skill's ID pattern, severities, labels and verdict rules, so this module
holds nothing skill-specific.

grade_evals.py calls run_check() for checks of type "findings";
check_evals.py calls validate_planted() and check_problems().

Matching rules:
- A row hits every planted issue whose gha_ids include the row's ID and
  whose span (same file) contains one of the row's listed lines.
- Listed lines outside every span of the row's ID are "unplanned"; recall
  lists them in its evidence for the grader. A listed line on a control
  span fails control_false_positives.
- A range such as 12-15 counts as its first line.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from common import is_int, load_json, prose_lines

PLANTED_KEYS = frozenset(
    {"id_pattern", "known_ids", "severity_order", "labels", "verdicts", "verdict_rules", "scanner_versions", "fixtures"}
)
FIXTURE_KEYS = frozenset({"ground_truth", "issues", "controls"})
ISSUE_KEYS = frozenset({"id", "gha_ids", "severity", "file", "line", "span", "anchor", "scanners", "note"})
CONTROL_KEYS = frozenset({"file", "span", "note", "expected_scanner"})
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


@dataclass
class Report:
    rows: list[Row] = field(default_factory=list)
    verdict: str | None = None
    no_findings: bool = False


# ---------------------------------------------------------------- parsing


def _clean(cell: str) -> str:
    return cell.replace("`", "").replace("**", "").replace("__", "").strip()


def _cells(line: str) -> list[str] | None:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return None
    inner = stripped[1:-1] if stripped.endswith("|") and len(stripped) > 1 else stripped[1:]
    return [c.strip() for c in CELL_SPLIT_RE.split(inner)]


def parse_locations(cell: str) -> list[tuple[str, int]]:
    """(path, line) pairs in a Location cell: `a.yml:3, 9` or `a.yml:3`, `b.yml:5`."""
    found: list[tuple[str, int]] = []
    for path, lines in LOCATION_RE.findall(_clean(cell)):
        path = posixpath.normpath(path)  # "./a.yml" and "a.yml" are one file
        for part in lines.split(","):
            first = re.split(r"[-–]", part.strip())[0].strip()
            if first.isdigit():
                found.append((path, int(first)))
    return found


def _row_from(cells: list[str], columns: dict[str, int]) -> Row:
    def cell(name: str) -> str:
        index = columns.get(name)
        return cells[index] if index is not None and index < len(cells) else ""

    return Row(
        id=_clean(cell("id")),
        severity=_clean(cell("severity")).lower(),
        locations=parse_locations(cell("location")),
        label=PAREN_TAIL_RE.sub("", _clean(cell("source")).lower()).rstrip("."),
        text=_clean(cell("finding")),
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
        cells = _cells(line)
        if cells is None:
            columns = None
            if report.verdict is None:
                match = VERDICT_RE.search(line)
                if match:
                    report.verdict = match.group(1).strip()
            if NO_FINDINGS_RE.match(line):
                report.no_findings = True
            continue
        cleaned = [_clean(c).lower() for c in cells]
        if all(SEPARATOR_RE.match(c.replace(" ", "")) for c in cleaned if c) and any(cleaned):
            continue
        if "id" in cleaned and "location" in cleaned:
            is_findings = not excluded and all(name in cleaned for name in REQUIRED_HEADER)
            columns = {name: cleaned.index(name) for name in HEADER_NAMES if name in cleaned} if is_findings else {}
            continue
        if excluded or columns == {}:
            continue  # a table that does not list findings
        first = _clean(cells[0]) if cells else ""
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


def _file_lines(root: Path, fixture: str, rel: object) -> list[str] | None:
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
    if not isinstance(labels, dict) or not labels or not all(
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
        return ["must be an object with issues, controls and optional ground_truth"]
    problems: list[str] = []
    gt = entry.get("ground_truth")
    if gt is not None and (not isinstance(gt, str) or not (root / gt).is_file()):
        problems.append("ground_truth must name an existing file")
    issues, controls = entry.get("issues"), entry.get("controls")
    if not isinstance(issues, list) or not isinstance(controls, list):
        return problems + ["issues and controls must be lists"]
    seen: set[str] = set()
    for n, issue in enumerate(issues):
        where = f"issues[{n}]"
        if not isinstance(issue, dict) or set(issue) - ISSUE_KEYS or not {"id", "gha_ids", "severity", "file", "line", "span", "anchor"} <= set(issue):
            problems.append(f"{where}: needs id, gha_ids, severity, file, line, span and anchor (optional scanners, note)")
            continue
        if not isinstance(issue["id"], str) or issue["id"] in seen:
            problems.append(f"{where}: id must be a unique string")
        seen.add(str(issue["id"]))
        if not isinstance(issue["gha_ids"], list) or not issue["gha_ids"] or not all(i in known for i in issue["gha_ids"]):
            problems.append(f"{where}: gha_ids must be a non-empty list of known_ids")
        if issue["severity"] not in order:
            problems.append(f"{where}: severity must be one of severity_order")
        lines = _file_lines(root, fixture, issue["file"])
        if lines is None:
            problems.append(f"{where}: file {issue['file']!r} is not a file in the fixture")
            continue
        span, line = issue["span"], issue["line"]
        if not _span_ok(span) or span[1] > len(lines) or not is_int(line) or not span[0] <= line <= span[1]:
            problems.append(f"{where}: span must be [first, last] within the file and contain line")
            continue
        if not isinstance(issue["anchor"], str) or not issue["anchor"] or not any(
            issue["anchor"] in text for text in lines[span[0] - 1 : span[1]]
        ):
            problems.append(f"{where}: anchor {issue['anchor']!r} is not inside its span (did the fixture move?)")
        scanners = issue.get("scanners", {})
        if not isinstance(scanners, dict) or not all(
            isinstance(t, str) and isinstance(r, list) and all(isinstance(x, str) for x in r) for t, r in scanners.items()
        ):
            problems.append(f"{where}: scanners must map tool names to lists of rule names")
        elif tools is not None and set(scanners) - tools:
            problems.append(f"{where}: scanners names tools {sorted(set(scanners) - tools)} that no label mentions")
    for n, control in enumerate(controls):
        where = f"controls[{n}]"
        if isinstance(control, dict) and _span_ok(control.get("span")):
            for issue in issues:
                if (
                    isinstance(issue, dict)
                    and issue.get("file") == control.get("file")
                    and _span_ok(issue.get("span"))
                    and issue["span"][0] <= control["span"][1]
                    and control["span"][0] <= issue["span"][1]
                ):
                    problems.append(
                        f"{where}: span overlaps issue {issue.get('id')!r}, so a correct finding would count as a false positive"
                    )
        if not isinstance(control, dict) or set(control) - CONTROL_KEYS or not {"file", "span"} <= set(control):
            problems.append(f"{where}: needs file and span (optional note, expected_scanner)")
            continue
        lines = _file_lines(root, fixture, control["file"])
        if lines is None or not _span_ok(control["span"]) or control["span"][1] > len(lines):
            problems.append(f"{where}: file must be in the fixture and span within it")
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


def _hits(issue: dict[str, Any], rows: list[Row], top: str | None = None) -> list[Row]:
    first, last = issue["span"]
    return [
        row
        for row in rows
        if row.id in issue["gha_ids"]
        and (top is None or row.severity == top)
        and any(f == issue["file"] and first <= n <= last for f, n in row.locations)
    ]


def _in_span(file: str, line: int, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [i for i in items if i["file"] == file and i["span"][0] <= line <= i["span"][1]]


def _unplanned(rows: list[Row], entry: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for row in rows:
        for f, n in row.locations:
            if not any(row.id in i["gha_ids"] for i in _in_span(f, n, entry["issues"])) and not _in_span(f, n, entry["controls"]):
                out.append(f"{row.id} {f}:{n}")
    return out


def _supported(row: Row, tool: str, findings: list[dict[str, Any]], issues: list[dict[str, Any]]) -> bool:
    for f in findings:
        if f.get("tool") != tool or f.get("gha_id") != row.id or f.get("role") not in ("finding", "context"):
            continue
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
            if any(row.id in i["gha_ids"] and i["span"][0] <= line <= i["span"][1] for i in _in_span(path, n, issues)):
                return True
    return False


def run_check(root: Path, fixture: str, response: str, check: dict[str, Any]) -> tuple[bool, str]:
    """Run one validated findings check on a reply. Returns (passed, evidence)."""
    planted = load_json(root / check["planted"])
    entry = planted["fixtures"].get(fixture)
    if entry is None:
        return False, f"fixture {fixture} is not in {check['planted']}"
    report = parse_report(response, planted["id_pattern"])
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
        missed = [f"{i['id']} {i['gha_ids'][0]} {i['file']}:{i['line']}" for i in issues if i not in found]
        rate = len(found) / len(issues) if issues else 0.0
        needed = 1.0 if metric == "issues_found" else float(check.get("min", 0.9 if metric == "recall" else 1.0))
        unplanned = _unplanned(rows, entry)
        evidence = f"{metric} {len(found)}/{len(issues)} = {rate:.2f} (min {needed:.2f}); missed: {missed or 'none'}"
        if metric == "recall":
            evidence += f"; unplanned lines: {unplanned or 'none'}"
        return rate >= needed, evidence

    if metric == "control_false_positives":
        hits = [f"{row.id} {f}:{n}" for row in rows for f, n in row.locations if _in_span(f, n, entry["controls"])]
        limit = int(check.get("max", 0))
        return len(hits) <= limit, f"{len(hits)} listed line(s) on control spans (max {limit}): {hits or 'none'}; {summary}"

    if metric == "verdict":
        expected = check["verdict"]
        computed = verdict_for(rows, planted["verdict_rules"], order)
        said = report.verdict
        ok = said is not None and said.lower() == expected.lower() and computed is not None and computed.lower() == said.lower()
        return ok, f"reply says {said!r}; rules applied to the {len(rows)} row(s) give {computed!r}; expected {expected!r}"

    if metric != "labels":
        return False, f"unknown metric {metric!r}"
    scanners = set(check["scanners"])
    labels: dict[str, list[str]] = planted["labels"]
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
                wrong.append(f"{row.id} at {row.locations[:3]} claims {tool}, which reported no {row.id} there")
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
        if row.label not in planted["labels"]:
            problems.append(f"{where}: label {row.label!r}")
        if not row.locations:
            problems.append(f"{where}: no path:line location")
        for path, line in row.locations:
            if path not in cache:
                lines = _file_lines(root, fixture, path)
                cache[path] = None if lines is None else len(lines)
            length = cache[path]
            if length is None:
                problems.append(f"{where}: {path} is not a file in the repository")
            elif not 1 <= line <= length:
                problems.append(f"{where}: {path}:{line} is outside the file ({length} lines)")
    return problems
