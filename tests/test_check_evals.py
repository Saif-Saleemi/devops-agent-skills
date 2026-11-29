"""Tests for scripts/check_evals.py and the shared helpers in scripts/common.py."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from . import support  # sets up the import path for the scripts
import check_evals
import common


class RepoTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = support.make_repo(Path(self._tmp.name))
        self.evals_json = self.root / "evals" / "demo" / "evals.json"
        self.checks_json = self.root / "evals" / "demo" / "expected" / "checks.json"
        self.results = self.root / "evals" / "results" / "demo"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_checks(self, fail_on_stale: bool = False) -> tuple[list[str], list[str]]:
        report = check_evals.run_checks(self.root, fail_on_stale)
        return (
            [f"{p}: {m}" for p, m in report.errors],
            [f"{p}: {m}" for p, m in report.warnings],
        )

    def edit_json(self, path: Path, change: Any) -> None:
        data = json.loads(path.read_text())
        change(data)
        support.write_json(path, data)

    def assert_error(self, fragment: str) -> None:
        errors, _ = self.run_checks()
        self.assertTrue(any(fragment in e for e in errors), errors)


class ValidRepoTest(RepoTestCase):
    def test_valid_repo_is_clean(self) -> None:
        self.assertEqual(self.run_checks(), ([], []))
        self.assertEqual(self.run_checks(fail_on_stale=True), ([], []))


class StalenessTest(RepoTestCase):
    def test_changed_skill_file_is_a_warning(self) -> None:
        support.write(self.root / "skills" / "demo" / "SKILL.md", support.SKILL_MD + "\nMore.\n")
        errors, warnings = self.run_checks()
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("stale snapshot", warnings[0])
        self.assertIn("changed: skills/demo/SKILL.md", warnings[0])

    def test_fail_on_stale_turns_it_into_an_error(self) -> None:
        support.write(self.root / "skills" / "demo" / "assets" / "new.md", "# New\n")
        errors, warnings = self.run_checks(fail_on_stale=True)
        self.assertEqual(warnings, [])
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("new: skills/demo/assets/new.md", errors[0])

    def test_fixture_and_removed_files_count(self) -> None:
        support.write(self.root / "evals" / "demo" / "fixtures" / "repo" / "README.md", "# Edited\n")
        (self.root / "skills" / "demo" / "assets" / "template.md").unlink()
        _, warnings = self.run_checks()
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("changed: evals/demo/fixtures/repo/README.md", warnings[0])
        self.assertIn("removed: skills/demo/assets/template.md", warnings[0])

    def test_trigger_queries_are_not_hashed(self) -> None:
        self.edit_json(
            self.root / "evals" / "demo" / "trigger-queries.json",
            lambda d: d.append({"query": "another query", "should_trigger": False}),
        )
        self.assertEqual(self.run_checks(), ([], []))

    def test_changed_expectation_text(self) -> None:
        def change(data: dict[str, Any]) -> None:
            data["evals"][0]["expectations"][1] = "The reply is short"

        self.edit_json(self.evals_json, change)
        _, warnings = self.run_checks()
        self.assertTrue(any("graded expectations differ" in w for w in warnings), warnings)


class SnapshotContentTest(RepoTestCase):
    def test_missing_snapshot(self) -> None:
        for path in sorted(self.results.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        self.results.rmdir()
        self.assert_error("no committed eval snapshot")

    def test_pass_rate_threshold(self) -> None:
        # One failing run out of three: mean (0.5 + 1 + 1) / 3 = 0.83 < 0.9.
        support.make_snapshot(self.root, failures={1: 1})
        self.assert_error("eval 1: with_skill mean pass rate 0.83 is below min_pass_rate 0.90")

    def test_threshold_defaults_to_all_passing_without_checks_json(self) -> None:
        self.checks_json.unlink()
        support.make_snapshot(self.root, failures={2: 1})
        self.assert_error("eval 2: with_skill mean pass rate 0.67 is below min_pass_rate 1.00")

    def test_needs_three_runs(self) -> None:
        for path in self.results.joinpath("grading").glob("*"):
            path.unlink()
        support.make_snapshot(self.root, runs=2)
        self.assert_error("2 with_skill run(s), need at least 3")

    def test_grading_file_must_match_benchmark(self) -> None:
        path = self.results / "grading" / "eval-1-with_skill-run-2.json"
        self.edit_json(path, lambda d: d["summary"].update(pass_rate=0.5))
        self.assert_error("does not match runs[")
        path.unlink()
        self.assert_error("eval-1-with_skill-run-2.json: file is missing")

    def test_meta_fields(self) -> None:
        self.edit_json(self.results / "meta.json", lambda d: d.update(date="29/11/2026", model=""))
        errors, _ = self.run_checks()
        self.assertTrue(any("date must be YYYY-MM-DD" in e for e in errors), errors)
        self.assertTrue(any("model must be a non-empty string" in e for e in errors), errors)

    def test_benchmark_run_shape(self) -> None:
        self.edit_json(self.results / "benchmark.json", lambda d: d["runs"][0].pop("run_number"))
        self.assert_error("needs eval_id, configuration, run_number and result.pass_rate")


class EvalsJsonTest(RepoTestCase):
    def test_schema_problems(self) -> None:
        cases: list[tuple[Any, str]] = [
            (lambda d: d.update(extra=1), "unknown top-level key 'extra'"),
            (lambda d: d.update(skill_name="other"), "skill_name is 'other'"),
            (lambda d: d["evals"][1].update(id=1), "duplicate id 1"),
            (lambda d: d["evals"][0].update(id=True), "id must be an integer"),
            (lambda d: d["evals"][0].pop("expected_output"), "missing 'expected_output'"),
            (lambda d: d["evals"][0].update(notes="x"), "unknown key 'notes'"),
            (lambda d: d["evals"][0].update(expectations=[]), "expectations must be a non-empty list"),
            (lambda d: d["evals"][0].update(files=["nope/missing.md"]), "does not exist"),
            (lambda d: d["evals"][0].update(files=["/etc/passwd"]), "relative to the repo root"),
            (lambda d: d["evals"][0].update(files=["../outside"]), "relative to the repo root"),
        ]
        original = self.evals_json.read_text()
        for change, expected in cases:
            with self.subTest(expected=expected):
                self.evals_json.write_text(original)
                self.edit_json(self.evals_json, change)
                self.assert_error(expected)

    def test_invalid_json(self) -> None:
        self.evals_json.write_text("{")
        self.assert_error("invalid JSON")

    def test_skill_without_evals_and_orphan_eval_folder(self) -> None:
        support.make_skill(self.root, name="other", skill_md=support.SKILL_MD.replace("demo", "other"))
        (self.root / "evals" / "orphan").mkdir()
        errors, _ = self.run_checks()
        self.assertTrue(any(e.startswith("evals/other: skill has no evals") for e in errors), errors)
        self.assertTrue(any(e.startswith("evals/orphan: eval folder has no matching skill") for e in errors))


class ChecksJsonTest(RepoTestCase):
    def test_problems(self) -> None:
        cases: list[tuple[Any, str]] = [
            (lambda d: d.update(min_pass_rate=1.5), "min_pass_rate must be a number from 0 to 1"),
            (lambda d: d["evals"][0].update(id=9), "id 9 is not an eval in evals.json"),
            (lambda d: d["evals"][0].update(name="Bad Name"), "name must be kebab-case"),
            (lambda d: d["evals"][0].update(fixture="evals/demo"), "fixture must be listed"),
            (lambda d: d["evals"][0]["checks"][0].update(type="magic"), "unknown check type 'magic'"),
            (lambda d: d["evals"][0]["checks"][0].update(expectation=5), "expectation must be an index"),
            (lambda d: d["evals"][0]["checks"][0].update(pattern="("), "not a valid regular expression"),
            (lambda d: d["evals"][0]["checks"][0].pop("count"), "missing parameter 'count'"),
        ]
        original = self.checks_json.read_text()
        for change, expected in cases:
            with self.subTest(expected=expected):
                self.checks_json.write_text(original)
                self.edit_json(self.checks_json, change)
                self.assert_error(expected)


class TriggerQueriesTest(RepoTestCase):
    def test_problems(self) -> None:
        path = self.root / "evals" / "demo" / "trigger-queries.json"
        for data, expected in (
            ([{"query": "only positives", "should_trigger": True}], "needs both should_trigger"),
            ([{"query": "q", "should_trigger": True}, {"query": "q", "should_trigger": False}], "duplicate query"),
            ([{"query": "q", "should_trigger": "yes"}, {"query": "r", "should_trigger": False}], "true or false"),
            ([{"query": "q"}], "exactly query and should_trigger"),
        ):
            with self.subTest(expected=expected):
                support.write_json(path, data)
                self.assert_error(expected)


class ValidateCheckTest(unittest.TestCase):
    def test_valid_checks(self) -> None:
        for check in (
            {"expectation": 0, "type": "unchanged"},
            {"expectation": 1, "type": "added_files", "count": 0},
            {"expectation": 0, "type": "front_matter", "equals": {"status": "accepted"}},
            {"expectation": 0, "type": "headings", "required": ["Context"]},
            {"expectation": 0, "type": "section_items", "section": "Options", "bullets": 2},
            {"expectation": 0, "type": "regex", "target": "response", "pattern": "x", "present": False},
        ):
            with self.subTest(check=check):
                self.assertEqual(common.validate_check(check, 2), [])

    def test_invalid_checks(self) -> None:
        for check, expected in (
            ("not an object", "check must be an object"),
            ({"expectation": 0, "type": "section_items", "section": "Options"}, "give bullets"),
            ({"expectation": 0, "type": "front_matter"}, "give equals, matches or both"),
            ({"expectation": 0, "type": "front_matter", "matches": {"date": "["}}, "matches['date']"),
            ({"expectation": 0, "type": "headings", "required": []}, "non-empty list"),
            ({"expectation": 0, "type": "regex", "target": "nowhere", "pattern": "x", "present": True}, "target"),
            ({"expectation": 0, "type": "regex", "target": "added", "pattern": "x", "present": "yes"}, "true or false"),
            ({"expectation": 0, "type": "added_files", "count": -1}, "count must be an integer >= 0"),
            ({"expectation": 0, "type": "unchanged", "extra": 1}, "unknown parameter 'extra'"),
            ({"expectation": True, "type": "unchanged"}, "expectation must be an index"),
        ):
            with self.subTest(expected=expected):
                problems = common.validate_check(check, 2)
                self.assertTrue(any(expected in p for p in problems), problems)


class ReportTest(unittest.TestCase):
    def test_github_annotations_are_escaped(self) -> None:
        report = common.Report(Path("/repo"))
        report.error(Path("/repo/a,b:c.json"), "line one\nline two 100%")
        report.warn(Path("/elsewhere/x.json"), "outside the root")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report.print(github=True)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "::warning file=/elsewhere/x.json::outside the root")
        self.assertEqual(lines[1], "::error file=a%2Cb%3Ac.json::line one%0Aline two 100%25")

    def test_plain_output(self) -> None:
        report = common.Report(Path("/repo"))
        report.error(Path("/repo/x.json"), "broken")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report.print(github=False)
        self.assertEqual(out.getvalue(), "ERROR x.json: broken\n")


class MainTest(RepoTestCase):
    def test_exit_codes(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(check_evals.main(["--root", str(self.root)]), 0)
        self.assertIn("1 skill(s), 0 error(s), 0 warning(s)", out.getvalue())

        support.write(self.root / "skills" / "demo" / "SKILL.md", support.SKILL_MD + "\nMore.\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}):
            self.assertEqual(check_evals.main(["--root", str(self.root)]), 0)
            self.assertEqual(check_evals.main(["--root", str(self.root), "--fail-on-stale"]), 1)
        self.assertIn("::warning file=evals/results/demo/meta.json::stale snapshot", out.getvalue())
        self.assertIn("::error file=evals/results/demo/meta.json::stale snapshot", out.getvalue())


if __name__ == "__main__":
    unittest.main()
