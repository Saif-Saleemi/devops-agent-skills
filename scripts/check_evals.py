#!/usr/bin/env python3
"""Validate eval definitions and the committed eval snapshots.

For every skill in skills/ this checks:

- evals/<skill>/evals.json follows skill-creator's evals schema, its ids
  are unique and every input file it lists exists;
- evals/<skill>/expected/checks.json, if present, is well formed and only
  refers to real evals and expectations;
- evals/<skill>/trigger-queries.json, if present, is a list of
  {"query", "should_trigger"} items;
- evals/results/<skill>/ holds a snapshot: benchmark.json, one grading
  file per run and meta.json;
- every eval has at least MIN_RUNS with_skill runs and their mean pass
  rate meets min_pass_rate from checks.json;
- the sha256 hashes in meta.json match the current skill and eval files.

A snapshot that no longer matches the files is "stale". Stale snapshots are
warnings unless --fail-on-stale is given (CI passes it on v* tags only).
Every other problem is an error. Exit status: 0 when there are no errors,
1 otherwise. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

from common import REPO_ROOT, Report, hash_files, is_int, load_json, validate_check

MIN_RUNS = 3
DEFAULT_MIN_PASS_RATE = 1.0
EVALS_TOP_KEYS = frozenset({"skill_name", "evals"})
EVAL_REQUIRED_KEYS = frozenset({"id", "prompt", "expected_output", "expectations"})
EVAL_OPTIONAL_KEYS = frozenset({"files"})
META_REQUIRED_KEYS = frozenset({"skill_name", "date", "model", "files"})
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_LISTED = 10


def _load(path: Path, report: Report) -> Any:
    """Load JSON, recording an error and returning None on failure."""
    if not path.is_file():
        report.error(path, "file is missing")
        return None
    try:
        return load_json(path)
    except ValueError as exc:
        report.error(path, str(exc))
        return None


def check_evals_json(root: Path, skill: str, report: Report) -> list[dict[str, Any]]:
    """Validate evals/<skill>/evals.json and return its well-formed evals."""
    path = root / "evals" / skill / "evals.json"
    data = _load(path, report)
    if data is None:
        return []
    if not isinstance(data, dict):
        report.error(path, "top level must be an object")
        return []
    for key in sorted(set(data) - EVALS_TOP_KEYS):
        report.error(path, f"unknown top-level key {key!r} (skill-creator schema)")
    if data.get("skill_name") != skill:
        report.error(
            path, f"skill_name is {data.get('skill_name')!r}, expected {skill!r}"
        )
    evals = data.get("evals")
    if not isinstance(evals, list) or not evals:
        report.error(path, "evals must be a non-empty list")
        return []

    good: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for position, item in enumerate(evals):
        where = f"evals[{position}]"
        if not isinstance(item, dict):
            report.error(path, f"{where} must be an object")
            continue
        problems: list[str] = []
        for key in sorted(EVAL_REQUIRED_KEYS - set(item)):
            problems.append(f"missing {key!r}")
        for key in sorted(set(item) - EVAL_REQUIRED_KEYS - EVAL_OPTIONAL_KEYS):
            problems.append(f"unknown key {key!r}")
        eval_id = item.get("id")
        if not is_int(eval_id):
            problems.append("id must be an integer")
        elif eval_id in seen_ids:
            problems.append(f"duplicate id {eval_id}")
        else:
            seen_ids.add(eval_id)
        for key in ("prompt", "expected_output"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{key} must be a non-empty string")
        expectations = item.get("expectations")
        if (
            not isinstance(expectations, list)
            or not expectations
            or not all(isinstance(e, str) and e.strip() for e in expectations)
        ):
            problems.append("expectations must be a non-empty list of strings")
        elif len(set(expectations)) != len(expectations):
            problems.append("expectations must be unique")
        files = item.get("files", [])
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            problems.append("files must be a list of strings")
        else:
            for name in files:
                rel = Path(name)
                if rel.is_absolute() or ".." in rel.parts:
                    problems.append(f"file {name!r} must be relative to the repo root")
                elif not (root / rel).exists():
                    problems.append(f"file {name!r} does not exist")
        for problem in problems:
            report.error(path, f"{where}: {problem}")
        if not problems:
            good.append(item)
    return good


def check_checks_json(
    root: Path, skill: str, evals: list[dict[str, Any]], report: Report
) -> float:
    """Validate expected/checks.json if present; return min_pass_rate."""
    path = root / "evals" / skill / "expected" / "checks.json"
    if not path.exists():
        return DEFAULT_MIN_PASS_RATE
    data = _load(path, report)
    if not isinstance(data, dict):
        if data is not None:
            report.error(path, "top level must be an object")
        return DEFAULT_MIN_PASS_RATE
    for key in sorted(set(data) - {"min_pass_rate", "evals"}):
        report.error(path, f"unknown top-level key {key!r}")
    rate = data.get("min_pass_rate", DEFAULT_MIN_PASS_RATE)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= rate <= 1:
        report.error(path, "min_pass_rate must be a number from 0 to 1")
        rate = DEFAULT_MIN_PASS_RATE

    by_id = {e["id"]: e for e in evals}
    entries = data.get("evals", [])
    if not isinstance(entries, list):
        report.error(path, "evals must be a list")
        return float(rate)
    seen: set[int] = set()
    for position, entry in enumerate(entries):
        where = f"evals[{position}]"
        if not isinstance(entry, dict):
            report.error(path, f"{where} must be an object")
            continue
        for key in sorted(set(entry) - {"id", "name", "fixture", "checks"}):
            report.error(path, f"{where}: unknown key {key!r}")
        eval_id = entry.get("id")
        if not is_int(eval_id) or eval_id not in by_id:
            report.error(path, f"{where}: id {eval_id!r} is not an eval in evals.json")
            continue
        if eval_id in seen:
            report.error(path, f"{where}: duplicate id {eval_id}")
        seen.add(eval_id)
        name = entry.get("name")
        if name is not None and (
            not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
        ):
            report.error(path, f"{where}: name must be kebab-case")
        fixture = entry.get("fixture")
        if fixture is not None:
            if fixture not in by_id[eval_id].get("files", []):
                report.error(path, f"{where}: fixture must be listed in the eval's files")
            elif not (root / str(fixture)).is_dir():
                report.error(path, f"{where}: fixture must be a directory")
        checks = entry.get("checks")
        if not isinstance(checks, list) or not checks:
            report.error(path, f"{where}: checks must be a non-empty list")
            continue
        n_expectations = len(by_id[eval_id]["expectations"])
        for number, check in enumerate(checks):
            for problem in validate_check(check, n_expectations):
                report.error(path, f"{where}.checks[{number}]: {problem}")
    return float(rate)


def check_trigger_queries(root: Path, skill: str, report: Report) -> None:
    path = root / "evals" / skill / "trigger-queries.json"
    if not path.exists():
        return
    data = _load(path, report)
    if data is None:
        return
    if not isinstance(data, list) or not data:
        report.error(path, "must be a non-empty list")
        return
    seen: set[str] = set()
    kinds: set[bool] = set()
    for position, item in enumerate(data):
        where = f"[{position}]"
        if not isinstance(item, dict) or set(item) != {"query", "should_trigger"}:
            report.error(path, f"{where}: must have exactly query and should_trigger")
            continue
        query, should = item["query"], item["should_trigger"]
        if not isinstance(query, str) or not query.strip():
            report.error(path, f"{where}: query must be a non-empty string")
        elif query in seen:
            report.error(path, f"{where}: duplicate query")
        else:
            seen.add(query)
        if not isinstance(should, bool):
            report.error(path, f"{where}: should_trigger must be true or false")
        else:
            kinds.add(should)
    if kinds and kinds != {True, False}:
        report.error(path, "needs both should_trigger true and false queries")


def _stale(report: Report, path: Path, message: str, fail_on_stale: bool) -> None:
    text = f"stale snapshot: {message}"
    if fail_on_stale:
        report.error(path, text)
    else:
        report.warn(path, text)


def _expectation_texts(items: object) -> list[str] | None:
    if not isinstance(items, list):
        return None
    texts: list[str] = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            return None
        texts.append(item["text"])
    return texts


def _summarise_changes(expected: dict[str, str], actual: dict[str, str]) -> str:
    changed = sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p])
    added = sorted(actual.keys() - expected.keys())
    removed = sorted(expected.keys() - actual.keys())
    parts: list[str] = []
    for label, paths in (("changed", changed), ("new", added), ("removed", removed)):
        if paths:
            shown = ", ".join(paths[:MAX_LISTED])
            more = f" and {len(paths) - MAX_LISTED} more" if len(paths) > MAX_LISTED else ""
            parts.append(f"{label}: {shown}{more}")
    return "; ".join(parts)


def check_results(
    root: Path,
    skill: str,
    evals: list[dict[str, Any]],
    min_pass_rate: float,
    report: Report,
    fail_on_stale: bool,
) -> None:
    results = root / "evals" / "results" / skill
    if not results.is_dir():
        report.error(results, "no committed eval snapshot (see evals/README.md)")
        return

    meta_path = results / "meta.json"
    meta = _load(meta_path, report)
    if isinstance(meta, dict):
        for key in sorted(META_REQUIRED_KEYS - set(meta)):
            report.error(meta_path, f"missing {key!r}")
        if meta.get("skill_name", skill) != skill:
            report.error(meta_path, f"skill_name must be {skill!r}")
        date = meta.get("date")
        if "date" in meta and (not isinstance(date, str) or not DATE_RE.match(date)):
            report.error(meta_path, "date must be YYYY-MM-DD")
        model = meta.get("model")
        if "model" in meta and (not isinstance(model, str) or not model.strip()):
            report.error(meta_path, "model must be a non-empty string")
        files = meta.get("files")
        if isinstance(files, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in files.items()
        ):
            actual = hash_files(root, skill)
            if files != actual:
                _stale(
                    report,
                    meta_path,
                    "skill or eval files changed since the snapshot was taken ("
                    + _summarise_changes(files, actual)
                    + "); re-run the evals",
                    fail_on_stale,
                )
        elif "files" in meta:
            report.error(meta_path, "files must map paths to sha256 strings")
    elif meta is not None:
        report.error(meta_path, "top level must be an object")

    bench_path = results / "benchmark.json"
    bench = _load(bench_path, report)
    if bench is None:
        return
    runs = bench.get("runs") if isinstance(bench, dict) else None
    if not isinstance(runs, list):
        report.error(bench_path, "runs must be a list")
        return

    with_skill: dict[int, list[float]] = {}
    for position, run in enumerate(runs):
        where = f"runs[{position}]"
        result = run.get("result") if isinstance(run, dict) else None
        if not isinstance(run, dict) or not isinstance(result, dict):
            report.error(bench_path, f"{where}: must be an object with a result")
            continue
        eval_id = run.get("eval_id")
        config = run.get("configuration")
        number = run.get("run_number")
        rate = result.get("pass_rate")
        if (
            not is_int(eval_id)
            or not isinstance(config, str)
            or not is_int(number)
            or isinstance(rate, bool)
            or not isinstance(rate, (int, float))
        ):
            report.error(
                bench_path,
                f"{where}: needs eval_id, configuration, run_number and result.pass_rate",
            )
            continue
        texts = _expectation_texts(run.get("expectations"))
        if texts is None:
            report.error(bench_path, f"{where}: expectations must be a list of {{text, passed}}")
            continue

        grading_path = results / "grading" / f"eval-{eval_id}-{config}-run-{number}.json"
        grading = _load(grading_path, report)
        if isinstance(grading, dict):
            summary = grading.get("summary")
            grading_rate = summary.get("pass_rate") if isinstance(summary, dict) else None
            if (
                isinstance(grading_rate, bool)
                or not isinstance(grading_rate, (int, float))
                or abs(grading_rate - rate) > 1e-6
                or grading.get("expectations") != run.get("expectations")
            ):
                report.error(
                    grading_path, f"does not match {where} in benchmark.json"
                )

        matching = [e for e in evals if e["id"] == eval_id]
        if not matching:
            _stale(report, bench_path, f"{where}: eval {eval_id} is not in evals.json", fail_on_stale)
            continue
        if texts != matching[0]["expectations"]:
            _stale(
                report,
                bench_path,
                f"{where}: graded expectations differ from evals.json",
                fail_on_stale,
            )
        if config == "with_skill":
            with_skill.setdefault(eval_id, []).append(float(rate))

    for item in evals:
        rates = with_skill.get(item["id"], [])
        if len(rates) < MIN_RUNS:
            report.error(
                bench_path,
                f"eval {item['id']}: {len(rates)} with_skill run(s), need at least {MIN_RUNS}",
            )
            continue
        mean = sum(rates) / len(rates)
        if mean + 1e-9 < min_pass_rate:
            report.error(
                bench_path,
                f"eval {item['id']}: with_skill mean pass rate {mean:.2f} "
                f"is below min_pass_rate {min_pass_rate:.2f}",
            )


def skill_names(root: Path) -> list[str]:
    """Skills that have a SKILL.md, ignoring skill-creator workspaces."""
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in skills_dir.iterdir()
        if p.is_dir() and not p.name.endswith("-workspace") and (p / "SKILL.md").is_file()
    )


def run_checks(root: Path, fail_on_stale: bool) -> Report:
    report = Report(root)
    names = skill_names(root)
    if not names:
        report.error(root / "skills", "no skills found")
    for skill in names:
        evals_dir = root / "evals" / skill
        if not evals_dir.is_dir():
            report.error(evals_dir, "skill has no evals")
            continue
        evals = check_evals_json(root, skill, report)
        min_pass_rate = check_checks_json(root, skill, evals, report)
        check_trigger_queries(root, skill, report)
        if evals:
            check_results(root, skill, evals, min_pass_rate, report, fail_on_stale)
    evals_root = root / "evals"
    if evals_root.is_dir():
        for path in sorted(evals_root.iterdir()):
            if path.is_dir() and path.name != "results" and path.name not in names:
                report.error(path, "eval folder has no matching skill in skills/")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT, help="repository root (default: this repo)"
    )
    parser.add_argument(
        "--fail-on-stale",
        action="store_true",
        help="treat a stale snapshot as an error (used for release tags)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    report = run_checks(root, args.fail_on_stale)
    report.print(github=os.environ.get("GITHUB_ACTIONS") == "true")
    skills = skill_names(root)
    print(
        f"check_evals: {len(skills)} skill(s), "
        f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)"
    )
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
