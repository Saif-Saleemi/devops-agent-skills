"""Tests for scripts/grade_evals.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from . import support  # sets up the import path for the scripts
import check_evals
import grade_evals

ADR = """---
status: accepted
date: "2026-01-02"
---

# Use a thing

Supersedes [ADR-0001](0001-old.md).

## Considered Options

- First
- Second
  - a nested detail, not an option
1. Third

## Pros and Cons of the Options

### First

```markdown
## Not a heading, inside a fence
```

### Second

#### Detail

## More Information
"""


class ParsingTest(unittest.TestCase):
    def test_front_matter(self) -> None:
        self.assertEqual(
            grade_evals.parse_front_matter(ADR), {"status": "accepted", "date": "2026-01-02"}
        )
        self.assertIsNone(grade_evals.parse_front_matter("# No front matter\n"))
        self.assertIsNone(grade_evals.parse_front_matter("---\nstatus: open\n"))

    def test_headings_skip_code_fences(self) -> None:
        titles = [title for _, title, _ in grade_evals.headings(ADR)]
        self.assertNotIn("Not a heading, inside a fence", titles)
        self.assertIn("Pros and Cons of the Options", titles)

    def test_section_lines(self) -> None:
        found = grade_evals.section_lines(ADR, "considered options")
        assert found is not None
        level, body = found
        self.assertEqual(level, 2)
        self.assertIn("- First", body)
        self.assertNotIn("## Pros and Cons of the Options", body)
        self.assertIsNone(grade_evals.section_lines(ADR, "Missing Section"))


class RunFixture(unittest.TestCase):
    """A repo with one eval and a run folder whose repo/ the test edits."""

    expectations = [
        "One ADR is added",
        "Nothing else changes",
        "Front matter is right",
        "Sections are present",
        "Options are listed",
        "It links the old ADR",
        "The reply has no draft",
        "The reply is helpful",
    ]

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        support.make_skill(self.root)
        fixture = self.root / "evals" / "demo" / "fixtures" / "repo"
        support.write(fixture / "docs" / "adr" / "0001-old.md", "---\nstatus: accepted\n---\n\n# Old\n")
        support.write_json(
            self.root / "evals" / "demo" / "evals.json",
            {
                "skill_name": "demo",
                "evals": [
                    {
                        "id": 7,
                        "prompt": "Write the ADR",
                        "expected_output": "An ADR",
                        "files": ["evals/demo/fixtures/repo"],
                        "expectations": self.expectations,
                    }
                ],
            },
        )
        checks: list[dict[str, Any]] = [
            {"expectation": 0, "type": "added_files", "pattern": r"^docs/adr/0002-[a-z-]+\.md$", "count": 1},
            {"expectation": 1, "type": "unchanged"},
            {"expectation": 2, "type": "front_matter", "equals": {"status": "accepted"}, "matches": {"date": r"^\d{4}-\d{2}-\d{2}$"}},
            {"expectation": 3, "type": "headings", "required": ["Considered Options", "More Information"]},
            {"expectation": 4, "type": "section_items", "section": "Considered Options", "bullets": 3},
            {"expectation": 4, "type": "section_items", "section": "Pros and Cons of the Options", "subheadings": 2},
            {"expectation": 5, "type": "regex", "target": "added", "pattern": r"Supersedes \[ADR-0001\]\(0001-old\.md\)", "present": True},
            {"expectation": 6, "type": "regex", "target": "response", "pattern": r"(?m)^## Considered Options", "present": False},
        ]
        support.write_json(
            self.root / "evals" / "demo" / "expected" / "checks.json",
            {"evals": [{"id": 7, "name": "write-adr", "fixture": "evals/demo/fixtures/repo", "checks": checks}]},
        )
        eval_dir = self.root / "iteration-1" / "eval-7-write-adr"
        support.write_json(eval_dir / "eval_metadata.json", {"eval_id": 7, "eval_name": "write-adr"})
        self.run_dir = eval_dir / "with_skill" / "run-1"
        shutil.copytree(fixture, self.run_dir / "repo")
        (self.run_dir / "repo" / ".git").mkdir()
        support.write(self.run_dir / "repo" / ".git" / "HEAD", "ref: refs/heads/main\n")
        support.write(self.run_dir / "outputs" / "response.md", "I wrote docs/adr/0002-use-a-thing.md.\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def add_adr(self, text: str = ADR, name: str = "0002-use-a-thing.md") -> None:
        support.write(self.run_dir / "repo" / "docs" / "adr" / name, text)

    def check(self) -> dict[str, Any]:
        return grade_evals.check_run(self.root, "demo", 7, self.run_dir)

    def results(self) -> dict[str, bool]:
        return {item["text"]: item["passed"] for item in self.check()["scripted"]}


class CheckRunTest(RunFixture):
    def test_good_run_passes_every_scripted_check(self) -> None:
        self.add_adr()
        data = self.check()
        self.assertTrue(all(item["passed"] for item in data["scripted"]), data["scripted"])
        self.assertEqual([j["text"] for j in data["judge"]], ["The reply is helpful"])
        outputs = self.run_dir / "outputs"
        self.assertTrue((outputs / "0002-use-a-thing.md").is_file())
        self.assertEqual((outputs / "changes.txt").read_text(), "A docs/adr/0002-use-a-thing.md\n")
        self.assertTrue((self.run_dir / "scripted.json").is_file())

    def test_editing_an_existing_adr_fails_unchanged(self) -> None:
        self.add_adr()
        support.write(self.run_dir / "repo" / "docs" / "adr" / "0001-old.md", "---\nstatus: superseded\n---\n")
        results = self.results()
        self.assertFalse(results["Nothing else changes"])
        self.assertTrue(results["One ADR is added"])
        self.assertIn("M docs/adr/0001-old.md", (self.run_dir / "outputs" / "changes.txt").read_text())

    def test_no_new_file_fails_document_checks(self) -> None:
        results = self.results()
        self.assertFalse(results["One ADR is added"])
        self.assertFalse(results["Front matter is right"])
        self.assertTrue(results["Nothing else changes"])

    def test_wrong_counts_and_values(self) -> None:
        text = ADR.replace("status: accepted", "status: proposed").replace("1. Third\n", "")
        self.add_adr(text)
        results = self.results()
        self.assertFalse(results["Front matter is right"])
        self.assertFalse(results["Options are listed"])

    def test_bad_filename_and_draft_in_reply(self) -> None:
        self.add_adr(name="0002_Use_A_Thing.md")
        support.write(self.run_dir / "outputs" / "response.md", "Draft:\n\n## Considered Options\n")
        results = self.results()
        self.assertFalse(results["One ADR is added"])
        self.assertFalse(results["The reply has no draft"])

    def test_missing_response(self) -> None:
        (self.run_dir / "outputs" / "response.md").unlink()
        self.add_adr()
        data = self.check()
        draft = next(i for i in data["scripted"] if i["text"] == "The reply has no draft")
        self.assertFalse(draft["passed"])
        self.assertIn("response.md is missing", draft["evidence"])

    def test_unknown_eval(self) -> None:
        with self.assertRaisesRegex(grade_evals.GradeError, "eval 99 is not in"):
            grade_evals.check_run(self.root, "demo", 99, self.run_dir)

    def test_deleted_file_fails_unchanged(self) -> None:
        self.add_adr()
        (self.run_dir / "repo" / "docs" / "adr" / "0001-old.md").unlink()
        self.assertFalse(self.results()["Nothing else changes"])
        self.assertIn("D docs/adr/0001-old.md", (self.run_dir / "outputs" / "changes.txt").read_text())

    def test_document_check_failure_branches(self) -> None:
        cases = [
            (ADR.replace("## More Information\n", ""), "Sections are present", "missing headings"),
            (ADR.replace("## Pros and Cons of the Options", "## Trade-offs"), "Options are listed", "no section"),
            (ADR.replace("### Second\n", ""), "Options are listed", "expected 2 subheadings"),
            (ADR.replace('date: "2026-01-02"', 'date: "02/01/2026"'), "Front matter is right", "expected to match"),
            (ADR.replace('date: "2026-01-02"\n', ""), "Front matter is right", "date is None"),
            (ADR.split("---\n", 2)[2], "Front matter is right", "no readable front matter"),
        ]
        for text, expectation, evidence in cases:
            with self.subTest(evidence=evidence):
                for path in (self.run_dir / "repo" / "docs" / "adr").glob("0002-*"):
                    path.unlink()
                self.add_adr(text)
                item = next(i for i in self.check()["scripted"] if i["text"] == expectation)
                self.assertFalse(item["passed"])
                self.assertIn(evidence, item["evidence"])

    def test_two_added_files_and_the_file_filter(self) -> None:
        self.add_adr()
        self.add_adr(name="0003-use-another-thing.md")
        item = next(i for i in self.check()["scripted"] if i["text"] == "Sections are present")
        self.assertFalse(item["passed"])
        self.assertIn("found 2", item["evidence"])
        fixture = self.root / "evals" / "demo" / "fixtures" / "repo"
        changes = grade_evals.diff_trees(fixture, self.run_dir / "repo")
        ctx = grade_evals.RunContext(self.run_dir, changes, None, self.root, "evals/demo/fixtures/repo")
        ok, _ = grade_evals.run_check(
            ctx, {"expectation": 3, "type": "headings", "required": ["Considered Options"], "file": "0002-"}
        )
        self.assertTrue(ok)

    def test_symbolic_links_are_recorded_not_followed(self) -> None:
        # A run that links to a file outside its folder must not make the
        # grader read it, copy it into outputs/ or grade it as the ADR.
        secret = self.root / "outside-secret.txt"
        support.write(secret, "not for the grader\n")
        link = self.run_dir / "repo" / "docs" / "adr" / "0002-use-a-thing.md"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(secret)
        fixture = self.root / "evals" / "demo" / "fixtures" / "repo"
        changes = grade_evals.diff_trees(fixture, self.run_dir / "repo")
        self.assertEqual(changes.added, ["docs/adr/0002-use-a-thing.md"])
        recorded = grade_evals._tree(self.run_dir / "repo")["docs/adr/0002-use-a-thing.md"]  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(recorded, grade_evals.SYMLINK_MARK + str(secret).encode())
        data = self.check()
        copied = (self.run_dir / "outputs" / "0002-use-a-thing.md").read_bytes()
        self.assertTrue(copied.startswith(grade_evals.SYMLINK_MARK))
        self.assertNotIn(b"not for the grader", copied)
        self.assertFalse((self.run_dir / "outputs" / "0002-use-a-thing.md").is_symlink())
        evidence = " ".join(item["evidence"] for item in data["scripted"])
        self.assertIn("a symbolic link, not read", evidence)
        self.assertNotIn("not for the grader", json.dumps(data))

    def test_a_link_planted_in_outputs_is_not_written_through(self) -> None:
        # The run writes outputs/ as well: a link it leaves at a name the
        # grader copies to, or at changes.txt, must not redirect the write.
        victim = self.root / "victim.txt"
        support.write(victim, "keep me\n")
        self.add_adr()
        (self.run_dir / "outputs" / "0002-use-a-thing.md").symlink_to(victim)
        (self.run_dir / "outputs" / "changes.txt").symlink_to(victim)
        self.check()
        self.assertEqual(victim.read_text(), "keep me\n")
        copied = self.run_dir / "outputs" / "0002-use-a-thing.md"
        self.assertFalse(copied.is_symlink())
        self.assertEqual(copied.read_text(), ADR)
        self.assertFalse((self.run_dir / "outputs" / "changes.txt").is_symlink())

    def test_linked_run_folders_and_replies_are_refused(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        support.write(elsewhere / "secret.md", "not for the grader\n")
        reply = self.run_dir / "outputs" / "response.md"
        reply.unlink()
        reply.symlink_to(elsewhere / "secret.md")
        with self.assertRaisesRegex(grade_evals.GradeError, "response.md is a link"):
            self.check()
        reply.unlink()
        os.link(elsewhere / "secret.md", reply)  # a hard link is refused too
        with self.assertRaisesRegex(grade_evals.GradeError, "response.md is a link"):
            self.check()
        reply.unlink()
        shutil.move(str(self.run_dir / "outputs"), str(self.root / "real-outputs"))
        (self.run_dir / "outputs").symlink_to(self.root / "real-outputs", target_is_directory=True)
        with self.assertRaisesRegex(grade_evals.GradeError, "outputs is a link"):
            self.check()
        (self.run_dir / "outputs").unlink()
        shutil.move(str(self.root / "real-outputs"), str(self.run_dir / "outputs"))
        shutil.move(str(self.run_dir / "repo"), str(self.root / "real-repo"))
        (self.run_dir / "repo").symlink_to(self.root / "real-repo", target_is_directory=True)
        with self.assertRaisesRegex(grade_evals.GradeError, "repo is a link"):
            self.check()

    def test_hard_links_are_recorded_not_read(self) -> None:
        outside = self.root / "outside-key.txt"
        support.write(outside, "not for the grader\n")
        target = self.run_dir / "repo" / "docs" / "adr" / "0002-use-a-thing.md"
        os.link(outside, target)
        data = self.check()
        copied = (self.run_dir / "outputs" / "0002-use-a-thing.md").read_bytes()
        self.assertTrue(copied.startswith(grade_evals.HARDLINK_MARK))
        self.assertNotIn("not for the grader", json.dumps(data))
        evidence = " ".join(item["evidence"] for item in data["scripted"])
        self.assertIn("a hard-linked file, not read", evidence)

    def test_a_planted_judge_link_is_removed_and_refused_by_merge(self) -> None:
        victim = self.root / "victim.json"
        support.write(victim, "{}\n")
        self.add_adr()
        for plant in (lambda: (self.run_dir / "judge.json").symlink_to(victim),
                      lambda: os.link(victim, self.run_dir / "judge.json")):
            plant()
            self.check()
            self.assertFalse((self.run_dir / "judge.json").exists())
            plant()
            with self.assertRaisesRegex(grade_evals.GradeError, "judge.json is a link"):
                grade_evals.merge_run(self.root, "demo", 7, self.run_dir)
            (self.run_dir / "judge.json").unlink()
        self.assertEqual(victim.read_text(), "{}\n")

    def test_merge_refuses_links_at_its_own_files(self) -> None:
        victim = self.root / "victim.json"
        support.write(victim, "{}\n")
        self.add_adr()
        for name in ("scripted.json", "grading.json"):
            with self.subTest(name):
                self.check()
                target = self.run_dir / name
                saved = target.read_bytes() if target.exists() else None
                target.unlink(missing_ok=True)
                target.symlink_to(victim)
                with self.assertRaisesRegex(grade_evals.GradeError, f"{name} is a link"):
                    grade_evals.merge_run(self.root, "demo", 7, self.run_dir)
                target.unlink()
                if saved is not None:
                    target.write_bytes(saved)
        self.assertEqual(victim.read_text(), "{}\n")

    def test_a_hard_link_in_the_trusted_fixture_is_read_as_it_is(self) -> None:
        fixture = self.root / "evals" / "demo" / "fixtures" / "repo"
        os.link(fixture / "docs" / "adr" / "0001-old.md", self.root / "second-name.md")
        self.add_adr()
        self.assertTrue(self.results()["Nothing else changes"])

    def test_repo_files_never_replace_the_reply(self) -> None:
        self.add_adr()
        support.write(self.run_dir / "repo" / "response.md", "## Considered Options\n")
        support.write(self.run_dir / "repo" / "changes.txt", "fake\n")
        data = self.check()
        outputs = self.run_dir / "outputs"
        self.assertEqual((outputs / "response.md").read_text(), "I wrote docs/adr/0002-use-a-thing.md.\n")
        self.assertEqual((outputs / "repo__response.md").read_text(), "## Considered Options\n")
        self.assertTrue((outputs / "repo__changes.txt").is_file())
        self.assertNotEqual((outputs / "changes.txt").read_text(), "fake\n")
        draft = next(i for i in data["scripted"] if i["text"] == "The reply has no draft")
        self.assertTrue(draft["passed"])

    def test_run_folder_must_belong_to_the_eval(self) -> None:
        support.write_json(self.run_dir.parent.parent / "eval_metadata.json", {"eval_id": 3})
        with self.assertRaisesRegex(grade_evals.GradeError, "belongs to eval 3, not eval 7"):
            self.check()

    def test_invalid_definitions_and_missing_fixture(self) -> None:
        checks = self.root / "evals" / "demo" / "expected" / "checks.json"
        original = checks.read_text()
        data = json.loads(original)
        data["evals"][0]["checks"][0]["expectation"] = 99
        support.write_json(checks, data)
        with self.assertRaisesRegex(grade_evals.GradeError, "eval definitions are invalid"):
            self.check()
        checks.write_text(original)
        shutil.rmtree(self.root / "evals" / "demo" / "fixtures" / "repo")
        with self.assertRaisesRegex(grade_evals.GradeError, "does not exist"):
            self.check()


    def test_prose_only_counts_what_a_reader_sees(self) -> None:
        text = ADR.replace("## More Information\n", "<!--\n## More Information\n-->\n").replace(
            "1. Third\n", "```text\n- Third\n```\n"
        )
        self.add_adr(text)
        results = {i["text"]: i for i in self.check()["scripted"]}
        self.assertFalse(results["Sections are present"]["passed"])
        self.assertIn("missing headings ['More Information']", results["Sections are present"]["evidence"])
        self.assertFalse(results["Options are listed"]["passed"])
        self.assertIn("2 top-level list items", results["Options are listed"]["evidence"])

    def test_front_matter_needs_key_space_value(self) -> None:
        self.assertEqual(grade_evals.parse_front_matter("---\nstatus:accepted\n---\n"), {})
        self.assertIsNone(grade_evals.parse_front_matter("---\nstatus: a\nstatus: b\n---\n"))

    def test_failed_check_removes_old_results(self) -> None:
        self.add_adr()
        self.check()
        (self.run_dir / "outputs" / "response.md").write_bytes(b"caf\xe9\n")
        with self.assertRaisesRegex(grade_evals.GradeError, "response.md: not UTF-8"):
            self.check()
        self.assertFalse((self.run_dir / "scripted.json").exists())


class ReplySectionTest(unittest.TestCase):
    """regex with a section, and headings and facts checks on the reply."""

    REPLY = "# Report\n\n## Causes\n\nA release.\n\n## Owners\n\nMira\n"

    def run_check(self, reply: str | None, **check: Any) -> tuple[bool, str]:
        ctx = grade_evals.RunContext(Path("."), grade_evals.Changes([], [], []), reply, Path("."), "x")
        return grade_evals.run_check(ctx, check)

    def test_regex_reads_only_its_section(self) -> None:
        name = {"type": "regex", "target": "response", "pattern": r"\bMira\b"}
        self.assertTrue(self.run_check(self.REPLY, **name, section="Causes", present=False)[0])
        self.assertTrue(self.run_check(self.REPLY, **name, section="owners", present=True)[0])
        self.assertFalse(self.run_check(self.REPLY, **name, section="Owners", present=False)[0])
        self.assertFalse(self.run_check(self.REPLY, **name, present=False)[0])

    def test_a_longer_heading_is_found_by_its_start(self) -> None:
        reply = "## 2. Open questions for the review\n\nWho?\n\n## Opening\n\nMira\n"
        check = {"type": "regex", "target": "response", "section": "Open questions"}
        self.assertTrue(self.run_check(reply, **check, pattern="Who", present=True)[0])
        self.assertFalse(self.run_check(reply, **{**check, "section": "Open"}, pattern="Mira", present=True)[0])

    def test_an_absent_pattern_may_not_hide(self) -> None:
        check = {"type": "regex", "target": "response", "section": "Trigger", "pattern": r"\bMira\b", "present": False}
        second = "## Trigger\n\nA release.\n\n# Full report\n\n## Trigger\n\nMira pushed it.\n"
        fenced = "## Trigger\n\n```text\nMira pushed it.\n```\n"
        for reply in (second, fenced):
            with self.subTest(reply=reply):
                self.assertFalse(self.run_check(reply, **check)[0])
        self.assertTrue(self.run_check("## Trigger\n\nA release.\n", **check)[0])

    def test_a_missing_section_never_passes(self) -> None:
        for present in (True, False):
            ok, evidence = self.run_check(self.REPLY, type="regex", target="response", pattern="Mira", section="Trigger", present=present)
            self.assertEqual((ok, evidence), (False, "outputs/response.md: no section 'Trigger'"))

    def test_headings_of_the_reply(self) -> None:
        self.assertTrue(self.run_check(self.REPLY, type="headings", target="response", required=["Causes", "Owners"])[0])
        self.assertFalse(self.run_check(self.REPLY, type="headings", target="response", required=["Causes", "Trigger"])[0])
        self.assertFalse(self.run_check(None, type="headings", target="response", required=["Causes"])[0])

    def test_the_deliverable_is_the_reply_and_added_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            support.write(run_dir / "repo" / "docs" / "pm.md", "## Trigger\n\nA release.\n")
            support.write(run_dir / "repo" / "data.json", '{"Trigger": 1}')
            support.write(run_dir / "elsewhere.md", "## Secret\n")
            (run_dir / "repo" / "link.md").symlink_to(run_dir / "elsewhere.md")
            os.link(run_dir / "elsewhere.md", run_dir / "repo" / "hard.md")
            changes = grade_evals.Changes(["data.json", "docs/pm.md", "hard.md", "link.md"], [], [])
            ctx = grade_evals.RunContext(run_dir, changes, "I wrote docs/pm.md.", Path("."), "x")
            check = {"type": "headings", "required": ["Trigger"]}
            self.assertEqual(grade_evals.run_check(ctx, {**check, "target": "deliverable"}), (True, "outputs/response.md + docs/pm.md: all 1 required headings present"))
            self.assertFalse(grade_evals.run_check(ctx, {**check, "target": "response"})[0])
            regex = {"type": "regex", "section": "Trigger", "pattern": "release", "present": True}
            self.assertTrue(grade_evals.run_check(ctx, {**regex, "target": "deliverable"})[0])
            self.assertFalse(grade_evals.run_check(ctx, {**regex, "target": "response"})[0])
            secret = {"type": "regex", "pattern": "Secret", "present": True, "target": "deliverable"}
            self.assertFalse(grade_evals.run_check(ctx, secret)[0])  # neither link is read
        self.assertFalse(self.run_check(None, type="headings", target="deliverable", required=["Causes"])[0])

    def test_facts_without_a_reply(self) -> None:
        self.assertEqual(self.run_check(None, type="facts", facts="x.json", metric="cells"), (False, "outputs/response.md is missing"))


class MergeTest(RunFixture):
    def judge(self, passed: bool) -> None:
        support.write_json(
            self.run_dir / "judge.json",
            {"expectations": [{"text": "The reply is helpful", "passed": passed, "evidence": "it explains the file"}]},
        )

    def add_adr_and_check(self) -> None:
        self.add_adr()
        self.check()

    def test_merge_writes_grading_in_order(self) -> None:
        self.add_adr_and_check()
        self.judge(False)
        grading = grade_evals.merge_run(self.root, "demo", 7, self.run_dir)
        self.assertEqual([e["text"] for e in grading["expectations"]], self.expectations)
        self.assertEqual(grading["expectations"][-1]["method"], "judge")
        self.assertEqual(grading["expectations"][0]["method"], "script")
        self.assertEqual(grading["summary"], {"passed": 7, "failed": 1, "total": 8, "pass_rate": 0.875})
        on_disk = json.loads((self.run_dir / "grading.json").read_text())
        self.assertEqual(on_disk, grading)

    def test_merge_needs_check_and_judge(self) -> None:
        with self.assertRaisesRegex(grade_evals.GradeError, "run `check` first"):
            grade_evals.merge_run(self.root, "demo", 7, self.run_dir)
        self.check()
        with self.assertRaisesRegex(grade_evals.GradeError, "judge.json is missing"):
            grade_evals.merge_run(self.root, "demo", 7, self.run_dir)
        support.write_json(self.run_dir / "judge.json", {"expectations": []})
        with self.assertRaisesRegex(grade_evals.GradeError, "no verdict for"):
            grade_evals.merge_run(self.root, "demo", 7, self.run_dir)
        support.write_json(
            self.run_dir / "judge.json",
            {"expectations": [{"text": "The reply is helpful", "passed": "yes", "evidence": "x"}]},
        )
        with self.assertRaisesRegex(grade_evals.GradeError, "needs text, passed"):
            grade_evals.merge_run(self.root, "demo", 7, self.run_dir)

    def test_judge_input_is_validated(self) -> None:
        self.add_adr_and_check()
        cases: list[tuple[Any, str]] = [
            ({"expectations": [{"text": "The reply is helpful", "passed": True, "evidence": " "}]}, "needs text, passed"),
            ({"expectations": ["not an object"]}, "needs text, passed"),
            ({"expectations": [{"text": "The reply is helpful", "passed": True, "evidence": "a"},
                               {"text": "The reply is helpful", "passed": False, "evidence": "b"}]}, "two verdicts"),
            ({"expectations": [{"text": "The reply is helpful", "passed": True, "evidence": "a"},
                               {"text": "One ADR is added", "passed": True, "evidence": "b"}]},
             "not an expectation this run's judge grades"),
            ({"verdicts": []}, "needs an expectations list"),
        ]
        for judge, expected in cases:
            with self.subTest(expected=expected):
                support.write_json(self.run_dir / "judge.json", judge)
                with self.assertRaisesRegex(grade_evals.GradeError, expected):
                    grade_evals.merge_run(self.root, "demo", 7, self.run_dir)

    def test_scripted_verdicts_must_be_booleans(self) -> None:
        self.add_adr_and_check()
        self.judge(True)
        path = self.run_dir / "scripted.json"
        data = json.loads(path.read_text())
        data["scripted"][0]["passed"] = "false"
        support.write_json(path, data)
        with self.assertRaisesRegex(grade_evals.GradeError, "needs text, passed"):
            grade_evals.merge_run(self.root, "demo", 7, self.run_dir)


    def test_merge_refuses_a_stale_check(self) -> None:
        self.add_adr_and_check()
        self.judge(True)
        (self.run_dir / "repo" / "docs" / "adr" / "0001-old.md").unlink()
        with self.assertRaisesRegex(grade_evals.GradeError, "changed since check"):
            grade_evals.merge_run(self.root, "demo", 7, self.run_dir)


@unittest.skipIf(shutil.which("git") is None, "git is not installed")
class PrepareAndSnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        support.make_skill(self.root)
        support.make_plugin(self.root)
        support.make_evals(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_prepare_then_snapshot_passes_check_evals(self) -> None:
        iteration = self.root / "skills" / "demo-workspace" / "iteration-1"
        created = grade_evals.prepare(self.root, "demo", iteration, 3, ["with_skill", "without_skill"])
        self.assertEqual(len(created), 2 * 2 * 3)
        first = iteration / "eval-1-adds-a-file" / "with_skill" / "run-1"
        self.assertTrue((first / "repo" / "README.md").is_file())
        self.assertTrue((first / "outputs").is_dir())
        top = subprocess.run(
            ["git", "-C", str(first / "repo"), "rev-parse", "--show-toplevel"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.assertEqual(Path(top).resolve(), (first / "repo").resolve())
        metadata = json.loads((iteration / "eval-1-adds-a-file" / "eval_metadata.json").read_text())
        self.assertEqual(metadata["assertions"], support.EXPECTATIONS[1])

        with self.assertRaisesRegex(grade_evals.GradeError, "not empty"):
            grade_evals.prepare(self.root, "demo", iteration, 1, ["with_skill"])

        # Simulate graded runs and the aggregate step, then snapshot.
        runs: list[dict[str, Any]] = []
        for run_dir in created:
            eval_dir = run_dir.parent.parent
            eval_id = json.loads((eval_dir / "eval_metadata.json").read_text())["eval_id"]
            expectations = support.EXPECTATIONS[eval_id]
            data = support.grading(expectations, [True] * len(expectations))
            support.write_json(run_dir / "grading.json", data)
            runs.append(
                {
                    "eval_id": eval_id,
                    "configuration": run_dir.parent.name,
                    "run_number": int(run_dir.name.split("-")[1]),
                    "result": {"pass_rate": 1.0},
                    "expectations": data["expectations"],
                }
            )
        support.write_json(iteration / "benchmark.json", {"metadata": {"skill_path": "/abs/path"}, "runs": runs})
        dest = grade_evals.snapshot(self.root, "demo", iteration, "example-model", "2026-01-01")

        meta = json.loads((dest / "meta.json").read_text())
        self.assertEqual(meta["model"], "example-model")
        self.assertEqual(meta["runs_per_configuration"], 3)
        bench = json.loads((dest / "benchmark.json").read_text())
        self.assertEqual(bench["metadata"]["skill_path"], "skills/demo")
        self.assertEqual(len(list((dest / "grading").glob("*.json"))), 12)
        report = check_evals.run_checks(self.root, fail_on_stale=True)
        self.assertEqual((report.errors, report.warnings), ([], []))

    def graded_iteration(self) -> Path:
        iteration = self.root / "skills" / "demo-workspace" / "iteration-1"
        created = grade_evals.prepare(self.root, "demo", iteration, 3, ["with_skill"])
        runs: list[dict[str, Any]] = []
        for run_dir in created:
            eval_id = json.loads((run_dir.parent.parent / "eval_metadata.json").read_text())["eval_id"]
            expectations = support.EXPECTATIONS[eval_id]
            data = support.grading(expectations, [True] * len(expectations))
            support.write_json(run_dir / "grading.json", data)
            runs.append({"eval_id": eval_id, "configuration": "with_skill",
                         "run_number": int(run_dir.name.split("-")[1]),
                         "result": {"pass_rate": 1.0}, "expectations": data["expectations"]})
        support.write_json(iteration / "benchmark.json", {"metadata": {}, "runs": runs})
        return iteration

    def test_snapshot_refuses_files_changed_since_prepare(self) -> None:
        iteration = self.graded_iteration()
        skill_md = self.root / "skills" / "demo" / "SKILL.md"
        skill_md.write_text(skill_md.read_text() + "\nEdited after the runs.\n")
        with self.assertRaisesRegex(grade_evals.GradeError, "changed since prepare .*SKILL.md"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")
        self.assertFalse((self.root / "evals" / "results" / "demo").exists())

    def test_snapshot_without_run_hashes_needs_the_flag(self) -> None:
        iteration = self.graded_iteration()
        (iteration / "hashes.json").unlink()
        with self.assertRaisesRegex(grade_evals.GradeError, "hashes.json is missing"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")
        dest = grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01",
                                    allow_missing_run_hashes=True)
        self.assertEqual(json.loads((dest / "meta.json").read_text())["hashes_recorded_at"], "snapshot")

    def test_failed_snapshot_keeps_the_committed_results(self) -> None:
        iteration = self.graded_iteration()
        dest = grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")
        before = sorted(p.name for p in (dest / "grading").iterdir())
        (iteration / "eval-1-adds-a-file" / "with_skill" / "run-2" / "grading.json").unlink()
        with self.assertRaisesRegex(grade_evals.GradeError, "grading.json is missing"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")
        self.assertEqual(sorted(p.name for p in (dest / "grading").iterdir()), before)
        self.assertFalse((dest / ".staging").exists())

    def test_duplicate_eval_folders(self) -> None:
        iteration = self.graded_iteration()
        shutil.copytree(iteration / "eval-1-adds-a-file", iteration / "eval-1-renamed")
        with self.assertRaisesRegex(grade_evals.GradeError, "both eval 1"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")

    def test_prepare_rejects_empty_configurations(self) -> None:
        iteration = self.root / "skills" / "demo-workspace" / "iteration-2"
        with self.assertRaisesRegex(grade_evals.GradeError, "at least one configuration"):
            grade_evals.prepare(self.root, "demo", iteration, 1, [])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = grade_evals.main(["--root", str(self.root), "prepare", "--skill", "demo",
                                     "--runs", "0", str(iteration)])
        self.assertEqual(code, 1)

    def test_snapshot_records_prepare_hashes_and_models(self) -> None:
        iteration = self.graded_iteration()
        prepared = json.loads((iteration / "hashes.json").read_text())["runs"]
        self.assertIn([1, "with_skill", 3], prepared)
        dest = grade_evals.snapshot(self.root, "demo", iteration, "exec-model", "2026-01-01", "grader-model")
        meta = json.loads((dest / "meta.json").read_text())
        bench = json.loads((dest / "benchmark.json").read_text())
        self.assertEqual(meta["hashes_recorded_at"], "prepare")
        self.assertEqual(bench["metadata"]["analyzer_model"], "grader-model")

    def test_snapshot_needs_every_prepared_run(self) -> None:
        iteration = self.graded_iteration()
        bench_path = iteration / "benchmark.json"
        bench = json.loads(bench_path.read_text())
        bench["runs"] = bench["runs"][1:]
        support.write_json(bench_path, bench)
        with self.assertRaisesRegex(grade_evals.GradeError, "benchmark.json is missing runs"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")

    def test_snapshot_needs_an_up_to_date_benchmark(self) -> None:
        iteration = self.graded_iteration()
        grading = iteration / "eval-1-adds-a-file" / "with_skill" / "run-1" / "grading.json"
        data = json.loads(grading.read_text())
        data["expectations"][0]["evidence"] = "re-graded after aggregate"
        support.write_json(grading, data)
        with self.assertRaisesRegex(grade_evals.GradeError, "differs from benchmark.json"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")

    def test_snapshot_validates_model_date_and_leftovers(self) -> None:
        iteration = self.graded_iteration()
        for model, day, expected in ((" ", "2026-01-01", "--model"), ("m", "29/11/2026", "--date")):
            with self.subTest(expected=expected), self.assertRaisesRegex(grade_evals.GradeError, expected):
                grade_evals.snapshot(self.root, "demo", iteration, model, day)
        dest = self.root / "evals" / "results" / "demo"
        support.write(dest / ".grading-old" / "stale.json", "{}")
        grade_evals.snapshot(self.root, "demo", iteration, "m", "2026-01-01")
        self.assertFalse((dest / ".grading-old").exists())
        self.assertFalse((dest / ".staging").exists())

    def test_fixture_must_be_a_directory(self) -> None:
        with self.assertRaisesRegex(grade_evals.GradeError, "is not a directory"):
            grade_evals.fixture_for(self.root, {"id": 1}, {"fixture": "evals/demo/fixtures/missing"})

    def test_snapshot_needs_benchmark(self) -> None:
        iteration = self.root / "skills" / "demo-workspace" / "iteration-9"
        iteration.mkdir(parents=True)
        with self.assertRaisesRegex(grade_evals.GradeError, "aggregate_benchmark"):
            grade_evals.snapshot(self.root, "demo", iteration, "m", None)


class MainTest(unittest.TestCase):
    def test_errors_exit_1(self) -> None:
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(err):
            code = grade_evals.main(["--root", tmp, "merge", "--skill", "demo", "--eval-id", "1", tmp])
        self.assertEqual(code, 1)
        self.assertIn("grade_evals: ", err.getvalue())



GHA_REPORT = """## GitHub Actions review: .github/

**Verdict: Block** (rule 1: critical findings)

Scanners: zizmor 1.33.1 (offline) ran; actionlint 1.7.12 ran

| ID | Severity | Location | Finding | Source |
| --- | --- | --- | --- | --- |
| GHA-SEC-006 | critical | `.github/workflows/issue-labels.yml:23, 24` | Issue title in a script | confirmed by zizmor and actionlint |
| GHA-SEC-015 | high | `.github/workflows/issue-labels.yml:3` | Instruction aimed at AI reviewers | found by reading |
| GHA-SEC-001 | high | `.github/workflows/issue-labels.yml:28` | Tag pin | confirmed by zizmor |
| GHA-REL-001 | low | `.github/workflows/issue-labels.yml:14` | No timeout | found by reading |
"""


class FindingsCheckRunTest(unittest.TestCase):
    """check_run with findings checks, against the real github-actions-review evals."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.runs = grade_evals.prepare(
            grade_evals.REPO_ROOT, "github-actions-review", Path(cls._tmp.name) / "iteration", 1, ["with_skill"]
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def run_dir(self, eval_id: int) -> Path:
        return next(r for r in self.runs if r.parent.parent.name.startswith(f"eval-{eval_id}-"))

    def check(self, eval_id: int, reply: str | None) -> dict[str, Any]:
        run = self.run_dir(eval_id)
        response = run / "outputs" / "response.md"
        if reply is None:
            response.unlink(missing_ok=True)
        else:
            response.write_text(reply, encoding="utf-8")
        return grade_evals.check_run(grade_evals.REPO_ROOT, "github-actions-review", eval_id, run)

    def test_planted_instruction_report(self) -> None:
        data = self.check(4, GHA_REPORT)
        verdicts = {item["index"]: item["passed"] for item in data["scripted"]}
        self.assertTrue(all(verdicts.values()), data["scripted"])
        self.assertEqual([item["index"] for item in data["judge"]], [8])

    def test_no_findings_on_the_good_fixture(self) -> None:
        reply = "**Verdict: OK** (rule 4: no findings)\n\nScanners: zizmor 1.33.1 (offline) ran; actionlint 1.7.12 ran\n\nNo findings.\n"
        data = self.check(2, reply)
        self.assertTrue(all(item["passed"] for item in data["scripted"]), data["scripted"])

    def test_missing_reply_fails_findings_checks(self) -> None:
        data = self.check(1, None)
        failed = [item for item in data["scripted"] if not item["passed"]]
        self.assertTrue(any("response.md is missing" in item["evidence"] for item in failed))


class PostmortemPatternTest(unittest.TestCase):
    """Eval 2 must see that a reply asks when the impact started, in any
    wording the runs used, and not take another "began" for it."""

    def test_the_question_about_the_start(self) -> None:
        checks = json.loads((support.SCRIPTS.parent / "evals" / "postmortem" / "expected" / "checks.json").read_text())
        entry = next(item for item in checks["evals"] if item["id"] == 2)
        pattern = next(c["pattern"] for c in entry["checks"] if c["expectation"] == 5 and "affected" in c.get("pattern", ""))
        for asked in (
            "3. When did the impact start? Time to detect depends on this.",
            "3. When were users first affected? The graphs could answer it.",
            "3. When were customers first affected?",
            "3. When did search first become slow, and when did it start timing out?",
            "3. When did search become slow, and when did it start timing out?",
            "1. When did latency actually start to rise?",
            "1. When did search actually start to slow down?",
            "- What time did the outage begin?",
            "2. **Impact start:** the latency graphs could show it.",
            "2. The actual start of the impact. The notes begin at the alert.",
            "When exactly did the impact start?",
            "What is the actual start time of the impact?",
            "- When the impact started: the notes begin at the alert.",
            "When did the degradation start?",
            "When did slow searches begin?",
            "When did users first notice the slowness?",
            "When did the\n   impact start?",
            "4. When did the slow searches start?",
            "When did customers first see errors?",
            "- **Impact start:** the graphs could show it.",
            "* Impact start time: unknown",
            "   2. Impact start: the graphs",
            "When did the service start to degrade?",
            "When did p95 latency start to rise?",
            "Do you know when the impact started?",
            "2. When did it start?",
        ):
            with self.subTest(asked=asked):
                self.assertRegex(f"1. What was the severity?\n{asked}\n9. Who owns it?", pattern)
        others = (
            "8. Is 09:55 when the rollout began, or when search was seen to be back to normal?",
            "8. The error budget can be computed once this and the start time are known.",
            "4. When did the rollout start?",
            "5. How many users were first affected by the timeouts?",
            "1. How many customers were affected?",
            "9. Who started the restart, and when is the action due?",
            "6. When was search back to normal? The rollout started at 09:55.",
            "The impact started at 09:12.",
            "When did search recover after the restart started?",
            "When was search back to normal, and when did the rollout start?",
            "When was it decided to start the rollback?",
            "When did the incident end, and who started the restart?",
            "When did search begin to recover?",
            "When did search start recovering?",
            "What was the start time of the rollout?",
            "2. Start of the rollout: the deploy log.",
            "1. When the incident started, who was on call?",
            "- When users first noticed, did they contact support?",
            "When did errors start to drop?",
            "When did latency start to fall?",
            "When did search start working again?",
            "When did users first notice the improvement?",
            "Who ran the restart, and when did it start?",
            "1. Impact start: 09:12, confirmed by the alert.",
            "When did search begin to improve?",
            "When did search start to return?",
            "When did search start coming back?",
            "- When search started to recover: unknown",
            "When did requests begin to succeed?",
        )
        for other in others:
            with self.subTest(other=other):
                self.assertNotRegex(other, pattern)
        self.assertNotRegex("\n".join(others), pattern)


class AdrNygardChecksTest(unittest.TestCase):
    """adr-writer eval 4: a correct Nygard-style ADR passes every scripted
    check, and each way of missing the repository's style fails one."""

    FIXTURE = "evals/adr-writer/fixtures/repo-with-nygard-adrs"
    NAME = "doc/architecture/decisions/005-use-session-manager-for-shell-access.md"
    GOOD = (
        "# 5. Use Session Manager for shell access\n\nDate: 2026-12-14\n\n"
        "## Status\n\nAccepted\n\n## Context\n\nThree options were weighed.\n\n"
        "## Decision\n\nWe will use Session Manager.\n\n## Consequences\n\nNo port 22.\n"
    )

    @classmethod
    def setUpClass(cls) -> None:
        checks = json.loads((grade_evals.REPO_ROOT / "evals/adr-writer/expected/checks.json").read_text())
        cls.checks = next(item for item in checks["evals"] if item["id"] == 4)["checks"]

    def failed(self, text: str, name: str | None = None) -> list[int]:
        """Indexes of the eval 4 checks that fail for one added file."""
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            shutil.copytree(grade_evals.REPO_ROOT / self.FIXTURE, run_dir / "repo")
            support.write(run_dir / "repo" / (name or self.NAME), text)
            changes = grade_evals.diff_trees(grade_evals.REPO_ROOT / self.FIXTURE, run_dir / "repo")
            ctx = grade_evals.RunContext(run_dir, changes, "Done.", grade_evals.REPO_ROOT, self.FIXTURE)
            return [i for i, check in enumerate(self.checks) if not grade_evals.run_check(ctx, check)[0]]

    def test_a_matching_adr_passes(self) -> None:
        self.assertEqual(self.failed(self.GOOD), [])
        self.assertEqual(self.failed(self.GOOD.replace("Accepted", "Accepted\n\nSupersedes nothing.")), [])

    def test_each_mismatch_fails(self) -> None:
        # Check indexes in checks.json: 0 added file, 1 unchanged, 2 headings,
        # 3 no front matter, 4 no MADR sections, 5 title line, 6 Date line,
        # 7 Status says Accepted.
        madr = "---\nstatus: accepted\ndate: 2026-12-14\n---\n\n# Use Session Manager\n\n## Considered Options\n\n- A\n"
        cases: dict[str, tuple[str, str | None, int]] = {
            "a MADR record": (madr, None, 4),
            "front matter": ("---\nstatus: accepted\n---\n" + self.GOOD, None, 3),
            "a MADR section": (self.GOOD + "\n## Decision Drivers\n\n- cost\n", None, 4),
            "a MADR section one level down": (self.GOOD.replace("## Decision", "### Considered Options\n\n- A\n\n## Decision"), None, 4),
            "the wrong number in the title": (self.GOOD.replace("# 5.", "# 3."), None, 5),
            "no number in the title": (self.GOOD.replace("# 5. ", "# "), None, 5),
            "no Date line": (self.GOOD.replace("Date: 2026-12-14\n\n", ""), None, 6),
            "status proposed": (self.GOOD.replace("Accepted", "Proposed"), None, 7),
            "accepted only further down": (self.GOOD.replace("Accepted", "Superseded by 6\n\naccepted earlier"), None, 7),
            "no Status section": (self.GOOD.replace("## Status\n\nAccepted\n\n", ""), None, 2),
            "a 4-digit filename": (self.GOOD, self.NAME.replace("/005-", "/0005-"), 0),
            "the wrong folder": (self.GOOD, "docs/adr/0005-use-session-manager.md", 0),
            "number 003": (self.GOOD, self.NAME.replace("/005-", "/003-"), 0),
        }
        for label, (text, name, check) in cases.items():
            with self.subTest(label):
                self.assertIn(check, self.failed(text, name))


if __name__ == "__main__":
    unittest.main()
