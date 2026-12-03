"""Helpers shared by the repo check scripts. Standard library only (Python 3.10+)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple, TypeGuard

REPO_ROOT = Path(__file__).resolve().parent.parent

# Paths under evals/<skill>/ that are left out of a snapshot's hashes.
# Trigger queries only drive description optimisation; editing them does not
# change how the skill behaves on the graded evals.
UNHASHED_EVAL_PATHS = frozenset({"trigger-queries.json"})
# Raw scanner output kept as evidence for scripts/check_ground_truth.py.
# Grading reads only the normalised file beside it, which stays hashed, so a
# scanner upgrade that changes nothing that matters keeps the snapshot fresh.
UNHASHED_EVAL_PATTERNS = (re.compile(r"^expected/ground-truth/[^/]+/raw/"),)

# Markdown structure shared by the graders: fenced code blocks and HTML
# comments, which readers do not see as headings, lists or tables.
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

# Local clutter that git ignores and a fresh checkout never has. Hashing it
# would make a snapshot taken on one machine look stale on another. Keep
# this in step with .gitignore.
JUNK_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini", "tfplan", "crash.log"})
JUNK_SUFFIXES = (":Zone.Identifier", ".swp", ".swo", "~", ".pyc", ".tfplan")
JUNK_DIRS = frozenset({"__pycache__", ".terraform", ".venv", ".idea", ".vscode"})
JUNK_RE = re.compile(r"^(crash\..*\.log|.*\.tfstate.*)$")


class CheckParams(NamedTuple):
    required: frozenset[str]
    optional: frozenset[str]


# Scripted check types and their parameters, not counting "expectation" and
# "type", which every check has. validate_check() also enforces the rules
# that do not fit this table: front_matter needs equals or matches, and
# section_items needs bullets or subheadings.
CHECK_PARAMS: Mapping[str, CheckParams] = {
    "added_files": CheckParams(frozenset({"count"}), frozenset({"pattern"})),
    "unchanged": CheckParams(frozenset(), frozenset()),
    "front_matter": CheckParams(frozenset(), frozenset({"equals", "matches", "file"})),
    "headings": CheckParams(frozenset({"required"}), frozenset({"file", "target"})),
    "section_items": CheckParams(
        frozenset({"section"}), frozenset({"bullets", "subheadings", "file"})
    ),
    "regex": CheckParams(frozenset({"target", "pattern", "present"}), frozenset({"file", "section"})),
    "findings": CheckParams(
        frozenset({"planted", "metric"}),
        frozenset({"min", "max", "verdict", "scanners", "issues"}),
    ),
    "facts": CheckParams(frozenset({"facts", "metric"}), frozenset({"min", "sections", "target"})),
}
# What a regex, headings or facts check reads: the added file (not for facts),
# the reply, or the deliverable, which is the reply followed by every Markdown file the run
# added. A baseline may answer in a file where the skill answers in chat.
TARGETS = frozenset({"added", "response", "deliverable"})
# Metrics of the findings check (scripts/findings_check.py) and the
# parameters each one accepts beyond planted and metric.
FINDINGS_METRICS: Mapping[str, frozenset[str]] = {
    "format": frozenset(),
    "recall": frozenset({"min"}),
    "critical_recall": frozenset({"min"}),
    "issues_found": frozenset({"issues"}),
    "control_false_positives": frozenset({"max"}),
    "verdict": frozenset({"verdict"}),
    "labels": frozenset({"scanners", "min"}),
}
# The same for the facts check (scripts/facts_check.py).
FACTS_METRICS: Mapping[str, frozenset[str]] = {
    "timeline": frozenset({"min"}),
    "numbers": frozenset({"sections"}),
    "cells": frozenset(),
}


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


@dataclass
class Report:
    """Collects errors and warnings, each tied to a path.

    Paths under `root` are stored relative to it, others as given. Add
    findings only through error() and warn().
    """

    root: Path
    errors: list[tuple[str, str]] = field(default_factory=list, init=False)
    warnings: list[tuple[str, str]] = field(default_factory=list, init=False)

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return path.as_posix()

    def error(self, path: Path, message: str) -> None:
        self.errors.append((self._rel(path), message))

    def warn(self, path: Path, message: str) -> None:
        self.warnings.append((self._rel(path), message))

    def print(self, github: bool) -> None:
        """Print warnings, then errors; as workflow annotations if github."""
        for level, items in (("warning", self.warnings), ("error", self.errors)):
            for path, message in items:
                if github:
                    print(
                        f"::{level} file={_escape_property(path)}::"
                        f"{_escape_data(message)}"
                    )
                else:
                    print(f"{level.upper()} {path}: {message}")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _reject_constant(token: str) -> Any:
    raise ValueError(f"{token} is not valid JSON")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"{token} is too large for a finite number")
    return value


def load_json(path: Path) -> Any:
    """Parse a UTF-8 JSON file strictly.

    Invalid JSON, duplicate object keys, NaN, Infinity or numbers too large
    to be finite, and non-UTF-8 content raise ValueError naming the file. A missing or unreadable file
    raises OSError. Strictness matters here: Python's json module would
    otherwise keep the last of two duplicate keys (as a botched merge
    conflict leaves them) and accept NaN, which compares false with
    everything and so passes any threshold.
    """
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: not UTF-8: {exc}") from exc
    except ValueError as exc:  # includes json.JSONDecodeError
        raise ValueError(f"{path}: invalid JSON: {exc}") from exc


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_junk(path: Path) -> bool:
    """True for local clutter that git ignores (see JUNK_NAMES and friends)."""
    return (
        path.name in JUNK_NAMES
        or path.name.endswith(JUNK_SUFFIXES)
        or bool(JUNK_RE.match(path.name))
        or any(part in JUNK_DIRS for part in path.parts)
    )


def _files_under(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return sorted(p for p in path.rglob("*") if p.is_file() and not is_junk(p))


def symlinks_under(root: Path, skill: str) -> list[Path]:
    """Symbolic links in the snapshot's folders. rglob does not follow
    linked folders, so whatever they point to would escape the hashes."""
    found: list[Path] = []
    for base in (root / "skills" / skill, root / "evals" / skill):
        if base.is_dir():
            found += [p for p in base.rglob("*") if p.is_symlink()]
    return sorted(found)


def snapshot_files(root: Path, skill: str) -> list[Path]:
    """Files a committed eval snapshot depends on.

    Every file on disk under skills/<skill>/ (SKILL.md, references/,
    assets/, scripts/) and under evals/<skill>/ (eval definitions, expected
    results, fixtures), tracked by git or not. Left out: what is_unhashed()
    matches and the local clutter is_junk() matches. Linked folders are not
    followed; check_evals.py reports any symlink as an error.
    """
    evals_dir = root / "evals" / skill
    files = _files_under(root / "skills" / skill)
    files += [p for p in _files_under(evals_dir) if not is_unhashed(p.relative_to(evals_dir).as_posix())]
    return sorted(files)


def is_unhashed(rel: str) -> bool:
    """True for a path under evals/<skill>/ that snapshots do not hash."""
    return rel in UNHASHED_EVAL_PATHS or any(p.match(rel) for p in UNHASHED_EVAL_PATTERNS)


def prose_lines(text: str) -> list[str]:
    """The document's lines with front matter, HTML comments and fenced code
    replaced by blank lines, so headings, list items and tables are only
    counted where a reader would see them. Line numbers are kept."""
    text = COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            lines[: end + 1] = [""] * (end + 1)
    fence: str | None = None
    for index, line in enumerate(lines):
        match = FENCE_RE.match(line)
        marker = match.group(1) if match else None
        if fence is not None:
            if marker and marker[0] == fence[0] and len(marker) >= len(fence) and line.strip() == marker:
                fence = None
            lines[index] = ""
        elif marker:
            fence = marker
            lines[index] = ""
    return lines


def headings_in(lines: list[str]) -> list[tuple[int, str, int]]:
    found: list[tuple[int, str, int]] = []
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if match:
            found.append((len(match.group(1)), match.group(2), index))
    return found


def headings(text: str) -> list[tuple[int, str, int]]:
    """(level, text, line index) for each ATX heading a reader would see."""
    return headings_in(prose_lines(text))


def norm_heading(heading: str) -> str:
    return " ".join(heading.lower().rstrip(":").split())


def section_lines(text: str, section: str) -> tuple[int, list[str]] | None:
    """(heading level, body lines) of the first heading named `section`.

    Body lines come from prose_lines(), so code and comments are blank.
    """
    lines = prose_lines(text)
    found = headings_in(lines)
    for position, (level, title, index) in enumerate(found):
        if norm_heading(title) == norm_heading(section):
            end = next(
                (i for lvl, _, i in found[position + 1 :] if lvl <= level), len(lines)
            )
            return level, lines[index + 1 : end]
    return None


def find_sections(text: str, name: str, raw: bool = False) -> list[list[str]]:
    """Body lines of every section called `name`, or whose heading starts
    with it: "Timeline" finds "3. Timeline (UTC)". Exact names come first.
    For replies, whose headings vary; section_lines() wants the exact name.
    With `raw`, the body keeps fenced code and starts with its heading: what
    a checker must not overlook."""
    lines = prose_lines(text)
    body = COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text).splitlines() if raw else lines
    found = [(level, re.sub(r"^\d+[.)]\s+", "", norm_heading(title)), index) for level, title, index in headings_in(lines)]
    wanted = norm_heading(name)
    exact: list[list[str]] = []
    longer: list[list[str]] = []
    covered = 0  # a matching heading inside a matching section is part of it
    for position, (level, title, index) in enumerate(found):
        if index >= covered and re.match(rf"{re.escape(wanted)}(?![\w-])", title):
            covered = end = next((i for lvl, _, i in found[position + 1 :] if lvl <= level), len(lines))
            (exact if title == wanted else longer).append(body[index if raw else index + 1 : end])
    return exact + longer


def find_section(text: str, name: str) -> list[str] | None:
    """The first of find_sections(), or None."""
    return next(iter(find_sections(text, name)), None)


def hash_files(root: Path, skill: str) -> dict[str, str]:
    """Map of repo-relative POSIX path to sha256 for snapshot_files()."""
    return {
        p.relative_to(root).as_posix(): sha256_file(p)
        for p in snapshot_files(root, skill)
    }


def summarise_changes(expected: Mapping[str, str], actual: Mapping[str, str], limit: int = 10) -> str:
    """Describe how two path-to-hash maps differ, for messages."""
    changed = sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p])
    added = sorted(actual.keys() - expected.keys())
    removed = sorted(expected.keys() - actual.keys())
    parts: list[str] = []
    for label, paths in (("changed", changed), ("new", added), ("removed", removed)):
        if paths:
            more = f" and {len(paths) - limit} more" if len(paths) > limit else ""
            parts.append(f"{label}: {', '.join(paths[:limit])}{more}")
    return "; ".join(parts)


def is_int(value: object) -> TypeGuard[int]:
    """True for real integers; JSON true/false are bools, not counts."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: object) -> TypeGuard[int | float]:
    """True for finite ints and floats, but not bools."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _regex_problem(pattern: object) -> str | None:
    if not isinstance(pattern, str) or not pattern:
        return "must be a non-empty string"
    try:
        re.compile(pattern)
    except re.error as exc:
        return f"is not a valid regular expression: {exc}"
    return None


def validate_check(check: object, n_expectations: int) -> list[str]:
    """Return problems with one scripted check from expected/checks.json."""
    if not isinstance(check, dict):
        return ["check must be an object"]
    check_type = check.get("type")
    if not isinstance(check_type, str) or check_type not in CHECK_PARAMS:
        known = ", ".join(sorted(CHECK_PARAMS))
        return [f"unknown check type {check_type!r} (known: {known})"]

    problems: list[str] = []
    index = check.get("expectation")
    if not is_int(index) or not 0 <= index < n_expectations:
        problems.append(
            f"expectation must be an index from 0 to {n_expectations - 1}"
        )
    params = CHECK_PARAMS[check_type]
    keys = set(check) - {"type", "expectation"}
    for missing in sorted(params.required - keys):
        problems.append(f"{check_type}: missing parameter {missing!r}")
    for unknown in sorted(keys - params.required - params.optional):
        problems.append(f"{check_type}: unknown parameter {unknown!r}")

    for name in ("pattern", "file"):
        if name in check:
            problem = _regex_problem(check[name])
            if problem:
                problems.append(f"{check_type}: {name} {problem}")
    for name in ("count", "bullets", "subheadings"):
        if name in check and (not is_int(check[name]) or check[name] < 0):
            problems.append(f"{check_type}: {name} must be an integer >= 0")

    if check_type == "front_matter":
        if "equals" not in check and "matches" not in check:
            problems.append("front_matter: give equals, matches or both")
        for name in ("equals", "matches"):
            if name not in check:
                continue
            value = check[name]
            if not isinstance(value, dict) or not value or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in value.items()
            ):
                problems.append(
                    f"front_matter: {name} must be a non-empty map of strings to strings"
                )
            elif name == "matches":
                for key, pattern in value.items():
                    problem = _regex_problem(pattern)
                    if problem:
                        problems.append(f"front_matter: matches[{key!r}] {problem}")
    elif check_type == "headings":
        required_headings = check.get("required")
        if not isinstance(required_headings, list) or not required_headings or not all(
            isinstance(h, str) and h.strip() for h in required_headings
        ):
            problems.append("headings: required must be a non-empty list of strings")
        problems += _target_problems(check_type, check, check.get("target", "added"))
    elif check_type == "section_items":
        if "bullets" not in check and "subheadings" not in check:
            problems.append("section_items: give bullets, subheadings or both")
        section = check.get("section")
        if not isinstance(section, str) or not section.strip():
            problems.append("section_items: section must be a non-empty string")
    elif check_type == "regex":
        problems += _target_problems(check_type, check, check.get("target"))
        if not isinstance(check.get("present"), bool):
            problems.append("regex: present must be true or false")
        section = check.get("section", "x")
        if not isinstance(section, str) or not section.strip():
            problems.append("regex: section must be a non-empty string")
    elif check_type == "findings":
        problems += _findings_problems(check)
    elif check_type == "facts":
        problems += _facts_problems(check)
    return problems


def _target_problems(check_type: str, check: dict[str, Any], target: object) -> list[str]:
    if not isinstance(target, str) or target not in TARGETS:
        return [f"{check_type}: target must be one of {', '.join(sorted(TARGETS))}"]
    if target != "added" and "file" in check:
        return [f"{check_type}: file applies only to target 'added'"]
    return []


def _facts_problems(check: dict[str, Any]) -> list[str]:
    """Shape rules of a facts check. The facts file itself is checked by
    check_evals.py, which knows the skill."""
    problems: list[str] = []
    facts = check.get("facts")
    if not isinstance(facts, str) or not facts.endswith(".json"):
        problems.append("facts: facts must be the path of a .json file")
    metric = check.get("metric")
    if not isinstance(metric, str) or metric not in FACTS_METRICS:
        return problems + [f"facts: metric must be one of {', '.join(sorted(FACTS_METRICS))}"]
    if check.get("target", "response") not in ("response", "deliverable"):
        problems.append("facts: target must be response or deliverable")
    for name in sorted(set(check) - {"type", "expectation", "facts", "metric", "target"} - FACTS_METRICS[metric]):
        problems.append(f"facts: {name} does not apply to metric {metric!r}")
    if "min" in check and (not is_number(check["min"]) or not 0 <= check["min"] <= 1):
        problems.append("facts: min must be a number from 0 to 1")
    if metric == "numbers":
        sections = check.get("sections")
        if not isinstance(sections, list) or not sections or not all(isinstance(s, str) and s.strip() for s in sections):
            problems.append("facts: metric numbers needs sections, a non-empty list of headings")
    return problems


def _findings_problems(check: dict[str, Any]) -> list[str]:
    """Shape rules of a findings check. The planted file itself is checked
    by check_evals.py, which knows the skill."""
    problems: list[str] = []
    planted = check.get("planted")
    if not isinstance(planted, str) or not planted.endswith(".json"):
        problems.append("findings: planted must be the path of a .json file")
    metric = check.get("metric")
    if not isinstance(metric, str) or metric not in FINDINGS_METRICS:
        known = ", ".join(sorted(FINDINGS_METRICS))
        return problems + [f"findings: metric must be one of {known}"]
    allowed = FINDINGS_METRICS[metric]
    for name in sorted(set(check) - {"type", "expectation", "planted", "metric"} - allowed):
        problems.append(f"findings: {name} does not apply to metric {metric!r}")
    if "min" in check and (not is_number(check["min"]) or not 0 <= check["min"] <= 1):
        problems.append("findings: min must be a number from 0 to 1")
    if "max" in check and (not is_int(check["max"]) or check["max"] < 0):
        problems.append("findings: max must be an integer >= 0")
    if metric == "verdict" and (not isinstance(check.get("verdict"), str) or not check["verdict"].strip()):
        problems.append("findings: metric verdict needs a verdict string")
    if metric == "labels":
        scanners = check.get("scanners")
        if not isinstance(scanners, list) or not all(isinstance(s, str) and s for s in scanners):
            problems.append("findings: metric labels needs scanners, a list of tool names (may be empty)")
    if metric == "issues_found":
        issues = check.get("issues")
        if not isinstance(issues, list) or not issues or not all(isinstance(i, str) and i for i in issues):
            problems.append("findings: metric issues_found needs issues, a non-empty list of planted issue ids")
    return problems
