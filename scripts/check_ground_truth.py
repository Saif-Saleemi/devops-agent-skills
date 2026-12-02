#!/usr/bin/env python3
"""Check, and regenerate, the scanner ground truth of review-skill fixtures.

For each review skill in ADAPTERS whose evals/<skill>/expected/
planted-issues.json exists, and each of its fixtures that names a
ground_truth file (expected/ground-truth/<fixture>/normalised.json, with the
raw scanner output beside it in raw/):

default   Normalise the committed raw output again with the skill's own
          scanner script and compare it with normalised.json, so the
          committed result matches the mapping in use. Then compare the
          planted file with it:
          - every scanner rule a planted issue lists is reported in one of
            its spans;
          - every scanner finding with the "finding" role, outside control
            spans, lies in a span of a planted issue with that check ID, so
            the planted list is complete;
          - every scanner finding on a control span is one that the control
            lists in expected_scanner (for terraform-review, findings with
            the "not-raised" role are exempt: checkov reports dozens of
            checks outside the catalogue on any real module).
--live    Also copy each fixture to a temporary git repository, as an eval
          run sees it, run the installed scanners there (their versions must
          equal scanner_versions) and compare the findings with the committed
          ones.
--update  Write raw/ and normalised.json from such a live run, then check.
--skill   Check only this skill (CI runs one job per skill's scanners).

Exit status: 0 when there are no errors, 1 otherwise. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common import REPO_ROOT, Report, load_json
from findings_check import covers_address, covers_line, finding_id, issue_ids, line_locations

SKILL = "github-actions-review"
SCANNER_SCRIPTS = REPO_ROOT / "skills" / SKILL / "scripts"
if str(SCANNER_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCANNER_SCRIPTS))

import run_scanners  # noqa: E402  (the skill's own script, found via the path above)

TF_SCANNER_SCRIPTS = REPO_ROOT / "skills" / "terraform-review" / "scripts"
if str(TF_SCANNER_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(TF_SCANNER_SCRIPTS))

import run_tf_scanners  # noqa: E402  (terraform-review's script, found via the path above)

GIT_IDENTITY = ["-c", "user.name=eval", "-c", "user.email=eval@example.invalid"]
# Keys that hold file paths in the raw and normalised scanner output. Only
# these are checked for absolute paths: other fields quote repository text.
# checkov's file_path is not one: it is relative to the scanned folder but
# starts with "/" ("/main.tf"). Its file_abs_path and repo_file_path hold
# real absolute paths; run_tf_scanners drops them, and this check makes
# sure they stay dropped.
PATH_KEYS = frozenset(
    {"verbatim_path", "given_path", "filepath", "file", "filename", "file_abs_path", "repo_file_path"}
)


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


def planted_path(root: Path, skill: str = SKILL) -> Path:
    return root / "evals" / skill / "expected" / "planted-issues.json"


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
    """The fixture as a fresh git repository, as an eval run sees it.
    `.terraform/` is left out: `terraform init` (CI validates the fixtures
    first) leaves provider binaries there, which a scan never reads."""
    repo = dest / "repo"
    shutil.copytree(fixture, repo, ignore=shutil.ignore_patterns(".terraform"))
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


def _spans_text(item: dict[str, Any]) -> str:
    return " or ".join(f"{loc['file']}:{loc['span']}" for loc in line_locations(item)) or "(no span)"


def compare_with_planted(
    entry: dict[str, Any], findings: list[dict[str, Any]], strict_controls: bool = True
) -> list[str]:
    """Disagreements between a fixture's planted entry and its scanner
    findings. With strict_controls False, "not-raised" findings may land on
    a control without being listed in its expected_scanner."""
    problems: list[str] = []
    for issue in entry["issues"]:
        for tool, rules in issue.get("scanners", {}).items():
            for rule in rules:
                if not any(f["tool"] == tool and f["rule"] == rule and covers_line(issue, f["file"], f["line"]) for f in findings):
                    problems.append(f"{issue['id']}: {tool} {rule} is not reported in {_spans_text(issue)}")
    for f in findings:
        fid = finding_id(f)
        where = f"{f['tool']} {f['rule']} ({fid}) at {f['file']}:{f['line']}"
        controls = [c for c in entry["controls"] if covers_line(c, f["file"], f["line"])]
        for control in controls:
            if not strict_controls and f["role"] == "not-raised":
                continue
            allowed = {(e["tool"], e["rule"]) for e in control.get("expected_scanner", [])}
            if (f["tool"], f["rule"]) not in allowed:
                problems.append(f"{where} lands on control {_spans_text(control)}")
        if f["role"] == "finding" and not controls and not any(
            fid in issue_ids(i) and (covers_line(i, f["file"], f["line"]) or covers_address(i, f.get("address")))
            for i in entry["issues"]
        ):
            problems.append(f"{where} is not covered by a planted issue with that ID")
    return problems


# ---------------------------------------------------------------- adapters


@dataclass(frozen=True)
class Adapter:
    """How one skill's scanners are run, stored and normalised.

    raw_files names the files in raw/. live(fixture) returns (versions,
    raw output by file name, problems); normalise(raw, fixture) returns
    the normalised ground truth. Both look up module-level functions when
    called, so tests can replace them."""

    raw_files: tuple[str, ...]
    live: Callable[[Path], tuple[dict[str, str], dict[str, Any], list[str]]]
    normalise: Callable[[dict[str, Any], Path], dict[str, Any]]
    strict_controls: bool = True


def _gha_live(fixture: Path) -> tuple[dict[str, str], dict[str, Any], list[str]]:
    versions, raw_z, raw_a, problems = live_run(fixture)
    return versions, {"zizmor.json": raw_z, "actionlint.json": raw_a}, problems


def _gha_normalise(raw: dict[str, Any], fixture: Path) -> dict[str, Any]:
    return normalise(raw["zizmor.json"], raw["actionlint.json"], fixture)


def tf_live_run(fixture: Path) -> tuple[dict[str, str], dict[str, Any], list[str]]:
    """(versions, raw output by file name, problems) from running
    terraform-review's scanner script on a git copy of the fixture. The
    AWS ruleset counts as a tool: its version is part of the ground truth."""
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        repo = _git_copy(fixture, Path(tmp))
        report, raw = run_tf_scanners.scan(["."], repo)
    versions: dict[str, str] = {}
    for tool in ("checkov", "tflint"):
        status = report["tools"][tool]
        if status["status"] != "ran":
            problems.append(f"{tool} {status['status']}: {status.get('error') or 'needed by --live and --update'}")
            continue
        versions[tool] = status.get("version") or "unknown"
    if report["tools"]["checkov"].get("parsing_errors"):
        problems.append(f"checkov could not parse {report['tools']['checkov']['parsing_errors']}")
    if report["tools"]["tflint"].get("modules_not_followed"):
        problems.append(f"tflint did not follow the modules of {report['tools']['tflint']['modules_not_followed']}")
    aws = report["tools"]["tflint"].get("aws_ruleset")
    if report["tools"]["tflint"]["status"] == "ran":
        if aws is None:
            problems.append("the tflint AWS ruleset is not installed; --live and --update need it")
        else:
            versions["tflint-ruleset-aws"] = str(aws)
    unparsed = {tool: n for tool, n in report["unparsed"].items() if n}
    if unparsed:
        problems.append(f"unreadable scanner entries: {unparsed}")
    if report["skipped_paths"]:
        problems.append(f"paths skipped: {report['skipped_paths']}")
    return versions, raw, problems


def tf_normalise(raw: dict[str, Any], fixture: Path) -> dict[str, Any]:
    """The part of run_tf_scanners' output that grading and this check use.
    Raises ValueError if any scanner entry could not be read."""
    del fixture  # paths in the raw output are already relative
    tflint, t_unparsed = run_tf_scanners.normalise_tflint(raw["tflint.json"])
    checkov, c_unparsed = run_tf_scanners.normalise_checkov(raw["checkov.json"])
    if t_unparsed or c_unparsed:
        raise ValueError(f"unreadable scanner entries: tflint {t_unparsed}, checkov {c_unparsed}")
    return {"findings": sorted(tflint + checkov, key=run_tf_scanners.sort_key)}


def _tf_live(fixture: Path) -> tuple[dict[str, str], dict[str, Any], list[str]]:
    return tf_live_run(fixture)


def _tf_normalise(raw: dict[str, Any], fixture: Path) -> dict[str, Any]:
    return tf_normalise(raw, fixture)


ADAPTERS: dict[str, Adapter] = {
    "github-actions-review": Adapter(("zizmor.json", "actionlint.json"), _gha_live, _gha_normalise),
    # checkov reports dozens of checks outside the catalogue on any real
    # module; as "not-raised" they may land on controls.
    "terraform-review": Adapter(("checkov.json", "tflint.json"), _tf_live, _tf_normalise, strict_controls=False),
}


def check(root: Path, live: bool, update: bool, skills: list[str] | None = None) -> Report:
    report = Report(root)
    names = skills if skills is not None else [s for s in ADAPTERS if planted_path(root, s).is_file()]
    if not names:
        report.error(root / "evals", "no review skill has a planted-issues file, so nothing is checked")
    for skill in names:
        _check_skill(root, skill, ADAPTERS[skill], live, update, report)
    return report


def _check_skill(root: Path, skill: str, adapter: Adapter, live: bool, update: bool, report: Report) -> None:
    path = planted_path(root, skill)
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
            versions, raw, problems = adapter.live(fixture)
            for problem in problems:
                report.error(fixture, problem)
            if problems:
                continue
            missing = sorted(set(expected_versions) - set(versions))
            for tool in missing:
                report.error(path, f"{tool} {expected_versions[tool]} did not run; the ground truth needs it")
            if missing:
                continue
            mismatched = [tool for tool, version in versions.items() if expected_versions.get(tool) != version]
            for tool in mismatched:
                report.error(path, f"{tool} {versions[tool]} is installed; the ground truth is for {expected_versions.get(tool)}")
            if mismatched:
                continue  # never compare with, or write, output from other versions
            live_result = adapter.normalise(raw, fixture)
            if update:
                raw_dir.mkdir(parents=True, exist_ok=True)
                for name in adapter.raw_files:
                    (raw_dir / name).write_text(json.dumps(raw[name], indent=2) + "\n", encoding="utf-8")
                gt_path.write_text(json.dumps(live_result, indent=2) + "\n", encoding="utf-8")
        raw_paths = [raw_dir / name for name in adapter.raw_files]
        if not gt_path.is_file() or not all(p.is_file() for p in raw_paths):
            report.error(gt_path, "ground truth is missing; run with --update")
            continue
        for item in (gt_path, *raw_paths):
            if absolute_paths(load_json(item)):
                report.error(item, "contains an absolute path; regenerate it from a relative run")
        committed = load_json(gt_path)
        again = adapter.normalise({p.name: load_json(p) for p in raw_paths}, fixture)
        if again != committed:
            report.error(gt_path, "differs from the committed raw output normalised again; run with --update")
        if live_result is not None and live_result != committed:
            report.error(gt_path, "differs from a live run of the installed scanners")
        for problem in compare_with_planted(entry, committed["findings"], adapter.strict_controls):
            report.error(path, f"{fixture_rel}: {problem}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="also compare with a live run of the installed scanners")
    mode.add_argument("--update", action="store_true", help="rewrite the ground truth from a live run")
    parser.add_argument("--skill", choices=sorted(ADAPTERS), help="check only this skill")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        report = check(root, args.live, args.update, [args.skill] if args.skill else None)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"check_ground_truth: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    report.print(github=os.environ.get("GITHUB_ACTIONS") == "true")
    errors = len(report.errors)
    print(f"check_ground_truth: {errors} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
