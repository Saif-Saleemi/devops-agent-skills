"""Tests for scripts/check_evals.py and the shared helpers in scripts/common.py."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from . import support  # sets up the import path for the scripts
import check_evals
import check_skills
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
        shutil.rmtree(self.results)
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
        self.assertTrue(any("date must be a real date" in e for e in errors), errors)
        self.assertTrue(any("model must be a non-empty string" in e for e in errors), errors)

    def test_benchmark_run_shape(self) -> None:
        self.edit_json(self.results / "benchmark.json", lambda d: d["runs"][0].pop("run_number"))
        self.assert_error("needs integer eval_id and run_number and a configuration")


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
            (lambda d: d["evals"][0].update(files=["evals/demo/nope/missing.md"]), "does not exist"),
            (lambda d: d["evals"][0].update(files=["README.md"]), "must be inside evals/demo/"),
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


class StrictLoadingTest(RepoTestCase):
    """Shapes and values that used to skip a check or pass a threshold."""

    def test_meta_shapes_that_must_fail(self) -> None:
        meta = self.results / "meta.json"
        original = meta.read_text()
        cases: list[tuple[str, Any]] = [
            ("missing files", lambda d: d.pop("files")),
            ("files list", lambda d: d.update(files=[])),
            ("files null", lambda d: d.update(files=None)),
            ("files empty", lambda d: d.update(files={})),
            ("hash not a string", lambda d: d.update(files={"skills/demo/SKILL.md": 1})),
        ]
        for label, change in cases:
            with self.subTest(label):
                meta.write_text(original)
                self.edit_json(meta, change)
                errors, _ = self.run_checks(fail_on_stale=True)
                self.assertTrue(any(e.startswith("evals/results/demo/meta.json") for e in errors), errors)
        for text in ("[]", "null"):
            with self.subTest(text):
                meta.write_text(text)
                errors, _ = self.run_checks(fail_on_stale=True)
                self.assertIn("evals/results/demo/meta.json: top level must be an object", errors)

    def test_null_files_are_errors(self) -> None:
        for path in (
            self.results / "benchmark.json",
            self.results / "grading" / "eval-1-with_skill-run-1.json",
            self.evals_json,
            self.checks_json,
        ):
            with self.subTest(path=path.name):
                original = path.read_text()
                path.write_text("null")
                errors, _ = self.run_checks()
                rel = path.relative_to(self.root).as_posix()
                self.assertIn(f"{rel}: top level must be an object", errors)
                path.write_text(original)

    def test_nan_and_duplicate_keys_are_rejected(self) -> None:
        bench = self.results / "benchmark.json"
        text = bench.read_text()
        bench.write_text(text.replace('"pass_rate": 1.0', '"pass_rate": NaN', 1))
        self.assert_error("NaN is not valid JSON")
        bench.write_text(text.replace('"metadata": {}', '"metadata": {}, "metadata": {}', 1))
        self.assert_error("duplicate key 'metadata'")

    def test_pass_rate_must_match_verdicts_and_range(self) -> None:
        bench = self.results / "benchmark.json"
        original = bench.read_text()
        cases: list[tuple[Any, str]] = [
            (lambda d: d["runs"][0]["result"].update(pass_rate=2.0), "must be a number from 0 to 1"),
            (lambda d: d["runs"][3]["result"].update(pass_rate=1.0), "does not match its expectations"),
            (lambda d: d["runs"][0]["expectations"][0].update(passed="no"), "passed: true|false"),
        ]
        for change, expected in cases:
            with self.subTest(expected=expected):
                bench.write_text(original)
                self.edit_json(bench, change)
                self.assert_error(expected)

    def test_duplicate_runs_and_unknown_configuration(self) -> None:
        bench = self.results / "benchmark.json"
        original = bench.read_text()
        self.edit_json(bench, lambda d: d["runs"].append(d["runs"][0]))
        self.assert_error("eval 1 with_skill run 1 is listed twice")
        bench.write_text(original)
        self.edit_json(bench, lambda d: d["runs"][0].update(configuration="baseline"))
        self.assert_error("configuration must be one of with_skill, without_skill")

    def test_grading_must_agree_and_be_listed(self) -> None:
        path = self.results / "grading" / "eval-2-with_skill-run-3.json"
        self.edit_json(path, lambda d: d["expectations"][0].update(passed=False))
        self.assert_error("eval-2-with_skill-run-3.json: does not match runs[")
        support.write_json(self.results / "grading" / "eval-9-with_skill-run-1.json", {})
        self.assert_error("eval-9-with_skill-run-1.json: not listed in benchmark.json")

    def test_mismatch_with_fresh_hashes_is_an_error(self) -> None:
        # Edit the benchmark's expectation texts but not evals.json: the
        # hashes still match, so the snapshot contradicts the files.
        bench = self.results / "benchmark.json"
        self.edit_json(bench, lambda d: d["runs"][0]["expectations"][0].update(text="Something else"))
        grading = self.results / "grading" / "eval-1-with_skill-run-1.json"
        self.edit_json(grading, lambda d: d["expectations"][0].update(text="Something else"))
        errors, warnings = self.run_checks()
        self.assertEqual(warnings, [])
        self.assertTrue(any("contradicts the eval files" in e for e in errors), errors)

    def test_run_for_unknown_eval_is_an_error_when_fresh(self) -> None:
        bench = self.results / "benchmark.json"

        def add_run(d: dict[str, Any]) -> None:
            run = json.loads(json.dumps(d["runs"][0]))
            run["eval_id"] = 9
            d["runs"].append(run)

        self.edit_json(bench, add_run)
        support.write_json(
            self.results / "grading" / "eval-9-with_skill-run-1.json",
            json.loads((self.results / "grading" / "eval-1-with_skill-run-1.json").read_text()),
        )
        self.assert_error("eval 9 is not in evals.json")

    def test_new_eval_without_runs_is_only_stale(self) -> None:
        def add_eval(d: dict[str, Any]) -> None:
            d["evals"].append({**d["evals"][1], "id": 3})

        self.edit_json(self.evals_json, add_eval)
        errors, warnings = self.run_checks()
        self.assertEqual(errors, [])
        self.assertTrue(any("eval 3 has no usable with_skill runs" in w for w in warnings), warnings)
        errors, _ = self.run_checks(fail_on_stale=True)
        self.assertTrue(any("eval 3 has no usable with_skill runs" in e for e in errors), errors)

    def test_changed_expectation_fails_on_tags(self) -> None:
        def change(data: dict[str, Any]) -> None:
            data["evals"][0]["expectations"][1] = "Changed"

        self.edit_json(self.evals_json, change)
        errors, _ = self.run_checks(fail_on_stale=True)
        self.assertTrue(any("graded expectations differ" in e for e in errors), errors)

    def test_orphan_results_folder(self) -> None:
        (self.root / "evals" / "results" / "gone").mkdir()
        self.assert_error("results folder has no matching skill")

    def test_more_definition_rules(self) -> None:
        cases: list[tuple[Path, Any, str]] = [
            (self.checks_json, lambda d: d.update(min_pass_rate=False), "min_pass_rate must be a number"),
            (self.checks_json, lambda d: d["evals"].append(d["evals"][0]), "duplicate id 1"),
            (self.checks_json, lambda d: d.pop("evals"), "evals must be a list"),
            (self.evals_json, lambda d: d["evals"][0]["expectations"].append(d["evals"][0]["expectations"][0]),
             "expectations must be unique"),
        ]
        for path, change, expected in cases:
            with self.subTest(expected=expected):
                original = path.read_text()
                self.edit_json(path, change)
                self.assert_error(expected)
                path.write_text(original)


class HashingTest(RepoTestCase):
    def test_same_length_edit_is_stale(self) -> None:
        skill_md = self.root / "skills" / "demo" / "SKILL.md"
        skill_md.write_text(skill_md.read_text().replace("license: MIT", "license: XYZ"))
        _, warnings = self.run_checks()
        self.assertTrue(any("changed: skills/demo/SKILL.md" in w for w in warnings), warnings)

    def test_hash_is_sha256_of_the_bytes(self) -> None:
        path = self.root / "skills" / "demo" / "SKILL.md"
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(common.hash_files(self.root, "demo")["skills/demo/SKILL.md"], expected)

    def test_local_clutter_is_not_hashed(self) -> None:
        skill = self.root / "skills" / "demo"
        for name in ("SKILL.md:Zone.Identifier", ".DS_Store", ".SKILL.md.swp", "notes.md~"):
            support.write(skill / name, "x")
        support.write(skill / "scripts" / "__pycache__" / "x.cpython-312.pyc", "x")
        self.assertEqual(self.run_checks(fail_on_stale=True), ([], []))


class NoSkillsTest(unittest.TestCase):
    def test_both_gates_fail_without_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            support.make_plugin(Path(tmp))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(check_evals.main(["--root", tmp]), 1)
                self.assertEqual(check_skills.main(["--root", tmp]), 1)
            self.assertEqual(out.getvalue().count("no skills found"), 2)


class ValidateCheckEdgeTest(unittest.TestCase):
    def test_edges(self) -> None:
        for check, expected in (
            ({"expectation": 2, "type": "unchanged"}, "expectation must be an index"),
            ({"expectation": -1, "type": "unchanged"}, "expectation must be an index"),
            ({"expectation": 0, "type": ["unchanged"]}, "unknown check type"),
            ({"expectation": 0, "type": "regex", "target": ["added"], "pattern": "x", "present": True}, "target"),
            ({"expectation": 0, "type": "front_matter", "equals": {}}, "non-empty map"),
            ({"expectation": 0, "type": "regex", "target": "response", "pattern": "x", "present": True, "file": "x"},
             "file applies only to target 'added'"),
        ):
            with self.subTest(check=check):
                problems = common.validate_check(check, 2)
                self.assertTrue(any(expected in p for p in problems), problems)



class SecondReviewTest(RepoTestCase):
    """Findings from the re-review of the first round of fixes."""

    def test_hash_source_field(self) -> None:
        meta = self.results / "meta.json"
        self.edit_json(meta, lambda d: d.update(hashes_recorded_at="snapshot"))
        errors, warnings = self.run_checks(fail_on_stale=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("recorded at snapshot time" in w for w in warnings), warnings)
        self.edit_json(meta, lambda d: d.update(hashes_recorded_at="whenever"))
        self.assert_error("hashes_recorded_at must be 'prepare' or 'snapshot'")

    def test_impossible_date(self) -> None:
        self.edit_json(self.results / "meta.json", lambda d: d.update(date="2026-19-45"))
        self.assert_error("date must be a real date")

    def test_run_counts_must_be_even(self) -> None:
        bench = self.results / "benchmark.json"
        self.edit_json(bench, lambda d: d["runs"].pop(5))  # eval 1, without_skill run 3
        (self.results / "grading" / "eval-1-without_skill-run-3.json").unlink()
        self.assert_error("eval 1 has uneven run counts: with_skill: 3, without_skill: 2 (meta.json says 3)")

    def test_result_counts_and_run_summary(self) -> None:
        bench = self.results / "benchmark.json"
        original = bench.read_text()
        self.edit_json(bench, lambda d: d["runs"][0]["result"].update(passed=99))
        self.assert_error("result passed disagree with its expectations")
        bench.write_text(original)
        self.edit_json(bench, lambda d: d.update(run_summary={"with_skill": {"pass_rate": {"mean": 0.1}}}))
        self.assert_error("run_summary with_skill pass_rate mean 0.1 does not match the runs")

    def test_results_folder_contents(self) -> None:
        support.write(self.results / ".staging" / "benchmark.json", "{}")
        self.assert_error("evals/results/demo/.staging: unexpected file in the results folder")

    def test_clutter_in_results_is_ignored(self) -> None:
        for path in (
            self.results / "grading" / ".DS_Store",
            self.results / "grading" / "eval-1-with_skill-run-1.json:Zone.Identifier",
            self.root / "evals" / "results" / ".DS_Store",
        ):
            support.write(path, "x")
        self.assertEqual(self.run_checks(), ([], []))

    def test_symlinks_are_errors(self) -> None:
        (self.root / "shared").mkdir()
        (self.root / "skills" / "demo" / "shared").symlink_to(self.root / "shared", target_is_directory=True)
        self.assert_error("symbolic links are not allowed")

    def test_reserved_workspace_name(self) -> None:
        import check_skills

        support.write(self.root / "skills" / "terraform-workspace" / "SKILL.md", support.SKILL_MD)
        self.assert_error("names ending in -workspace are reserved")
        report, _ = check_skills.run_checks(self.root)
        self.assertTrue(any("reserved" in m for _, m in report.errors), report.errors)

    def test_numbers_too_large_to_be_finite(self) -> None:
        bench = self.results / "benchmark.json"
        bench.write_text(bench.read_text().replace('"pass_rate": 1.0', '"pass_rate": 1e999', 1))
        self.assert_error("too large for a finite number")


PLANTED_REL = "evals/demo/expected/planted.json"


def demo_planted() -> dict[str, Any]:
    return {
        "id_pattern": r"^D-\d{3}$",
        "known_ids": ["D-001"],
        "severity_order": ["critical", "low"],
        "labels": {"found by reading": []},
        "verdicts": ["Block", "OK"],
        "verdict_rules": [{"verdict": "Block", "min_severity": "critical"}, {"verdict": "OK"}],
        "fixtures": {
            "evals/demo/fixtures/repo": {
                "issues": [
                    {"id": "P1", "gha_ids": ["D-001"], "severity": "critical", "file": "README.md",
                     "line": 1, "span": [1, 1], "anchor": "Fixture"}
                ],
                "controls": [],
            },
            "evals/demo/fixtures/empty": {"issues": [], "controls": []},
        },
    }


class FindingsCheckValidationTest(RepoTestCase):
    def setUp(self) -> None:
        super().setUp()
        support.write(self.root / "evals/demo/fixtures/empty/README.md", "# Empty\n")
        support.write_json(self.root / PLANTED_REL, demo_planted())

    def add_check(self, **check: Any) -> None:
        full = {"expectation": 1, "type": "findings", "planted": PLANTED_REL, **check}
        self.edit_json(self.checks_json, lambda d: d["evals"][0]["checks"].append(full))

    def test_valid_findings_checks(self) -> None:
        for check in (
            {"metric": "recall", "min": 0.9},
            {"metric": "critical_recall"},
            {"metric": "issues_found", "issues": ["P1"]},
            {"metric": "control_false_positives", "max": 0},
            {"metric": "verdict", "verdict": "Block"},
            {"metric": "labels", "scanners": []},
            {"metric": "format"},
        ):
            with self.subTest(check=check):
                self.assertEqual(common.validate_check({"expectation": 0, "type": "findings", "planted": "x.json", **check}, 2), [])
        self.add_check(metric="recall", min=0.9)
        errors, _ = self.run_checks()
        self.assertFalse([e for e in errors if "checks.json" in e or "planted" in e], errors)

    def test_shape_problems(self) -> None:
        for check, expected in (
            ({"metric": "nonsense"}, "metric must be one of"),
            ({"metric": "recall", "max": 1}, "max does not apply"),
            ({"metric": "recall", "min": 2}, "min must be a number from 0 to 1"),
            ({"metric": "control_false_positives", "max": -1}, "max must be an integer"),
            ({"metric": "verdict"}, "needs a verdict"),
            ({"metric": "labels"}, "needs scanners"),
            ({"metric": "issues_found", "issues": []}, "non-empty list"),
            ({"metric": "format", "planted": "x.txt"}, "path of a .json file"),
        ):
            with self.subTest(expected=expected):
                full = {"expectation": 0, "type": "findings", "planted": "x.json", **check}
                problems = common.validate_check(full, 2)
                self.assertTrue(any(expected in p for p in problems), problems)

    def test_planted_must_be_in_expected(self) -> None:
        self.add_check(metric="format", planted="evals/demo/fixtures/planted.json")
        self.assert_error("planted must be inside evals/demo/expected/")

    def test_invalid_planted_file_is_reported_once(self) -> None:
        self.edit_json(self.root / PLANTED_REL, lambda d: d.pop("labels"))
        self.add_check(metric="format")
        self.add_check(metric="recall")
        errors, _ = self.run_checks()
        self.assertEqual(sum("missing key 'labels'" in e for e in errors), 1, errors)

    def test_fixture_and_metric_rules(self) -> None:
        self.edit_json(self.checks_json, lambda d: d["evals"][0].update(fixture="evals/demo/fixtures/empty"))
        self.edit_json(self.evals_json, lambda d: d["evals"][0]["files"].append("evals/demo/fixtures/empty"))
        self.add_check(metric="recall")
        self.assert_error("recall needs a fixture with planted issues")

    def test_facts_checks(self) -> None:
        facts_rel = "evals/demo/expected/facts.json"
        support.write(self.root / "evals/demo/fixtures/repo/log.txt", "2026-01-02T03:04:05Z up\n")
        times = [{"file": "log.txt", "line": 1, "as_written": "2026-01-02T03:04:05Z", "local": "2026-01-02 03:04:05", "offset": "+00:00", "utc": "2026-01-02 03:04:05"}]
        columns = {"section": "Timeline", "time": "Time", "as_written": "As written", "source": "Source"}
        facts = {"unknown": "unknown", "timeline": columns, "fixtures": {"evals/demo/fixtures/repo": {"times": times, "results": []}}}
        support.write_json(self.root / facts_rel, facts)
        self.add_check(type="facts", facts=facts_rel, metric="numbers", sections=["Timeline"])
        self.edit_json(self.checks_json, lambda d: d["evals"][0]["checks"][-1].pop("planted"))
        errors, _ = self.run_checks()
        self.assertFalse([e for e in errors if "checks.json" in e or "facts" in e], errors)
        self.edit_json(self.checks_json, lambda d: d["evals"][0]["checks"][-1].update(metric="timeline") or d["evals"][0]["checks"][-1].pop("sections"))
        self.assert_error("timeline needs a fixture with key times")
        self.edit_json(self.root / facts_rel, lambda d: d["fixtures"]["evals/demo/fixtures/repo"]["times"][0].update(utc="2026-01-02 03:04:06"))
        self.assert_error("local minus offset is")
        self.edit_json(self.checks_json, lambda d: d["evals"][0]["checks"][-1].update(facts="evals/demo/fixtures/facts.json"))
        self.assert_error("facts must be inside evals/demo/expected/")

    def test_facts_and_text_check_shapes(self) -> None:
        facts = {"type": "facts", "facts": "x.json"}
        regex = {"type": "regex", "target": "response", "pattern": "x", "present": True}
        headings = {"type": "headings", "required": ["A"]}
        for check, expected in (
            ({**facts, "metric": "cells"}, None),
            ({**facts, "metric": "timeline", "min": 0.9}, None),
            ({**facts, "metric": "numbers", "sections": ["Impact"]}, None),
            ({**regex, "section": "Impact"}, None),
            ({**headings, "target": "response"}, None),
            ({**headings, "file": "x"}, None),
            ({**headings, "target": "deliverable"}, None),
            ({**facts, "metric": "cells", "target": "deliverable"}, None),
            ({**facts, "metric": "cells", "target": "added"}, "target must be response or deliverable"),
            ({**regex, "target": "deliverable", "file": "x"}, "file applies only to target 'added'"),
            ({**facts, "metric": "x"}, "metric must be one of"),
            ({**facts, "metric": "numbers"}, "needs sections"),
            ({**facts, "metric": "cells", "min": 1}, "min does not apply"),
            ({**facts, "metric": "timeline", "min": 2}, "min must be a number"),
            ({**facts, "facts": "x.txt", "metric": "cells"}, "path of a .json file"),
            ({**regex, "section": " "}, "section must be a non-empty string"),
            ({**headings, "target": "repo"}, "target must be one of"),
            ({**headings, "target": "response", "file": "x"}, "file applies only to target 'added'"),
        ):
            with self.subTest(check=check):
                problems = common.validate_check({"expectation": 0, **check}, 2)
                self.assertEqual(problems, []) if expected is None else self.assertTrue(any(expected in p for p in problems), problems)

    def test_raw_ground_truth_is_not_hashed(self) -> None:
        support.write(self.root / "evals/demo/expected/ground-truth/repo/raw/tool.json", "[]\n")
        support.write(self.root / "evals/demo/expected/ground-truth/repo/normalised.json", "{}\n")
        hashed = common.hash_files(self.root, "demo")
        self.assertIn("evals/demo/expected/ground-truth/repo/normalised.json", hashed)
        self.assertNotIn("evals/demo/expected/ground-truth/repo/raw/tool.json", hashed)


if __name__ == "__main__":
    unittest.main()
