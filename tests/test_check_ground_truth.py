"""Tests for scripts/check_ground_truth.py."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from . import support  # sets up the import path for the scripts
import check_ground_truth

REPO = support.SCRIPTS.parent
GT = Path("evals/github-actions-review/expected/ground-truth/bad-workflows")
BAD = "evals/github-actions-review/fixtures/bad-workflows"


def finding(tool: str, rule: str, gha_id: str, line: int, role: str = "finding", file: str = "ci.yml") -> dict[str, Any]:
    return {"tool": tool, "rule": rule, "gha_id": gha_id, "role": role, "file": file, "line": line, "end_line": line}


ENTRY: dict[str, Any] = {
    "issues": [
        {"id": "P1", "gha_ids": ["GHA-SEC-001"], "file": "ci.yml", "span": [5, 7], "scanners": {"zizmor": ["unpinned-uses"]}},
    ],
    "controls": [
        {"file": "ci.yml", "span": [10, 12], "expected_scanner": [{"tool": "zizmor", "rule": "self-repository", "reason": "r"}]},
    ],
}


class CompareTest(unittest.TestCase):
    def test_agreement(self) -> None:
        findings = [
            finding("zizmor", "unpinned-uses", "GHA-SEC-001", 6),
            finding("zizmor", "self-repository", "GHA-HYG-005", 11, role="not-raised"),
            finding("zizmor", "dangerous-triggers", "GHA-SEC-005", 2, role="context"),
        ]
        self.assertEqual(check_ground_truth.compare_with_planted(ENTRY, findings), [])

    def test_missing_planted_rule(self) -> None:
        problems = check_ground_truth.compare_with_planted(ENTRY, [finding("zizmor", "unpinned-uses", "GHA-SEC-001", 9)])
        self.assertTrue(any("P1: zizmor unpinned-uses is not reported" in p for p in problems))

    def test_uncovered_finding(self) -> None:
        findings = [finding("zizmor", "unpinned-uses", "GHA-SEC-001", 6), finding("actionlint", "job-needs", "GHA-HYG-002", 20)]
        problems = check_ground_truth.compare_with_planted(ENTRY, findings)
        self.assertEqual(problems, ["actionlint job-needs (GHA-HYG-002) at ci.yml:20 is not covered by a planted issue with that ID"])

    def test_a_finding_must_match_the_planted_id(self) -> None:
        # A mapping regression (the right line, the wrong ID) is not covered.
        problems = check_ground_truth.compare_with_planted(ENTRY, [
            finding("zizmor", "unpinned-uses", "GHA-SEC-001", 6),
            finding("zizmor", "unpinned-uses", "GHA-SEC-007", 6),
        ])
        self.assertEqual(problems, ["zizmor unpinned-uses (GHA-SEC-007) at ci.yml:6 is not covered by a planted issue with that ID"])

    def test_a_planted_rule_must_come_from_its_tool(self) -> None:
        problems = check_ground_truth.compare_with_planted(ENTRY, [finding("actionlint", "unpinned-uses", "GHA-SEC-001", 6)])
        self.assertTrue(any("P1: zizmor unpinned-uses is not reported" in p for p in problems))

    def test_finding_on_a_control(self) -> None:
        findings = [finding("zizmor", "unpinned-uses", "GHA-SEC-001", 6), finding("zizmor", "artipacked", "GHA-SEC-007", 11)]
        problems = check_ground_truth.compare_with_planted(ENTRY, findings)
        self.assertEqual(len(problems), 1)
        self.assertIn("lands on control", problems[0])


class CheckTest(unittest.TestCase):
    """check() on a copy of the real eval folder (no scanners needed)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(REPO / "evals" / "github-actions-review", self.root / "evals" / "github-actions-review")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def errors(self) -> list[str]:
        return [message for _, message in check_ground_truth.check(self.root, live=False, update=False).errors]

    def test_committed_ground_truth_is_consistent(self) -> None:
        self.assertEqual(self.errors(), [])

    def test_edited_normalised_file(self) -> None:
        path = self.root / GT / "normalised.json"
        data = json.loads(path.read_text())
        data["findings"][0]["gha_id"] = "GHA-OTH-001"
        path.write_text(json.dumps(data))
        self.assertTrue(any("normalised again" in e for e in self.errors()))

    def test_absolute_path(self) -> None:
        path = self.root / GT / "raw" / "actionlint.json"
        data = json.loads(path.read_text())
        data[0]["filepath"] = "/home/someone/repo/.github/workflows/ci.yml"
        path.write_text(json.dumps(data))
        self.assertTrue(any("absolute path" in e for e in self.errors()))

    def test_workflow_text_is_not_a_path(self) -> None:
        path = self.root / GT / "raw" / "actionlint.json"
        data = json.loads(path.read_text())
        data[0]["snippet"] = "run: cp out /tmp/cache"
        path.write_text(json.dumps(data))
        (self.root / GT / "raw" / ".DS_Store").write_bytes(b"\x00\x01\xff")
        self.assertEqual(self.errors(), [])

    def test_absolute_path_helper(self) -> None:
        found = check_ground_truth.absolute_paths(
            [{"file": "a.yml", "snippet": "/tmp/x"}, {"x": {"verbatim_path": "C:\\repo\\a.yml"}}, {"filepath": "/home/u/a.yml"}]
        )
        self.assertEqual(found, ["C:\\repo\\a.yml", "/home/u/a.yml"])

    def test_missing_ground_truth(self) -> None:
        (self.root / GT / "raw" / "zizmor.json").unlink()
        self.assertTrue(any("--update" in e for e in self.errors()))

    def test_no_ground_truth_at_all_is_an_error(self) -> None:
        path = self.root / "evals/github-actions-review/expected/planted-issues.json"
        data = json.loads(path.read_text())
        for entry in data["fixtures"].values():
            entry.pop("ground_truth", None)
        path.write_text(json.dumps(data))
        self.assertTrue(any("nothing is checked" in e for e in self.errors()))

    def live(self, versions: dict[str, str] | None = None, edit_zizmor: bool = False, update: bool = False) -> list[str]:
        """check() in --live or --update mode, with the committed raw output
        standing in for the scanners."""
        planted = json.loads((self.root / "evals/github-actions-review/expected/planted-issues.json").read_text())
        expected = planted["scanner_versions"]

        def fake_live_run(fixture: Path) -> tuple[dict[str, str], list[Any], list[Any], list[str]]:
            gt = planted["fixtures"][fixture.relative_to(self.root).as_posix()]["ground_truth"]
            raw = (self.root / gt).parent / "raw"
            z = json.loads((raw / "zizmor.json").read_text())
            if edit_zizmor and z:
                z = z[1:]
            return versions or expected, z, json.loads((raw / "actionlint.json").read_text()), []

        with mock.patch.object(check_ground_truth, "live_run", side_effect=fake_live_run):
            report = check_ground_truth.check(self.root, live=not update, update=update)
        return [message for _, message in report.errors]

    def test_live_run_that_matches(self) -> None:
        self.assertEqual(self.live(), [])

    def test_live_run_that_differs(self) -> None:
        self.assertTrue(any("differs from a live run" in e for e in self.live(edit_zizmor=True)))

    def test_other_scanner_versions_are_an_error_and_never_written(self) -> None:
        before = {p: p.read_bytes() for p in (self.root / GT).rglob("*.json")}
        errors = self.live(versions={"zizmor": "0.0.1", "actionlint": "1.7.12"}, edit_zizmor=True, update=True)
        self.assertTrue(any("zizmor 0.0.1 is installed" in e for e in errors))
        self.assertEqual({p: p.read_bytes() for p in (self.root / GT).rglob("*.json")}, before)

    def test_unreadable_raw_entries_are_an_error(self) -> None:
        with self.assertRaises(ValueError):
            check_ground_truth.normalise([{"ident": "x", "locations": []}], [], self.root)

    def test_planted_issue_without_its_scanner(self) -> None:
        path = self.root / "evals/github-actions-review/expected/planted-issues.json"
        data = json.loads(path.read_text())
        data["fixtures"][BAD]["issues"][0]["scanners"]["zizmor"].append("made-up-rule")
        path.write_text(json.dumps(data))
        self.assertTrue(any("made-up-rule is not reported" in e for e in self.errors()))


class GenericCompareTest(unittest.TestCase):
    """ids/check_id, also_at spans and lenient controls (terraform-review)."""

    ENTRY: dict[str, Any] = {
        "issues": [
            {
                "id": "P3", "ids": ["TFR-SEC-002"], "file": "network.tf", "line": 5, "span": [4, 8],
                "also_at": [{"file": "database.tf", "line": 9, "span": [9, 9], "anchor": "publicly_accessible"}],
                "scanners": {"checkov": ["CKV_AWS_17"]},
            },
        ],
        "controls": [{"file": "network.tf", "span": [20, 30]}],
    }

    @staticmethod
    def tf(rule: str, check_id: str | None, line: int, file: str, role: str = "finding") -> dict[str, Any]:
        return {"tool": "checkov", "rule": rule, "check_id": check_id, "role": role, "file": file, "line": line, "end_line": line}

    def test_a_scanner_rule_may_be_reported_in_any_span(self) -> None:
        findings = [self.tf("CKV_AWS_17", "TFR-SEC-002", 9, "database.tf")]
        self.assertEqual(check_ground_truth.compare_with_planted(self.ENTRY, findings), [])

    def test_missing_rule_names_every_span(self) -> None:
        problems = check_ground_truth.compare_with_planted(self.ENTRY, [])
        self.assertEqual(problems, ["P3: checkov CKV_AWS_17 is not reported in network.tf:[4, 8] or database.tf:[9, 9]"])

    def test_not_raised_on_a_control_is_allowed_only_when_lenient(self) -> None:
        findings = [self.tf("CKV_AWS_17", "TFR-SEC-002", 9, "database.tf"), self.tf("CKV_AWS_382", None, 22, "network.tf", "not-raised")]
        self.assertTrue(check_ground_truth.compare_with_planted(self.ENTRY, findings))
        self.assertEqual(check_ground_truth.compare_with_planted(self.ENTRY, findings, strict_controls=False), [])

    def test_a_finding_on_a_control_is_an_error_even_when_lenient(self) -> None:
        findings = [self.tf("CKV_AWS_17", "TFR-SEC-002", 9, "database.tf"), self.tf("CKV_AWS_24", "TFR-SEC-001", 22, "network.tf")]
        problems = check_ground_truth.compare_with_planted(self.ENTRY, findings, strict_controls=False)
        self.assertEqual(problems, ["checkov CKV_AWS_24 (TFR-SEC-001) at network.tf:22 lands on control network.tf:[20, 30]"])

    def test_new_path_keys(self) -> None:
        found = check_ground_truth.absolute_paths([{"file_abs_path": "/home/u/m/main.tf", "repo_file_path": "/m/main.tf"}])
        self.assertEqual(found, ["/home/u/m/main.tf", "/m/main.tf"])


class GitCopyTest(unittest.TestCase):
    def test_terraform_folders_are_not_copied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture"
            support.write(fixture / "main.tf", "# module\n")
            support.write(fixture / ".terraform" / "providers" / "provider-binary", "x" * 10)
            repo = check_ground_truth._git_copy(fixture, Path(tmp) / "out")
            self.assertTrue((repo / "main.tf").is_file())
            self.assertFalse((repo / ".terraform").exists())


class SkillSelectionTest(unittest.TestCase):
    def test_no_planted_file_means_nothing_is_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            errors = [m for _, m in check_ground_truth.check(Path(tmp), live=False, update=False).errors]
        self.assertEqual(errors, ["no review skill has a planted-issues file, so nothing is checked"])

    def test_skill_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(REPO / "evals" / "github-actions-review", root / "evals" / "github-actions-review")
            report = check_ground_truth.check(root, live=False, update=False, skills=["github-actions-review"])
            self.assertEqual(report.errors, [])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(check_ground_truth.main(["--root", str(root), "--skill", "github-actions-review"]), 0)
            self.assertIn("0 error(s)", out.getvalue())


TF_GT = Path("evals/terraform-review/expected/ground-truth")


class TerraformCheckTest(unittest.TestCase):
    """The terraform-review adapter on a copy of the real eval folder."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(REPO / "evals" / "terraform-review", self.root / "evals" / "terraform-review")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def errors(self, live: bool = False, update: bool = False) -> list[str]:
        report = check_ground_truth.check(self.root, live=live, update=update, skills=["terraform-review"])
        return [message for _, message in report.errors]

    def test_committed_ground_truth_is_consistent(self) -> None:
        self.assertEqual(self.errors(), [])

    def test_an_edited_raw_file_is_caught(self) -> None:
        path = self.root / TF_GT / "bad-module" / "raw" / "tflint.json"
        data = json.loads(path.read_text())
        module = next(iter(data))
        data[module]["issues"] = []
        path.write_text(json.dumps(data))
        self.assertTrue(any("normalised again" in e for e in self.errors()))

    def test_a_failed_live_run_is_an_error_and_writes_nothing(self) -> None:
        before = {p: p.read_bytes() for p in (self.root / TF_GT).rglob("*.json")}
        for problem in (
            {"checkov": {"status": "failed", "error": "no JSON report"}},
            {"tflint": {"status": "ran", "version": "0.66.0", "aws_ruleset": None}},
            {"checkov": {"status": "ran", "version": "3.4.11", "parsing_errors": ["prod/x.tf"]}},
            {"tflint": {"status": "ran", "version": "0.66.0", "aws_ruleset": "0.50.0", "modules_not_followed": ["prod"]}},
        ):
            with self.subTest(problem=problem):
                report = {
                    "tools": {
                        "checkov": {"status": "ran", "version": "3.4.11"},
                        "tflint": {"status": "ran", "version": "0.66.0", "aws_ruleset": "0.50.0"},
                        **problem,
                    },
                    "unparsed": {"tflint": 0, "checkov": 0, "trivy": 0},
                    "skipped_paths": [],
                }
                with mock.patch.object(check_ground_truth.run_tf_scanners, "scan", return_value=(report, {})):
                    self.assertTrue(self.errors(live=True, update=True))
        after = {p: p.read_bytes() for p in (self.root / TF_GT).rglob("*.json")}
        self.assertEqual(before, after)

    def test_a_missing_tool_version_is_an_error(self) -> None:
        planted = self.root / "evals" / "terraform-review" / "expected" / "planted-issues.json"
        report = {
            "tools": {"checkov": {"status": "ran", "version": "3.4.11"}, "tflint": {"status": "ran", "version": "0.66.0", "aws_ruleset": "0.50.0"}},
            "unparsed": {"tflint": 0, "checkov": 0, "trivy": 0},
            "skipped_paths": [],
        }
        doc = json.loads(planted.read_text())
        doc["scanner_versions"]["trivy"] = "0.1.0"
        planted.write_text(json.dumps(doc))
        with mock.patch.object(check_ground_truth.run_tf_scanners, "scan", return_value=(report, {})):
            self.assertTrue(any("trivy 0.1.0 did not run" in e for e in self.errors(live=True)))


class TerraformMappingTest(unittest.TestCase):
    def test_every_mapped_id_is_in_the_catalogue(self) -> None:
        refs = REPO / "skills" / "terraform-review" / "references"
        catalogue = "".join(p.read_text() for p in refs.glob("checks-*.md")) + (refs / "plan-impact.md").read_text()
        rts = check_ground_truth.run_tf_scanners
        mapped = {tid for tid, _ in [*rts.CHECKOV_RULES.values(), *rts.TFLINT_RULES.values(), rts.TFLINT_DEFAULT] if tid}
        for tid in sorted(mapped):
            with self.subTest(id=tid):
                self.assertIn(f"## {tid}:", catalogue)


if __name__ == "__main__":
    unittest.main()
