#!/usr/bin/env python3
"""Validate eval definitions and the committed eval snapshots.

For every skill in skills/ this checks:

- evals/<skill>/evals.json follows skill-creator's evals schema (with
  `files` relative to the repository root), its ids and expectation texts
  are unique and every input file it lists exists;
- evals/<skill>/expected/checks.json, if present, is well formed and only
  refers to real evals and expectations; for `findings` and `facts` checks,
  the planted or facts file lies under evals/<skill>/expected/ and passes
  findings_check.validate_planted() or facts_check.validate_facts();
- evals/<skill>/trigger-queries.json, if present, is a non-empty list of
  unique {"query", "should_trigger"} items with both true and false cases;
- evals/results/<skill>/ holds a consistent snapshot: meta.json,
  benchmark.json with each (eval, configuration, run) listed once, and one
  grading file per run whose verdicts agree with the run's pass rate;
- every eval has at least MIN_RUNS with_skill runs and their mean pass rate
  meets min_pass_rate from checks.json;
- the sha256 hashes in meta.json match the current skill and eval files.

A snapshot whose hashes no longer match the files is "stale": the files
changed after the evals ran. Staleness, and the differences it explains (an
edited expectation, a new eval with no runs yet), is a warning unless
--fail-on-stale is given; CI passes that flag on v* tags only. When the
hashes do match, the same differences mean the snapshot contradicts itself,
and they are errors. Every other problem is an error.

Exit status: 0 when there are no errors, 1 otherwise. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import facts_check
import findings_check
from common import (
    REPO_ROOT,
    Report,
    hash_files,
    is_int,
    is_junk,
    is_number,
    load_json,
    summarise_changes,
    symlinks_under,
    validate_check,
)

MIN_RUNS = 3
DEFAULT_MIN_PASS_RATE = 1.0
CONFIGS = ("with_skill", "without_skill")
# grade_evals.py rounds pass rates to 4 decimal places.
RATE_TOLERANCE = 1e-4
EVALS_TOP_KEYS = frozenset({"skill_name", "evals"})
EVAL_REQUIRED_KEYS = frozenset({"id", "prompt", "expected_output", "expectations"})
EVAL_OPTIONAL_KEYS = frozenset({"files"})
META_REQUIRED_KEYS = frozenset({"skill_name", "date", "model", "files"})
HASH_SOURCES = frozenset({"prepare", "snapshot"})
RESULT_ENTRIES = frozenset({"benchmark.json", "meta.json", "grading", "description-optimisation.json"})
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
KEBAB_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _load(path: Path, report: Report, kind: type) -> Any:
    """Load JSON whose top level must be `kind` (dict or list).

    Returns None after recording an error, so None always means "already
    reported". A file that is literally `null` is an error too.
    """
    if not path.is_file():
        report.error(path, "file is missing")
        return None
    try:
        data = load_json(path)
    except ValueError as exc:
        report.error(path, str(exc))
        return None
    if not isinstance(data, kind):
        report.error(path, f"top level must be {'an object' if kind is dict else 'a list'}")
        return None
    return data


def check_evals_json(root: Path, skill: str, report: Report) -> list[dict[str, Any]]:
    """Validate evals/<skill>/evals.json and return its well-formed evals."""
    path = root / "evals" / skill / "evals.json"
    data = _load(path, report, dict)
    if data is None:
        return []
    for key in sorted(set(data) - EVALS_TOP_KEYS):
        report.error(path, f"unknown top-level key {key!r} (skill-creator schema)")
    if data.get("skill_name") != skill:
        report.error(path, f"skill_name is {data.get('skill_name')!r}, expected {skill!r}")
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
                elif rel.parts[:2] != ("evals", skill):
                    problems.append(f"file {name!r} must be inside evals/{skill}/ so it is hashed")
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
    data = _load(path, report, dict)
    if data is None:
        return DEFAULT_MIN_PASS_RATE
    for key in sorted(set(data) - {"min_pass_rate", "evals"}):
        report.error(path, f"unknown top-level key {key!r}")
    rate = data.get("min_pass_rate", DEFAULT_MIN_PASS_RATE)
    if not is_number(rate) or not 0 <= rate <= 1:
        report.error(path, "min_pass_rate must be a number from 0 to 1")
        rate = DEFAULT_MIN_PASS_RATE

    by_id = {e["id"]: e for e in evals}
    answer_files: dict[str, dict[str, Any] | None] = {}
    entries = data.get("evals")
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
        if name is not None and (not isinstance(name, str) or not KEBAB_RE.fullmatch(name)):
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
            problems = validate_check(check, n_expectations)
            if not problems and isinstance(check, dict) and check.get("type") in ANSWER_FILES:
                problems = _answer_problems(root, skill, check, fixture, answer_files, report)
            for problem in problems:
                report.error(path, f"{where}.checks[{number}]: {problem}")
    return float(rate)


# Check types that read an answer file: the parameter that names it, its
# validator, and the check's own problems against a valid file.
ANSWER_FILES: dict[str, tuple[str, Callable[[object, Path], list[str]], Callable[..., list[str]]]] = {
    "findings": ("planted", findings_check.validate_planted, findings_check.check_problems),
    "facts": ("facts", facts_check.validate_facts, facts_check.check_problems),
}


def _answer_problems(
    root: Path,
    skill: str,
    check: dict[str, Any],
    fixture: object,
    answer_files: dict[str, dict[str, Any] | None],
    report: Report,
) -> list[str]:
    """Problems of a well-formed findings or facts check that need the skill
    and the answer file. Each file is validated (and reported) once."""
    kind = check["type"]
    param, validate, check_problems = ANSWER_FILES[kind]
    rel = Path(check[param])
    if rel.is_absolute() or ".." in rel.parts or rel.parts[:3] != ("evals", skill, "expected"):
        return [f"{param} must be inside evals/{skill}/expected/"]
    key = f"{kind}:{rel.as_posix()}"
    if key not in answer_files:
        answer_files[key] = None
        data = _load(root / rel, report, dict)
        if data is not None:
            problems = validate(data, root)
            for problem in problems:
                report.error(root / rel, problem)
            if not problems:
                answer_files[key] = data
    answer = answer_files[key]
    if answer is None:
        return []  # already reported against the answer file
    if not isinstance(fixture, str):
        return [f"a {kind} check needs the eval's fixture set in checks.json"]
    return check_problems(check, answer, fixture)


def validated_definitions(root: Path, skill: str) -> tuple[list[dict[str, Any]], Report]:
    """evals.json and checks.json checked as in CI, for grade_evals.py."""
    report = Report(root)
    evals = check_evals_json(root, skill, report)
    check_checks_json(root, skill, evals, report)
    return evals, report


def check_trigger_queries(root: Path, skill: str, report: Report) -> None:
    path = root / "evals" / skill / "trigger-queries.json"
    if not path.exists():
        return
    data = _load(path, report, list)
    if data is None:
        return
    if not data:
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


def _verdicts(items: object) -> tuple[list[str], list[bool]] | None:
    """(texts, passed flags) of a list of {text, passed, ...}, or None."""
    if not isinstance(items, list) or not items:
        return None
    texts: list[str] = []
    flags: list[bool] = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("text"), str)
            or not isinstance(item.get("passed"), bool)
        ):
            return None
        texts.append(item["text"])
        flags.append(item["passed"])
    return texts, flags


def _valid_date(value: object) -> bool:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _check_meta(
    root: Path, skill: str, meta_path: Path, report: Report, fail_on_stale: bool
) -> tuple[bool | None, int | None]:
    """Validate meta.json. Returns (fresh, runs_per_configuration): fresh is
    True if its hashes match the files, False if stale, None if meta.json is
    unusable (an error was recorded)."""
    meta = _load(meta_path, report, dict)
    if meta is None:
        return None, None
    runs = meta.get("runs_per_configuration")
    if runs is not None and (not is_int(runs) or runs < 1):
        report.error(meta_path, "runs_per_configuration must be a positive integer")
        runs = None
    source = meta.get("hashes_recorded_at")
    if source is not None and source not in HASH_SOURCES:
        report.error(meta_path, "hashes_recorded_at must be 'prepare' or 'snapshot'")
    elif source == "snapshot":
        report.warn(
            meta_path,
            "hashes were recorded at snapshot time, not when the runs were "
            "prepared, so they do not prove which files the runs used",
        )
    for key in sorted(META_REQUIRED_KEYS - set(meta)):
        report.error(meta_path, f"missing {key!r}")
    if meta.get("skill_name", skill) != skill:
        report.error(meta_path, f"skill_name must be {skill!r}")
    if "date" in meta and not _valid_date(meta["date"]):
        report.error(meta_path, "date must be a real date as YYYY-MM-DD")
    model = meta.get("model")
    if "model" in meta and (not isinstance(model, str) or not model.strip()):
        report.error(meta_path, "model must be a non-empty string")
    files = meta.get("files")
    if not isinstance(files, dict) or not files or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        if "files" in meta:
            report.error(meta_path, "files must be a non-empty map of paths to sha256 strings")
        return None, runs
    try:
        actual = hash_files(root, skill)
    except OSError as exc:
        report.error(meta_path, f"cannot hash the skill and eval files: {exc}")
        return None, runs
    if files == actual:
        return True, runs
    _stale(
        report,
        meta_path,
        "skill or eval files changed since the evals ran ("
        + summarise_changes(files, actual)
        + "); re-run the evals",
        fail_on_stale,
    )
    return False, runs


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
    fresh, meta_runs = _check_meta(root, skill, results / "meta.json", report, fail_on_stale)
    for path in sorted(results.iterdir()):
        if path.name not in RESULT_ENTRIES and not is_junk(path):
            report.error(path, "unexpected file in the results folder")

    def mismatch(path: Path, message: str) -> None:
        # With matching hashes nothing changed since the run, so a mismatch
        # means the snapshot itself is wrong. Otherwise it is staleness.
        if fresh is False:
            _stale(report, path, message, fail_on_stale)
        else:
            report.error(path, f"snapshot contradicts the eval files: {message}")

    bench_path = results / "benchmark.json"
    bench = _load(bench_path, report, dict)
    if bench is None:
        return
    runs = bench.get("runs")
    if not isinstance(runs, list) or not runs:
        report.error(bench_path, "runs must be a non-empty list")
        return

    by_id = {e["id"]: e for e in evals}
    seen: set[tuple[int, str, int]] = set()
    referenced: set[str] = set()
    with_skill: dict[int, list[float]] = {}
    rates_by_config: dict[str, list[float]] = {}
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
        if not is_int(eval_id) or not isinstance(config, str) or not is_int(number):
            report.error(bench_path, f"{where}: needs integer eval_id and run_number and a configuration")
            continue
        if config not in CONFIGS:
            report.error(bench_path, f"{where}: configuration must be one of {', '.join(CONFIGS)}")
            continue
        key = (eval_id, config, number)
        if key in seen:
            report.error(bench_path, f"{where}: eval {eval_id} {config} run {number} is listed twice")
            continue
        seen.add(key)
        grading_name = f"eval-{eval_id}-{config}-run-{number}.json"
        referenced.add(grading_name)

        verdicts = _verdicts(run.get("expectations"))
        if verdicts is None:
            report.error(bench_path, f"{where}: expectations must be a non-empty list of {{text, passed: true|false}}")
            continue
        texts, flags = verdicts
        expected_rate = sum(flags) / len(flags)
        if not is_number(rate) or not 0 <= rate <= 1:
            report.error(bench_path, f"{where}: result.pass_rate must be a number from 0 to 1")
            continue
        if abs(rate - expected_rate) > RATE_TOLERANCE:
            report.error(
                bench_path,
                f"{where}: pass_rate {rate} does not match its expectations "
                f"({sum(flags)} of {len(flags)} passed)",
            )
            continue
        counts = {"passed": sum(flags), "failed": len(flags) - sum(flags), "total": len(flags)}
        wrong = [k for k, v in counts.items() if k in result and result[k] != v]
        if wrong:
            report.error(bench_path, f"{where}: result {', '.join(wrong)} disagree with its expectations")
            continue
        rates_by_config.setdefault(config, []).append(float(rate))

        grading_path = results / "grading" / grading_name
        grading = _load(grading_path, report, dict)
        if grading is not None:
            summary = grading.get("summary")
            if (
                not isinstance(summary, dict)
                or summary.get("passed") != sum(flags)
                or summary.get("total") != len(flags)
                or not is_number(summary.get("pass_rate"))
                or abs(summary["pass_rate"] - rate) > RATE_TOLERANCE
                or grading.get("expectations") != run.get("expectations")
            ):
                report.error(grading_path, f"does not match {where} in benchmark.json")
                continue

        item = by_id.get(eval_id)
        if item is None:
            mismatch(bench_path, f"{where}: eval {eval_id} is not in evals.json")
            continue
        if texts != item["expectations"]:
            mismatch(bench_path, f"{where}: graded expectations differ from evals.json")
            continue
        if config == "with_skill":
            with_skill.setdefault(eval_id, []).append(float(rate))

    grading_dir = results / "grading"
    if grading_dir.is_dir():
        for path in sorted(grading_dir.iterdir()):
            if path.name not in referenced and not is_junk(path):
                report.error(path, "not listed in benchmark.json")

    # Every configuration must have the same number of runs for each eval,
    # equal to meta.json's runs_per_configuration when it is given.
    per_eval: dict[int, dict[str, int]] = {}
    for eval_id, config, _ in seen:
        per_eval.setdefault(eval_id, {}).setdefault(config, 0)
        per_eval[eval_id][config] += 1
    for eval_id, by_config in sorted(per_eval.items()):
        counts_seen = set(by_config.values())
        if len(counts_seen) > 1 or (meta_runs is not None and counts_seen != {meta_runs}):
            shown = ", ".join(f"{c}: {n}" for c, n in sorted(by_config.items()))
            expected = f" (meta.json says {meta_runs})" if meta_runs is not None else ""
            report.error(bench_path, f"eval {eval_id} has uneven run counts: {shown}{expected}")

    summary = bench.get("run_summary")
    if isinstance(summary, dict):
        for config, rates in sorted(rates_by_config.items()):
            stated = summary.get(config, {}).get("pass_rate", {}).get("mean") \
                if isinstance(summary.get(config), dict) else None
            mean = sum(rates) / len(rates)
            if not is_number(stated) or abs(stated - mean) > RATE_TOLERANCE:
                report.error(
                    bench_path,
                    f"run_summary {config} pass_rate mean {stated!r} does not match the runs ({mean:.4f})",
                )

    for item in evals:
        rates = with_skill.get(item["id"], [])
        if not rates:
            mismatch(bench_path, f"eval {item['id']} has no usable with_skill runs")
            continue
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


def reserved_skill_dirs(root: Path) -> list[Path]:
    """Folders that look like skills but use the *-workspace name, which
    skill-creator workspaces and .gitignore reserve."""
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return []
    return sorted(
        p for p in skills_dir.iterdir()
        if p.is_dir() and p.name.endswith("-workspace") and (p / "SKILL.md").is_file()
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
    for path in reserved_skill_dirs(root):
        report.error(path, "names ending in -workspace are reserved for skill-creator workspaces")
    for skill in names:
        for link in symlinks_under(root, skill):
            report.error(link, "symbolic links are not allowed in skill or eval folders")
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
    results_root = evals_root / "results"
    if results_root.is_dir():
        for path in sorted(results_root.iterdir()):
            if path.name not in names and not is_junk(path):
                report.error(path, "results folder has no matching skill in skills/")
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
