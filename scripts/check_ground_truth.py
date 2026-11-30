#!/usr/bin/env python3
"""Check, and regenerate, the scanner ground truth of review-skill fixtures.

For each fixture in evals/<skill>/expected/planted-issues.json that names a
ground_truth file (expected/ground-truth/<fixture>/normalised.json, with the
raw scanner output beside it in raw/):

default   Normalise the committed raw output again with the skill's
          scripts/run_scanners.py and compare it with normalised.json, so
          the committed result matches the mapping in use. Then compare the
          planted file with it:
          - every scanner rule a planted issue lists is reported in its span;
          - every scanner finding with the "finding" role, outside control
            spans, lies in the span of a planted issue with that GHA ID, so
            the planted list is complete;
          - every scanner finding on a control span is one that the control
            lists in expected_scanner.
--live    Also copy each fixture to a temporary git repository, as an eval
          run sees it, run the installed scanners there (their versions must
          equal scanner_versions) and compare the findings with the committed
          ones.
--update  Write raw/ and normalised.json from such a live run, then check.

Only github-actions-review has scanner ground truth today. Exit status: 0
when there are no errors, 1 otherwise. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from common import REPO_ROOT, Report, load_json

SKILL = "github-actions-review"
SCANNER_SCRIPTS = REPO_ROOT / "skills" / SKILL / "scripts"
if str(SCANNER_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCANNER_SCRIPTS))

import run_scanners  # noqa: E402  (the skill's own script, found via the path above)

GIT_IDENTITY = ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid"]
# Keys that hold file paths in the raw and normalised scanner output. Only
# these are checked for absolute paths: other fields quote workflow text.
PATH_KEYS = frozenset({"verbatim_path", "given_path", "filepath", "file"})


def absolute_paths(data: object) -> list[str]:
    """Values of PATH_KEYS anywhere in `data` that are absolute paths."""
    found: list[str] = []
    if isinstance(data, dict):
        for key, value in data.items():
            if key in PATH_KEYS and isinstance(value, str) and (
                value.startswith("/") or (len(value) > 2 and value[1] == ":" and value[2] in "\\/")
            ):
                found.append(value)
            else:
                found += absolute_paths(value)
    elif isinstance(data, list):
        for item in data:
            found += absolute_paths(item)
    return found


def planted_path(root: Path) -> Path:
    return root / "evals" / SKILL / "expected" / "planted-issues.json"


def normalise(raw_zizmor: list[Any], raw_actionlint: list[Any], cwd: Path) -> dict[str, Any]:
    """The part of run_scanners' output that grading and this check use.
    Raises ValueError if any scanner entry could not be read, so a change in
    a scanner's output format cannot shrink the ground truth unnoticed."""
    zizmor, dropped, z_unparsed = run_scanners.normalise_zizmor(raw_zizmor, cwd)
    actionlint, a_unparsed = run_scanners.normalise_actionlint(raw_actionlint, cwd)
    if z_unparsed or a_unparsed:
        raise ValueError(f"unreadable scanner entries: zizmor {z_unparsed}, actionlint {a_unparsed}")
    findings = sorted(run_scanners.dedupe(zizmor + actionlint), key=run_scanners.sort_key)
    return {"findings": findings, "dropped": dict(sorted(dropped.items()))}


def _git_copy(fixture: Path, dest: Path) -> Path:
    repo = dest / "repo"
    shutil.copytree(fixture, repo)
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        [*GIT_IDENTITY, "commit", "-q", "--no-gpg-sign", "-m", "chore: initial commit"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def live_run(fixture: Path) -> tuple[dict[str, str], list[Any], list[Any], list[str]]:
    """(versions, raw zizmor output, raw actionlint output, problems) from
    running the installed scanners on a git copy of the fixture, with the
    same commands as run_scanners.py and no external linters."""
    problems: list[str] = []
    versions: dict[str, str] = {}
    raw: dict[str, list[Any]] = {"zizmor": [], "actionlint": []}
    with tempfile.TemporaryDirectory() as tmp:
        repo = _git_copy(fixture, Path(tmp))
        scope = run_scanners.collect_scope(["."], repo)
        workflows = [f for f in scope if run_scanners.is_workflow(Path(f))]
        commands = {
            "zizmor": (run_scanners.zizmor_command(["."]), "--version", (0,)),
            "actionlint": (run_scanners.actionlint_command(workflows, None, None), "-version", (0, 1)),
        }
        for tool, (cmd, version_flag, ok_codes) in commands.items():
            exe = run_scanners.find_tool(tool, [repo.resolve()])
            if exe is None:
                problems.append(f"{tool} is not installed; --live and --update need it")
                continue
            versions[tool] = run_scanners.tool_version(exe, version_flag, repo) or "unknown"
            proc = run_scanners.run_command([exe, *cmd[1:]], repo)
            if proc.returncode not in ok_codes:
                tail = (proc.stderr.strip().splitlines() or [""])[-1]
                problems.append(f"{tool} exited with {proc.returncode}: {tail[:200]}")
                continue
            if tool == "zizmor":
                skipped = sorted(set(scope) - run_scanners.completed_files(proc.stderr, repo))
                if skipped:
                    problems.append(f"zizmor skipped {skipped} (could not parse them)")
            data = json.loads(proc.stdout) if proc.stdout.strip() else None
            if not isinstance(data, list):
                problems.append(f"{tool} printed no JSON list")
                continue
            raw[tool] = data
    return versions, raw["zizmor"], raw["actionlint"], problems


def _in_span(item: dict[str, Any], file: object, line: object) -> bool:
    return item["file"] == file and isinstance(line, int) and item["span"][0] <= line <= item["span"][1]


def compare_with_planted(entry: dict[str, Any], findings: list[dict[str, Any]]) -> list[str]:
    """Disagreements between a fixture's planted entry and its scanner findings."""
    problems: list[str] = []
    for issue in entry["issues"]:
        for tool, rules in issue.get("scanners", {}).items():
            for rule in rules:
                if not any(f["tool"] == tool and f["rule"] == rule and _in_span(issue, f["file"], f["line"]) for f in findings):
                    problems.append(f"{issue['id']}: {tool} {rule} is not reported in {issue['file']}:{issue['span']}")
    for f in findings:
        where = f"{f['tool']} {f['rule']} ({f['gha_id']}) at {f['file']}:{f['line']}"
        controls = [c for c in entry["controls"] if _in_span(c, f["file"], f["line"])]
        for control in controls:
            allowed = {(e["tool"], e["rule"]) for e in control.get("expected_scanner", [])}
            if (f["tool"], f["rule"]) not in allowed:
                problems.append(f"{where} lands on control {control['file']}:{control['span']}")
        if f["role"] == "finding" and not controls and not any(
            f["gha_id"] in i["gha_ids"] and _in_span(i, f["file"], f["line"]) for i in entry["issues"]
        ):
            problems.append(f"{where} is not covered by a planted issue with that ID")
    return problems


def check(root: Path, live: bool, update: bool) -> Report:
    report = Report(root)
    path = planted_path(root)
    planted = load_json(path)
    expected_versions: dict[str, str] = planted.get("scanner_versions", {})
    if not any(entry.get("ground_truth") for entry in planted["fixtures"].values()):
        report.error(path, "no fixture names a ground_truth file, so nothing is checked")
    for fixture_rel, entry in planted["fixtures"].items():
        gt_rel = entry.get("ground_truth")
        if gt_rel is None:
            continue
        gt_path = root / gt_rel
        raw_dir = gt_path.parent / "raw"
        fixture = root / fixture_rel
        live_result: dict[str, Any] | None = None
        if live or update:
            versions, raw_z, raw_a, problems = live_run(fixture)
            for problem in problems:
                report.error(fixture, problem)
            if problems:
                continue
            mismatched = [tool for tool, version in versions.items() if expected_versions.get(tool) != version]
            for tool in mismatched:
                report.error(path, f"{tool} {versions[tool]} is installed; the ground truth is for {expected_versions.get(tool)}")
            if mismatched:
                continue  # never compare with, or write, output from other versions
            live_result = normalise(raw_z, raw_a, fixture)
            if update:
                raw_dir.mkdir(parents=True, exist_ok=True)
                (raw_dir / "zizmor.json").write_text(json.dumps(raw_z, indent=2) + "\n", encoding="utf-8")
                (raw_dir / "actionlint.json").write_text(json.dumps(raw_a, indent=2) + "\n", encoding="utf-8")
                gt_path.write_text(json.dumps(live_result, indent=2) + "\n", encoding="utf-8")
        if not gt_path.is_file() or not (raw_dir / "zizmor.json").is_file() or not (raw_dir / "actionlint.json").is_file():
            report.error(gt_path, "ground truth is missing; run with --update")
            continue
        for item in (gt_path, raw_dir / "zizmor.json", raw_dir / "actionlint.json"):
            if absolute_paths(load_json(item)):
                report.error(item, "contains an absolute path; regenerate it from a relative run")
        committed = load_json(gt_path)
        again = normalise(load_json(raw_dir / "zizmor.json"), load_json(raw_dir / "actionlint.json"), fixture)
        if again != committed:
            report.error(gt_path, "differs from the committed raw output normalised again; run with --update")
        if live_result is not None and live_result != committed:
            report.error(gt_path, "differs from a live run of the installed scanners")
        for problem in compare_with_planted(entry, committed["findings"]):
            report.error(path, f"{fixture_rel}: {problem}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="also compare with a live run of the installed scanners")
    mode.add_argument("--update", action="store_true", help="rewrite the ground truth from a live run")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        report = check(root, args.live, args.update)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"check_ground_truth: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    report.print(github=os.environ.get("GITHUB_ACTIONS") == "true")
    errors = len(report.errors)
    print(f"check_ground_truth: {errors} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
