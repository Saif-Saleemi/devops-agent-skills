"""Tests for scripts/findings_check.py."""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from typing import Any

from . import support  # sets up the import path for the scripts
import findings_check

FIXTURE = "evals/demo/fixtures/repo"
PLANTED = "evals/demo/expected/planted.json"
WORKFLOW = """name: CI
on: pull_request_target
jobs:
  build:
    runs-on: ubuntu-24.04
    steps:
      - uses: example-org/thing@v1
      - run: echo "${{ github.event.pull_request.title }}"
      - name: Safe
        run: echo "${{ github.sha }}"
"""


def planted_document() -> dict[str, Any]:
    return {
        "id_pattern": r"^X-(?:SEC|REL)-\d{3}$",
        "known_ids": ["X-SEC-001", "X-SEC-002", "X-REL-001"],
        "severity_order": ["critical", "high", "medium", "low", "info"],
        "labels": {"found by reading": [], "confirmed by scan": ["scan"]},
        "verdicts": ["Block", "Fix first", "OK"],
        "verdict_rules": [
            {"verdict": "Block", "min_severity": "critical"},
            {"verdict": "Fix first", "min_severity": "high"},
            {"verdict": "Fix first", "min_severity": "medium", "id_prefixes": ["X-SEC-"]},
            {"verdict": "OK"},
        ],
        "fixtures": {
            FIXTURE: {
                "ground_truth": "evals/demo/expected/gt.json",
                "issues": [
                    {
                        "id": "P1", "gha_ids": ["X-SEC-001"], "severity": "high",
                        "file": "ci.yml", "line": 7, "span": [7, 7], "anchor": "example-org/thing@v1",
                        "scanners": {"scan": ["pin"]},
                    },
                    {
                        "id": "P2", "gha_ids": ["X-SEC-002"], "severity": "critical",
                        "file": "ci.yml", "line": 8, "span": [8, 8], "anchor": "pull_request.title",
                        "scanners": {"scan": ["inject"]},
                    },
                    {
                        "id": "P3", "gha_ids": ["X-REL-001"], "severity": "low",
                        "file": "ci.yml", "line": 4, "span": [4, 5], "anchor": "build:",
                    },
                ],
                "controls": [{"file": "ci.yml", "span": [9, 10], "note": "github.sha is safe"}],
            }
        },
    }


GROUND_TRUTH = {
    "findings": [
        {"tool": "scan", "rule": "pin", "gha_id": "X-SEC-001", "role": "finding", "file": "ci.yml", "line": 7, "end_line": 7},
        {"tool": "scan", "rule": "inject", "gha_id": "X-SEC-002", "role": "finding", "file": "ci.yml", "line": 8, "end_line": 8},
        {"tool": "scan", "rule": "trigger", "gha_id": "X-SEC-002", "role": "context", "file": "ci.yml", "line": 2, "end_line": 2},
    ],
    "dropped": {},
}

GOOD_REPORT = """## Review

**Verdict: Block** (rule 1: one critical finding)

Scanners: scan 1.0 ran

| ID | Severity | Location | Finding | Source |
| --- | --- | --- | --- | --- |
| X-SEC-002 | critical | `ci.yml:8` | Title in a script | confirmed by scan |
| **X-SEC-001** | High | `ci.yml:7` | Tag pin | confirmed by scan (pin) |
| X-REL-001 | low | `ci.yml:4` | No timeout | found by reading |

```markdown
| X-SEC-001 | low | `ci.yml:9` | inside a fence, not a row | found by reading |
```
"""


def table(*rows: str, verdict: str = "Block") -> str:
    head = f"**Verdict: {verdict}** (rule 1)\n\n| ID | Severity | Location | Finding | Source |\n| --- | --- | --- | --- | --- |\n"
    return head + "\n".join(rows) + "\n"


class FindingsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        support.write(self.root / FIXTURE / "ci.yml", WORKFLOW)
        support.write_json(self.root / PLANTED, planted_document())
        support.write_json(self.root / "evals/demo/expected/gt.json", GROUND_TRUTH)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_metric(self, text: str, **check: Any) -> tuple[bool, str]:
        return findings_check.run_check(self.root, FIXTURE, text, {"planted": PLANTED, **check})


class ParseReportTest(unittest.TestCase):
    def test_rows_and_verdict(self) -> None:
        report = findings_check.parse_report(GOOD_REPORT, r"^X-")
        self.assertEqual(report.verdict, "Block")
        self.assertEqual([r.id for r in report.rows], ["X-SEC-002", "X-SEC-001", "X-REL-001"])
        self.assertEqual(report.rows[1].severity, "high")
        self.assertEqual(report.rows[1].label, "confirmed by scan")  # parenthetical dropped
        self.assertFalse(report.no_findings)

    def test_locations(self) -> None:
        parse = findings_check.parse_locations
        self.assertEqual(parse("`a/b.yml:3, 9`"), [("a/b.yml", 3), ("a/b.yml", 9)])
        self.assertEqual(parse("`a.yml:3`, `c.yaml:5`"), [("a.yml", 3), ("c.yaml", 5)])
        self.assertEqual(parse(".github/workflows/x.yml:12-15"), [(".github/workflows/x.yml", 12)])
        self.assertEqual(parse("no location here"), [])

    def test_verdict_needs_the_colon(self) -> None:
        text = "The verdict covers only what was reviewed.\n\nVerdict: **Fix first** (rule 2)\n"
        self.assertEqual(findings_check.parse_report(text, r"^X-").verdict, "Fix first")

    def test_no_findings_and_comments(self) -> None:
        text = "**Verdict: OK** (rule 4)\n\n<!--\n| X-SEC-001 | low | `ci.yml:1` | hidden | found by reading |\n-->\nNo findings.\n"
        report = findings_check.parse_report(text, r"^X-")
        self.assertTrue(report.no_findings)
        self.assertEqual(report.rows, [])

    def test_rows_without_header_use_template_order(self) -> None:
        text = "| X-SEC-001 | high | `ci.yml:7` | tag | found by reading |\n"
        rows = findings_check.parse_report(text, r"^X-").rows
        self.assertEqual((rows[0].id, rows[0].locations), ("X-SEC-001", [("ci.yml", 7)]))

    def test_tables_that_list_no_findings_are_ignored(self) -> None:
        text = (
            "**Verdict: OK** (rule 4)\n\nNo findings.\n\n### Scanner findings not raised\n\n"
            "| ID | Severity | Location | Finding | Source |\n| --- | --- | --- | --- | --- |\n"
            "| X-SEC-001 | low | `ci.yml:9` | not raised | confirmed by scan |\n\n"
            "| ID | Tool | Rule | Location | Reason |\n| --- | --- | --- | --- | --- |\n"
            "| X-SEC-002 | scan | r | `ci.yml:10` | not a finding |\n"
        )
        report = findings_check.parse_report(text, r"^X-")
        self.assertEqual(report.rows, [])
        self.assertTrue(report.no_findings)

    def test_columns_follow_the_header(self) -> None:
        text = (
            "| # | Source | ID | Location | Severity | Finding |\n| --- | --- | --- | --- | --- | --- |\n"
            "| 1 | found by reading | X-SEC-001 | `ci.yml:7` | high | tag |\n"
        )
        (row,) = findings_check.parse_report(text, r"^X-").rows
        self.assertEqual((row.id, row.severity, row.locations, row.label), ("X-SEC-001", "high", [("ci.yml", 7)], "found by reading"))

    def test_a_later_heading_ends_the_not_raised_section(self) -> None:
        text = (
            "### Scanner findings not raised\n\n"
            "| ID | Severity | Location | Finding | Source |\n| --- | --- | --- | --- | --- |\n"
            "| X-SEC-001 | low | `ci.yml:9` | not raised | confirmed by scan |\n\n"
            "### Findings\n\n"
            "| ID | Severity | Location | Finding | Source |\n| --- | --- | --- | --- | --- |\n"
            "| X-SEC-001 | high | `ci.yml:7` | tag | found by reading |\n"
        )
        rows = findings_check.parse_report(text, r"^X-").rows
        self.assertEqual([(r.id, r.severity) for r in rows], [("X-SEC-001", "high")])

    def test_dot_slash_locations_are_the_same_file(self) -> None:
        self.assertEqual(findings_check.parse_locations("`./ci.yml:9`"), [("ci.yml", 9)])

    def test_other_tables_are_ignored(self) -> None:
        text = "| Severity | Count |\n| --- | --- |\n| high | 2 |\n"
        self.assertEqual(findings_check.parse_report(text, r"^X-").rows, [])


class VerdictForTest(unittest.TestCase):
    def test_first_matching_rule_wins(self) -> None:
        doc = planted_document()
        rules, order = doc["verdict_rules"], doc["severity_order"]

        def row(rid: str, sev: str) -> findings_check.Row:
            return findings_check.Row(rid, sev, [("ci.yml", 1)], "found by reading", "")

        self.assertEqual(findings_check.verdict_for([], rules, order), "OK")
        self.assertEqual(findings_check.verdict_for([row("X-REL-001", "medium")], rules, order), "OK")
        self.assertEqual(findings_check.verdict_for([row("X-SEC-001", "medium")], rules, order), "Fix first")
        self.assertEqual(findings_check.verdict_for([row("X-REL-001", "high")], rules, order), "Fix first")
        self.assertEqual(
            findings_check.verdict_for([row("X-REL-001", "low"), row("X-SEC-002", "critical")], rules, order), "Block"
        )


class ValidatePlantedTest(FindingsTestCase):
    def problems(self, doc: dict[str, Any]) -> list[str]:
        return findings_check.validate_planted(doc, self.root)

    def test_valid(self) -> None:
        self.assertEqual(self.problems(planted_document()), [])

    def test_missing_and_unknown_keys(self) -> None:
        doc = planted_document()
        del doc["labels"]
        doc["extra"] = 1
        self.assertEqual(self.problems(doc), ["unknown key 'extra'", "missing key 'labels'"])

    def test_anchor_must_sit_in_span(self) -> None:
        doc = planted_document()
        doc["fixtures"][FIXTURE]["issues"][0]["span"] = [8, 8]
        doc["fixtures"][FIXTURE]["issues"][0]["line"] = 8
        self.assertTrue(any("anchor" in p for p in self.problems(doc)))

    def test_span_and_line_rules(self) -> None:
        doc = planted_document()
        doc["fixtures"][FIXTURE]["issues"][0]["span"] = [7, 99]
        self.assertTrue(any("span must be" in p for p in self.problems(doc)))
        doc = planted_document()
        doc["fixtures"][FIXTURE]["issues"][0]["line"] = 3
        self.assertTrue(any("span must be" in p for p in self.problems(doc)))

    def test_ids_files_and_rules(self) -> None:
        doc = planted_document()
        issue = doc["fixtures"][FIXTURE]["issues"][0]
        issue["gha_ids"] = ["X-SEC-999"]
        issue["file"] = "../ci.yml"
        doc["verdict_rules"] = doc["verdict_rules"][:2]
        problems = self.problems(doc)
        self.assertTrue(any("gha_ids" in p for p in problems))
        self.assertTrue(any("not a file in the fixture" in p for p in problems))
        self.assertTrue(any("last verdict rule" in p for p in problems))

    def test_controls_and_ground_truth(self) -> None:
        doc = planted_document()
        entry = doc["fixtures"][FIXTURE]
        entry["ground_truth"] = "evals/demo/expected/missing.json"
        entry["controls"][0]["expected_scanner"] = [{"tool": "scan"}]
        problems = self.problems(doc)
        self.assertTrue(any("ground_truth" in p for p in problems))
        self.assertTrue(any("expected_scanner" in p for p in problems))

    def test_issue_and_control_spans_must_not_overlap(self) -> None:
        doc = planted_document()
        doc["fixtures"][FIXTURE]["controls"][0]["span"] = [8, 9]
        self.assertTrue(any("overlaps issue 'P2'" in p for p in self.problems(doc)))

    def test_duplicate_ids_and_unknown_severities(self) -> None:
        doc = planted_document()
        issues = doc["fixtures"][FIXTURE]["issues"]
        issues[1]["id"] = "P1"
        issues[2]["severity"] = "severe"
        doc["verdict_rules"][1]["min_severity"] = "huge"
        problems = " | ".join(self.problems(doc))
        for part in ("issues[1]: id must be a unique string", "issues[2]: severity", "verdict_rules[1].min_severity"):
            self.assertIn(part, problems)

    def test_verdict_rule_order(self) -> None:
        doc = planted_document()
        del doc["verdict_rules"][1]["min_severity"]  # would always match, hiding rules 2 and 3
        doc["verdict_rules"][3]["id_prefixes"] = ["X-SEC-"]
        problems = " | ".join(self.problems(doc))
        self.assertIn("verdict_rules[1] has no min_severity", problems)
        self.assertIn("no min_severity or id_prefixes", problems)

    def test_fixture_keys_and_files_must_be_canonical(self) -> None:
        doc = planted_document()
        doc["fixtures"]["./" + FIXTURE] = doc["fixtures"].pop(FIXTURE)
        self.assertTrue(any("canonical" in p for p in self.problems(doc)))
        doc = planted_document()
        doc["fixtures"][FIXTURE]["issues"][0]["file"] = "./ci.yml"
        self.assertTrue(any("not a file in the fixture" in p for p in self.problems(doc)))

    def test_invalid_labels_are_reported_not_used(self) -> None:
        for labels in ({"found by reading": 5}, {"confirmed by scan": "scan"}):
            with self.subTest(labels=labels):
                doc = planted_document()
                doc["labels"] = labels
                self.assertEqual(self.problems(doc), ["labels must map lower-case label text to a list of tool names"])

    def test_issue_scanners_must_be_tools_a_label_names(self) -> None:
        doc = planted_document()
        doc["fixtures"][FIXTURE]["issues"][0]["scanners"] = {"scna": ["pin"]}
        self.assertTrue(any("no label mentions" in p for p in self.problems(doc)))

    def test_check_problems(self) -> None:
        doc = planted_document()
        doc["fixtures"]["evals/demo/fixtures/empty"] = {"issues": [], "controls": []}
        cp = findings_check.check_problems
        self.assertEqual(cp({"metric": "recall"}, doc, FIXTURE), [])
        self.assertTrue(cp({"metric": "recall"}, doc, "evals/demo/fixtures/empty"))
        self.assertTrue(cp({"metric": "critical_recall"}, doc, "evals/demo/fixtures/empty"))
        self.assertTrue(cp({"metric": "recall"}, doc, "evals/demo/fixtures/other"))
        self.assertTrue(cp({"metric": "issues_found", "issues": ["P9"]}, doc, FIXTURE))
        self.assertTrue(cp({"metric": "verdict", "verdict": "Maybe"}, doc, FIXTURE))
        self.assertTrue(cp({"metric": "labels", "scanners": ["scan"]}, doc, "evals/demo/fixtures/empty"))
        self.assertTrue(cp({"metric": "labels", "scanners": ["scna"]}, doc, FIXTURE))
        self.assertTrue(cp({"metric": "control_false_positives"}, doc, "evals/demo/fixtures/empty"))
        self.assertEqual(cp({"metric": "control_false_positives"}, doc, FIXTURE), [])


class MetricTest(FindingsTestCase):
    def test_good_report_passes_everything(self) -> None:
        for check in (
            {"metric": "format"},
            {"metric": "recall", "min": 0.9},
            {"metric": "critical_recall"},
            {"metric": "issues_found", "issues": ["P1", "P3"]},
            {"metric": "control_false_positives", "max": 0},
            {"metric": "verdict", "verdict": "Block"},
            {"metric": "labels", "scanners": ["scan"], "min": 0.9},
        ):
            ok, evidence = self.run_metric(GOOD_REPORT, **check)
            self.assertTrue(ok, f"{check}: {evidence}")

    def test_prose_reply_fails_instead_of_passing_vacuously(self) -> None:
        for check in ({"metric": "control_false_positives"}, {"metric": "labels", "scanners": []}, {"metric": "format"}):
            ok, evidence = self.run_metric("The workflow at ci.yml line 8 is unsafe.", **check)
            self.assertFalse(ok)
            self.assertIn("no findings table", evidence)

    def test_no_findings_line(self) -> None:
        text = "**Verdict: OK** (rule 4)\n\nNo findings.\n"
        self.assertTrue(self.run_metric(text, metric="control_false_positives")[0])
        self.assertTrue(self.run_metric(text, metric="format")[0])
        self.assertTrue(self.run_metric(text, metric="verdict", verdict="OK")[0])
        self.assertFalse(self.run_metric(text, metric="recall")[0])

    def test_recall_needs_id_and_span(self) -> None:
        wrong_id = table("| X-REL-001 | high | `ci.yml:7` | x | found by reading |")
        self.assertFalse(self.run_metric(wrong_id, metric="issues_found", issues=["P1"])[0])
        outside = table("| X-SEC-001 | high | `ci.yml:6` | x | found by reading |")
        self.assertFalse(self.run_metric(outside, metric="issues_found", issues=["P1"])[0])
        ok, evidence = self.run_metric(outside, metric="recall")
        self.assertFalse(ok)
        self.assertIn("X-SEC-001 ci.yml:6", evidence)  # unplanned line shown to the grader

    def test_critical_recall_needs_the_top_severity(self) -> None:
        text = table("| X-SEC-002 | high | `ci.yml:8` | x | found by reading |")
        self.assertTrue(self.run_metric(text, metric="issues_found", issues=["P2"])[0])
        self.assertFalse(self.run_metric(text, metric="critical_recall")[0])

    def test_dot_slash_control_hit_is_counted(self) -> None:
        text = table("| X-SEC-001 | high | `./ci.yml:10` | x | found by reading |")
        self.assertFalse(self.run_metric(text, metric="control_false_positives", max=0)[0])

    def test_control_lines_count(self) -> None:
        text = table("| X-SEC-001 | high | `ci.yml:7, 10` | x | found by reading |")
        ok, evidence = self.run_metric(text, metric="control_false_positives", max=0)
        self.assertFalse(ok)
        self.assertIn("ci.yml:10", evidence)

    def test_verdict_must_match_rules(self) -> None:
        text = table("| X-REL-001 | low | `ci.yml:4` | x | found by reading |", verdict="Block")
        ok, evidence = self.run_metric(text, metric="verdict", verdict="Block")
        self.assertFalse(ok)
        self.assertIn("give 'OK'", evidence)

    def test_verdict_must_equal_the_expected_one(self) -> None:
        # Consistent with its own rows, but the rows under-rate everything.
        text = table("| X-SEC-001 | low | `ci.yml:7` | x | found by reading |", verdict="OK")
        ok, evidence = self.run_metric(text, metric="verdict", verdict="Block")
        self.assertFalse(ok)
        self.assertIn("expected 'Block'", evidence)

    def test_table_and_no_findings_line_fail_format(self) -> None:
        text = table("| X-SEC-001 | high | `ci.yml:7` | x | found by reading |") + "\nNo findings.\n"
        ok, evidence = self.run_metric(text, metric="format")
        self.assertFalse(ok)
        self.assertIn("both a findings table and 'No findings.'", evidence)

    def test_unknown_metric_fails(self) -> None:
        self.assertEqual(self.run_metric(GOOD_REPORT, metric="precision"), (False, "unknown metric 'precision'"))

    def test_format_problems(self) -> None:
        text = table(
            "| X-SEC-999 | severe | `ci.yml:99` | x | guessed |",
            "| X-SEC-001 | high | `missing.yml:1` | x | found by reading |",
        )
        ok, evidence = self.run_metric(text, metric="format")
        self.assertFalse(ok)
        for part in ("unknown ID", "severity 'severe'", "label 'guessed'", "outside the file", "missing.yml is not a file"):
            self.assertIn(part, evidence)

    def test_label_claims_must_be_backed(self) -> None:
        unbacked = table("| X-REL-001 | low | `ci.yml:4` | x | confirmed by scan |")
        ok, evidence = self.run_metric(unbacked, metric="labels", scanners=["scan"], min=0.0)
        self.assertFalse(ok)
        self.assertIn("reported no X-REL-001 there", evidence)
        not_run = table("| X-SEC-001 | high | `ci.yml:7` | x | confirmed by scan |")
        ok, evidence = self.run_metric(not_run, metric="labels", scanners=[])
        self.assertFalse(ok)
        self.assertIn("did not run", evidence)

    def test_unknown_label_fails_labels(self) -> None:
        text = table("| X-SEC-001 | high | `ci.yml:7` | x | spotted by scan |")
        ok, evidence = self.run_metric(text, metric="labels", scanners=["scan"], min=0.0)
        self.assertFalse(ok)
        self.assertIn("unknown label", evidence)

    def test_a_label_needs_its_tool_file_and_role(self) -> None:
        doc = planted_document()
        doc["labels"]["confirmed by scan and lint"] = ["scan", "lint"]
        support.write_json(self.root / PLANTED, doc)
        both = table("| X-SEC-001 | high | `ci.yml:7` | x | confirmed by scan and lint |")
        ok, evidence = self.run_metric(both, metric="labels", scanners=["scan", "lint"], min=0.0)
        self.assertFalse(ok)  # only scan reported it
        self.assertIn("claims lint", evidence)
        for change in ({"file": "other.yml"}, {"role": "not-raised"}):
            with self.subTest(change=change):
                gt = copy.deepcopy(GROUND_TRUTH)
                gt["findings"][0].update(change)
                support.write_json(self.root / "evals/demo/expected/gt.json", gt)
                text = table("| X-SEC-001 | high | `ci.yml:7` | x | confirmed by scan |")
                self.assertFalse(self.run_metric(text, metric="labels", scanners=["scan"], min=0.0)[0])

    def test_labels_fail_when_no_scanner_flagged_issue_was_found(self) -> None:
        # 0 of 0 is not a pass when the scanners flagged planted issues.
        for text in ("**Verdict: OK** (rule 4)\n\nNo findings.\n", table("| X-REL-001 | low | `ci.yml:4` | x | found by reading |", verdict="OK")):
            with self.subTest(text=text[:30]):
                ok, evidence = self.run_metric(text, metric="labels", scanners=["scan"], min=0.9)
                self.assertFalse(ok, evidence)
        # Without scanners there is nothing they could confirm.
        self.assertTrue(self.run_metric("**Verdict: OK** (rule 4)\n\nNo findings.\n", metric="labels", scanners=[])[0])

    def test_context_findings_back_a_row_anywhere_in_the_file(self) -> None:
        doc = planted_document()
        gt = copy.deepcopy(GROUND_TRUTH)
        gt["findings"] = [f for f in gt["findings"] if f["role"] == "context"]
        support.write_json(self.root / "evals/demo/expected/gt.json", gt)
        support.write_json(self.root / PLANTED, doc)
        text = table("| X-SEC-002 | critical | `ci.yml:8` | x | confirmed by scan |")
        self.assertTrue(self.run_metric(text, metric="labels", scanners=["scan"], min=0.0)[0])

    def test_label_coverage(self) -> None:
        text = table(
            "| X-SEC-002 | critical | `ci.yml:8` | x | found by reading |",
            "| X-SEC-001 | high | `ci.yml:7` | x | found by reading |",
        )
        ok, evidence = self.run_metric(text, metric="labels", scanners=["scan"], min=0.9)
        self.assertFalse(ok)
        self.assertIn("0/2", evidence)
        self.assertTrue(self.run_metric(text, metric="labels", scanners=["scan"], min=0.0)[0])


if __name__ == "__main__":
    unittest.main()
