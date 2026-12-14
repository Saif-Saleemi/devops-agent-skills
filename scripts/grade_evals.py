#!/usr/bin/env python3
"""Prepare, grade and snapshot skill-creator eval runs. Standard library only.

The eval loop (see evals/README.md) uses four subcommands:

prepare   Create iteration-N/eval-<id>-<name>/<config>/run-<n>/ folders. Each
          run gets a fresh copy of the eval's fixture repository in repo/
          (as its own git repository) and an empty outputs/ folder. Each
          eval folder gets the eval_metadata.json that skill-creator's tools
          read (<name> comes from checks.json, or is just the id), and the
          iteration gets hashes.json: the sha256 of the skill and eval files
          the runs are about to use.
check     After a run: compare repo/ with the fixture, copy new and changed
          files into outputs/, run the scripted checks from
          evals/<skill>/expected/checks.json and write scripted.json. It
          lists the expectations that need a judge (grader agent).
merge     Combine scripted.json with the grader agent's judge.json into
          grading.json, in the format skill-creator's viewer and
          aggregate_benchmark.py read.
snapshot  Replace evals/results/<skill>/ benchmark.json, meta.json and
          grading/ with the aggregated iteration. meta.json takes the hashes
          recorded by prepare; snapshot refuses if the files have changed
          since, because the results would then describe other files.

check and merge validate evals.json and checks.json the same way CI does,
and refuse a run folder whose eval_metadata.json names a different eval.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import date as Date, datetime, timezone
from pathlib import Path
from typing import Any

import facts_check
import findings_check
from check_evals import CONFIGS, validated_definitions
from common import (
    REPO_ROOT,
    find_sections,
    hash_files,
    headings,
    headings_in,
    is_int,
    load_json,
    norm_heading,
    section_lines,
    summarise_changes,
)

RESERVED_OUTPUTS = frozenset({"response.md", "changes.txt"})
# How a link in a run folder is recorded: never followed or read. A run
# writes its own folder, so it could leave a link to a file elsewhere.
SYMLINK_MARK = b"symbolic link -> "
HARDLINK_MARK = b"hard-linked file, not read; links: "
FRONT_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:[ \t]+(.*))?$")
BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+\S")
GIT_IDENTITY = ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid"]


class GradeError(Exception):
    """A problem that stops a subcommand; main() prints it and exits 1."""


def _load_object(path: Path) -> dict[str, Any]:
    """Load a JSON file whose top level must be an object."""
    data = load_json(path)
    if not isinstance(data, dict):
        raise GradeError(f"{path}: top level must be an object")
    return data


@dataclass(frozen=True)
class Changes:
    """Repo-relative POSIX paths, each list sorted; built by diff_trees()."""

    added: list[str]
    modified: list[str]
    deleted: list[str]


@dataclass(frozen=True)
class RunContext:
    run_dir: Path
    changes: Changes
    response: str | None  # None when outputs/response.md is missing
    root: Path
    fixture: str  # repo-relative fixture folder of the eval


# ---------------------------------------------------------------- loading


def load_eval(root: Path, skill: str, eval_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (eval from evals.json, entry from expected/checks.json).

    Both files are validated first, so later code can index them freely.
    """
    evals, report = validated_definitions(root, skill)
    if report.errors:
        shown = "; ".join(f"{path}: {message}" for path, message in report.errors[:5])
        more = f" (and {len(report.errors) - 5} more)" if len(report.errors) > 5 else ""
        raise GradeError(f"eval definitions are invalid: {shown}{more}")
    item = next((e for e in evals if e["id"] == eval_id), None)
    if item is None:
        raise GradeError(f"eval {eval_id} is not in evals/{skill}/evals.json")
    checks_path = root / "evals" / skill / "expected" / "checks.json"
    entries = load_json(checks_path)["evals"] if checks_path.exists() else []
    entry = next((c for c in entries if c["id"] == eval_id), {})
    return item, entry


def fixture_for(root: Path, item: dict[str, Any], entry: dict[str, Any]) -> Path:
    name = entry.get("fixture")
    if name is None:
        dirs = [f for f in item.get("files", []) if (root / f).is_dir()]
        if len(dirs) != 1:
            raise GradeError(f"eval {item['id']}: set a fixture in checks.json")
        name = dirs[0]
    path = root / name
    if not path.is_dir():
        raise GradeError(f"fixture {name} is not a directory")
    return path


def _check_run_dir(run_dir: Path, eval_id: int) -> None:
    """Refuse a run folder that prepare made for a different eval."""
    metadata = run_dir.parent.parent / "eval_metadata.json"
    if metadata.is_file():
        recorded = _load_object(metadata).get("eval_id")
        if recorded != eval_id:
            raise GradeError(f"{run_dir} belongs to eval {recorded}, not eval {eval_id}")


# ---------------------------------------------------------------- prepare


def prepare(root: Path, skill: str, iteration: Path, runs: int, configs: list[str]) -> list[Path]:
    if not configs or runs < 1:
        raise GradeError("need at least one configuration and one run")
    if iteration.exists() and any(iteration.iterdir()):
        raise GradeError(f"{iteration} already exists and is not empty")
    evals, report = validated_definitions(root, skill)
    if report.errors:
        raise GradeError(f"eval definitions are invalid: {report.errors[0][0]}: {report.errors[0][1]}")
    iteration.mkdir(parents=True, exist_ok=True)
    recorded = {
        "skill_name": skill,
        "runs": [[item["id"], config, n] for item in evals for config in configs for n in range(1, runs + 1)],
        "files": hash_files(root, skill),
    }
    (iteration / "hashes.json").write_text(json.dumps(recorded, indent=2) + "\n", encoding="utf-8")
    created: list[Path] = []
    for item in evals:
        _, entry = load_eval(root, skill, item["id"])
        name = entry.get("name", f"eval-{item['id']}")
        fixture = fixture_for(root, item, entry)
        eval_dir = iteration / f"eval-{item['id']}-{name}"
        eval_dir.mkdir(parents=True)
        metadata = {
            "eval_id": item["id"],
            "eval_name": name,
            "prompt": item["prompt"],
            "assertions": item["expectations"],
        }
        (eval_dir / "eval_metadata.json").write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        for config in configs:
            for number in range(1, runs + 1):
                run_dir = eval_dir / config / f"run-{number}"
                repo = run_dir / "repo"
                shutil.copytree(fixture, repo)
                (run_dir / "outputs").mkdir()
                # Its own git repository, so `git rev-parse --show-toplevel`
                # inside a run never resolves to this repository.
                for args in (
                    ["init", "-q", "-b", "main"],
                    ["add", "-A"],
                    [*GIT_IDENTITY, "commit", "-q", "--no-gpg-sign", "-m", "chore: initial commit"],
                ):
                    subprocess.run(["git", "-C", str(repo), *args], check=True)
                created.append(run_dir)
    return created


# ---------------------------------------------------------------- check


def _link_mark(path: Path) -> bytes | None:
    """A marker instead of the content of a file the grader must not read: a
    symbolic link (recorded by its target text), or a regular file with more
    than one hard link, which may be a file outside the run. None for an
    ordinary file."""
    if path.is_symlink():
        return SYMLINK_MARK + os.fsencode(os.readlink(path))
    info = path.stat()
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        return HARDLINK_MARK + str(info.st_nlink).encode()
    return None


def _tree(path: Path, trusted: bool = False) -> dict[str, bytes]:
    """Every file under `path` (without .git) by relative path. In a run's
    folder links are recorded by a marker and never followed or read (see
    _link_mark); a trusted tree (the fixture in this repository, where
    check_evals.py refuses symbolic links) is read as it is."""
    tree: dict[str, bytes] = {}
    for p in sorted(path.rglob("*")):
        rel = p.relative_to(path)
        if ".git" in rel.parts or not (p.is_symlink() or p.is_file()):
            continue
        mark = None if trusted else _link_mark(p)
        tree[rel.as_posix()] = mark if mark is not None else p.read_bytes()
    return tree


def diff_trees(fixture: Path, repo: Path) -> Changes:
    before, after = _tree(fixture, trusted=True), _tree(repo)
    return Changes(
        added=sorted(after.keys() - before.keys()),
        modified=sorted(p for p in before.keys() & after.keys() if before[p] != after[p]),
        deleted=sorted(before.keys() - after.keys()),
    )


def parse_front_matter(text: str) -> dict[str, str] | None:
    """Top-level `key: value` pairs of YAML front matter, or None if it is
    missing, unclosed or repeats a key.

    Deliberately small: enough for flat ADR front matter, with surrounding
    quotes removed. A line without ': ' (such as `status:accepted`, which
    YAML reads as plain text) is not a pair. Indented lines are skipped, so a
    key with a nested mapping or block scalar comes back with its same-line
    text ('' or '>').
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return None
    result: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line[0].isspace() or line.lstrip().startswith("#"):
            continue
        match = FRONT_KEY_RE.match(line.rstrip())
        if not match:
            continue
        key, value = match.group(1), (match.group(2) or "").strip()
        if key in result:
            return None
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key] = value
    return result


def _target_file(ctx: RunContext, check: dict[str, Any]) -> tuple[str | None, str]:
    """(text, path) of the one added file a document check applies to, or
    (None, reason) when there is not exactly one."""
    pattern = check.get("file")
    candidates = [p for p in ctx.changes.added if pattern is None or re.search(pattern, p)]
    if len(candidates) != 1:
        return None, f"expected exactly one added file to check, found {len(candidates)}: {candidates}"
    path = candidates[0]
    mark = _link_mark(ctx.run_dir / "repo" / path)
    if mark is not None:
        kind = "a symbolic link" if mark.startswith(SYMLINK_MARK) else "a hard-linked file"
        return None, f"{path}: {kind}, not read"
    try:
        return (ctx.run_dir / "repo" / path).read_text(encoding="utf-8"), path
    except UnicodeDecodeError:
        return None, f"{path}: not UTF-8 text"


def _reply(ctx: RunContext, target: str) -> tuple[str | None, str]:
    """(text, where) of the reply or the deliverable, or (None, reason)."""
    if ctx.response is None:
        return None, "outputs/response.md is missing"
    if target != "deliverable":
        return ctx.response, "outputs/response.md"
    parts, names = [ctx.response], ["outputs/response.md"]
    for path in ctx.changes.added:
        if not path.endswith(".md"):
            continue
        file = ctx.run_dir / "repo" / path
        if _link_mark(file) is not None:
            continue  # a link is never read (the copy in outputs/ is a marker)
        parts.append(file.read_text(encoding="utf-8", errors="replace"))
        names.append(path)
    return "\n\n".join(parts), " + ".join(names)


def run_check(ctx: RunContext, check: dict[str, Any]) -> tuple[bool, str]:
    """Run one validated scripted check. Returns (passed, evidence)."""
    kind = check["type"]
    changes = ctx.changes
    if kind == "added_files":
        pattern = check.get("pattern")
        bad = [p for p in changes.added if pattern and not re.search(pattern, p)]
        ok = len(changes.added) == check["count"] and not bad
        detail = f"added files: {changes.added or 'none'}"
        if bad:
            detail += f"; not matching {pattern}: {bad}"
        return ok, f"{detail} (expected {check['count']})"
    if kind == "unchanged":
        ok = not changes.modified and not changes.deleted
        return ok, f"modified: {changes.modified or 'none'}; deleted: {changes.deleted or 'none'}"
    if kind == "findings":
        # Grades the reply against the planted issues; a review adds no file.
        if ctx.response is None:
            return False, "outputs/response.md is missing"
        return findings_check.run_check(ctx.root, ctx.fixture, ctx.response, check)
    if kind == "facts":
        # Compares the reply's times and figures with the fixture's facts.
        text, where = _reply(ctx, check.get("target", "response"))
        if text is None:
            return False, where
        return facts_check.run_check(ctx.root, ctx.fixture, text, check)
    if kind in ("regex", "headings") and check.get("target", "added") != "added":
        text, where = _reply(ctx, check["target"])
    else:
        text, where = _target_file(ctx, check)
    if text is None:
        return False, where

    if kind == "front_matter":
        front = parse_front_matter(text)
        if front is None:
            return False, f"{where}: no readable front matter (missing, unclosed or with a repeated key)"
        equals = check.get("equals", {})
        matches = check.get("matches", {})
        problems = [
            f"{key} is {front.get(key)!r}, expected {value!r}"
            for key, value in equals.items()
            if front.get(key) != value
        ]
        problems += [
            f"{key} is {front.get(key)!r}, expected to match {pattern}"
            for key, pattern in matches.items()
            if key not in front or not re.search(pattern, front[key])
        ]
        shown = {key: front.get(key) for key in [*equals, *matches]}
        evidence = f"{where}: front matter {shown}"
        if problems:
            evidence += "; " + "; ".join(problems)
        return not problems, evidence
    if kind == "headings":
        present = {norm_heading(title) for _, title, _ in headings(text)}
        missing = [h for h in check["required"] if norm_heading(h) not in present]
        if missing:
            return False, f"{where}: missing headings {missing}"
        return True, f"{where}: all {len(check['required'])} required headings present"
    if kind == "section_items":
        found = section_lines(text, check["section"])
        if found is None:
            return False, f"{where}: no section {check['section']!r}"
        level, body = found
        problems: list[str] = []
        counts: list[str] = []
        if "bullets" in check:
            bullets = sum(1 for line in body if BULLET_RE.match(line))
            counts.append(f"{bullets} top-level list items")
            if bullets != check["bullets"]:
                problems.append(f"expected {check['bullets']} list items")
        if "subheadings" in check:
            subs = sum(1 for lvl, _, _ in headings_in(body) if lvl == level + 1)
            counts.append(f"{subs} subheadings")
            if subs != check["subheadings"]:
                problems.append(f"expected {check['subheadings']} subheadings")
        evidence = f"{where}: {check['section']!r} has {', '.join(counts)}"
        if problems:
            evidence += "; " + "; ".join(problems)
        return not problems, evidence
    if kind == "regex":
        if "section" in check:
            # A missing section fails either way: it cannot show that the
            # pattern is absent from it. Every section of that name counts,
            # and an absent pattern may not hide in a code block either.
            bodies = find_sections(text, check["section"], raw=not check["present"])
            if not bodies:
                return False, f"{where}: no section {check['section']!r}"
            text, where = "\n".join("\n".join(body) for body in bodies), f"{where}, section {check['section']!r}"
        match = re.search(check["pattern"], text)
        found_text = f"found {match.group(0)!r}" if match else "no match"
        wanted = "present" if check["present"] else "absent"
        return (match is not None) == check["present"], (
            f"{where}: {found_text} (pattern must be {wanted})"
        )
    raise GradeError(f"unknown check type {kind!r}")


def _output_name(rel: str, used: set[str]) -> str:
    """A flat name in outputs/ for a repo file that clashes with nothing."""
    name = Path(rel).name
    if name in used:
        base = "repo__" + rel.replace("/", "__")
        name, n = base, 2
        while name in used:
            name, n = f"{n}__{base}", n + 1
    used.add(name)
    return name


def _write_output(target: Path, data: bytes) -> None:
    """Write a new file in outputs/. The run wrote into outputs/ too, so an
    existing entry is removed first (a link is removed, never followed), and
    the file is created exclusively, without following links."""
    try:
        target.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(target, flags, 0o644), "wb") as handle:
            handle.write(data)
    except OSError as exc:
        raise GradeError(f"{target}: cannot write ({exc.strerror})") from exc


def _copy_outputs(run_dir: Path, changes: Changes) -> None:
    outputs = run_dir / "outputs"
    if outputs.is_symlink():
        raise GradeError(f"{outputs} is a symbolic link; the grader does not write through links")
    outputs.mkdir(exist_ok=True)
    used = set(RESERVED_OUTPUTS)
    for rel in changes.added + changes.modified:
        source, target = run_dir / "repo" / rel, outputs / _output_name(rel, used)
        mark = _link_mark(source)
        if mark is not None:
            data = mark + b"\n"  # never copy what a link points at
        else:
            data = source.read_bytes()
        _write_output(target, data)
    lines = (
        [f"A {p}" for p in changes.added]
        + [f"M {p}" for p in changes.modified]
        + [f"D {p}" for p in changes.deleted]
    )
    summary = "\n".join(lines) if lines else "no changes"
    _write_output(outputs / "changes.txt", f"{summary}\n".encode())


def run_inputs_digest(run_dir: Path) -> str:
    """sha256 over what `check` grades: repo/ (without .git) and the reply."""
    digest = hashlib.sha256()
    for rel, content in sorted(_tree(run_dir / "repo").items()):
        digest.update(rel.encode() + b"\0" + hashlib.sha256(content).digest())
    response = run_dir / "outputs" / "response.md"
    if response.is_symlink() or response.is_file():
        content = _link_mark(response) or response.read_bytes()
    else:
        content = b"<missing>"
    digest.update(b"response\0" + content)
    return digest.hexdigest()


def _refuse_links(*paths: Path) -> None:
    """Refuse any of `paths` that is a symbolic link, or a regular file with
    more than one hard link: the grader would read or write outside the
    run."""
    for path in paths:
        if path.is_symlink() or (path.is_file() and _link_mark(path) is not None):
            raise GradeError(f"{path} is a link; the grader does not follow links in a run folder")


def check_run(root: Path, skill: str, eval_id: int, run_dir: Path) -> dict[str, Any]:
    item, entry = load_eval(root, skill, eval_id)
    _check_run_dir(run_dir, eval_id)
    repo = run_dir / "repo"
    response_path = run_dir / "outputs" / "response.md"
    _refuse_links(repo, run_dir / "outputs", response_path)
    if not repo.is_dir():
        raise GradeError(f"{repo} does not exist")
    # Results from an earlier check must not survive a failed one. A link
    # (symbolic or hard) left where the grader agent will write judge.json is
    # removed too; a plain judge.json from an earlier grading is kept for
    # merge, and the grader agent rewrites it whole.
    for stale in ("scripted.json", "grading.json"):
        (run_dir / stale).unlink(missing_ok=True)
    judge_file = run_dir / "judge.json"
    if judge_file.is_symlink() or (judge_file.is_file() and _link_mark(judge_file) is not None):
        judge_file.unlink()
    changes = diff_trees(fixture_for(root, item, entry), repo)
    # Read the reply before copying anything into outputs/.
    try:
        response = response_path.read_text(encoding="utf-8") if response_path.is_file() else None
    except UnicodeDecodeError as exc:
        raise GradeError(f"{response_path}: not UTF-8 text") from exc
    digest = run_inputs_digest(run_dir)
    _copy_outputs(run_dir, changes)
    fixture = fixture_for(root, item, entry).relative_to(root).as_posix()
    ctx = RunContext(run_dir, changes, response, root, fixture)

    by_expectation: dict[int, list[tuple[bool, str]]] = {}
    for check in entry.get("checks", []):
        by_expectation.setdefault(check["expectation"], []).append(run_check(ctx, check))
    scripted: list[dict[str, Any]] = []
    judge: list[dict[str, Any]] = []
    for index, text in enumerate(item["expectations"]):
        results = by_expectation.get(index)
        if results is None:
            judge.append({"index": index, "text": text})
        else:
            scripted.append(
                {
                    "index": index,
                    "text": text,
                    "passed": all(ok for ok, _ in results),
                    "evidence": " | ".join(evidence for _, evidence in results),
                }
            )
    data = {"eval_id": eval_id, "inputs_sha256": digest, "scripted": scripted, "judge": judge}
    (run_dir / "scripted.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


# ---------------------------------------------------------------- merge


def _verdict(entry: object, where: str) -> tuple[str, bool, str]:
    """(text, passed, evidence) from one verdict, or GradeError."""
    if (
        not isinstance(entry, dict)
        or not isinstance(entry.get("text"), str)
        or not isinstance(entry.get("passed"), bool)
        or not isinstance(entry.get("evidence"), str)
        or not entry["evidence"].strip()
    ):
        raise GradeError(
            f"{where}: each expectation needs text, passed (true or false) and evidence"
        )
    return entry["text"], entry["passed"], entry["evidence"]


def merge_run(root: Path, skill: str, eval_id: int, run_dir: Path) -> dict[str, Any]:
    item, _ = load_eval(root, skill, eval_id)
    _check_run_dir(run_dir, eval_id)
    scripted_path = run_dir / "scripted.json"
    _refuse_links(scripted_path, run_dir / "judge.json", run_dir / "grading.json")
    if not scripted_path.is_file():
        raise GradeError(f"{scripted_path} is missing; run `check` first")
    scripted = _load_object(scripted_path)
    if scripted.get("eval_id") != eval_id:
        raise GradeError(f"{scripted_path} is not the scripted result for eval {eval_id}")
    if scripted.get("inputs_sha256") != run_inputs_digest(run_dir):
        raise GradeError(f"{run_dir}: repo/ or outputs/response.md changed since check; run check again")
    from_script: dict[str, tuple[bool, str]] = {}
    for entry in scripted.get("scripted", []):
        text, passed, evidence = _verdict(entry, str(scripted_path))
        from_script[text] = (passed, evidence)
    wanted = {j["text"] for j in scripted.get("judge", []) if isinstance(j, dict)}

    judged: dict[str, tuple[bool, str]] = {}
    if wanted:
        judge_path = run_dir / "judge.json"
        if not judge_path.is_file():
            raise GradeError(f"{judge_path} is missing; the grader agent writes it")
        judge = load_json(judge_path)
        entries = judge.get("expectations") if isinstance(judge, dict) else None
        if not isinstance(entries, list):
            raise GradeError(f"{judge_path}: needs an expectations list")
        for entry in entries:
            text, passed, evidence = _verdict(entry, str(judge_path))
            if text in judged:
                raise GradeError(f"{judge_path}: two verdicts for {text!r}")
            if text not in wanted:
                raise GradeError(
                    f"{judge_path}: {text!r} is not an expectation this run's judge grades"
                )
            judged[text] = (passed, evidence)
    missing = sorted(wanted - judged.keys())
    if missing:
        raise GradeError(f"judge.json has no verdict for: {missing}")

    expectations: list[dict[str, Any]] = []
    for text in item["expectations"]:
        if text in from_script:
            passed, evidence = from_script[text]
            method = "script"
        elif text in judged:
            passed, evidence = judged[text]
            method = "judge"
        else:
            raise GradeError(f"expectation was neither checked nor judged: {text!r}")
        expectations.append(
            {"text": text, "passed": passed, "evidence": evidence, "method": method}
        )
    n_passed = sum(1 for e in expectations if e["passed"])
    grading = {
        "expectations": expectations,
        "summary": {
            "passed": n_passed,
            "failed": len(expectations) - n_passed,
            "total": len(expectations),
            "pass_rate": round(n_passed / len(expectations), 4),
        },
    }
    (run_dir / "grading.json").write_text(json.dumps(grading, indent=2) + "\n", encoding="utf-8")
    return grading


# ---------------------------------------------------------------- snapshot


def _eval_dirs(iteration: Path) -> dict[int, Path]:
    found: dict[int, Path] = {}
    for eval_dir in sorted(iteration.glob("eval-*")):
        metadata = eval_dir / "eval_metadata.json"
        if metadata.is_file():
            eval_id = _load_object(metadata).get("eval_id")
            if not is_int(eval_id):
                raise GradeError(f"{metadata}: eval_id must be an integer")
            if eval_id in found:
                raise GradeError(f"{found[eval_id].name} and {eval_dir.name} are both eval {eval_id}")
            found[eval_id] = eval_dir
    return found


def _run_hashes(
    root: Path, skill: str, iteration: Path, allow_missing: bool
) -> tuple[dict[str, str], str, set[tuple[int, str, int]] | None]:
    """The hashes to commit, where they came from, and the runs prepare
    created (None when unknown)."""
    current = hash_files(root, skill)
    recorded_path = iteration / "hashes.json"
    if not recorded_path.is_file():
        if allow_missing:
            return current, "snapshot", None
        raise GradeError(
            f"{recorded_path} is missing (prepare writes it); pass "
            "--allow-missing-run-hashes only if you know the files are unchanged"
        )
    recorded_data = _load_object(recorded_path)
    recorded = recorded_data.get("files")
    if recorded != current:
        changes = summarise_changes(recorded, current) if isinstance(recorded, dict) else "unreadable"
        raise GradeError(
            f"skill or eval files changed since prepare ({changes}); "
            "re-run the evals, or snapshot from the files they ran with"
        )
    runs = recorded_data.get("runs")
    prepared = {(r[0], r[1], r[2]) for r in runs} if isinstance(runs, list) else None
    return current, "prepare", prepared


def snapshot(
    root: Path,
    skill: str,
    iteration: Path,
    model: str,
    date: str | None,
    grader_model: str | None = None,
    allow_missing_run_hashes: bool = False,
) -> Path:
    if not model.strip():
        raise GradeError("--model must not be empty")
    snapshot_date = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        Date.fromisoformat(snapshot_date)
    except ValueError as exc:
        raise GradeError(f"--date {snapshot_date!r} is not a YYYY-MM-DD date") from exc
    bench_path = iteration / "benchmark.json"
    if not bench_path.is_file():
        raise GradeError(f"{bench_path} is missing; run aggregate_benchmark.py first")
    bench = _load_object(bench_path)
    if not isinstance(bench.get("runs"), list) or not isinstance(bench.get("metadata"), dict):
        raise GradeError(f"{bench_path}: needs a runs list and a metadata object")
    files, hashes_from, prepared = _run_hashes(root, skill, iteration, allow_missing_run_hashes)
    eval_dirs = _eval_dirs(iteration)

    # Check every source before touching the committed results.
    copies: list[tuple[Path, str]] = []
    listed: set[tuple[int, str, int]] = set()
    runs_per_config: dict[tuple[int, str], int] = {}
    for run in bench["runs"]:
        if not isinstance(run, dict):
            raise GradeError(f"{bench_path}: each run must be an object")
        eval_id, config, number = run.get("eval_id"), run.get("configuration"), run.get("run_number")
        if not is_int(eval_id) or not isinstance(config, str) or not is_int(number):
            raise GradeError(f"{bench_path}: each run needs eval_id, configuration and run_number")
        if eval_id not in eval_dirs:
            raise GradeError(f"no eval_metadata.json for eval {eval_id} in {iteration}")
        source = eval_dirs[eval_id] / config / f"run-{number}" / "grading.json"
        if not source.is_file():
            raise GradeError(f"{source} is missing")
        if _load_object(source).get("expectations") != run.get("expectations"):
            raise GradeError(f"{source} differs from benchmark.json; run aggregate_benchmark.py again")
        listed.add((eval_id, config, number))
        copies.append((source, f"eval-{eval_id}-{config}-run-{number}.json"))
        runs_per_config[(eval_id, config)] = runs_per_config.get((eval_id, config), 0) + 1

    # Every run that exists must be in the benchmark: a run that failed to
    # grade would otherwise drop out of the committed pass rates unnoticed.
    on_disk = {
        (eval_id, run.parent.name, int(run.name.split("-")[1]))
        for eval_id, eval_dir in eval_dirs.items()
        for run in eval_dir.glob("*/run-*")
        if run.is_dir() and run.name.split("-")[1].isdigit()
    }
    expected_runs = prepared if prepared is not None else on_disk
    missing = sorted(expected_runs - listed)
    if missing:
        raise GradeError(f"benchmark.json is missing runs {missing}; grade them and aggregate again")

    runs = min(runs_per_config.values(), default=0)
    bench["metadata"].update(
        skill_path=f"skills/{skill}",
        executor_model=model,
        analyzer_model=grader_model or model,
        runs_per_configuration=runs,
    )
    meta = {
        "skill_name": skill,
        "date": snapshot_date,
        "model": model,
        "runs_per_configuration": runs,
        "hash_algorithm": "sha256",
        "hashes_recorded_at": hashes_from,
        "files": files,
    }

    # Build the new results next to the old ones, then swap them in.
    dest = root / "evals" / "results" / skill
    staging = dest / ".staging"
    old = dest / ".grading-old"
    for leftover in (staging, old):
        if leftover.exists():
            shutil.rmtree(leftover)
    try:
        (staging / "grading").mkdir(parents=True)
        for source, name in copies:
            shutil.copyfile(source, staging / "grading" / name)
        (staging / "benchmark.json").write_text(json.dumps(bench, indent=2) + "\n", encoding="utf-8")
        (staging / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        if (dest / "grading").exists():
            os.replace(dest / "grading", old)
        os.replace(staging / "grading", dest / "grading")
        os.replace(staging / "benchmark.json", dest / "benchmark.json")
        os.replace(staging / "meta.json", dest / "meta.json")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
    return dest


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    sub = parser.add_subparsers(dest="command", required=True)

    p_prepare = sub.add_parser("prepare", help="create run folders for an iteration")
    p_prepare.add_argument("--skill", required=True)
    p_prepare.add_argument("--runs", type=int, default=1, help="runs per configuration")
    p_prepare.add_argument(
        "--configs", default=",".join(CONFIGS), help="comma-separated configurations"
    )
    p_prepare.add_argument("iteration", type=Path, help="e.g. skills/<skill>-workspace/iteration-1")

    for name, text in (("check", "run scripted checks"), ("merge", "write grading.json")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--skill", required=True)
        p.add_argument("--eval-id", type=int, required=True)
        p.add_argument("run_dir", type=Path)

    p_snap = sub.add_parser("snapshot", help="commit-ready copy of an iteration")
    p_snap.add_argument("--skill", required=True)
    p_snap.add_argument("--model", required=True, help="model id the runs used")
    p_snap.add_argument("--grader-model", help="model id of the grader agents (default: --model)")
    p_snap.add_argument("--date", help="YYYY-MM-DD (default: today, UTC)")
    p_snap.add_argument(
        "--allow-missing-run-hashes",
        action="store_true",
        help="for an iteration prepared before hashes.json existed: hash the files now",
    )
    p_snap.add_argument("iteration", type=Path)

    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "prepare":
            configs = [c for c in args.configs.split(",") if c]
            unknown = sorted(set(configs) - set(CONFIGS))
            if unknown:
                raise GradeError(f"unknown configurations {unknown}")
            for run_dir in prepare(root, args.skill, args.iteration, args.runs, configs):
                print(run_dir)
        elif args.command == "check":
            data = check_run(root, args.skill, args.eval_id, args.run_dir)
            for item in data["scripted"]:
                print(f"{'PASS' if item['passed'] else 'FAIL'} [{item['index']}] {item['text']}")
                print(f"     {item['evidence']}")
            for item in data["judge"]:
                print(f"JUDGE [{item['index']}] {item['text']}")
        elif args.command == "merge":
            summary = merge_run(root, args.skill, args.eval_id, args.run_dir)["summary"]
            print(f"{summary['passed']}/{summary['total']} passed ({summary['pass_rate']:.2f})")
        else:
            dest = snapshot(
                root,
                args.skill,
                args.iteration,
                args.model,
                args.date,
                args.grader_model,
                args.allow_missing_run_hashes,
            )
            print(dest)
    except (GradeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"grade_evals: {exc}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError) as exc:
        print(f"grade_evals: an input file has an unexpected shape ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
