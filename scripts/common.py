"""Helpers shared by the repo check scripts. Standard library only."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeGuard

REPO_ROOT = Path(__file__).resolve().parent.parent

# Paths under evals/<skill>/ that are left out of a snapshot's hashes.
# Trigger queries only drive description optimisation; editing them does not
# change how the skill behaves on the graded evals.
UNHASHED_EVAL_PATHS = frozenset({"trigger-queries.json"})

# Scripted check types: (required parameters, optional parameters), not
# counting "expectation" and "type", which every check has.
CHECK_PARAMS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "added_files": (frozenset({"count"}), frozenset({"pattern"})),
    "unchanged": (frozenset(), frozenset()),
    "front_matter": (frozenset(), frozenset({"equals", "matches", "file"})),
    "headings": (frozenset({"required"}), frozenset({"file"})),
    "section_items": (
        frozenset({"section"}),
        frozenset({"bullets", "subheadings", "file"}),
    ),
    "regex": (frozenset({"target", "pattern", "present"}), frozenset({"file"})),
}
REGEX_TARGETS = frozenset({"added", "response"})


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


@dataclass
class Report:
    """Collects errors and warnings, each tied to a repo-relative path."""

    root: Path
    errors: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[tuple[str, str]] = field(default_factory=list)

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
        for level, items in (("warning", self.warnings), ("error", self.errors)):
            for path, message in items:
                if github:
                    print(
                        f"::{level} file={_escape_property(path)}::"
                        f"{_escape_data(message)}"
                    )
                else:
                    print(f"{level.upper()} {path}: {message}")


def load_json(path: Path) -> Any:
    """Parse a JSON file. Raises ValueError that names the file."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path}: not UTF-8: {exc}") from exc


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files_under(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return sorted(
        p
        for p in path.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


def snapshot_files(root: Path, skill: str) -> list[Path]:
    """Files a committed eval snapshot depends on.

    That is everything in skills/<skill>/ (SKILL.md, references/, assets/,
    scripts/) plus the eval definitions and fixtures in evals/<skill>/.
    """
    evals_dir = root / "evals" / skill
    files = _files_under(root / "skills" / skill)
    files += [
        p
        for p in _files_under(evals_dir)
        if p.relative_to(evals_dir).as_posix() not in UNHASHED_EVAL_PATHS
    ]
    return sorted(files)


def hash_files(root: Path, skill: str) -> dict[str, str]:
    """Map of repo-relative POSIX path to sha256 for snapshot_files()."""
    return {
        p.relative_to(root).as_posix(): sha256_file(p)
        for p in snapshot_files(root, skill)
    }


def is_int(value: object) -> TypeGuard[int]:
    """True for real integers; JSON true/false are bools, not counts."""
    return isinstance(value, int) and not isinstance(value, bool)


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
    problems: list[str] = []
    check_type = check.get("type")
    if check_type not in CHECK_PARAMS:
        known = ", ".join(sorted(CHECK_PARAMS))
        return [f"unknown check type {check_type!r} (known: {known})"]
    index = check.get("expectation")
    if not is_int(index) or not 0 <= index < n_expectations:
        problems.append(
            f"expectation must be an index from 0 to {n_expectations - 1}"
        )
    required, optional = CHECK_PARAMS[check_type]
    keys = set(check) - {"type", "expectation"}
    for missing in sorted(required - keys):
        problems.append(f"{check_type}: missing parameter {missing!r}")
    for unknown in sorted(keys - required - optional):
        problems.append(f"{check_type}: unknown parameter {unknown!r}")

    for name in ("pattern", "file"):
        if name in check:
            problem = _regex_problem(check[name])
            if problem:
                problems.append(f"{check_type}: {name} {problem}")
    for name in ("count", "bullets", "subheadings"):
        if name in check and (not is_int(check[name]) or check[name] < 0):
            problems.append(f"{check_type}: {name} must be an integer >= 0")
    if check_type == "section_items" and not (
        "bullets" in check or "subheadings" in check
    ):
        problems.append("section_items: give bullets, subheadings or both")
    if check_type == "front_matter":
        if "equals" not in check and "matches" not in check:
            problems.append("front_matter: give equals, matches or both")
        for name in ("equals", "matches"):
            value = check.get(name, {})
            if not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in value.items()
            ):
                problems.append(
                    f"front_matter: {name} must map strings to strings"
                )
            elif name == "matches":
                for key, pattern in value.items():
                    problem = _regex_problem(pattern)
                    if problem:
                        problems.append(
                            f"front_matter: matches[{key!r}] {problem}"
                        )
    if check_type == "headings":
        required_headings = check.get("required")
        if not isinstance(required_headings, list) or not required_headings or not all(
            isinstance(h, str) and h.strip() for h in required_headings
        ):
            problems.append("headings: required must be a non-empty list of strings")
    if check_type == "section_items":
        section = check.get("section")
        if not isinstance(section, str) or not section.strip():
            problems.append("section_items: section must be a non-empty string")
    if check_type == "regex":
        if check.get("target") not in REGEX_TARGETS:
            targets = ", ".join(sorted(REGEX_TARGETS))
            problems.append(f"regex: target must be one of {targets}")
        if not isinstance(check.get("present"), bool):
            problems.append("regex: present must be true or false")
    return problems
