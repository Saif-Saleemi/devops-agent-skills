"""Tests for scripts/check_skills.py."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

from . import support  # sets up the import path for the scripts
import check_skills


def front(body: str = "# Demo\n", **fields: str) -> str:
    lines = ["---"] + [f"{key}: {value}" for key, value in fields.items()] + ["---", "", body]
    return "\n".join(lines)


VALID = {"name": "demo", "description": "Does demo things. Use it for demos.", "license": "MIT"}


class SkillCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        support.make_skill(self.root)
        support.make_plugin(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def errors(self) -> list[str]:
        report, _ = check_skills.run_checks(self.root)
        return [f"{path}: {message}" for path, message in report.errors]

    def set_skill_md(self, text: str) -> None:
        support.write(self.root / "skills" / "demo" / "SKILL.md", text)

    def assert_one_error(self, fragment: str) -> None:
        errors = self.errors()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(fragment, errors[0])

    def test_valid_repo_has_no_errors(self) -> None:
        self.assertEqual(self.errors(), [])

    def test_workspace_folders_are_skipped(self) -> None:
        (self.root / "skills" / "demo-workspace" / "iteration-1").mkdir(parents=True)
        self.assertEqual(self.errors(), [])

    def test_folder_without_skill_md(self) -> None:
        (self.root / "skills" / "empty").mkdir()
        self.assert_one_error("SKILL.md is missing")

    def test_name_must_match_folder(self) -> None:
        self.set_skill_md(front(**{**VALID, "name": "other"}))
        self.assert_one_error("must match the folder 'demo'")

    def test_bad_names(self) -> None:
        for name in ("Demo", "-demo", "demo-", "de--mo", "de_mo"):
            with self.subTest(name=name):
                skill_dir = self.root / "skills" / name
                support.write(skill_dir / "SKILL.md", front(**{**VALID, "name": name}))
                errors = [e for e in self.errors() if e.startswith(f"skills/{name}/")]
                self.assertTrue(any("lowercase" in e for e in errors), errors)
                (skill_dir / "SKILL.md").unlink()
                skill_dir.rmdir()

    def test_name_too_long(self) -> None:
        name = "a" * 65
        support.write(self.root / "skills" / name / "SKILL.md", front(**{**VALID, "name": name}))
        self.assertTrue(any("longer than 64" in e for e in self.errors()))

    def test_description_limits(self) -> None:
        self.set_skill_md(front(**{**VALID, "description": "x" * 1025}))
        self.assert_one_error("1025 characters, limit is 1024")
        self.set_skill_md(front(**{**VALID, "description": "x" * 1024}))
        self.assertEqual(self.errors(), [])

    def test_description_without_angle_brackets(self) -> None:
        self.set_skill_md(front(**{**VALID, "description": "Writes a <b>record</b>"}))
        self.assert_one_error("angle brackets")

    def test_license_must_be_mit(self) -> None:
        self.set_skill_md(front(**{**VALID, "license": "Apache-2.0"}))
        self.assert_one_error("license must be MIT")
        self.set_skill_md(front(name="demo", description="Demo."))
        self.assert_one_error("license must be MIT")

    def test_non_spec_key_is_rejected(self) -> None:
        self.set_skill_md(front(**VALID, when_to_use="always"))
        self.assert_one_error("'when_to_use' is not an Agent Skills frontmatter key")

    def test_spec_keys_the_repo_does_not_use(self) -> None:
        self.set_skill_md(front(**VALID, **{"allowed-tools": "Read"}))
        self.assert_one_error("allowed by the spec but not used in this repo")
        text = front(**VALID).replace("---\n\n", "metadata:\n  owner: example\n---\n\n", 1)
        self.set_skill_md(text)
        self.assert_one_error("'metadata' is allowed by the spec")

    def test_compatibility(self) -> None:
        self.set_skill_md(front(**VALID, compatibility="Needs git"))
        self.assertEqual(self.errors(), [])
        self.set_skill_md(front(**VALID, compatibility="x" * 501))
        self.assert_one_error("compatibility must be 1-500 characters")

    def test_body_line_limit(self) -> None:
        self.set_skill_md(front(body="line\n" * 498, **VALID))
        self.assertEqual(self.errors(), [])
        self.set_skill_md(front(body="line\n" * 500, **VALID))
        self.assert_one_error("keep it under 500")

    def test_relative_links(self) -> None:
        cases = {
            "[ok](assets/template.md)": None,
            "[ok](assets/template.md#top)": None,
            "[web](https://example.com/x.md)": None,
            "[anchor](#step-1)": None,
            "`[code](missing.md)`": None,
            "[missing](references/missing.md)": "points to a missing file",
            "[outside](../../README.md)": "leaves the skill folder",
        }
        support.write(self.root / "README.md", "# Repo\n")
        for link, expected in cases.items():
            with self.subTest(link=link):
                self.set_skill_md(front(body=f"See {link}.\n", **VALID))
                if expected is None:
                    self.assertEqual(self.errors(), [])
                else:
                    self.assert_one_error(expected)

    def test_links_in_code_fences_are_ignored(self) -> None:
        body = "```markdown\n[missing](nowhere.md)\n```\n"
        self.set_skill_md(front(body=body, **VALID))
        self.assertEqual(self.errors(), [])

    def test_front_matter_must_exist_and_close(self) -> None:
        self.set_skill_md("# No front matter\n")
        self.assert_one_error("must start with '---'")
        self.set_skill_md("---\nname: demo\n")
        self.assert_one_error("no closing '---'")

    def test_required_fields(self) -> None:
        self.set_skill_md(front(description="Demo.", license="MIT"))
        self.assert_one_error("name is required")
        self.set_skill_md(front(name="demo", description='"   "', license="MIT"))
        self.assert_one_error("description is required")

    def test_name_boundaries(self) -> None:
        name = "a" * 64
        support.write(self.root / "skills" / name / "SKILL.md", front(**{**VALID, "name": name}))
        self.assertEqual(self.errors(), [])

    def test_more_link_forms(self) -> None:
        cases = {
            "See [the guide][g].\n\n[g]: references/missing.md\n": "points to a missing file",
            "See [x](references/missing.md 'Title').\n": "points to a missing file",
            "See [x](references/missing.md (Title)).\n": "points to a missing file",
            "~~~text\n```\n~~~\n\nSee [x](references/missing.md).\n": "points to a missing file",
            "````markdown\n```\n[x](missing.md)\n```\n````\n": None,
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                self.set_skill_md(front(body=body, **VALID))
                if expected is None:
                    self.assertEqual(self.errors(), [])
                else:
                    self.assert_one_error(expected)


    def test_second_review_link_forms(self) -> None:
        cases = {
            "Read the [numbering and supersede\nrules](references/missing-1.md).\n": "missing-1.md",
            "See [RFC [2119]](references/missing-2.md).\n": "missing-2.md",
            "See [x](<references/missing 3.md>).\n": "missing 3.md",
            "A footnote.[^1]\n\n[^1]: The footnote text, not a link.\n": None,
            "[TODO]: fix this later\n": None,
            "See [x](references/a%00b.md).\n": "is not a valid path",
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                self.set_skill_md(front(body=body, **VALID))
                if expected is None:
                    self.assertEqual(self.errors(), [])
                else:
                    self.assert_one_error(expected)

    def test_non_breaking_space_in_front_matter(self) -> None:
        self.set_skill_md(front(**{**VALID, "name": "demo "}))
        self.assert_one_error("non-ASCII space")


class FrontMatterParserTest(unittest.TestCase):
    def parse(self, text: str) -> Mapping[str, object]:
        data, _ = check_skills.parse_front_matter(text)
        return data

    def test_quoted_and_plain_scalars(self) -> None:
        data = self.parse('---\nname: demo\ndescription: "Say \\"hi\\": politely"\nlicense: \'MIT\'\n---\n')
        self.assertEqual(data, {"name": "demo", "description": 'Say "hi": politely', "license": "MIT"})

    def test_block_scalars(self) -> None:
        data = self.parse("---\ndescription: >\n  First line\n  second line\nlicense: MIT\n---\n")
        self.assertEqual(data["description"], "First line second line")
        data = self.parse("---\ndescription: |\n  one\n  two\n---\n")
        self.assertEqual(data["description"], "one\ntwo")

    def test_ambiguous_plain_scalar_is_an_error(self) -> None:
        for value in (
            "Use it: always",
            "Notes # not a comment",
            "Notes\t# tab comment",
            "[a, b]",
            "Use it when:",
            "- item",
            "%TAG x",
            "#TODO later",
            "null",
            "true",
            "No",
            "'it's here'",
            "2026",
            "3.12",
            "2026-01-01",
            "12:30",
            "0x1F",
        ):
            with self.subTest(value=value), self.assertRaises(check_skills.FrontMatterError):
                self.parse(f"---\ndescription: {value}\n---\n")

    def test_duplicate_and_malformed_keys(self) -> None:
        with self.assertRaisesRegex(check_skills.FrontMatterError, "duplicate key"):
            self.parse("---\nname: a\nname: b\n---\n")
        with self.assertRaisesRegex(check_skills.FrontMatterError, "expected 'key: value'"):
            self.parse("---\n- item\n---\n")

    def test_body_is_returned(self) -> None:
        _, body = check_skills.parse_front_matter("---\nname: demo\n---\n# Title\ntext\n")
        self.assertEqual(body, ["# Title", "text"])


class PluginCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        support.make_skill(self.root)
        support.make_plugin(self.root)
        self.market = self.root / ".claude-plugin" / "marketplace.json"
        self.plugin = self.root / ".claude-plugin" / "plugin.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def update(self, path: Path, **changes: object) -> None:
        data = json.loads(path.read_text())
        data.update(changes)
        support.write_json(path, data)

    def update_entry(self, **changes: object) -> None:
        data = json.loads(self.market.read_text())
        data["plugins"][0].update(changes)
        support.write_json(self.market, data)

    def errors(self) -> list[str]:
        report, _ = check_skills.run_checks(self.root)
        return [message for _, message in report.errors]

    def test_entry_rules(self) -> None:
        cases = [
            ({"name": "something-else"}, "must equal plugin.json's 'demo-plugin'"),
            ({"source": "./plugins/demo"}, "source must be './'"),
            ({"version": "0.1.0"}, "set version only in plugin.json"),
            ({"skills": ["./skills/demo"]}, "do not set skills"),
        ]
        for change, expected in cases:
            with self.subTest(change=change):
                support.make_plugin(self.root)
                self.update_entry(**change)
                errors = self.errors()
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(expected, errors[0])

    def test_plugin_rules(self) -> None:
        for change, expected in (
            ({"version": "1.0"}, "semver"),
            ({"name": "Demo Plugin"}, "kebab-case"),
            ({"author": {}}, "author.name"),
            ({"license": "GPL-3.0"}, "license must be MIT"),
        ):
            with self.subTest(change=change):
                support.make_plugin(self.root)
                self.update(self.plugin, **change)
                self.assertTrue(any(expected in e for e in self.errors()), self.errors())

    def test_marketplace_name_and_entries(self) -> None:
        self.update(self.market, name="bad name")
        self.assertTrue(any("name must use letters" in e for e in self.errors()))
        support.make_plugin(self.root)
        self.update(self.market, plugins=[])
        self.assertTrue(any("exactly one entry" in e for e in self.errors()))

    def test_missing_and_invalid_manifests(self) -> None:
        self.plugin.unlink()
        self.assertIn("file is missing", self.errors())
        support.write(self.plugin, "{not json")
        self.assertTrue(any("invalid JSON" in e for e in self.errors()))


class MainTest(unittest.TestCase):
    def test_exit_codes_and_annotations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            support.make_skill(root)
            support.make_plugin(root)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(check_skills.main(["--root", str(root)]), 0)
            self.assertIn("1 skill(s), 0 error(s)", out.getvalue())

            (root / ".claude-plugin" / "plugin.json").unlink()
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.dict(
                "os.environ", {"GITHUB_ACTIONS": "true"}
            ):
                self.assertEqual(check_skills.main(["--root", str(root)]), 1)
            self.assertIn("::error file=.claude-plugin/plugin.json::file is missing", out.getvalue())


if __name__ == "__main__":
    unittest.main()
