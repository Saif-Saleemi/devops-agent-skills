#!/usr/bin/env python3
"""Check skills and plugin manifests against the Agent Skills spec and repo rules.

For every skills/<name>/ folder (skill-creator's *-workspace folders are
skipped, as .gitignore ignores them):

- SKILL.md exists and starts with front matter in the YAML subset that
  parse_front_matter() reads;
- the front matter uses only the keys this repo allows, a subset of the
  spec: name, description and license, plus compatibility for a skill that
  needs particular tools (the spec's metadata and allowed-tools are not
  used here);
- name is 1-64 characters of a-z, 0-9 and single hyphens, does not start
  or end with a hyphen, and matches the folder name;
- description is 1-1024 characters with no angle brackets;
- license is MIT, the repository's licence;
- compatibility, if present, is 1-500 characters;
- the body after the front matter is under 500 lines;
- every link, image and reference-style link definition in SKILL.md
  outside code (including link text wrapped over lines) resolves to an
  existing path inside the skill folder, so the folder still works when
  copied on its own;
- no folder in skills/ that holds a SKILL.md uses the reserved -workspace
  suffix.

It also checks the plugin manifests. plugin.json has a kebab-case name, a
semver version, author.name and license MIT. marketplace.json has a valid
name, owner.name and exactly one plugin entry, with source "./" and the
plugin's name, and with neither version (plugin.json is the single source)
nor skills (on a root-source entry that replaces the default skills/ scan).

`skills-ref validate` and `claude plugin validate --strict` remain the
reference validators; this script adds the repo rules and needs only
Python 3.10 or later. Exit status: 0 when there are no errors, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from common import REPO_ROOT, Report, load_json

ALLOWED_KEYS = ("name", "description", "license", "compatibility")
SPEC_ONLY_KEYS = frozenset({"allowed-tools", "metadata"})
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:[ \t]+(.*))?$")
BLOCK_RE = re.compile(r"^[>|][+-]?$")
MARKETPLACE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
# Any "](target" in a paragraph: catches wrapped link text, nested brackets
# and linked images. Reporting a few extra targets only makes the check
# stricter.
LINK_TARGET_RE = re.compile(r"\]\(\s*(?:<([^>\n]*)>|([^)\s]+))")
# Reference definitions; footnote labels ([^1]: ...) are not links.
REF_DEF_RE = re.compile(
    r"^ {0,3}(?:> ?)*\[(?!\^)[^\]]+\]:[ \t]*\n?[ \t]*(?:<([^>\n]*)>|(\S+))"
    r"(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?[ \t]*$",
    re.M,
)
# Inline code spans: a backtick run closed by a run of exactly the same length.
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.S)
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# A plain YAML scalar must not start with one of these (YAML 1.2, 7.3.3).
PLAIN_START = tuple("[]{},#&*!|>'\"%@`")
# Plain values YAML (1.1, as PyYAML reads it) resolves to a number or a date.
NON_STRING_RE = re.compile(
    r"^(?:[-+]?(?:0|[1-9][0-9_]*)"            # int
    r"|0[0-7_]+|0x[0-9a-fA-F_]+|0b[01_]+"     # octal, hex, binary
    r"|[-+]?(?:[0-9][0-9_]*)?\.[0-9_]*(?:[eE][-+]?[0-9]+)?"  # float
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?"     # 12:30
    r"|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt ].*)?)$"          # dates
)
# Plain values YAML resolves to null or a boolean instead of a string.
_BOOL_WORDS = ("true", "false", "yes", "no", "on", "off")
NON_STRINGS = frozenset(
    {"~", "null", "Null", "NULL"}
    | {spelling(word) for word in _BOOL_WORDS for spelling in (str.lower, str.title, str.upper)}
)
MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_COMPATIBILITY = 500
MAX_BODY_LINES = 500

FrontMatter = dict[str, str | dict[str, str]]
# Whitespace other than space and tab, and control characters.
OTHER_SPACE_RE = re.compile(r"[^\S \t]|[\x00-\x08\x0b-\x1f\x7f]")


class FrontMatterError(ValueError):
    """Front matter that this checker cannot read safely."""


def _plain_problem(value: str) -> str | None:
    if value.startswith(PLAIN_START):
        return f"starts with {value[0]!r}"
    if value in ("-", "?", ":") or value.startswith(("- ", "? ", ": ")):
        return f"starts with {value[:2]!r}"
    if ": " in value or ":\t" in value or value.endswith(":"):
        return "contains ': ' or ends with ':'"
    if " #" in value or "\t#" in value:
        return "contains ' #', which starts a YAML comment"
    if value in NON_STRINGS:
        return "is read by YAML as null or true/false"
    if NON_STRING_RE.match(value):
        return "is read by YAML as a number or a date"
    return None


def _scalar(raw: str, line_no: int) -> str:
    """Parse a single-line YAML scalar: plain, 'single' or "double" quoted.

    Double-quoted values are decoded as JSON strings, so YAML-only escapes
    are rejected. Plain values that YAML would read differently from this
    parser raise FrontMatterError and must be quoted.
    """
    if raw.startswith('"'):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FrontMatterError(f"line {line_no}: bad double-quoted string") from exc
        if not isinstance(value, str):
            raise FrontMatterError(f"line {line_no}: expected a string")
        return value
    if raw.startswith("'"):
        if len(raw) < 2 or not raw.endswith("'"):
            raise FrontMatterError(f"line {line_no}: unterminated single-quoted string")
        inner = raw[1:-1]
        if "'" in inner.replace("''", ""):
            raise FrontMatterError(
                f"line {line_no}: single quote inside a single-quoted string (write '')"
            )
        return inner.replace("''", "'")
    value = raw.strip()
    problem = _plain_problem(value)
    if problem:
        raise FrontMatterError(f"line {line_no}: value needs quotes: it {problem}")
    return value


def parse_front_matter(text: str) -> tuple[FrontMatter, list[str]]:
    """Split SKILL.md into (front matter, body lines).

    Supports the YAML subset skills need: `key: value` lines with plain or
    quoted single-line scalars, `>`/`|` block scalars, and one level of
    nested mapping (as used by `metadata`). Constructs it recognises as
    unsupported or ambiguous (flow collections, anchors, tags, block lists,
    unquoted ': ' or ' #', null and boolean spellings) raise
    FrontMatterError, because a mis-parsed description is worse than a clear
    error.
    """
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        raise FrontMatterError("SKILL.md must start with '---' front matter")
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if end is None:
        raise FrontMatterError("front matter has no closing '---'")

    data: FrontMatter = {}
    index = 1
    while index < end:
        line = lines[index]
        line_no = index + 1
        if OTHER_SPACE_RE.search(line):
            raise FrontMatterError(
                f"line {line_no}: contains a non-ASCII space or control character; YAML does not treat it as a space"
            )
        if not line.strip() or line.lstrip().startswith("#"):
            index += 1
            continue
        match = KEY_RE.match(line)
        if not match:
            raise FrontMatterError(f"line {line_no}: expected 'key: value'")
        key, raw = match.group(1), (match.group(2) or "").rstrip()
        if key in data:
            raise FrontMatterError(f"line {line_no}: duplicate key {key!r}")
        index += 1
        if BLOCK_RE.match(raw):
            block: list[str] = []
            while index < end and (not lines[index].strip() or lines[index][0] in " \t"):
                block.append(lines[index].strip())
                index += 1
            joiner = " " if raw.startswith(">") else "\n"
            data[key] = joiner.join(block).strip()
        elif raw == "":
            mapping: dict[str, str] = {}
            while index < end and lines[index][:1] in (" ", "\t") and lines[index].strip():
                nested = KEY_RE.match(lines[index].strip())
                if not nested or nested.group(2) is None:
                    raise FrontMatterError(f"line {index + 1}: expected nested 'key: value'")
                mapping[nested.group(1)] = _scalar(nested.group(2).rstrip(), index + 1)
                index += 1
            data[key] = mapping
        else:
            data[key] = _scalar(raw, line_no)
    return data, lines[end + 1 :]


def _paragraphs(body: list[str]) -> list[str]:
    """Runs of non-blank lines outside fenced code, joined with newlines."""
    paragraphs: list[str] = []
    current: list[str] = []
    fence: str | None = None
    for line in body:
        match = FENCE_RE.match(line)
        marker = match.group(1) if match else None
        if fence is not None:
            # A fence closes only with the same character, at least as long.
            if (
                marker is not None
                and marker[0] == fence[0]
                and len(marker) >= len(fence)
                and line.strip() == marker
            ):
                fence = None
            continue
        if marker is not None or not line.strip():
            if current:
                paragraphs.append("\n".join(current))
                current = []
            if marker is not None:
                fence = marker
            continue
        current.append(line)
    if current:
        paragraphs.append("\n".join(current))
    return paragraphs


def relative_links(body: list[str]) -> list[str]:
    """Targets of links, images and reference definitions outside code that
    point at local paths (not URLs or #anchors)."""
    targets: list[str] = []
    for paragraph in _paragraphs(body):
        text = INLINE_CODE_RE.sub("", paragraph)
        found = [a or b for a, b in LINK_TARGET_RE.findall(text)]
        found += [a or b for a, b in REF_DEF_RE.findall(text)]
        for target in found:
            if not target or target.startswith("#") or SCHEME_RE.match(target):
                continue
            targets.append(target)
    return targets


def check_skill(skill_dir: Path, report: Report) -> None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        report.error(skill_dir, "SKILL.md is missing")
        return
    try:
        front, body = parse_front_matter(skill_md.read_text(encoding="utf-8"))
    except (FrontMatterError, UnicodeDecodeError) as exc:
        report.error(skill_md, str(exc))
        return

    for key in sorted(set(front) - set(ALLOWED_KEYS)):
        if key in SPEC_ONLY_KEYS:
            report.error(skill_md, f"{key!r} is allowed by the spec but not used in this repo")
        else:
            report.error(skill_md, f"{key!r} is not an Agent Skills frontmatter key")

    name = front.get("name")
    if not isinstance(name, str) or not name:
        report.error(skill_md, "name is required")
    else:
        if len(name) > MAX_NAME:
            report.error(skill_md, f"name is longer than {MAX_NAME} characters")
        if not NAME_RE.match(name):
            report.error(
                skill_md,
                "name must be lowercase a-z, 0-9 and single hyphens, "
                "with no leading or trailing hyphen",
            )
        if name != skill_dir.name:
            report.error(skill_md, f"name {name!r} must match the folder {skill_dir.name!r}")

    description = front.get("description")
    if not isinstance(description, str) or not description.strip():
        report.error(skill_md, "description is required")
    else:
        if len(description) > MAX_DESCRIPTION:
            report.error(
                skill_md,
                f"description is {len(description)} characters, limit is {MAX_DESCRIPTION}",
            )
        if "<" in description or ">" in description:
            report.error(skill_md, "description must not contain angle brackets")

    if front.get("license") != "MIT":
        report.error(skill_md, "license must be MIT, the repository licence")

    compatibility = front.get("compatibility")
    if compatibility is not None and (
        not isinstance(compatibility, str)
        or not 1 <= len(compatibility) <= MAX_COMPATIBILITY
    ):
        report.error(skill_md, f"compatibility must be 1-{MAX_COMPATIBILITY} characters")

    if len(body) >= MAX_BODY_LINES:
        report.error(skill_md, f"body is {len(body)} lines, keep it under {MAX_BODY_LINES}")

    root = skill_dir.resolve()
    for target in relative_links(body):
        path_part = unquote(target.split("#", 1)[0].split("?", 1)[0])
        if not path_part:
            continue
        try:
            resolved = (skill_dir / path_part).resolve()
        except (ValueError, OSError):
            report.error(skill_md, f"link {target!r} is not a valid path")
            continue
        if not resolved.is_relative_to(root):
            report.error(skill_md, f"link {target!r} leaves the skill folder")
        elif not resolved.exists():
            report.error(skill_md, f"link {target!r} points to a missing file")


def _load_manifest(path: Path, report: Report) -> dict[str, Any] | None:
    if not path.is_file():
        report.error(path, "file is missing")
        return None
    try:
        data = load_json(path)
    except ValueError as exc:
        report.error(path, str(exc))
        return None
    if not isinstance(data, dict):
        report.error(path, "top level must be an object")
        return None
    return data


def check_plugin(root: Path, report: Report) -> None:
    plugin_path = root / ".claude-plugin" / "plugin.json"
    market_path = root / ".claude-plugin" / "marketplace.json"
    plugin = _load_manifest(plugin_path, report)
    market = _load_manifest(market_path, report)

    plugin_name = None
    if plugin is not None:
        plugin_name = plugin.get("name")
        if not isinstance(plugin_name, str) or not NAME_RE.match(plugin_name):
            report.error(plugin_path, "name must be kebab-case")
        version = plugin.get("version")
        if not isinstance(version, str) or not SEMVER_RE.match(version):
            report.error(plugin_path, "version must be semver, such as 0.1.0")
        author = plugin.get("author")
        if not isinstance(author, dict) or not author.get("name"):
            report.error(plugin_path, "author.name is required")
        if plugin.get("license") != "MIT":
            report.error(plugin_path, "license must be MIT")

    if market is None:
        return
    name = market.get("name")
    if not isinstance(name, str) or not MARKETPLACE_NAME_RE.match(name) or ".." in name:
        report.error(market_path, "name must use letters, digits, '.', '_' and '-'")
    owner = market.get("owner")
    if not isinstance(owner, dict) or not owner.get("name"):
        report.error(market_path, "owner.name is required")
    entries = market.get("plugins")
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        report.error(market_path, "plugins must hold exactly one entry, this repo's plugin")
        return
    entry = entries[0]
    if entry.get("source") != "./":
        report.error(market_path, "the entry's source must be './' (the repository root)")
    if plugin_name is not None and entry.get("name") != plugin_name:
        report.error(market_path, f"the entry's name must equal plugin.json's {plugin_name!r}")
    if "version" in entry:
        report.error(market_path, "set version only in plugin.json")
    if "skills" in entry:
        report.error(market_path, "do not set skills: it replaces the default skills/ scan")


def skill_dirs(root: Path) -> list[Path]:
    skills = root / "skills"
    if not skills.is_dir():
        return []
    return sorted(
        p for p in skills.iterdir() if p.is_dir() and not p.name.endswith("-workspace")
    )


def run_checks(root: Path) -> tuple[Report, int]:
    report = Report(root)
    dirs = skill_dirs(root)
    if not dirs:
        report.error(root / "skills", "no skills found")
    skills = root / "skills"
    if skills.is_dir():
        for path in sorted(skills.iterdir()):
            if path.name.endswith("-workspace") and (path / "SKILL.md").is_file():
                report.error(path, "names ending in -workspace are reserved for skill-creator workspaces")
    for skill_dir in dirs:
        check_skill(skill_dir, report)
    check_plugin(root, report)
    return report, len(dirs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT, help="repository root (default: this repo)"
    )
    args = parser.parse_args(argv)
    report, count = run_checks(args.root.resolve())
    report.print(github=os.environ.get("GITHUB_ACTIONS") == "true")
    print(f"check_skills: {count} skill(s), {len(report.errors)} error(s)")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
