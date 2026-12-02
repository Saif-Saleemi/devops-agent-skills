#!/usr/bin/env python3
"""Run tflint, checkov and (if installed) trivy on Terraform, read-only and
offline, and print one normalised JSON document on stdout.

Part of the terraform-review skill. Standard library only (Python 3.10+).

    python3 run_tf_scanners.py [PATH ...]

Run it from the repository root. Each PATH (default ".") is a folder or a
file inside it: `.tf`, `.tf.json`, `.tfvars`, `.tfvars.json`, or a plan
JSON from `terraform show -json`. The script never runs Terraform, never
installs or downloads anything, never passes `--init` or `--fix`, and
writes nothing in the repository:

- The tools scan a **sanitised copy**: only regular `*.tf`, `*.tf.json`,
  `*.tfvars` and `*.tfvars.json` files (and a plan JSON for plan-only
  reviews), with their relative paths. Dotfiles and symlinks are never
  copied, and dot-folders and node_modules are skipped unless the code
  calls a local module there. So a `.checkov.yaml` (which checkov reads
  from the folder it scans, and whose `external-checks-dir` runs Python),
  a `.tflint.hcl` or a `.tflint.d/plugins` folder in the reviewed
  repository can neither configure the tools nor make them run its code.
- The copy and an empty working folder (also the tools' HOME) are
  owner-only temporary folders, removed when the script ends, even when a
  tool fails or times out: `*.tfvars` files can hold secrets.
- Each tool gets an allowlisted environment, not a copy of ours: no cloud
  credentials, no API keys, no tool configuration variables.
- tflint gets the skill's own config: the Terraform ruleset's recommended
  preset, and the AWS ruleset when the user has installed it. checkov runs
  without uploads, downloads, external modules or an update check. trivy,
  if already installed, runs without check updates, version check or
  telemetry, and its findings are leads only: they never confirm a
  finding. trivy downloads every remote module source it sees, so it is
  skipped when the code calls one, a module block cannot be read, or the
  script cannot rule a hidden one out; its HTTP and git traffic is also
  sent to a closed local port.
- Tools are taken only from absolute PATH entries outside the reviewed
  tree, and never through a symlink into it. Any other tool is reported as
  "not installed" (with a note when a copy exists inside the tree).

The output has: "tools" (status, version and details of each scanner:
files checkov could not parse, tflint's linted and failed modules),
"scope" (root modules, plans, the local modules the code calls, which are
copied too, and remote module sources, which make trivy skip: it would
download them), "findings" (one entry per scanner result with the role
"finding", "context" or "lead", 1-based lines, mapped to a TFR ID),
"not_raised" (results outside the catalogue, grouped by rule with every
location), "unparsed", "config_files_ignored", "ignore_comments",
"skipped_paths" and, only if it happens, "cleanup_failed". The mapping
from scanner rules to TFR IDs is the table in
references/scanner-mapping.md; the repository's tests keep the two in
step.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

TIMEOUT_SECONDS = 300
COPY_SUFFIXES = (".tf", ".tf.json", ".tfvars", ".tfvars.json")
MODULE_SUFFIXES = (".tf", ".tf.json")
SKIP_DIRS = frozenset({"node_modules"})  # and every dot-folder
# Dot-folders that never hold reviewable Terraform, so they are skipped quietly.
QUIET_DOT_DIRS = frozenset({".git", ".terraform", ".tflint.d", ".github", ".venv", ".idea", ".vscode"})
CONFIG_NAMES = frozenset(
    {".tflint.hcl", ".tflint.json", ".checkov.yaml", ".checkov.yml", "trivy.yaml", ".trivyignore", ".trivyignore.yaml"}
)
CONFIG_DIRS = frozenset({".tflint.d"})
IGNORE_COMMENT_RE = re.compile(r"(tflint-ignore(?:-file)?\s*:|checkov:skip\s*=|trivy:ignore:)", re.I)
# Variables passed through to the tools; everything else is dropped.
ENV_ALLOW = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT", "PATHEXT", "TZ")
MESSAGE_LIMIT = 300
AWS_RULESET_SOURCE = "github.com/terraform-linters/tflint-ruleset-aws"
# `tflint --init` writes plugins to <dir>/<source>/<version>/, version without a "v".
VERSION_DIR_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
WINDOWS = os.name == "nt"
# checkov record keys kept in raw output. Everything else is dropped: it can
# hold code (code_block), secrets or absolute home paths (file_abs_path,
# repo_file_path, caller_file_path).
CHECKOV_KEEP = ("check_id", "check_name", "file_path", "file_line_range", "resource", "check_result")

# ---------------------------------------------------------------- mapping
# Rule -> (TFR ID, role). Roles: "finding" (report it under that ID),
# "context" (can confirm a reading finding with that ID in the same file,
# never a finding on its own), "not-raised" (list it under "Scanner
# findings not raised"). Keep in step with references/scanner-mapping.md.

CHECKOV_RULES: dict[str, tuple[str, str]] = {
    "CKV_AWS_24": ("TFR-SEC-001", "finding"),
    "CKV_AWS_25": ("TFR-SEC-001", "finding"),
    "CKV_AWS_277": ("TFR-SEC-001", "finding"),
    "CKV_AWS_17": ("TFR-SEC-002", "finding"),
    "CKV_AWS_20": ("TFR-SEC-003", "finding"),
    "CKV_AWS_57": ("TFR-SEC-003", "finding"),
    "CKV_AWS_70": ("TFR-SEC-003", "finding"),
    "CKV_AWS_53": ("TFR-SEC-004", "context"),
    "CKV_AWS_54": ("TFR-SEC-004", "context"),
    "CKV_AWS_55": ("TFR-SEC-004", "context"),
    "CKV_AWS_56": ("TFR-SEC-004", "context"),
    "CKV_AWS_62": ("TFR-SEC-005", "finding"),
    "CKV_AWS_63": ("TFR-SEC-005", "finding"),
    "CKV2_AWS_40": ("TFR-SEC-005", "finding"),
    "CKV_AWS_286": ("TFR-SEC-005", "context"),
    "CKV_AWS_287": ("TFR-SEC-005", "context"),
    "CKV_AWS_288": ("TFR-SEC-005", "context"),
    "CKV_AWS_289": ("TFR-SEC-005", "context"),
    "CKV_AWS_290": ("TFR-SEC-005", "context"),
    "CKV_AWS_355": ("TFR-SEC-005", "context"),
    "CKV_AWS_60": ("TFR-SEC-006", "finding"),
    "CKV_AWS_16": ("TFR-SEC-007", "finding"),
    "CKV_AWS_3": ("TFR-SEC-008", "finding"),
    "CKV_AWS_8": ("TFR-SEC-008", "finding"),
    "CKV_AWS_145": ("TFR-SEC-009", "context"),
    "CKV_AWS_79": ("TFR-SEC-010", "finding"),
    "CKV_AWS_41": ("TFR-SEC-011", "finding"),
    "CKV_AWS_46": ("TFR-SEC-011", "finding"),
    "CKV_AWS_7": ("TFR-SEC-013", "finding"),
    "CKV_AWS_157": ("TFR-REL-002", "finding"),
    "CKV_AWS_133": ("TFR-REL-003", "finding"),
    "CKV_AWS_293": ("TFR-REL-004", "finding"),
    "CKV_AWS_21": ("TFR-REL-006", "context"),
    "CKV2_AWS_61": ("TFR-COST-004", "context"),
}
CHECKOV_DEFAULT: tuple[str | None, str] = (None, "not-raised")

TFLINT_RULES: dict[str, tuple[str, str]] = {
    "aws_instance_previous_type": ("TFR-COST-005", "finding"),
    "aws_db_instance_previous_type": ("TFR-COST-005", "finding"),
    "aws_elasticache_cluster_previous_type": ("TFR-COST-005", "finding"),
    "terraform_required_version": ("TFR-HYG-002", "finding"),
    "terraform_required_providers": ("TFR-HYG-002", "finding"),
    "terraform_module_pinned_source": ("TFR-HYG-003", "finding"),
    "terraform_module_version": ("TFR-HYG-003", "finding"),
    "terraform_typed_variables": ("TFR-HYG-005", "finding"),
}
TFLINT_DEFAULT: tuple[str, str] = ("TFR-HYG-006", "finding")


def checkov_id(rule: str) -> tuple[str | None, str]:
    return CHECKOV_RULES.get(rule, CHECKOV_DEFAULT)


def tflint_id(rule: str) -> tuple[str, str]:
    return TFLINT_RULES.get(rule, TFLINT_DEFAULT)


# ---------------------------------------------------------------- scope


@dataclass
class Scope:
    """What the review covers, as paths relative to the current folder."""

    files: list[str] = field(default_factory=list)  # copied for the scanners
    modules: list[str] = field(default_factory=list)  # folders with .tf files, linted as roots
    plans: list[str] = field(default_factory=list)  # plan JSON files
    skipped: list[dict[str, str]] = field(default_factory=list)
    # Local modules the reviewed code calls, copied so tflint can follow them.
    called: list[str] = field(default_factory=list)
    # Root folders that call a local module outside the current folder.
    unresolved: list[str] = field(default_factory=list)
    # Module sources that are not local paths; trivy would download them.
    remote_sources: list[str] = field(default_factory=list)
    # Files that might hide a module call (see module_sources); trivy is
    # skipped for them too.
    doubts: list[str] = field(default_factory=list)


def _rel(path: Path, cwd: Path) -> str | None:
    """`path` relative to cwd (lexically), or None when it is outside."""
    try:
        return Path(os.path.normpath(path)).relative_to(os.path.normpath(cwd)).as_posix()
    except ValueError:
        return None


def _inside(path: Path, cwd: Path) -> bool:
    """True if the real location of `path` is inside the real cwd, so no
    symlinked folder can pull in a file from elsewhere."""
    real, base = os.path.realpath(path), os.path.realpath(cwd)
    return real == base or real.startswith(base.rstrip(os.sep) + os.sep)


def plan_problem(path: Path) -> str | None:
    """Why a named .json file is not a plan this review can use, or None.
    The reason names the problem, never the file's content."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return f"unreadable: {exc.strerror or exc}"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "UTF-16 text (Windows PowerShell 5.1 writes this); save it as UTF-8 and review it again"
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return "not UTF-8 text"
    except json.JSONDecodeError as exc:
        return f"not valid JSON (line {exc.lineno}, column {exc.colno}); it may be cut short"
    except RecursionError:
        return "JSON nested too deeply"
    if not isinstance(data, dict) or "format_version" not in data:
        return "not `terraform show -json` output"
    if "resource_changes" not in data and "planned_values" not in data:
        return "Terraform state, not a plan: run `terraform show -json PLANFILE` on a saved plan"
    return None


def is_plan_json(path: Path) -> bool:
    """A `terraform show -json` plan: an object with format_version and
    resource_changes (or planned_values)."""
    return plan_problem(path) is None


def _consider(path: Path, cwd: Path, scope: Scope, explicit: bool) -> None:
    rel = _rel(path, cwd)
    if rel is None:
        scope.skipped.append({"path": str(path), "reason": "outside the current folder; run from the repository root"})
        return
    if path.is_symlink():
        scope.skipped.append({"path": rel, "reason": "symbolic link, not followed"})
        return
    if not _inside(path, cwd):
        scope.skipped.append({"path": rel, "reason": "resolves outside the current folder"})
        return
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        scope.skipped.append({"path": rel, "reason": f"unreadable: {exc.strerror or exc}"})
        return
    if not stat.S_ISREG(mode):
        return
    if path.name.endswith(COPY_SUFFIXES) and not path.name.startswith("."):
        scope.files.append(rel)
    elif explicit and path.suffix == ".json":
        problem = plan_problem(path)
        if problem is None:
            scope.plans.append(rel)
        else:
            scope.skipped.append({"path": rel, "reason": problem})
    elif explicit:
        scope.skipped.append({"path": rel, "reason": "not a Terraform file or a plan JSON"})


# ---------------------------------------------------------------- module sources

IDENT_RE = re.compile(r"[^\W\d][\w-]*")
HEREDOC_RE = re.compile(r"<<-?([^\W\d][\w-]*)[^\S\n]*\n")
# The word `module` standing alone: every one must be the keyword of a
# module block the reader parsed, or the file may hide one.
MODULE_WORD_RE = re.compile(r"(?<![\w.-])module(?![\w.-])")
# Line breaks and spaces HCL and this reader may not agree on.
UNUSUAL_RE = re.compile("[\r\f\v\x85  ﻿]")
ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}


class HclError(ValueError):
    """The text could not be read safely (an unclosed string, comment or
    heredoc, or duplicate JSON keys)."""


class ModuleRead(NamedTuple):
    """What one Terraform file says about its module calls."""

    sources: list[str]  # plain string sources, unescaped
    problems: list[str]  # module blocks (or the file) that could not be read
    doubts: list[str]  # reasons the file might hide a module block


def _skip_string(text: str, i: int) -> tuple[int, str]:
    """From the opening quote at i, the index after the closing quote and
    the string's raw text (escapes kept). Template interpolations (${...},
    %{...}), which may hold nested strings, are skipped and kept raw."""
    assert text[i] == '"'
    i += 1
    out: list[str] = []
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == '"':
            return i + 1, "".join(out)
        if ch in "$%" and text[i + 1 : i + 2] == "{" and text[i - 1 : i] != ch:
            depth, j = 1, i + 2
            while j < len(text) and depth:
                if text[j] == '"':
                    j, _ = _skip_string(text, j)
                    continue
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                j += 1
            if depth:
                raise HclError("unclosed template interpolation")
            out.append(text[i:j])
            i = j
            continue
        if ch == "\n":
            raise HclError("string not closed on its line")
        out.append(ch)
        i += 1
    raise HclError("unclosed string")


def unescape(raw: str) -> str | None:
    """An HCL quoted string's value from its raw text, or None for an
    escape this reader does not know."""
    out: list[str] = []
    i = 0
    while i < len(raw):
        if raw[i] != "\\":
            out.append(raw[i])
            i += 1
            continue
        code = raw[i + 1 : i + 2]
        if code in ESCAPES:
            out.append(ESCAPES[code])
            i += 2
            continue
        width = {"u": 4, "U": 8}.get(code)
        digits = raw[i + 2 : i + 2 + width] if width else ""
        if not width or len(digits) != width or not all(c in "0123456789abcdefABCDEF" for c in digits):
            return None
        value = int(digits, 16)
        if value > 0x10FFFF:
            return None
        out.append(chr(value))
        i += 2 + width
    return "".join(out)


def hcl_tokens(text: str) -> list[tuple[str, str, int]]:
    """Tokens of HCL text as (kind, value, offset): ("ident", name),
    ("str", raw text), or ("punct", "{" | "}" | "=" | other). Comments and
    heredocs are dropped. Raises HclError on anything it cannot read
    safely."""
    tokens: list[tuple[str, str, int]] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch == "#" or text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end + 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise HclError("unclosed comment")
            i = end + 2
        elif ch == '"':
            start = i
            i, value = _skip_string(text, i)
            tokens.append(("str", value, start))
        elif text.startswith("<<", i):
            match = HEREDOC_RE.match(text, i)
            if not match:
                tokens.append(("punct", "<", i))
                i += 1
                continue
            marker = match.group(1)
            closing = re.compile(rf"^[^\S\n]*{re.escape(marker)}[^\S\n]*$", re.M)
            found = closing.search(text, match.end())
            if not found:
                raise HclError("unclosed heredoc")
            tokens.append(("str", "", i))
            i = found.end()
        else:
            match = IDENT_RE.match(text, i)
            if match:
                tokens.append(("ident", match.group(0), i))
                i = match.end()
            else:
                tokens.append(("punct", ch, i))
                i += 1
    return tokens


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """json.loads object hook: HCL's JSON reader keeps every duplicate key
    as another block, json.loads only the last, so refuse them."""
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise HclError("duplicate JSON keys")
    return dict(pairs)


def _json_module_sources(text: str) -> ModuleRead:
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
    except HclError as exc:
        return ModuleRead([], [str(exc)], [])
    except (ValueError, RecursionError):
        return ModuleRead([], ["not valid JSON (or nested too deeply)"], [])
    modules = data.get("module") if isinstance(data, dict) else None
    if modules is None:
        return ModuleRead([], [], [])
    bodies: list[Any] = []
    for value in modules if isinstance(modules, list) else [modules]:
        if not isinstance(value, dict):
            return ModuleRead([], ["unexpected module structure"], [])
        for item in value.values():
            bodies += item if isinstance(item, list) else [item]
    sources = [b["source"] for b in bodies if isinstance(b, dict) and isinstance(b.get("source"), str)]
    problems = ["a module block has no plain string source"] if len(sources) != len(bodies) else []
    return ModuleRead(sources, problems, [])


def module_sources(text: str, is_json: bool) -> ModuleRead:
    """The module calls of one Terraform file. Only module blocks count:
    providers have a `source` too. It fails closed in two ways:

    - a module block whose source is not one plain string, or a file the
      reader cannot read, is a problem (callers treat it as remote);
    - every standalone word `module` must be the keyword of a block the
      reader parsed. If one is not (a comment, a string, or a block the
      reader misread), it is a doubt: the file might hide a module call,
      so trivy, which would download it, is not run."""
    if is_json:
        return _json_module_sources(text)
    text = text.replace("\r\n", "\n")
    if "module" not in text:
        return ModuleRead([], [], [])
    if UNUSUAL_RE.search(text):
        return ModuleRead([], ["unusual line break or space character (form feed, lone carriage return...)"], [])
    try:
        tokens = hcl_tokens(text)
    except HclError as exc:
        return ModuleRead([], [str(exc)], [])
    except RecursionError:
        return ModuleRead([], ["strings nested too deeply"], [])
    sources: list[str] = []
    problems: list[str] = []
    keywords: set[int] = set()
    depth = 0
    n = 0
    while n < len(tokens):
        kind, value, offset = tokens[n]
        if depth == 0 and kind == "ident" and value == "module":
            keywords.add(offset)
            label = tokens[n + 1] if n + 1 < len(tokens) else None
            brace = tokens[n + 2] if n + 2 < len(tokens) else None
            if not label or label[0] not in ("str", "ident") or not brace or brace[:2] != ("punct", "{"):
                problems.append("a module block could not be read")
                n += 1
                continue
            body_depth, m, found = 1, n + 3, []
            while m < len(tokens) and body_depth:
                token = tokens[m][:2]
                if token == ("punct", "{"):
                    body_depth += 1
                elif token == ("punct", "}"):
                    body_depth -= 1
                elif body_depth == 1 and token == ("ident", "source") and m + 2 < len(tokens) and tokens[m + 1][:2] == ("punct", "="):
                    assigned = tokens[m + 2]
                    following = tokens[m + 3] if m + 3 < len(tokens) else ("punct", "}", 0)
                    # Plain: one string without interpolation that is the
                    # whole expression (the next argument or `}` follows).
                    plain = (
                        assigned[0] == "str"
                        and "${" not in assigned[1]
                        and "%{" not in assigned[1]
                        and (following[0] == "ident" or following[:2] == ("punct", "}"))
                    )
                    found.append(unescape(assigned[1]) if plain else None)
                m += 1
            if body_depth:
                problems.append("a module block is not closed")
            elif len(found) > 1:
                problems.append("a module block has more than one source")
            elif found and found[0]:
                sources.append(found[0])
            else:
                problems.append("a module block has no plain string source")
            n = m
            continue
        if (kind, value) == ("punct", "{"):
            depth += 1
        elif (kind, value) == ("punct", "}"):
            depth = max(depth - 1, 0)
        n += 1
    doubts = [
        f"line {text.count(chr(10), 0, match.start()) + 1}: the word `module` is not a module block the script could read"
        for match in MODULE_WORD_RE.finditer(text)
        if match.start() not in keywords
    ]
    return ModuleRead(sources, problems, doubts)


LOCAL_PREFIXES = ("./", "../", ".\\", "..\\")


def is_local_source(source: str) -> bool:
    """A local path, as Terraform reads it (backslashes too)."""
    return source.startswith(LOCAL_PREFIXES)


REDACT_RE = re.compile(r"(://)[^/@\s]+@|((?:sshkey|token|password)=)[^&\s]+", re.I)


def redact_source(source: str) -> str:
    """A module source without credentials (user:password@, sshkey=...),
    which some sources carry."""
    return REDACT_RE.sub(lambda m: f"{m.group(1)}[redacted]@" if m.group(1) else f"{m.group(2)}[redacted]", source)


def _read_terraform(path: Path) -> str:
    """A Terraform file's text, exactly as written (no newline
    translation). Raises OSError, or ValueError if it is not UTF-8."""
    return path.read_bytes().decode("utf-8-sig")


def _follow_modules(scope: Scope, cwd: Path) -> None:
    """Copy the local modules that the reviewed code calls, so tflint can
    follow them, and record what cannot be followed:

    - remote module sources, and module blocks or files that cannot be
      read (which count as remote): trivy is skipped, it would download
      them;
    - doubts: words `module` that are not a block the reader parsed, so a
      module call might be hidden: trivy is skipped too;
    - local sources outside the current folder, missing or unreadable,
      which are not copied: every root that reaches one, directly or
      through other local modules, is marked unresolved, and tflint does
      not follow module calls there."""
    reach: dict[str, set[str]] = {root: {root} for root in scope.modules}
    queue = sorted(reach)
    while queue:
        folder = queue.pop(0)
        roots = reach[folder]
        for rel in [f for f in scope.files if posixpath_dir(f) == folder and f.endswith(MODULE_SUFFIXES)]:
            try:
                read = module_sources(_read_terraform(cwd / rel), rel.endswith(".json"))
            except OSError as exc:
                read = ModuleRead([], [f"unreadable ({exc.strerror or exc})"], [])
            except ValueError:
                read = ModuleRead([], ["not UTF-8 text"], [])
            for problem in read.problems:
                scope.remote_sources.append(f"{rel}: {problem}")
                scope.unresolved.extend(roots)
            scope.doubts.extend(f"{rel}: {doubt}" for doubt in read.doubts)
            for source in read.sources:
                if not is_local_source(source):
                    scope.remote_sources.append(f"{rel}: {redact_source(source)}")
                    continue
                target = os.path.normpath(os.path.join(folder, source.replace("\\", "/"))).replace(os.sep, "/")
                target_dir = cwd / target
                where = f"{rel}: {source}"
                if target == ".." or target.startswith("../") or not _inside(target_dir, cwd):
                    scope.skipped.append({"path": where, "reason": "local module outside the current folder; not copied"})
                    scope.unresolved.extend(roots)
                    continue
                if not target_dir.is_dir() or target_dir.is_symlink():
                    scope.skipped.append({"path": where, "reason": "local module folder not found (or a symlink); not copied"})
                    scope.unresolved.extend(roots)
                    continue
                known = reach.setdefault(target, set())
                if roots <= known:
                    continue
                if target not in scope.modules and target not in scope.called:
                    try:
                        names = sorted(os.listdir(target_dir))
                    except OSError as exc:
                        scope.skipped.append({"path": where, "reason": f"local module folder unreadable: {exc.strerror or exc}"})
                        scope.unresolved.extend(roots)
                        continue
                    scope.called.append(target)
                    for name in names:
                        _consider(target_dir / name, cwd, scope, explicit=False)
                known |= roots
                queue.append(target)
    scope.files = sorted(set(scope.files))
    scope.called = sorted(set(scope.called))
    scope.unresolved = sorted(set(scope.unresolved) & set(scope.modules))
    scope.remote_sources = sorted(set(scope.remote_sources))
    scope.doubts = sorted(set(scope.doubts))


def _dot_folder_has_terraform(folder: Path) -> bool:
    try:
        return any(p.name.endswith(MODULE_SUFFIXES) for p in folder.rglob("*") if not p.is_symlink())
    except OSError:
        return True


def collect_scope(paths: list[str], cwd: Path) -> Scope:
    """Terraform files and plan JSON files under the given paths. Folders
    are walked without following symlinks, skipping dot-folders and
    node_modules (a dot-folder that holds Terraform is listed in skipped,
    as is any folder that cannot be read); plan JSON files count only when
    named explicitly, and only for a plan-only review. Local modules the
    code calls are added (see _follow_modules)."""
    scope = Scope()

    def unreadable(exc: OSError) -> None:
        where = _rel(Path(exc.filename), cwd) if exc.filename else None
        scope.skipped.append({"path": where or str(exc.filename), "reason": f"unreadable folder: {exc.strerror or exc}"})

    for raw in paths:
        base = Path(os.path.abspath(cwd / raw))
        if base.is_symlink() or not base.is_dir():
            if base.exists() or base.is_symlink():
                _consider(base, cwd, scope, explicit=True)
            else:
                scope.skipped.append({"path": raw, "reason": "not found"})
            continue
        if _rel(base, cwd) is None:
            scope.skipped.append({"path": raw, "reason": "outside the current folder; run from the repository root"})
            continue
        for dirpath, dirnames, filenames in os.walk(base, onerror=unreadable):
            here = Path(dirpath)
            for d in list(dirnames):
                if (here / d).is_symlink():
                    scope.skipped.append({"path": _rel(here / d, cwd) or d, "reason": "symbolic link, not followed"})
                elif d.startswith(".") and d not in QUIET_DOT_DIRS and _dot_folder_has_terraform(here / d):
                    scope.skipped.append({"path": _rel(here / d, cwd) or d, "reason": "dot-folder with Terraform files, not reviewed"})
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS and not (here / d).is_symlink()
            )
            for name in sorted(filenames):
                _consider(here / name, cwd, scope, explicit=False)
    scope.files = sorted(set(scope.files))
    scope.plans = sorted(set(scope.plans))
    scope.modules = sorted({posixpath_dir(f) for f in scope.files if f.endswith(MODULE_SUFFIXES)})
    if scope.modules and scope.plans:
        for plan in scope.plans:
            scope.skipped.append({"path": plan, "reason": "plan not scanned by the tools: the code is scanned instead"})
        scope.plans = []
    _follow_modules(scope, cwd)
    return scope


def posixpath_dir(rel: str) -> str:
    parent = Path(rel).parent.as_posix()
    return "." if parent in ("", ".") else parent


def config_files(paths: list[str], cwd: Path) -> list[str]:
    """Scanner configuration in the reviewed tree, which the review does not
    honour: tool config files and `.tflint.d` plugin folders."""
    hits: set[str] = set()
    for raw in paths:
        base = Path(os.path.abspath(cwd / raw))
        if not base.is_dir() or base.is_symlink():
            continue
        # Unreadable folders are already listed by collect_scope().
        for dirpath, dirnames, filenames in os.walk(base, onerror=lambda _exc: None):
            here = Path(dirpath)
            hits |= {_rel(here / d, cwd) or d for d in dirnames if d in CONFIG_DIRS}
            hits |= {_rel(here / n, cwd) or n for n in filenames if n in CONFIG_NAMES}
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and d not in {".git", ".terraform"} | CONFIG_DIRS]
    return sorted(hits)


def ignore_comments(files: list[str], cwd: Path) -> list[dict[str, Any]]:
    """Suppression comments for tflint, checkov or trivy, which the review
    does not honour but reports."""
    hits: list[dict[str, Any]] = []
    for rel in files:
        try:
            lines = (cwd / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for n, line in enumerate(lines, 1):
            match = IGNORE_COMMENT_RE.search(line)
            if match:
                kind = match.group(1).lower()
                tool = "tflint" if kind.startswith("tflint") else "checkov" if kind.startswith("checkov") else "trivy"
                hits.append({"file": rel, "line": n, "tool": tool})
    return hits


# ---------------------------------------------------------------- running


def _home_and_above() -> set[Path]:
    """The home folder and its ancestors, spelt with and without symlinks
    resolved. They are never a project root: a dotfiles repository at home
    must not hide every tool installed under it."""
    found: set[Path] = set()
    for home in {Path.home(), Path.home().resolve()}:
        found |= {home, *home.parents}
    return found


def _project_root(folder: Path, outside: set[Path]) -> Path:
    """The outermost git repository around `folder`, else `folder` itself.
    Folders in `outside` are never a root."""
    candidates = [c for c in (folder, *folder.parents) if c not in outside]
    repos = [c for c in candidates if (c / ".git").exists()]
    return repos[-1] if repos else folder


def review_roots(paths: list[str], cwd: Path) -> list[Path]:
    """The trees under review, which tools are never taken from: the current
    folder (unless it is the home folder or above it) and, for each path,
    the project it belongs to, as written and with symlinks resolved."""
    outside = _home_and_above()
    roots: set[Path] = set()
    if cwd.resolve() not in outside:
        roots.add(cwd.resolve())
    for raw in paths:
        given = Path(os.path.abspath(cwd / raw))
        for base in (given, given.resolve()):
            folder = base if base.is_dir() else base.parent
            roots.add(_project_root(folder, outside).resolve())
    return sorted(roots)


def _under(path: Path, roots: list[Path]) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return True
    return any(resolved == root or root in resolved.parents for root in roots)


def _candidates(name: str) -> list[tuple[Path, Path]]:
    """(PATH folder, executable) for every `name` in an absolute PATH entry,
    in PATH order."""
    exts = [""]
    if WINDOWS:
        pathext = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        exts += [ext for ext in pathext.split(os.pathsep) if ext]
    found: list[tuple[Path, Path]] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        directory = Path(entry)
        for ext in exts:
            candidate = directory / f"{name}{ext}"
            try:
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    found.append((directory, candidate))
            except OSError:
                continue
    return found


def find_tool(name: str, roots: list[Path]) -> str | None:
    """The executable `name` from an absolute PATH entry outside the trees
    under review (`roots`), or None. Neither the PATH folder nor the file
    (after following symlinks) may be inside a reviewed tree, so the
    repository cannot plant the tool. shutil.which() is not used because on
    Windows it looks in the current directory first."""
    for directory, candidate in _candidates(name):
        if not _under(directory, roots) and not _under(candidate, roots):
            return str(candidate)
    return None


def missing_tool_status(name: str) -> dict[str, Any]:
    """The status of a tool find_tool() did not return: "not installed",
    with a note when a copy exists only inside the reviewed tree."""
    if _candidates(name):
        return _status("not installed", note="found only inside the reviewed tree, so not used")
    return _status("not installed")


def tool_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """An allowlisted environment: PATH, locale and temp settings, HOME set
    to the empty working folder, and `extra`. Nothing else is passed, so no
    credentials, API keys or tool settings reach the scanners."""
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    env["HOME"] = str(home)
    env["NO_COLOR"] = "1"
    env.update(extra or {})
    return env


def run_command(cmd: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=False,
    )


def _status(status: str, **fields: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"status": status, "version": None, "exit_code": None, "error": None}
    entry.update(fields)
    return entry


def _tail(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return (lines[-1] if lines else "")[:MESSAGE_LIMIT]


def _remove_tree(folder: Path) -> bool:
    """Remove `folder`, making read-only parts writable first. True when it
    is gone."""

    def retry(func: Any, path: str, _exc: object) -> None:
        try:
            os.chmod(os.path.dirname(path), stat.S_IRWXU)
            os.chmod(path, stat.S_IRWXU)
            func(path)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=retry)
    else:  # pragma: no cover - Python 3.10 and 3.11
        shutil.rmtree(folder, onerror=retry)
    return not folder.exists()


class ScanSpace:
    """Two owner-only temporary folders, removed on exit whatever happens:
    `copy` (the sanitised copy) and `work` (an empty working folder, also the
    tools' HOME). Folders that could not be removed are kept in `leftover`,
    so the report can say so: the copy may hold `*.tfvars` secrets."""

    def __init__(self) -> None:
        self.leftover: list[str] = []
        self.copy = Path(tempfile.mkdtemp(prefix="tfr-copy-"))
        try:
            self.work = Path(tempfile.mkdtemp(prefix="tfr-work-"))
        except BaseException:
            shutil.rmtree(self.copy, ignore_errors=True)
            raise

    def __enter__(self) -> ScanSpace:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        for folder in (self.copy, self.work):
            if folder.exists() and not _remove_tree(folder):
                self.leftover.append(str(folder))
                # Said here too, so an error exit cannot hide it.
                print(f"run_tf_scanners: could not remove the temporary folder {folder}; "
                      "delete it by hand (it may hold *.tfvars values)", file=sys.stderr)


def make_copy(scope: Scope, cwd: Path, dest: Path) -> list[dict[str, str]]:
    """Copy the scope's files (and plan JSON files) into `dest`, keeping
    relative paths. Each file is checked again just before it is read, and
    opened without following symlinks where the platform allows."""
    skipped: list[dict[str, str]] = []
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    for rel in [*scope.files, *scope.plans]:
        src = cwd / rel
        target = dest / rel
        try:
            if src.is_symlink() or not _inside(src, cwd):
                skipped.append({"path": rel, "reason": "changed into a symbolic link while scanning"})
                continue
            fd = os.open(src, os.O_RDONLY | nofollow)
            with os.fdopen(fd, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            skipped.append({"path": rel, "reason": f"unreadable: {exc.strerror or exc}"})
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            skipped.append({"path": rel, "reason": f"could not be copied for the scanners: {exc.strerror or exc}"})
    return skipped


# ---------------------------------------------------------------- tflint


def plugin_dir(roots: list[Path]) -> tuple[Path | None, str | None]:
    """The user's tflint plugin folder: TFLINT_PLUGIN_DIR if it is an
    absolute path, else ~/.tflint.d/plugins. Returns (folder, note); folder
    is None, with a note, when the chosen folder is inside a reviewed tree
    (there is no fallback then)."""
    configured = os.environ.get("TFLINT_PLUGIN_DIR")
    if configured and os.path.isabs(configured):
        folder = Path(configured)
    else:
        folder = Path.home() / ".tflint.d" / "plugins"
    if _under(folder, roots):
        return None, f"plugin folder {folder} is inside the reviewed tree, not used"
    return folder, None


def aws_ruleset(folder: Path | None) -> tuple[str | None, Path | None]:
    """The AWS ruleset the user installed: (version, binary). The `--init`
    layout github.com/terraform-linters/tflint-ruleset-aws/<version>/ wins,
    highest version first; else a manually placed tflint-ruleset-aws in the
    folder itself, with version "manual". (None, None) if there is none."""
    if folder is None:
        return None, None
    exe = "tflint-ruleset-aws" + (".exe" if WINDOWS else "")
    versions: list[tuple[tuple[int, int, int], str, Path]] = []
    base = folder / AWS_RULESET_SOURCE
    try:
        entries = list(base.iterdir()) if base.is_dir() else []
    except OSError:
        entries = []
    for entry in entries:
        match = VERSION_DIR_RE.match(entry.name)
        binary = entry / exe
        if match and binary.is_file() and os.access(binary, os.X_OK):
            key = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
            versions.append((key, entry.name, binary))
    if versions:
        _, name, binary = max(versions)
        return name.lstrip("v"), binary
    manual = folder / exe
    if manual.is_file() and os.access(manual, os.X_OK):
        return "manual", manual
    return None, None


def _hcl_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("${", "$${").replace("%{", "%%{") + '"'


def tflint_config(folder: Path | None, aws_version: str | None) -> str:
    """The skill's own tflint config: the Terraform language ruleset's
    recommended preset, and the AWS ruleset when it is installed."""
    lines: list[str] = []
    if folder is not None:
        lines += ["config {", f"  plugin_dir = {_hcl_string(str(folder))}", "}", ""]
    lines += ['plugin "terraform" {', "  enabled = true", '  preset  = "recommended"', "}"]
    if aws_version is not None:
        lines += ["", 'plugin "aws" {', "  enabled = true"]
        if aws_version != "manual":
            lines += [f"  version = {_hcl_string(aws_version)}", f"  source  = {_hcl_string(AWS_RULESET_SOURCE)}"]
        lines += ["}"]
    return "\n".join(lines) + "\n"


def tflint_command(exe: str, config: Path, call_modules: bool = True) -> list[str]:
    """The fixed tflint command. call_modules is False for a root module that
    calls a local module outside the reviewed folder, which is not copied."""
    calls = "local" if call_modules else "none"
    return [exe, f"--config={config}", "--format=json", "--no-color", "--force", f"--call-module-type={calls}"]


def _tflint_versions(text: str) -> tuple[str | None, str | None]:
    """(tflint version, AWS ruleset version) from `tflint --version`."""
    tool = re.search(r"TFLint version (\S+)", text)
    aws = re.search(r"ruleset\.aws \(([^)]+)\)", text)
    return (tool.group(1) if tool else None), (aws.group(1) if aws else None)


def run_tflint(scope: Scope, space: ScanSpace, roots: list[Path]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run tflint in each module folder of the copy. Returns (status, raw
    output by module folder). The status is "ran" when every module was
    linted, "partial" when some were (`linted_modules`, `failed_modules`;
    raw output holds only the linted ones), and "failed" when none was."""
    exe = find_tool("tflint", roots)
    if exe is None:
        return {**missing_tool_status("tflint"), "aws_ruleset": None}, {}
    if not scope.modules:
        return _status("skipped", error="no .tf files in scope", aws_ruleset=None), {}
    folder, note = plugin_dir(roots)
    aws_version, _ = aws_ruleset(folder)
    config = space.work / "tflint.hcl"
    config.write_text(tflint_config(folder, aws_version), encoding="utf-8")
    extra = {"TFLINT_PLUGIN_DIR": str(folder)} if folder is not None else {}
    env = tool_env(space.work, extra)
    command = tflint_command(exe, config)
    shown = [Path(exe).name, "--config=<skill config>", *command[2:]]
    details: dict[str, Any] = {"aws_ruleset": aws_version, "plugin_dir_note": note, "command": shown}
    try:
        proc = run_command([exe, f"--config={config}", "--version"], space.work, env)
    except subprocess.TimeoutExpired:
        return _status("failed", error=f"timed out after {TIMEOUT_SECONDS} s", **details), {}
    except OSError as exc:
        return _status("failed", error=str(exc)[:MESSAGE_LIMIT], **details), {}
    version, loaded_aws = _tflint_versions(proc.stdout)
    if aws_version is not None and aws_version != "manual" and loaded_aws != aws_version:
        details["aws_ruleset"] = loaded_aws
    elif aws_version == "manual":
        details["aws_ruleset"] = f"{loaded_aws} (manual install)" if loaded_aws else "manual install"
    raw: dict[str, Any] = {}
    failed: list[dict[str, str]] = []
    for module in scope.modules:
        if not (space.copy / module).is_dir():
            failed.append({"module": module, "reason": "none of its files could be copied"})
            continue
        try:
            proc = run_command(tflint_command(exe, config, module not in scope.unresolved), space.copy / module, env)
        except subprocess.TimeoutExpired:
            failed.append({"module": module, "reason": f"timed out after {TIMEOUT_SECONDS} s"})
            continue
        except OSError as exc:
            failed.append({"module": module, "reason": str(exc.strerror or exc)[:MESSAGE_LIMIT]})
            continue
        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else None
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
            reason = _tail(proc.stderr) or "no output"
            failed.append({"module": module, "reason": f"exit {proc.returncode}, no JSON report: {reason}"})
            continue
        errors = data.get("errors") or []
        if errors:
            first = errors[0].get("message", "") if isinstance(errors[0], dict) else str(errors[0])
            failed.append({"module": module, "reason": f"{len(errors)} error(s): {str(first)[:MESSAGE_LIMIT]}"})
            continue
        raw[module] = data
    if scope.unresolved:
        details["modules_not_followed"] = scope.unresolved
    details["linted_modules"] = sorted(raw)
    if failed:
        details["failed_modules"] = failed
        status = "partial" if raw else "failed"
        summary = f"{len(failed)} of {len(scope.modules)} module(s) not linted"
        return _status(status, version=version, error=summary, **details), raw
    return _status("ran", version=version, exit_code=0, **details), raw


def normalise_tflint(raw: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Findings from tflint's JSON, keyed by module folder; file names in
    tflint's output are relative to that folder."""
    findings: list[dict[str, Any]] = []
    unparsed = 0
    for module, data in sorted(raw.items()):
        issues = data.get("issues") if isinstance(data, dict) else None
        for issue in issues if isinstance(issues, list) else []:
            rule = _obj(_obj(issue).get("rule")).get("name")
            rng = _obj(_obj(issue).get("range"))
            name, start, end = rng.get("filename"), _obj(rng.get("start")).get("line"), _obj(rng.get("end")).get("line")
            if not isinstance(rule, str) or not isinstance(name, str) or not _is_line(start):
                unparsed += 1
                continue
            check_id, role = tflint_id(rule)
            path = os.path.normpath(os.path.join(module, name)).replace(os.sep, "/")
            findings.append(
                {
                    "tool": "tflint",
                    "rule": rule,
                    "check_id": check_id,
                    "role": role,
                    "file": path,
                    "line": start,
                    "end_line": end if _is_line(end) else start,
                    "address": None,
                    "suppressed": False,
                    "severity": _obj(_obj(issue).get("rule")).get("severity"),
                    "message": str(_obj(issue).get("message", ""))[:MESSAGE_LIMIT],
                }
            )
    return findings, unparsed


# ---------------------------------------------------------------- checkov


# terraform_json covers .tf.json files; with two frameworks checkov prints a
# JSON list with one report per framework.
CHECKOV_FRAMEWORKS = ["terraform", "terraform_json"]
CHECKOV_COMMON = [
    "--output", "json", "--compact", "--skip-download", "--skip-results-upload",
    "--download-external-modules", "false", "--soft-fail",
]


def checkov_commands(exe: str, space: ScanSpace, scope: Scope) -> list[tuple[str | None, list[str]]]:
    """The fixed checkov commands, each with the plan it scans: one for the
    copied tree, or one per copied plan for a plan-only review (checkov names
    a scanned file by its base name, so each plan runs on its own and keeps
    its path). Empty when there is nothing to scan.

    No --quiet: it also drops skipped_checks, the results the repository
    suppressed with checkov:skip, which the review must still see. Passed
    checks are dropped later by strip_checkov()."""
    if scope.modules:
        return [(None, [exe, "--directory", str(space.copy), "--framework", *CHECKOV_FRAMEWORKS, *CHECKOV_COMMON])]
    return [
        (plan, [exe, "--file", str(space.copy / plan), "--framework", "terraform_plan", *CHECKOV_COMMON])
        for plan in scope.plans
    ]


def _relative_to_copy(path: str, copy_prefix: str) -> str:
    if copy_prefix and path.startswith(copy_prefix):
        path = path[len(copy_prefix):]
    return path.lstrip("/\\").replace("\\", "/")


def strip_checkov(data: object, copy_prefix: str = "", plan: str | None = None) -> object:
    """checkov's JSON with each record cut down to CHECKOV_KEEP and passed
    checks dropped, so no code, secret or absolute path is kept. Files
    checkov could not parse are kept as relative paths under
    parsing_errors. For a plan scan, `plan` (its path in the reviewed
    tree) replaces checkov's base name in file_path."""
    reports = data if isinstance(data, list) else [data]
    out: list[Any] = []
    for report in reports:
        if not isinstance(report, dict):
            continue
        results = _obj(report.get("results"))
        kept: dict[str, Any] = {}
        for key in ("failed_checks", "skipped_checks"):
            records = results.get(key)
            if isinstance(records, list):
                kept[key] = [{k: r[k] for k in CHECKOV_KEEP if k in r} for r in records if isinstance(r, dict)]
        check_result_keys = ("result", "suppress_comment")
        for record in kept.get("failed_checks", []) + kept.get("skipped_checks", []):
            if isinstance(record.get("check_result"), dict):
                record["check_result"] = {k: record["check_result"][k] for k in check_result_keys if k in record["check_result"]}
            if plan is not None:
                record["file_path"] = "/" + plan
        errors = results.get("parsing_errors")
        if isinstance(errors, list) and errors:
            kept["parsing_errors"] = sorted({_relative_to_copy(str(e), copy_prefix) for e in errors})
        out.append({"check_type": report.get("check_type"), "results": kept})
    return out


def checkov_parsing_errors(raw: object) -> list[str]:
    """Files checkov could not parse, from stripped output."""
    found: set[str] = set()
    for report in raw if isinstance(raw, list) else [raw]:
        errors = _obj(_obj(report).get("results")).get("parsing_errors")
        if isinstance(errors, list):
            found |= {str(e) for e in errors}
    return sorted(found)


def run_checkov(scope: Scope, space: ScanSpace, roots: list[Path]) -> tuple[dict[str, Any], object]:
    exe = find_tool("checkov", roots)
    if exe is None:
        return missing_tool_status("checkov"), []
    commands = checkov_commands(exe, space, scope)
    if not commands:
        return _status("skipped", error="no Terraform files or plan in scope"), []
    env = tool_env(space.work, {"CKV_SKIP_PACKAGE_UPDATE_CHECK": "true", "BC_SKIP_MAPPING": "TRUE"})
    shown = [Path(exe).name, *[a.replace(str(space.copy), "<copy>") for a in commands[0][1][1:]]]
    try:
        version_proc = run_command([exe, "--version"], space.work, env)
    except subprocess.TimeoutExpired:
        return _status("failed", command=shown, error=f"timed out after {TIMEOUT_SECONDS} s"), []
    except OSError as exc:
        return _status("failed", command=shown, error=str(exc)[:MESSAGE_LIMIT]), []
    version = (version_proc.stdout.strip().splitlines() or [None])[-1]
    raw: list[Any] = []
    for plan, command in commands:
        try:
            proc = run_command(command, space.work, env)
        except subprocess.TimeoutExpired:
            return _status("failed", version=version, command=shown, error=f"timed out after {TIMEOUT_SECONDS} s"), []
        except OSError as exc:
            return _status("failed", version=version, command=shown, error=str(exc)[:MESSAGE_LIMIT]), []
        if proc.returncode != 0:
            reason = _tail(proc.stderr) or f"exit {proc.returncode}, no output"
            return _status("failed", version=version, command=shown, exit_code=proc.returncode, error=reason), []
        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else None
        except ValueError:
            data = None
        if not isinstance(data, (dict, list)):
            return _status("failed", version=version, command=shown, exit_code=0, error="no JSON report"), []
        stripped = strip_checkov(data, str(space.copy), plan)
        raw += stripped if isinstance(stripped, list) else [stripped]
    status = _status("ran", version=version, command=shown, exit_code=0)
    errors = checkov_parsing_errors(raw)
    if errors:
        status["parsing_errors"] = errors
    return status, raw


def normalise_checkov(raw: object) -> tuple[list[dict[str, Any]], int]:
    """Findings from stripped checkov JSON. checkov's file paths start with
    "/" (relative to the scanned copy, which mirrors the current folder)."""
    findings: list[dict[str, Any]] = []
    unparsed = 0
    for report in raw if isinstance(raw, list) else [raw]:
        results = _obj(_obj(report).get("results"))
        for key, suppressed in (("failed_checks", False), ("skipped_checks", True)):
            records = results.get(key)
            for record in records if isinstance(records, list) else []:
                rec = _obj(record)
                rule, path, lines = rec.get("check_id"), rec.get("file_path"), rec.get("file_line_range")
                if (
                    not isinstance(rule, str)
                    or not isinstance(path, str)
                    or not isinstance(lines, list)
                    or len(lines) != 2
                    or not all(isinstance(n, int) and not isinstance(n, bool) for n in lines)
                ):
                    unparsed += 1
                    continue
                check_id, role = checkov_id(rule)
                address = rec.get("resource")
                findings.append(
                    {
                        "tool": "checkov",
                        "rule": rule,
                        "check_id": check_id,
                        "role": role,
                        "file": os.path.normpath(path.lstrip("/\\")).replace(os.sep, "/"),
                        # A plan file from `terraform show -json` without
                        # pretty-printing puts everything on line 0.
                        "line": max(lines[0], 1),
                        "end_line": max(lines[1], lines[0], 1),
                        "address": address if isinstance(address, str) else None,
                        "suppressed": suppressed,
                        "severity": None,
                        "message": str(rec.get("check_name", ""))[:MESSAGE_LIMIT],
                    }
                )
    return findings, unparsed


# ---------------------------------------------------------------- trivy (leads)


# A second line of defence against module downloads, should the reader
# miss one: HTTP(S) goes to a closed local port, git may use only local
# files, and ssh fails. trivy and git honour the proxy variables.
DEAD_PROXY = "http://127.0.0.1:9"
TRIVY_ENV = {
    "AWS_EC2_METADATA_DISABLED": "true",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "file",
    "GIT_SSH_COMMAND": "false",
    **{name: DEAD_PROXY for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")},
}


def trivy_commands(exe: str, space: ScanSpace, scope: Scope) -> list[list[str]]:
    """The fixed trivy commands: the copied tree, or each copied plan for a
    plan-only review."""
    targets = [str(space.copy)] if scope.modules else [str(space.copy / p) for p in scope.plans]
    empty_config, empty_ignore = space.work / "trivy.yaml", space.work / "trivyignore"
    return [
        [
            exe, "config", "--format", "json", "--quiet", "--skip-check-update",
            # The version check and telemetry share one request to
            # check.trivy.dev; both flags are needed to stop it.
            "--skip-version-check", "--disable-telemetry",
            "--config", str(empty_config), "--ignorefile", str(empty_ignore),
            "--cache-dir", str(space.work / "trivy-cache"), target,
        ]
        for target in targets
    ]


def run_trivy(scope: Scope, space: ScanSpace, roots: list[Path]) -> tuple[dict[str, Any], object]:
    """trivy, only if it is already installed. Its findings are leads for
    reading and never confirm a finding. It is skipped when the code calls
    remote modules: trivy downloads every remote module source while it
    scans, and cannot be told not to, so an untrusted repository could make
    this machine contact hosts of its choosing."""
    exe = find_tool("trivy", roots)
    if exe is None:
        return missing_tool_status("trivy"), {}
    if scope.modules and (scope.remote_sources or scope.doubts):
        reason = "the code calls remote (or unreadable) modules" if scope.remote_sources else "the script cannot rule out a hidden module call"
        return _status("skipped", error=f"{reason}, which trivy would download; not run", module_doubts=scope.doubts), {}
    commands = trivy_commands(exe, space, scope)
    if not commands:
        return _status("skipped", error="no Terraform files or plan in scope"), {}
    (space.work / "trivy.yaml").write_text("{}\n", encoding="utf-8")
    (space.work / "trivyignore").write_text("", encoding="utf-8")
    env = tool_env(space.work, TRIVY_ENV)
    shown = [Path(exe).name, *[a.replace(str(space.copy), "<copy>").replace(str(space.work), "<work>") for a in commands[0][1:]]]
    try:
        version_proc = run_command([exe, "--version"], space.work, env)
    except subprocess.TimeoutExpired:
        return _status("failed", command=shown, error=f"timed out after {TIMEOUT_SECONDS} s"), {}
    except OSError as exc:
        return _status("failed", command=shown, error=str(exc)[:MESSAGE_LIMIT]), {}
    match = re.search(r"Version:\s*(\S+)", version_proc.stdout)
    version = match.group(1) if match else None
    results: list[Any] = []
    for command in commands:
        try:
            proc = run_command(command, space.work, env)
        except subprocess.TimeoutExpired:
            return _status("failed", version=version, command=shown, error=f"timed out after {TIMEOUT_SECONDS} s"), {}
        except OSError as exc:
            return _status("failed", version=version, command=shown, error=str(exc)[:MESSAGE_LIMIT]), {}
        try:
            data = json.loads(proc.stdout) if proc.stdout.strip() else None
        except ValueError:
            data = None
        if proc.returncode != 0 or not isinstance(data, dict):
            reason = _tail(proc.stderr) or f"exit {proc.returncode}, no JSON report"
            return _status("failed", version=version, command=shown, exit_code=proc.returncode, error=reason), {}
        found = data.get("Results")
        results += found if isinstance(found, list) else []
    return _status("ran", version=version, command=shown, exit_code=0, role="leads only"), {"Results": results}


def normalise_trivy(raw: object, space_copy: str = "") -> tuple[list[dict[str, Any]], int]:
    findings: list[dict[str, Any]] = []
    unparsed = 0
    results = _obj(raw).get("Results")
    for result in results if isinstance(results, list) else []:
        target = _obj(result).get("Target")
        misconfigs = _obj(result).get("Misconfigurations")
        for item in misconfigs if isinstance(misconfigs, list) else []:
            entry = _obj(item)
            if entry.get("Status", "FAIL") != "FAIL":
                continue
            meta = _obj(entry.get("CauseMetadata"))
            rule = entry.get("AVDID") or entry.get("ID")
            start, end = meta.get("StartLine"), meta.get("EndLine")
            if not isinstance(rule, str) or not isinstance(target, str) or not _is_line(start):
                unparsed += 1
                continue
            path = target[len(space_copy):] if space_copy and target.startswith(space_copy) else target
            findings.append(
                {
                    "tool": "trivy",
                    "rule": rule,
                    "check_id": None,
                    "role": "lead",
                    "file": os.path.normpath(path.lstrip("/\\")).replace(os.sep, "/"),
                    "line": start,
                    "end_line": end if _is_line(end) else start,
                    "address": meta.get("Resource") if isinstance(meta.get("Resource"), str) else None,
                    "suppressed": False,
                    "severity": entry.get("Severity"),
                    "message": str(entry.get("Title", ""))[:MESSAGE_LIMIT],
                }
            )
    return findings, unparsed


# ---------------------------------------------------------------- report


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _is_line(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def sort_key(finding: dict[str, Any]) -> tuple[str, int, str, str]:
    return (finding["file"], finding["line"], finding["tool"], finding["rule"])


def group_not_raised(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Results outside the catalogue (role "not-raised"), one entry per tool
    and rule with every location, so the report stays short: checkov alone
    reports dozens of them on a typical module."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for f in findings:
        if f["role"] != "not-raised":
            continue
        entry = groups.setdefault(
            (f["tool"], f["rule"]),
            {"tool": f["tool"], "rule": f["rule"], "message": f["message"], "locations": [], "suppressed_count": 0},
        )
        entry["locations"].append(f"{f['file']}:{f['line']}")
        entry["suppressed_count"] += 1 if f["suppressed"] else 0
    return [groups[key] for key in sorted(groups)]


def scan(paths: list[str], cwd: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the scanners. Returns (report, raw output by file name), where
    raw holds `checkov.json` and `tflint.json` as the ground truth keeps
    them."""
    scope = collect_scope(paths, cwd)
    roots = review_roots(paths, cwd)
    with ScanSpace() as space:
        skipped = make_copy(scope, cwd, space.copy)
        tflint_status, tflint_raw = run_tflint(scope, space, roots)
        checkov_status, checkov_raw = run_checkov(scope, space, roots)
        trivy_status, trivy_raw = run_trivy(scope, space, roots)
        copy_prefix = str(space.copy)
    leftover = space.leftover
    t_findings, t_unparsed = normalise_tflint(tflint_raw)
    c_findings, c_unparsed = normalise_checkov(checkov_raw)
    v_findings, v_unparsed = normalise_trivy(trivy_raw, copy_prefix)
    findings = sorted(t_findings + c_findings + v_findings, key=sort_key)
    report = {
        "tools": {"tflint": tflint_status, "checkov": checkov_status, "trivy": trivy_status},
        "scope": {
            "modules": scope.modules,
            "plans": scope.plans,
            "files": len(scope.files),
            "local_modules_copied": scope.called,
            "remote_module_sources": scope.remote_sources,
        },
        "findings": [f for f in findings if f["role"] != "not-raised"],
        "not_raised": group_not_raised(findings),
        "unparsed": {"tflint": t_unparsed, "checkov": c_unparsed, "trivy": v_unparsed},
        "config_files_ignored": config_files(paths, cwd),
        "ignore_comments": ignore_comments(scope.files, cwd),
        "skipped_paths": scope.skipped + skipped,
    }
    if leftover:
        report["cleanup_failed"] = leftover
    return report, {"checkov.json": checkov_raw, "tflint.json": tflint_raw}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("paths", nargs="*", help='folders or files to review (default ".")')
    args = parser.parse_args(argv)
    # A SIGTERM (a caller's timeout, say) or SIGHUP becomes SystemExit, so
    # ScanSpace still removes the copy, which may hold *.tfvars secrets.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(129))
    try:
        report, _ = scan(args.paths or ["."], Path.cwd())
    except (OSError, ValueError) as exc:
        print(f"run_tf_scanners: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(compact_json(report))
    return 0


def compact_json(report: dict[str, Any]) -> str:
    """The report as JSON with one line per top-level key and per list
    item, so it is short to read and still easy to scan."""
    lines = ["{"]
    keys = list(report)
    for n, key in enumerate(keys):
        value = report[key]
        end = "," if n < len(keys) - 1 else ""
        if isinstance(value, list) and value:
            items = [f"  {json.dumps(item, separators=(',', ':'))}" for item in value]
            lines.append(f"{json.dumps(key)}: [")
            lines.append(",\n".join(items))
            lines.append(f"]{end}")
        elif isinstance(value, dict) and value:
            lines.append(f"{json.dumps(key)}: {{")
            inner = [f"  {json.dumps(k)}: {json.dumps(v, separators=(',', ':'))}" for k, v in value.items()]
            lines.append(",\n".join(inner))
            lines.append(f"}}{end}")
        else:
            lines.append(f"{json.dumps(key)}: {json.dumps(value)}{end}")
    lines.append("}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
