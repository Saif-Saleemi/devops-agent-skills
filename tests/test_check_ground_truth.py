"""Tests for scripts/check_ground_truth.py."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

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

    def test_planted_issue_without_its_scanner(self) -> None:
        path = self.root / "evals/github-actions-review/expected/planted-issues.json"
        data = json.loads(path.read_text())
        data["fixtures"][BAD]["issues"][0]["scanners"]["zizmor"].append("made-up-rule")
        path.write_text(json.dumps(data))
        self.assertTrue(any("made-up-rule is not reported" in e for e in self.errors()))


if __name__ == "__main__":
    unittest.main()
