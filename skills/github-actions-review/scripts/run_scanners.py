#!/usr/bin/env python3
"""Run zizmor and actionlint on GitHub Actions files, read-only and offline,
and print one normalised JSON document on stdout.

Part of the github-actions-review skill. Standard library only (Python 3.10+).

    python3 run_scanners.py [--no-external-linters] [PATH ...]
    python3 run_scanners.py [--zizmor-json FILE] [--actionlint-json FILE] [PATH ...]

Run it from the repository root. Each PATH (default ".") is a file or folder
to review. The script never installs or downloads anything, never passes
--fix, never uses a GitHub token and never writes a file:

- zizmor runs with --offline, with GH_TOKEN, GITHUB_TOKEN and
  ZIZMOR_GITHUB_TOKEN removed from its environment;
- zizmor runs with --no-config --no-ignores, and actionlint with an empty
  config file (os.devnull), so files in the reviewed repository cannot
  silence or reshape findings;
- a tool that is not on PATH is reported as "not installed", and one that
  is on PATH only inside the tree under review is not run and is reported
  as "skipped", with that folder as the reason.

The second form normalises output saved earlier (for example by CI)
instead of running the tools.

The output has: "tools" (status, version and command of each scanner),
"scope" (the files in scope), "findings" (one entry per scanner finding,
1-based lines, mapped to a GHA ID and a role), "dropped" (zizmor findings
left out because only its pedantic or auditor persona shows them, counted
per rule), "config_files_ignored" and "ignore_comments". The mapping from
scanner rules to GHA IDs is the table in references/scanner-mapping.md;
the repository's tests keep the two in step.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

TIMEOUT_SECONDS = 120
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN", "ZIZMOR_GITHUB_TOKEN")
SKIP_DIRS = frozenset({".git", "node_modules"})
YAML_SUFFIXES = frozenset({".yml", ".yaml"})
ACTION_NAMES = frozenset({"action.yml", "action.yaml"})
CONFIG_FILES = (
    "zizmor.yml",
    "zizmor.yaml",
    ".github/zizmor.yml",
    ".github/zizmor.yaml",
    ".github/actionlint.yml",
    ".github/actionlint.yaml",
)
IGNORE_COMMENT_RE = re.compile(r"#\s*zizmor:\s*ignore\[")
# zizmor logs one "completed <path>" line per input it audited.
COMPLETED_RE = re.compile(r"\bcompleted (.+?)\s*$")
MESSAGE_LIMIT = 300

# Roles: "finding" is reported under the GHA ID; "context" supports a
# reading finding of that ID in the same file and is never a finding on its
# own; "not-raised" is listed under "Scanner findings not raised" with the
# reason given in references/scanner-mapping.md.
ZIZMOR_RULES: dict[str, tuple[str, str]] = {
    "unpinned-uses": ("GHA-SEC-001", "finding"),
    "unpinned-images": ("GHA-SEC-002", "finding"),
    "unsafe-checkout": ("GHA-SEC-005", "finding"),
    "dangerous-checkout": ("GHA-SEC-005", "finding"),
    "dangerous-triggers": ("GHA-SEC-005", "context"),
    "template-injection": ("GHA-SEC-006", "finding"),
    "github-env": ("GHA-SEC-006", "finding"),
    "artipacked": ("GHA-SEC-007", "finding"),
    "use-trusted-publishing": ("GHA-SEC-008", "finding"),
    "secrets-inherit": ("GHA-SEC-009", "finding"),
    "overprovisioned-secrets": ("GHA-SEC-010", "finding"),
    "unredacted-secrets": ("GHA-SEC-010", "finding"),
    "self-hosted-runner": ("GHA-SEC-011", "finding"),
    "cache-poisoning": ("GHA-SEC-012", "finding"),
    "insecure-commands": ("GHA-SEC-013", "finding"),
    "hardcoded-container-credentials": ("GHA-SEC-014", "finding"),
    "unsound-condition": ("GHA-REL-003", "finding"),
    "self-repository": ("GHA-HYG-005", "not-raised"),
}
# excessive-permissions covers two catalogue checks; the annotation says which.
EXCESSIVE_PERMISSIONS_IDS = ("GHA-SEC-003", "GHA-SEC-004")
OTHER = ("GHA-OTH-001", "finding")
# zizmor findings that only the pedantic or auditor persona shows are
# dropped, except for these audits, whose findings belong in the catalogue.
KEEP_BEYOND_REGULAR = frozenset({"excessive-permissions", "self-hosted-runner", "unpinned-images"})

ACTIONLINT_RULES: dict[str, str] = {
    "syntax-check": "GHA-HYG-002",
    "job-needs": "GHA-HYG-002",
    "events": "GHA-HYG-002",
    "matrix": "GHA-HYG-002",
    "permissions": "GHA-HYG-002",
    "workflow-call": "GHA-HYG-002",
    "id": "GHA-HYG-002",
    "env-var": "GHA-HYG-002",
    "glob": "GHA-HYG-002",
    "runner-label": "GHA-HYG-002",
    "shell-name": "GHA-HYG-002",
    "deprecated-commands": "GHA-HYG-001",
    "credentials": "GHA-SEC-014",
    "if-cond": "GHA-REL-003",
    "shellcheck": "GHA-HYG-004",
    "pyflakes": "GHA-HYG-004",
}
# expression and action cover two catalogue checks; the message says which.
EXPRESSION_IDS = ("GHA-SEC-006", "GHA-HYG-002")
ACTION_IDS = ("GHA-HYG-003", "GHA-HYG-002")


def zizmor_id(rule: str, annotation: str) -> tuple[str, str]:
    """(GHA ID, role) for a zizmor finding."""
    if rule == "excessive-permissions":
        no_block = "default permissions" in annotation
        return EXCESSIVE_PERMISSIONS_IDS[0 if no_block else 1], "finding"
    return ZIZMOR_RULES.get(rule, OTHER)


def actionlint_id(kind: str, message: str) -> tuple[str, str]:
    """(GHA ID, role) for an actionlint error."""
    if kind == "expression":
        return EXPRESSION_IDS[0 if "potentially untrusted" in message else 1], "finding"
    if kind == "action":
        return ACTION_IDS[0 if "too old" in message else 1], "finding"
    return ACTIONLINT_RULES.get(kind, OTHER[0]), "finding"


def possible_ids() -> dict[tuple[str, str], set[str]]:
    """Every (tool, rule) the script maps explicitly, with the GHA IDs it can
    produce. Used by the tests to compare with references/scanner-mapping.md."""
    table: dict[tuple[str, str], set[str]] = {
        ("zizmor", rule): {gha} for rule, (gha, _) in ZIZMOR_RULES.items()
    }
    table[("zizmor", "excessive-permissions")] = set(EXCESSIVE_PERMISSIONS_IDS)
    table.update({("actionlint", kind): {gha} for kind, gha in ACTIONLINT_RULES.items()})
    table[("actionlint", "expression")] = set(EXPRESSION_IDS)
    table[("actionlint", "action")] = set(ACTION_IDS)
    return table


# ---------------------------------------------------------------- scope


def _rel(path: str, cwd: Path) -> str:
    """One spelling for a path, whichever form a tool printed it in: relative
    to cwd when inside it ("./a/../b" -> "b"), else absolute. Lexical only,
    so zizmor's, actionlint's and our own paths always compare equal."""
    base = Path(os.path.normpath(cwd))
    candidate = Path(os.path.normpath(Path(path) if Path(path).is_absolute() else base / path))
    try:
        return candidate.relative_to(base).as_posix()
    except ValueError:
        return candidate.as_posix()


def is_workflow(path: Path) -> bool:
    return (
        path.suffix in YAML_SUFFIXES
        and path.parent.name == "workflows"
        and path.parent.parent.name == ".github"
    )


def collect_scope(paths: list[str], cwd: Path) -> list[str]:
    """Workflow files (.github/workflows/*.yml|yaml) and action definitions
    (action.yml|yaml) under the given paths, as sorted relative paths.

    In a folder that is a git root, only its own .github/workflows/ counts,
    as on GitHub (and in zizmor's root-aware collection); workflows of
    nested repositories or fixtures are not in scope. Action definitions
    count anywhere outside .git/ and node_modules/.
    """
    found: set[str] = set()
    for raw in paths:
        base = (cwd / raw) if not Path(raw).is_absolute() else Path(raw)
        if base.is_file():
            if is_workflow(base) or base.name in ACTION_NAMES:
                found.add(_rel(str(base), cwd))
            continue
        if not base.is_dir():
            continue
        git_root = (base / ".git").exists()
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in filenames:
                path = Path(dirpath) / name
                if name in ACTION_NAMES:
                    found.add(_rel(str(path), cwd))
                elif is_workflow(path) and (not git_root or path.parent.parent.parent == base):
                    found.add(_rel(str(path), cwd))
    return sorted(found)


def config_files(paths: list[str], cwd: Path) -> list[str]:
    """Scanner configuration files the review does not honour."""
    roots = {cwd} | {(cwd / p) for p in paths if (cwd / p).is_dir()}
    hits = {
        _rel(str(root / name), cwd)
        for root in roots
        for name in CONFIG_FILES
        if (root / name).is_file()
    }
    return sorted(hits)


def ignore_comments(scope: list[str], cwd: Path) -> list[dict[str, Any]]:
    """Lines with a `# zizmor: ignore[...]` comment, which the review does
    not honour but reports."""
    hits: list[dict[str, Any]] = []
    for rel in scope:
        try:
            lines = (cwd / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        hits += [{"file": rel, "line": n} for n, line in enumerate(lines, 1) if IGNORE_COMMENT_RE.search(line)]
    return hits


# ---------------------------------------------------------------- running


def _home_and_above() -> set[Path]:
    """The home folder and its ancestors, spelt with and without symlinks
    resolved. They are passed over when looking for the outermost git
    repository: a dotfiles repository at home must not hide every tool
    installed under it (see _project_root for when home is still a root)."""
    found: set[Path] = set()
    for home in {Path.home(), Path.home().resolve()}:
        found |= {home, *home.parents}
    return found


def _project_root(folder: Path, outside: set[Path]) -> Path:
    """The root of the project that `folder` belongs to: the outermost git
    repository around it (so a submodule or a planted `.git` folder cannot
    shrink it), else the folder that holds the outermost `.github`, else
    `folder` itself. Folders in `outside` (home and above) are passed over
    when looking for `.git` and `.github`. The home folder can still be the
    root: it holds a `~/.github`, or it is `folder` itself (the script run
    from home with "."). Then tools under it are not run, and are reported
    as skipped."""
    candidates = [c for c in (folder, *folder.parents) if c not in outside]
    repos = [c for c in candidates if (c / ".git").exists()]
    if repos:
        return repos[-1]
    dot_github = [c for c in candidates if c.name == ".github"]
    if dot_github:
        return dot_github[-1].parent
    return folder


def review_roots(paths: list[str], cwd: Path) -> list[Path]:
    """The trees under review, which tools are never taken from.

    - The current folder, unless it is the home folder or above it: the
      skill runs from the root of the tree under review, which may have no
      `.git` (an archive download, for example).
    - For each path argument, the project it belongs to, both as written
      and with symlinks resolved, so neither a single file nor a symlink
      chosen by the repository can narrow the protection.
    """
    outside = _home_and_above()
    roots: set[Path] = set()
    if cwd.resolve() not in outside:
        roots.add(cwd.resolve())
    for raw in paths:
        given = Path(os.path.abspath(cwd / raw))  # symlinks not followed
        for base in (given, given.resolve()):
            folder = base if base.is_dir() else base.parent
            roots.add(_project_root(folder, outside).resolve())
    return sorted(roots)


def _path_candidates(name: str) -> Iterator[tuple[Path, Path, Path]]:
    """(PATH folder, executable, its real path) for `name`, from absolute
    PATH entries only, in PATH order. Entries we may not read, or that loop,
    are skipped."""
    exts = [""]
    if sys.platform == "win32":
        pathext = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
        exts += [ext for ext in pathext.split(os.pathsep) if ext]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        try:
            directory = Path(entry).resolve()
            for ext in exts:
                candidate = directory / f"{name}{ext}"
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    yield directory, candidate, candidate.resolve()
        except (OSError, RuntimeError):
            # An entry we may not read (for example a Windows folder on WSL),
            # or a symlink loop (RuntimeError up to Python 3.12), cannot hold
            # the tool for us; shutil.which() skips it too.
            continue


def _inside(path: Path, roots: list[Path]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def find_tool(name: str, roots: list[Path]) -> str | None:
    """The executable `name` from an absolute PATH entry outside the folders
    under review (`roots`), or None.

    shutil.which() is not used because on Windows it looks in the current
    directory first, so a `zizmor.cmd` planted in the repository under review
    would run. Relative PATH entries, entries inside a root, and executables
    that link into a root (~/.local/bin/zizmor -> <repo>/.venv/bin/zizmor)
    are skipped.
    """
    for directory, candidate, real in _path_candidates(name):
        if not _inside(directory, roots) and not _inside(real, roots):
            return str(candidate)
    return None


def missing_tool_status(name: str, roots: list[Path]) -> dict[str, Any]:
    """Status for a tool that find_tool() did not return: "skipped" with the
    folder when it is on PATH only inside a tree under review (so it is not
    run), else "not installed"."""
    for directory, _, real in _path_candidates(name):
        if _inside(directory, roots) or _inside(real, roots):
            where = directory if _inside(directory, roots) else real
            return _status(
                "skipped",
                error=f"{name} is on PATH only inside the tree under review ({where}), "
                "so it was not run; install it outside the reviewed tree "
                "(if the script ran from your home folder, run it from the repository root)",
            )
    return _status("not installed")


def scanner_env() -> dict[str, str]:
    # RUST_LOG would change zizmor's logging, and its "completed <path>"
    # lines are how skipped files are found.
    env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARIABLES and k != "RUST_LOG"}
    env["ZIZMOR_OFFLINE"] = "1"
    env["NO_COLOR"] = "1"
    return env


def run_command(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=scanner_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=False,
    )


def tool_version(exe: str, flag: str, cwd: Path) -> str | None:
    try:
        out = run_command([exe, flag], cwd).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    first = out.splitlines()[0] if out else ""
    return first.split()[-1] if first else None


def _status(status: str, **fields: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "status": status,
        "version": None,
        "command": None,
        "exit_code": None,
        "error": None,
    }
    entry.update(fields)
    return entry


def zizmor_command(paths: list[str]) -> list[str]:
    return [
        "zizmor",
        "--offline",
        "--no-config",
        "--no-ignores",
        "--persona=auditor",
        "--format=json-v1",
        "--no-exit-codes",
        "--no-progress",
        "--color=never",
        "--collect=workflows,actions",
        "--",  # a path such as "-x" is a path, never an option
        *paths,
    ]


def actionlint_command(workflows: list[str], shellcheck: str | None, pyflakes: str | None) -> list[str]:
    """`shellcheck` and `pyflakes` are absolute paths from find_tool(), or
    None to turn that linter off. Never left to actionlint's own PATH lookup,
    which could find a copy inside the reviewed repository."""
    cmd = ["actionlint", "-format", "{{json .}}", "-no-color", "-config-file", os.devnull]
    cmd.append(f"-shellcheck={shellcheck or ''}")
    cmd.append(f"-pyflakes={pyflakes or ''}")
    # "--" ends the options: a reviewed repository could otherwise name a
    # folder "-shellcheck=evil" and make actionlint run a file it ships.
    return [*cmd, "--", *workflows]


def completed_files(stderr: str, cwd: Path) -> set[str]:
    found: set[str] = set()
    for line in stderr.splitlines():
        match = COMPLETED_RE.search(line)
        if match:
            found.add(_rel(match.group(1), cwd))
    return found


def run_zizmor(paths: list[str], scope: list[str], cwd: Path) -> tuple[dict[str, Any], list[Any]]:
    roots = review_roots(paths, cwd)
    exe = find_tool("zizmor", roots)
    if exe is None:
        return missing_tool_status("zizmor", roots), []
    cmd = zizmor_command(paths)
    version = tool_version(exe, "--version", cwd)
    try:
        proc = run_command([exe, *cmd[1:]], cwd)
    except subprocess.TimeoutExpired:
        return _status("failed", version=version, command=cmd, error=f"timed out after {TIMEOUT_SECONDS} s"), []
    except OSError as exc:
        return _status("failed", version=version, command=cmd, error=str(exc)), []
    audited = completed_files(proc.stderr, cwd)
    skipped = [f for f in scope if f not in audited]
    if proc.returncode == 3:
        # No auditable inputs: zizmor audited nothing. With files in scope
        # that is a failure, never a clean scan.
        if not scope:
            return _status("skipped", version=version, command=cmd, exit_code=3,
                           error="no workflow or action files in scope"), []
        return _status("failed", version=version, command=cmd, exit_code=3,
                       error=f"zizmor audited none of the {len(scope)} file(s) in scope "
                       "(it could not parse them, or .gitignore excludes them)",
                       skipped_files=skipped), []
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-1:] or [""]
        return _status("failed", version=version, command=cmd, exit_code=proc.returncode, error=tail[0][:MESSAGE_LIMIT]), []
    if not proc.stdout.strip():
        return _status("failed", version=version, command=cmd, exit_code=0, error="zizmor printed no output"), []
    try:
        raw = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return _status("failed", version=version, command=cmd, exit_code=0, error=f"output is not JSON: {exc}"), []
    if not isinstance(raw, list):
        return _status("failed", version=version, command=cmd, exit_code=0, error="output is not a JSON list"), []
    return _status("ran", version=version, command=cmd, exit_code=0, skipped_files=skipped), raw


def run_actionlint(
    scope: list[str], cwd: Path, external: bool, roots: list[Path]
) -> tuple[dict[str, Any], list[Any]]:
    exe = find_tool("actionlint", roots)
    if exe is None:
        return missing_tool_status("actionlint", roots), []
    workflows = [f for f in scope if is_workflow(Path(f))]
    shellcheck = find_tool("shellcheck", roots) if external else None
    pyflakes = find_tool("pyflakes", roots) if external else None
    linters = {"shellcheck": shellcheck is not None, "pyflakes": pyflakes is not None}
    cmd = actionlint_command(workflows, shellcheck, pyflakes)
    version = tool_version(exe, "-version", cwd)
    if not workflows:
        return _status("skipped", version=version, error="no workflow files in scope", external_linters=linters), []
    try:
        proc = run_command([exe, *cmd[1:]], cwd)
    except subprocess.TimeoutExpired:
        return _status("failed", version=version, command=cmd, error=f"timed out after {TIMEOUT_SECONDS} s", external_linters=linters), []
    except OSError as exc:
        return _status("failed", version=version, command=cmd, error=str(exc), external_linters=linters), []
    if proc.returncode not in (0, 1):
        tail = (proc.stderr or proc.stdout).strip().splitlines()[:1] or [""]
        return _status("failed", version=version, command=cmd, exit_code=proc.returncode,
                       error=tail[0][:MESSAGE_LIMIT], external_linters=linters), []
    if not proc.stdout.strip():
        return _status("failed", version=version, command=cmd, exit_code=proc.returncode,
                       error="actionlint printed no output", external_linters=linters), []
    try:
        raw = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return _status("failed", version=version, command=cmd, exit_code=proc.returncode,
                       error=f"output is not JSON: {exc}", external_linters=linters), []
    if not isinstance(raw, list):
        return _status("failed", version=version, command=cmd, exit_code=proc.returncode,
                       error="output is not a JSON list", external_linters=linters), []
    if proc.returncode == 1 and not raw:
        return _status("failed", version=version, command=cmd, exit_code=1,
                       error="actionlint reported problems but listed none", external_linters=linters), []
    return _status("ran", version=version, command=cmd, exit_code=proc.returncode, external_linters=linters), raw


# ---------------------------------------------------------------- normalising


def _obj(value: object) -> dict[str, Any]:
    """`value` if it is a JSON object, else an empty one."""
    return value if isinstance(value, dict) else {}


def _primary_location(finding: dict[str, Any]) -> dict[str, Any] | None:
    raw_locations = finding.get("locations")
    if not isinstance(raw_locations, list):
        return None
    locations = [loc for loc in raw_locations if isinstance(loc, dict)]
    primary = [loc for loc in locations if _obj(loc.get("symbolic")).get("kind") == "Primary"]
    candidates = primary or locations
    return candidates[0] if candidates else None


def normalise_zizmor(raw: list[Any], cwd: Path) -> tuple[list[dict[str, Any]], dict[str, int], int]:
    """Findings in the common shape, counts of dropped findings per rule, and
    the number of entries that could not be read (no object or no file)."""
    findings: list[dict[str, Any]] = []
    dropped: dict[str, int] = {}
    unparsed = 0
    for item in raw:
        if not isinstance(item, dict):
            unparsed += 1
            continue
        rule = str(item.get("ident", ""))
        det = _obj(item.get("determinations"))
        persona = str(det.get("persona", "Regular"))
        if persona != "Regular" and rule not in KEEP_BEYOND_REGULAR:
            dropped[rule] = dropped.get(rule, 0) + 1
            continue
        location = _obj(_primary_location(item))
        symbolic = _obj(location.get("symbolic"))
        local = _obj(_obj(symbolic.get("key")).get("Local"))
        path = local.get("verbatim_path") or local.get("given_path")
        if not isinstance(path, str):  # no location, or one without a file
            unparsed += 1
            continue
        concrete = _obj(_obj(location.get("concrete")).get("location"))
        start = _obj(concrete.get("start_point")).get("row")
        end = _obj(concrete.get("end_point")).get("row")
        annotation = str(symbolic.get("annotation") or "")
        gha_id, role = zizmor_id(rule, annotation)
        findings.append(
            {
                "tool": "zizmor",
                "rule": rule,
                "gha_id": gha_id,
                "role": role,
                "file": _rel(path, cwd),
                "line": start + 1 if isinstance(start, int) else None,
                "end_line": end + 1 if isinstance(end, int) else None,
                "scanner_severity": str(det.get("severity", "")).lower() or None,
                "confidence": str(det.get("confidence", "")).lower() or None,
                "persona": persona.lower(),
                "message": f"{item.get('desc', '')} ({annotation})"[:MESSAGE_LIMIT] if annotation else str(item.get("desc", ""))[:MESSAGE_LIMIT],
            }
        )
    return findings, dropped, unparsed


def normalise_actionlint(raw: list[Any], cwd: Path) -> tuple[list[dict[str, Any]], int]:
    """Findings in the common shape, and the number of entries that could not
    be read. The snippet (workflow text) is left out."""
    findings: list[dict[str, Any]] = []
    unparsed = 0
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("filepath"), str):
            unparsed += 1
            continue
        kind = str(item.get("kind", ""))
        message = str(item.get("message", ""))
        gha_id, role = actionlint_id(kind, message)
        line = item.get("line")
        findings.append(
            {
                "tool": "actionlint",
                "rule": kind,
                "gha_id": gha_id,
                "role": role,
                "file": _rel(item["filepath"], cwd),
                "line": line if isinstance(line, int) else None,
                "end_line": line if isinstance(line, int) else None,
                "scanner_severity": "error",
                "confidence": None,
                "persona": None,
                "message": message[:MESSAGE_LIMIT],
            }
        )
    return findings, unparsed


def dedupe(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop repeated findings; overlapping path arguments make zizmor audit a
    file twice."""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for finding in findings:
        key = json.dumps(finding, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(finding)
    return unique


def sort_key(finding: dict[str, Any]) -> tuple[str, int, str, str]:
    line = finding.get("line")
    return (str(finding["file"]), line if isinstance(line, int) else 0, str(finding["tool"]), str(finding["rule"]))


def _load_saved(path: str) -> list[Any]:
    """A saved scanner output; empty or non-list output is an error, because
    a scanner that found nothing still prints `[]`."""
    text = Path(path).read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("the file is empty")
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("expected a JSON list")
    return data


def build_report(args: argparse.Namespace, cwd: Path) -> dict[str, Any]:
    paths: list[str] = args.paths or ["."]
    scope = collect_scope(paths, cwd)
    saved = args.zizmor_json is not None or args.actionlint_json is not None
    if saved:
        tools: dict[str, Any] = {}
        z_raw: list[Any] = []
        a_raw: list[Any] = []
        for name, source in (("zizmor", args.zizmor_json), ("actionlint", args.actionlint_json)):
            if source is None:
                tools[name] = _status("not run")
                continue
            try:
                data = _load_saved(source)
            except (OSError, ValueError) as exc:
                tools[name] = _status("failed", source=Path(source).name, error=str(exc)[:MESSAGE_LIMIT])
                continue
            tools[name] = _status("from file", source=Path(source).name)
            if name == "zizmor":
                z_raw = data
            else:
                a_raw = data
    else:
        z_status, z_raw = run_zizmor(paths, scope, cwd)
        a_status, a_raw = run_actionlint(
            scope, cwd, external=not args.no_external_linters, roots=review_roots(paths, cwd)
        )
        tools = {"zizmor": z_status, "actionlint": a_status}
    z_findings, dropped, z_unparsed = normalise_zizmor(z_raw, cwd)
    a_findings, a_unparsed = normalise_actionlint(a_raw, cwd)
    findings = sorted(dedupe(z_findings + a_findings), key=sort_key)
    return {
        "tools": tools,
        "scope": scope,
        "findings": findings,
        "dropped": dict(sorted(dropped.items())),
        "unparsed": {"zizmor": z_unparsed, "actionlint": a_unparsed},
        "config_files_ignored": config_files(paths, cwd),
        "ignore_comments": ignore_comments(scope, cwd),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("paths", nargs="*", help='files or folders to review (default ".")')
    parser.add_argument(
        "--no-external-linters",
        action="store_true",
        help="run actionlint without shellcheck and pyflakes even if they are installed",
    )
    parser.add_argument("--zizmor-json", help="normalise saved zizmor --format=json-v1 output instead of running zizmor")
    parser.add_argument("--actionlint-json", help="normalise saved actionlint -format '{{json .}}' output instead of running actionlint")
    args = parser.parse_args(argv)
    try:
        report = build_report(args, Path.cwd())
    except (OSError, ValueError) as exc:
        print(f"run_scanners: {exc}", file=sys.stderr)
        return 1
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
