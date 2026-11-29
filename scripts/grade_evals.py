#!/usr/bin/env python3
"""Prepare, grade and snapshot skill-creator eval runs. Standard library only.

The eval loop (see evals/README.md) uses four subcommands:

prepare   Create iteration-N/eval-<id>-<name>/<config>/run-<n>/ folders. Each
          run gets a fresh copy of the eval's fixture repository in repo/
          (as its own git repository) and an empty outputs/ folder.
check     After a run: compare repo/ with the fixture, copy new and changed
          files into outputs/, run the scripted checks from
          evals/<skill>/expected/checks.json and write scripted.json. It
          lists the expectations that need a judge (grader agent).
merge     Combine scripted.json with the grader agent's judge.json into
          grading.json, in the format skill-creator's viewer and
          aggregate_benchmark.py read.
snapshot  Copy an aggregated iteration (benchmark.json plus every run's
          grading.json) into evals/results/<skill>/ and write meta.json
          with the hashes check_evals.py compares against.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from common import REPO_ROOT, hash_files, load_json

CONFIGS = ("with_skill", "without_skill")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
BULLET_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+\S")
GIT_IDENTITY = ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid"]


class GradeError(Exception):
    """A problem that stops a subcommand; main() prints it and exits 1."""


@dataclass(frozen=True)
class Changes:
    added: list[str]
    modified: list[str]
    deleted: list[str]


@dataclass(frozen=True)
class RunContext:
    run_dir: Path
    changes: Changes
    response: str | None


# ---------------------------------------------------------------- loading


def load_eval(root: Path, skill: str, eval_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (eval from evals.json, entry from expected/checks.json)."""
    evals = load_json(root / "evals" / skill / "evals.json")["evals"]
    matching = [e for e in evals if e.get("id") == eval_id]
    if not matching:
        raise GradeError(f"eval {eval_id} is not in evals/{skill}/evals.json")
    checks_path = root / "evals" / skill / "expected" / "checks.json"
    entries = load_json(checks_path)["evals"] if checks_path.exists() else []
    entry = next((c for c in entries if c.get("id") == eval_id), {})
    return matching[0], entry


def fixture_for(root: Path, item: dict[str, Any], entry: dict[str, Any]) -> Path:
    name = entry.get("fixture")
    if name is None:
        dirs = [f for f in item.get("files", []) if (root / f).is_dir()]
        if len(dirs) != 1:
            raise GradeError(f"eval {item['id']}: set a fixture in checks.json")
        name = dirs[0]
    return root / name


# ---------------------------------------------------------------- prepare


def prepare(root: Path, skill: str, iteration: Path, runs: int, configs: list[str]) -> list[Path]:
    if iteration.exists() and any(iteration.iterdir()):
        raise GradeError(f"{iteration} already exists and is not empty")
    evals = load_json(root / "evals" / skill / "evals.json")["evals"]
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


def _tree(path: Path) -> dict[str, bytes]:
    return {
        p.relative_to(path).as_posix(): p.read_bytes()
        for p in sorted(path.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(path).parts
    }


def diff_trees(fixture: Path, repo: Path) -> Changes:
    before, after = _tree(fixture), _tree(repo)
    return Changes(
        added=sorted(after.keys() - before.keys()),
        modified=sorted(p for p in before.keys() & after.keys() if before[p] != after[p]),
        deleted=sorted(before.keys() - after.keys()),
    )


def parse_front_matter(text: str) -> dict[str, str] | None:
    """Top-level `key: value` pairs of YAML front matter, or None if absent.

    Deliberately small: enough for flat ADR front matter, with surrounding
    quotes removed. Nested values are skipped.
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
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key.strip()] = value
    return result


def headings(text: str) -> list[tuple[int, str, int]]:
    """(level, text, line index) for each ATX heading outside code fences."""
    found: list[tuple[int, str, int]] = []
    in_fence = False
    for index, line in enumerate(text.splitlines()):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if match:
            found.append((len(match.group(1)), match.group(2), index))
    return found


def _norm(heading: str) -> str:
    return " ".join(heading.lower().rstrip(":").split())


def section_lines(text: str, section: str) -> tuple[int, list[str]] | None:
    """(heading level, body lines) of the first heading named `section`."""
    lines = text.splitlines()
    found = headings(text)
    for position, (level, title, index) in enumerate(found):
        if _norm(title) == _norm(section):
            end = next(
                (i for lvl, _, i in found[position + 1 :] if lvl <= level), len(lines)
            )
            return level, lines[index + 1 : end]
    return None


def _target_file(ctx: RunContext, check: dict[str, Any]) -> tuple[str | None, str]:
    """(text, evidence) of the added file a document check applies to."""
    pattern = check.get("file")
    candidates = [p for p in ctx.changes.added if pattern is None or re.search(pattern, p)]
    if len(candidates) != 1:
        return None, f"expected exactly one added file to check, found {len(candidates)}: {candidates}"
    path = candidates[0]
    return (ctx.run_dir / "repo" / path).read_text(encoding="utf-8"), path


def run_check(ctx: RunContext, check: dict[str, Any]) -> tuple[bool, str]:
    """Run one scripted check. Returns (passed, evidence)."""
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
    if kind == "regex" and check["target"] == "response":
        if ctx.response is None:
            return False, "outputs/response.md is missing"
        text, where = ctx.response, "outputs/response.md"
    else:
        text, where = _target_file(ctx, check)
        if text is None:
            return False, where

    if kind == "front_matter":
        front = parse_front_matter(text)
        if front is None:
            return False, f"{where}: no front matter"
        problems = [
            f"{key} is {front.get(key)!r}, expected {value!r}"
            for key, value in check.get("equals", {}).items()
            if front.get(key) != value
        ] + [
            f"{key} is {front.get(key)!r}, expected to match {pattern}"
            for key, pattern in check.get("matches", {}).items()
            if not re.search(pattern, front.get(key, ""))
        ]
        shown = {k: front.get(k) for k in [*check.get("equals", {}), *check.get("matches", {})]}
        return not problems, f"{where}: front matter {shown}" + (
            f"; {'; '.join(problems)}" if problems else ""
        )
    if kind == "headings":
        present = {_norm(title) for _, title, _ in headings(text)}
        missing = [h for h in check["required"] if _norm(h) not in present]
        return not missing, f"{where}: missing headings {missing}" if missing else (
            f"{where}: all {len(check['required'])} required headings present"
        )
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
            subs = sum(1 for lvl, _, _ in headings("\n".join(body)) if lvl == level + 1)
            counts.append(f"{subs} subheadings")
            if subs != check["subheadings"]:
                problems.append(f"expected {check['subheadings']} subheadings")
        evidence = f"{where}: {check['section']!r} has {', '.join(counts)}"
        return not problems, evidence + (f"; {'; '.join(problems)}" if problems else "")
    if kind == "regex":
        match = re.search(check["pattern"], text)
        found_text = f"found {match.group(0)!r}" if match else "no match"
        return (match is not None) == check["present"], (
            f"{where}: {found_text} (pattern must be {'present' if check['present'] else 'absent'})"
        )
    raise GradeError(f"unknown check type {kind!r}")


def _copy_outputs(run_dir: Path, changes: Changes) -> None:
    outputs = run_dir / "outputs"
    outputs.mkdir(exist_ok=True)
    used: set[str] = {"response.md", "changes.txt"}
    for rel in changes.added + changes.modified:
        name = Path(rel).name
        if name in used:
            name = rel.replace("/", "__")
        used.add(name)
        shutil.copyfile(run_dir / "repo" / rel, outputs / name)
    lines = (
        [f"A {p}" for p in changes.added]
        + [f"M {p}" for p in changes.modified]
        + [f"D {p}" for p in changes.deleted]
    )
    (outputs / "changes.txt").write_text(
        ("\n".join(lines) if lines else "no changes") + "\n", encoding="utf-8"
    )


def check_run(root: Path, skill: str, eval_id: int, run_dir: Path) -> dict[str, Any]:
    item, entry = load_eval(root, skill, eval_id)
    repo = run_dir / "repo"
    if not repo.is_dir():
        raise GradeError(f"{repo} does not exist")
    changes = diff_trees(fixture_for(root, item, entry), repo)
    _copy_outputs(run_dir, changes)
    response_path = run_dir / "outputs" / "response.md"
    response = response_path.read_text(encoding="utf-8") if response_path.is_file() else None
    ctx = RunContext(run_dir, changes, response)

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
    data = {"eval_id": eval_id, "scripted": scripted, "judge": judge}
    (run_dir / "scripted.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


# ---------------------------------------------------------------- merge


def merge_run(root: Path, skill: str, eval_id: int, run_dir: Path) -> dict[str, Any]:
    item, _ = load_eval(root, skill, eval_id)
    scripted_path = run_dir / "scripted.json"
    if not scripted_path.is_file():
        raise GradeError(f"{scripted_path} is missing; run `check` first")
    scripted = load_json(scripted_path)
    if scripted.get("eval_id") != eval_id:
        raise GradeError(f"{scripted_path} is for eval {scripted.get('eval_id')}, not {eval_id}")
    judged: dict[str, dict[str, Any]] = {}
    if scripted["judge"]:
        judge_path = run_dir / "judge.json"
        if not judge_path.is_file():
            raise GradeError(f"{judge_path} is missing; the grader agent writes it")
        for entry in load_json(judge_path).get("expectations", []):
            if not isinstance(entry.get("passed"), bool) or not entry.get("evidence"):
                raise GradeError(f"{judge_path}: each expectation needs passed and evidence")
            judged[entry["text"]] = entry
    missing = [j["text"] for j in scripted["judge"] if j["text"] not in judged]
    if missing:
        raise GradeError(f"judge.json has no verdict for: {missing}")
    from_script = {s["text"]: s for s in scripted["scripted"]}

    expectations: list[dict[str, Any]] = []
    for text in item["expectations"]:
        if text in from_script:
            source, method = from_script[text], "script"
        elif text in judged:
            source, method = judged[text], "judge"
        else:
            raise GradeError(f"expectation was neither checked nor judged: {text!r}")
        expectations.append(
            {
                "text": text,
                "passed": bool(source["passed"]),
                "evidence": str(source["evidence"]),
                "method": method,
            }
        )
    passed = sum(1 for e in expectations if e["passed"])
    grading = {
        "expectations": expectations,
        "summary": {
            "passed": passed,
            "failed": len(expectations) - passed,
            "total": len(expectations),
            "pass_rate": round(passed / len(expectations), 4),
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
            found[int(load_json(metadata)["eval_id"])] = eval_dir
    return found


def snapshot(root: Path, skill: str, iteration: Path, model: str, date: str | None) -> Path:
    bench_path = iteration / "benchmark.json"
    if not bench_path.is_file():
        raise GradeError(f"{bench_path} is missing; run aggregate_benchmark.py first")
    bench = load_json(bench_path)
    eval_dirs = _eval_dirs(iteration)
    dest = root / "evals" / "results" / skill
    grading_dest = dest / "grading"
    if grading_dest.exists():
        shutil.rmtree(grading_dest)
    grading_dest.mkdir(parents=True)

    runs_per_config: dict[tuple[int, str], int] = {}
    for run in bench["runs"]:
        eval_id, config, number = run["eval_id"], run["configuration"], run["run_number"]
        if eval_id not in eval_dirs:
            raise GradeError(f"no eval_metadata.json for eval {eval_id} in {iteration}")
        source = eval_dirs[eval_id] / config / f"run-{number}" / "grading.json"
        if not source.is_file():
            raise GradeError(f"{source} is missing")
        shutil.copyfile(source, grading_dest / f"eval-{eval_id}-{config}-run-{number}.json")
        runs_per_config[(eval_id, config)] = runs_per_config.get((eval_id, config), 0) + 1

    bench["metadata"]["skill_path"] = f"skills/{skill}"
    bench["metadata"]["executor_model"] = model
    bench["metadata"]["analyzer_model"] = model
    bench["metadata"]["runs_per_configuration"] = min(runs_per_config.values(), default=0)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "benchmark.json").write_text(json.dumps(bench, indent=2) + "\n", encoding="utf-8")
    meta = {
        "skill_name": skill,
        "date": date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "model": model,
        "runs_per_configuration": bench["metadata"]["runs_per_configuration"],
        "hash_algorithm": "sha256",
        "files": hash_files(root, skill),
    }
    (dest / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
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
    p_snap.add_argument("--date", help="YYYY-MM-DD (default: today, UTC)")
    p_snap.add_argument("iteration", type=Path)

    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "prepare":
            configs = [c for c in args.configs.split(",") if c]
            unknown = sorted(set(configs) - set(CONFIGS))
            if unknown or args.runs < 1:
                raise GradeError(f"bad --configs {unknown} or --runs {args.runs}")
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
            print(snapshot(root, args.skill, args.iteration, args.model, args.date))
    except (GradeError, ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        print(f"grade_evals: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
