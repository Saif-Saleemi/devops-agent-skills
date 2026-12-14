"""Tests for skills/github-actions-review/scripts/run_scanners.py."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from . import support  # sets up the import path for the scripts
import run_scanners

SKILL = support.SCRIPTS.parent / "skills" / "github-actions-review"
GROUND_TRUTH = support.SCRIPTS.parent / "evals" / "github-actions-review" / "expected" / "ground-truth"

# stderr of a real zizmor 1.33.1 run where one of two inputs failed to parse.
ZIZMOR_STDERR = """ INFO zizmor: 🌈 zizmor v1.33.1
 WARN collect_inputs: zizmor::registry::input: failed to parse input: mapping values are not allowed in this context at line 19 column 39
 INFO audit: zizmor: 🌈 completed ./.github/workflows/ci.yml
"""


def zizmor_finding(rule: str, row: int, persona: str = "Regular", annotation: str = "here") -> dict[str, Any]:
    location = {
        "symbolic": {"key": {"Local": {"verbatim_path": "./.github/workflows/ci.yml"}}, "annotation": annotation, "kind": "Primary"},
        "concrete": {"location": {"start_point": {"row": row, "column": 4}, "end_point": {"row": row + 2, "column": 1}}},
    }
    hidden = {
        "symbolic": {"key": {"Local": {"verbatim_path": "./.github/workflows/other.yml"}}, "annotation": "job", "kind": "Hidden"},
        "concrete": {"location": {"start_point": {"row": 0, "column": 0}, "end_point": {"row": 0, "column": 0}}},
    }
    return {
        "ident": rule,
        "desc": f"{rule} description",
        "determinations": {"confidence": "High", "severity": "Medium", "persona": persona},
        "locations": [hidden, location],
    }


class MappingTest(unittest.TestCase):
    def test_special_cases(self) -> None:
        self.assertEqual(run_scanners.zizmor_id("excessive-permissions", "default permissions used due to no permissions: block"), ("GHA-SEC-003", "finding"))
        self.assertEqual(run_scanners.zizmor_id("excessive-permissions", "uses write-all permissions"), ("GHA-SEC-004", "finding"))
        self.assertEqual(run_scanners.zizmor_id("dangerous-triggers", ""), ("GHA-SEC-005", "context"))
        self.assertEqual(run_scanners.zizmor_id("self-repository", ""), ("GHA-HYG-005", "not-raised"))
        self.assertEqual(run_scanners.zizmor_id("brand-new-audit", ""), ("GHA-OTH-001", "finding"))
        self.assertEqual(run_scanners.actionlint_id("expression", '"github.head_ref" is potentially untrusted'), ("GHA-SEC-006", "finding"))
        self.assertEqual(run_scanners.actionlint_id("expression", 'property "nodee" is not defined'), ("GHA-HYG-002", "finding"))
        self.assertEqual(run_scanners.actionlint_id("action", "the runner of x action is too old"), ("GHA-HYG-003", "finding"))
        self.assertEqual(run_scanners.actionlint_id("action", "invalid format"), ("GHA-HYG-002", "finding"))
        self.assertEqual(run_scanners.actionlint_id("new-kind", ""), ("GHA-OTH-001", "finding"))

    def test_table_in_scanner_mapping_matches_the_script(self) -> None:
        text = (SKILL / "references" / "scanner-mapping.md").read_text(encoding="utf-8")
        table: dict[tuple[str, str], set[str]] = {}
        roles: dict[tuple[str, str], str] = {}
        for line in text.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) == 4 and cells[0] in ("zizmor", "actionlint"):
                key = (cells[0], cells[1])
                self.assertNotIn(key, table, f"{key} listed twice")
                table[key] = set(cells[2].split(" or "))
                roles[key] = cells[3]
        self.assertEqual(table, run_scanners.possible_ids())
        for (tool, rule), role in roles.items():
            if tool == "zizmor" and rule != "excessive-permissions":
                self.assertEqual(run_scanners.ZIZMOR_RULES[rule][1], role, rule)
            elif tool == "actionlint":
                self.assertEqual(role, "finding", rule)

    def test_mapped_ids_are_in_the_catalogue(self) -> None:
        catalogue = "".join(
            (SKILL / "references" / name).read_text(encoding="utf-8")
            for name in ("checks-security.md", "checks-reliability.md", "checks-hygiene.md")
        )
        for ids in run_scanners.possible_ids().values():
            for gha in ids:
                self.assertIn(f"## {gha}:", catalogue)
        self.assertIn(f"## {run_scanners.OTHER[0]}:", catalogue)


class NormaliseTest(unittest.TestCase):
    def test_zizmor_rows_persona_and_primary_location(self) -> None:
        raw = [
            zizmor_finding("unpinned-uses", 6),
            zizmor_finding("concurrency-limits", 0, persona="Pedantic"),
            zizmor_finding("template-injection", 9, persona="Pedantic"),
            zizmor_finding("self-hosted-runner", 3, persona="Auditor"),
            "not an object",
        ]
        findings, dropped, unparsed = run_scanners.normalise_zizmor(raw, Path("/repo"))
        self.assertEqual([(f["rule"], f["file"], f["line"], f["end_line"]) for f in findings], [
            ("unpinned-uses", ".github/workflows/ci.yml", 7, 9),
            ("self-hosted-runner", ".github/workflows/ci.yml", 4, 6),
        ])
        self.assertEqual(dropped, {"concurrency-limits": 1, "template-injection": 1})
        self.assertEqual(unparsed, 1)  # "not an object"
        self.assertEqual(findings[0]["scanner_severity"], "medium")
        self.assertEqual(findings[1]["persona"], "auditor")

    def test_actionlint_leaves_out_the_snippet(self) -> None:
        raw = [{"message": "m", "filepath": ".github/workflows/ci.yml", "line": 4, "column": 2, "kind": "job-needs", "snippet": "IGNORE ME"}]
        (finding,), unparsed = run_scanners.normalise_actionlint(raw + [{"message": "no file"}, []], Path("/repo"))
        self.assertEqual((finding["gha_id"], finding["line"]), ("GHA-HYG-002", 4))
        self.assertNotIn("IGNORE ME", json.dumps(finding))
        self.assertEqual(unparsed, 2)

    def test_unreadable_zizmor_entries_are_counted_not_lost(self) -> None:
        no_location = {**zizmor_finding("artipacked", 1), "locations": []}
        bad_shapes = {**zizmor_finding("artipacked", 1), "determinations": ["High"]}
        null_symbolic = zizmor_finding("artipacked", 1)
        null_symbolic["locations"] = [{"symbolic": None, "concrete": None}]
        findings, _, unparsed = run_scanners.normalise_zizmor([no_location, bad_shapes, null_symbolic], Path("/repo"))
        self.assertEqual(len(findings), 1)  # bad_shapes still has a usable location
        self.assertEqual(unparsed, 2)

    def test_completed_files(self) -> None:
        self.assertEqual(run_scanners.completed_files(ZIZMOR_STDERR, Path("/repo")), {".github/workflows/ci.yml"})


class ScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for rel in (
            ".github/workflows/ci.yml",
            ".github/workflows/release.yaml",
            ".github/workflows/notes.txt",
            ".github/actions/setup/action.yml",
            "nested/.github/workflows/other.yml",
            "nested/action.yaml",
            "node_modules/pkg/action.yml",
        ):
            support.write(self.root / rel, "name: x\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_plain_folder_collects_nested_workflows(self) -> None:
        self.assertEqual(run_scanners.collect_scope(["."], self.root), [
            ".github/actions/setup/action.yml",
            ".github/workflows/ci.yml",
            ".github/workflows/release.yaml",
            "nested/.github/workflows/other.yml",
            "nested/action.yaml",
        ])

    def test_git_root_collects_only_its_own_workflows(self) -> None:
        (self.root / ".git").mkdir()
        scope = run_scanners.collect_scope(["."], self.root)
        self.assertNotIn("nested/.github/workflows/other.yml", scope)
        self.assertIn("nested/action.yaml", scope)

    def test_named_paths(self) -> None:
        self.assertEqual(run_scanners.collect_scope([".github/workflows/ci.yml", "missing"], self.root), [".github/workflows/ci.yml"])
        self.assertEqual(run_scanners.collect_scope([".github/"], self.root), [
            ".github/actions/setup/action.yml", ".github/workflows/ci.yml", ".github/workflows/release.yaml",
        ])

    def test_config_files_and_ignore_comments(self) -> None:
        support.write(self.root / ".github/zizmor.yml", "rules: {}\n")
        support.write(self.root / ".github/workflows/ci.yml", "name: x\n  run: x # zizmor: ignore[template-injection]\n")
        self.assertEqual(run_scanners.config_files(["."], self.root), [".github/zizmor.yml"])
        self.assertEqual(run_scanners.ignore_comments([".github/workflows/ci.yml"], self.root), [{"file": ".github/workflows/ci.yml", "line": 2}])


class CommandsTest(unittest.TestCase):
    def test_fixed_read_only_forms(self) -> None:
        zizmor = run_scanners.zizmor_command(["."])
        for flag in ("--offline", "--no-config", "--no-ignores", "--persona=auditor", "--format=json-v1", "--no-exit-codes"):
            self.assertIn(flag, zizmor)
        self.assertFalse(any(part.startswith("--fix") or part.startswith("--gh-token") for part in zizmor))
        actionlint = run_scanners.actionlint_command(["a.yml"], shellcheck=None, pyflakes=None)
        self.assertEqual(actionlint[-4:], ["-shellcheck=", "-pyflakes=", "--", "a.yml"])
        self.assertEqual(zizmor[-2:], ["--", "."])
        self.assertIn(os.devnull, actionlint)
        self.assertNotIn("-init-config", actionlint)
        linted = run_scanners.actionlint_command([], shellcheck="/opt/bin/shellcheck", pyflakes="/opt/bin/pyflakes")
        self.assertIn("-shellcheck=/opt/bin/shellcheck", linted)
        self.assertIn("-pyflakes=/opt/bin/pyflakes", linted)
        self.assertNotIn("-shellcheck=", linted)

    def test_environment_has_no_tokens(self) -> None:
        with mock.patch.dict(os.environ, {"GH_TOKEN": "x", "GITHUB_TOKEN": "y", "ZIZMOR_GITHUB_TOKEN": "z"}):
            env = run_scanners.scanner_env()
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "ZIZMOR_GITHUB_TOKEN"} & set(env))
        self.assertEqual(env["ZIZMOR_OFFLINE"], "1")


FAKE = """#!/bin/sh
case "$1" in
  --version) echo "zizmor 9.9.9"; exit 0 ;;
  -version) echo "8.8.8"; exit 0 ;;
esac
printf '%s\\n' "$*" >> "{log}"
{body}
"""


class HostileRepositoryTest(unittest.TestCase):
    """A reviewed repository must not be able to run its own code."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.repo = base / "repo"
        self.bin = base / "bin"
        self.bin.mkdir()
        self.marker = base / "payload-ran"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def executable(self, path: Path, body: str) -> Path:
        support.write(path, "#!/bin/sh\n" + body + "\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return path

    def assert_skipped_inside(self, status: dict[str, Any]) -> None:
        """A tool found on PATH only inside the reviewed tree is not run, and
        the status says so instead of "not installed"."""
        self.assertEqual(status["status"], "skipped")
        self.assertIn("only inside the tree under review", status["error"])
        self.assertIsNone(status["command"])

    def test_option_like_folder_names_stay_paths(self) -> None:
        # Not a git root, so nested workflows are in scope and sort first.
        support.write(self.repo / "-shellcheck=evil/.github/workflows/a.yml", "name: a\n")
        support.write(self.repo / ".github/workflows/ci.yml", "name: ci\n")
        scope = run_scanners.collect_scope(["."], self.repo)
        self.assertEqual(scope[0], "-shellcheck=evil/.github/workflows/a.yml")
        cmd = run_scanners.actionlint_command(scope, shellcheck=None, pyflakes=None)
        separator = cmd.index("--")
        self.assertEqual(cmd[separator + 1 :], scope)  # every path after "--"
        self.assertEqual(run_scanners.zizmor_command(["-x"])[-2:], ["--", "-x"])

    def test_tools_are_never_taken_from_the_reviewed_repository(self) -> None:
        planted = self.executable(self.repo / "zizmor", f"touch {self.marker}")
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(self.repo), ".", ""])}):
            self.assertIsNone(run_scanners.find_tool("zizmor", [self.repo.resolve()]))
            status, _ = run_scanners.run_zizmor(["."], [], self.repo)
        self.assert_skipped_inside(status)
        self.assertFalse(self.marker.exists())
        self.assertTrue(planted.exists())
        real = self.executable(self.bin / "zizmor", "exit 0")
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(self.repo), str(self.bin)])}):
            self.assertEqual(run_scanners.find_tool("zizmor", [self.repo.resolve()]), str(real.resolve()))

    def test_unreadable_path_entries_are_skipped(self) -> None:
        locked = self.bin.parent / "locked"
        locked.mkdir()
        real = self.executable(self.bin / "actionlint", "exit 0")
        locked.chmod(0)
        try:
            with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(locked / "sub"), str(self.bin)])}):
                self.assertEqual(run_scanners.find_tool("actionlint", [self.repo.resolve()]), str(real.resolve()))
        finally:
            locked.chmod(0o755)

    def test_external_linters_are_passed_by_absolute_path(self) -> None:
        # A shellcheck inside the reviewed repository must never run, even if
        # its folder is on PATH before the real one.
        support.write(self.repo / ".github/workflows/ci.yml", "name: ci\n")
        self.executable(self.repo / "tools" / "shellcheck", f"touch {self.marker}")
        real = self.executable(self.bin / "shellcheck", "exit 0")
        lint = self.executable(self.bin / "actionlint", 'case "$1" in -version) echo 9.9.9;; *) printf "%s\\n" "$@" > ARGS; echo "[]";; esac')
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(self.repo / "tools"), str(self.bin)])}):
            status, _ = run_scanners.run_actionlint(
                [".github/workflows/ci.yml"], self.repo, external=True, roots=[self.repo.resolve()]
            )
        self.assertTrue(lint.exists())
        self.assertIn(f"-shellcheck={real.resolve()}", status["command"])
        self.assertTrue(status["external_linters"]["shellcheck"])
        self.assertFalse(self.marker.exists())

    def test_tools_are_found_when_only_a_subfolder_is_reviewed(self) -> None:
        # Running from a folder that holds the tool (for example the home
        # folder) while reviewing a project inside it must still find it.
        real = self.executable(self.bin / "zizmor", "exit 0")
        project = self.bin.parent / "project"
        project.mkdir()
        with mock.patch.object(Path, "home", return_value=self.bin.parent):
            roots = run_scanners.review_roots(["project"], self.bin.parent)
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            self.assertEqual(run_scanners.find_tool("zizmor", roots), str(real.resolve()))

    def test_reviewing_one_file_protects_the_whole_repository(self) -> None:
        # A tool folder elsewhere in the repository, such as node_modules/.bin
        # put on PATH by npm or direnv, must not run when only one workflow
        # is reviewed: with git, and without git (the .github folder marks
        # the root).
        for git in (True, False):
            with self.subTest(git=git):
                if git:
                    (self.repo / ".git").mkdir(parents=True)
                else:
                    (self.repo / ".git").rmdir()
                support.write(self.repo / ".github/workflows/ci.yml", "name: ci\n")
                self.executable(self.repo / "node_modules/.bin/zizmor", f"touch {self.marker}")
                with mock.patch.dict(os.environ, {"PATH": str(self.repo / "node_modules/.bin")}):
                    status, _ = run_scanners.run_zizmor([".github/workflows/ci.yml"], [".github/workflows/ci.yml"], self.repo)
                self.assert_skipped_inside(status)
                self.assertFalse(self.marker.exists())

    def test_a_symlink_chosen_by_the_repository_does_not_move_the_root(self) -> None:
        # .github/workflows/ci.yml links to a file outside the repository;
        # the repository itself must stay protected.
        (self.repo / ".git").mkdir(parents=True)
        outside = self.bin.parent / "elsewhere" / "file.yml"
        support.write(outside, "name: x\n")
        (self.repo / ".github/workflows").mkdir(parents=True)
        (self.repo / ".github/workflows/ci.yml").symlink_to(outside)
        self.executable(self.repo / "node_modules/.bin/zizmor", f"touch {self.marker}")
        base = self.bin.parent
        with mock.patch.object(Path, "home", return_value=base), \
                mock.patch.dict(os.environ, {"PATH": str(self.repo / "node_modules/.bin")}):
            self.assertIn(self.repo.resolve(), run_scanners.review_roots(["repo/.github/workflows/ci.yml"], base))
            status, _ = run_scanners.run_zizmor(["repo/.github/workflows/ci.yml"], [], base)
        self.assert_skipped_inside(status)
        self.assertFalse(self.marker.exists())

    def test_a_reviewed_symlink_into_another_repository_protects_that_repository(self) -> None:
        # Run from a trusted folder; the argument links to a subfolder of a
        # hostile repository, whose own tool folder is on PATH.
        hostile = self.bin.parent / "hostile"
        (hostile / ".git").mkdir(parents=True)
        (hostile / "sub").mkdir()
        self.executable(hostile / "node_modules/.bin/zizmor", f"touch {self.marker}")
        trusted = self.bin.parent / "trusted"
        trusted.mkdir()
        (trusted / "review-me").symlink_to(hostile / "sub", target_is_directory=True)
        with mock.patch.dict(os.environ, {"PATH": str(hostile / "node_modules/.bin")}):
            self.assertIn(hostile.resolve(), run_scanners.review_roots(["review-me"], trusted))
            status, _ = run_scanners.run_zizmor(["review-me"], [], trusted)
        self.assert_skipped_inside(status)
        self.assertFalse(self.marker.exists())

    def test_the_outermost_repository_is_the_root(self) -> None:
        # A submodule (or a planted .git folder) at .github must not shrink it.
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / ".github/.git").mkdir(parents=True)
        support.write(self.repo / ".github/workflows/ci.yml", "name: ci\n")
        base = self.bin.parent
        with mock.patch.object(Path, "home", return_value=base):
            roots = run_scanners.review_roots(["repo/.github/workflows/ci.yml"], base)
        self.assertEqual(roots, [self.repo.resolve()])

    def test_a_tree_without_git_is_protected_from_its_root(self) -> None:
        # An archive download: no .git. Reviewing a subfolder from the root
        # (as the skill does) still protects the whole tree.
        support.write(self.repo / "actions/setup/action.yml", "name: setup\n")
        self.executable(self.repo / "node_modules/.bin/zizmor", f"touch {self.marker}")
        with mock.patch.dict(os.environ, {"PATH": str(self.repo / "node_modules/.bin")}):
            for path in ("actions/setup", "does/not/exist", "actions/setup/action.yml"):
                with self.subTest(path=path):
                    status, _ = run_scanners.run_zizmor([path], [], self.repo)
                    self.assert_skipped_inside(status)
        self.assertFalse(self.marker.exists())

    def test_a_dotfiles_repository_in_the_home_folder_does_not_hide_tools(self) -> None:
        home = self.bin.parent / "home"
        (home / ".git").mkdir(parents=True)
        real = self.executable(home / ".local/bin/zizmor", "exit 0")
        (home / "project").mkdir()
        with mock.patch.object(Path, "home", return_value=home):
            roots = run_scanners.review_roots(["project"], home)
        self.assertEqual(roots, [(home / "project").resolve()])
        with mock.patch.dict(os.environ, {"PATH": str(home / ".local/bin")}):
            self.assertEqual(run_scanners.find_tool("zizmor", roots), str(real.resolve()))

    def test_a_path_entry_that_reaches_the_repository_through_a_symlink_is_skipped(self) -> None:
        self.executable(self.repo / "tools" / "zizmor", f"touch {self.marker}")
        link = self.bin.parent / "link"
        link.symlink_to(self.repo, target_is_directory=True)
        with mock.patch.dict(os.environ, {"PATH": str(link / "tools")}):
            self.assertIsNone(run_scanners.find_tool("zizmor", [self.repo.resolve()]))

    def test_tools_inside_a_subfolder_of_the_repository_are_skipped(self) -> None:
        self.executable(self.repo / "tools" / "actionlint", f"touch {self.marker}")
        with mock.patch.dict(os.environ, {"PATH": str(self.repo / "tools")}):
            self.assertIsNone(run_scanners.find_tool("actionlint", [self.repo.resolve()]))

    def test_run_from_the_home_folder_with_dot_skips_with_a_reason(self) -> None:
        # The documented use is the repository root. Run from the home folder
        # with ".", the home folder is the tree under review, so tools in
        # ~/.local/bin are not run, and the status says why.
        home = self.bin.parent / "home"
        self.executable(home / ".local/bin/zizmor", f"touch {self.marker}")
        self.executable(home / ".local/bin/actionlint", f"touch {self.marker}")
        support.write(home / ".github/workflows/ci.yml", "name: ci\n")
        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(os.environ, {"PATH": str(home / ".local/bin")}):
            roots = run_scanners.review_roots(["."], home)
            self.assertEqual(roots, [home.resolve()])
            zizmor, _ = run_scanners.run_zizmor(["."], [".github/workflows/ci.yml"], home)
            actionlint, _ = run_scanners.run_actionlint([".github/workflows/ci.yml"], home, external=False, roots=roots)
        for status in (zizmor, actionlint):
            self.assert_skipped_inside(status)
            self.assertIn(str((home / ".local/bin").resolve()), status["error"])
        self.assertFalse(self.marker.exists())

    def test_a_tool_that_links_into_the_reviewed_tree_is_not_run(self) -> None:
        planted = self.executable(self.repo / ".venv" / "bin" / "zizmor", f"touch {self.marker}")
        (self.bin / "zizmor").symlink_to(planted)  # outside folder, inside target
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            self.assertIsNone(run_scanners.find_tool("zizmor", [self.repo.resolve()]))
            status, _ = run_scanners.run_zizmor(["."], [], self.repo)
        self.assert_skipped_inside(status)
        self.assertFalse(self.marker.exists())

    def test_a_symlink_loop_on_path_is_skipped(self) -> None:
        loop = self.bin.parent / "loop"
        loop.symlink_to(loop)
        real = self.executable(self.bin / "zizmor", "exit 0")
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(loop), str(self.bin)])}):
            self.assertEqual(run_scanners.find_tool("zizmor", [self.repo.resolve()]), str(real.resolve()))

    def test_the_outside_copy_runs_when_the_tree_has_one_too(self) -> None:
        self.executable(self.repo / "node_modules" / ".bin" / "zizmor", f"touch {self.marker}")
        log = self.bin.parent / "ran.txt"
        self.executable(self.bin / "zizmor", f'case "$1" in --version) echo "zizmor 9.9.9";; *) echo outside >> {log}; echo "[]";; esac')
        support.write(self.repo / ".github/workflows/ci.yml", "name: ci\n")
        path = os.pathsep.join([str(self.repo / "node_modules" / ".bin"), str(self.bin)])
        with mock.patch.dict(os.environ, {"PATH": path}):
            status, _ = run_scanners.run_zizmor(["."], [".github/workflows/ci.yml"], self.repo)
        self.assertEqual(status["status"], "ran")
        self.assertEqual(log.read_text(), "outside\n")
        self.assertFalse(self.marker.exists())

    def test_a_tool_on_path_nowhere_is_not_installed(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            status, _ = run_scanners.run_zizmor(["."], [], self.repo)
        self.assertEqual((status["status"], status["error"]), ("not installed", None))


class PathHandlingTest(unittest.TestCase):
    def test_rel_gives_one_spelling(self) -> None:
        cwd = Path("/work/repo")
        self.assertEqual(run_scanners._rel("./.github/workflows/ci.yml", cwd), ".github/workflows/ci.yml")
        self.assertEqual(run_scanners._rel("../repo/a/../ci.yml", cwd), "ci.yml")
        self.assertEqual(run_scanners._rel("/work/repo/x.yml", cwd), "x.yml")
        self.assertEqual(run_scanners._rel("../other/x.yml", cwd), "/work/other/x.yml")

    def test_completed_lines_with_spaces(self) -> None:
        log = " INFO audit: zizmor: completed ./.github/workflows/my wf.yml\n"
        self.assertEqual(run_scanners.completed_files(log, Path("/repo")), {".github/workflows/my wf.yml"})

    def test_named_files_must_be_workflows_or_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (".github/labeler.yml", ".github/workflows/ci.yml", "act/action.yaml"):
                support.write(root / rel, "x: 1\n")
            scope = run_scanners.collect_scope([".github/labeler.yml", ".github/workflows/ci.yml", "act/action.yaml"], root)
        self.assertEqual(scope, [".github/workflows/ci.yml", "act/action.yaml"])

    def test_rust_log_is_not_passed_on(self) -> None:
        with mock.patch.dict(os.environ, {"RUST_LOG": "warn"}):
            self.assertNotIn("RUST_LOG", run_scanners.scanner_env())

    def test_duplicate_findings_are_dropped(self) -> None:
        finding = {"tool": "zizmor", "rule": "x", "gha_id": "GHA-OTH-001", "role": "finding", "file": "a.yml", "line": 3}
        self.assertEqual(run_scanners.dedupe([finding, dict(finding), {**finding, "line": 4}]), [finding, {**finding, "line": 4}])


class RunToolsTest(unittest.TestCase):
    """Runs the script against fake zizmor and actionlint executables."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.bin = base / "bin"
        self.bin.mkdir()
        self.repo = base / "repo"
        support.write(self.repo / ".github/workflows/ci.yml", "name: x\n")
        support.write(self.repo / ".github/workflows/bad.yml", "x: [\n")
        self.log = base / "calls.log"
        self.env = mock.patch.dict(os.environ, {"PATH": str(self.bin)})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self._tmp.cleanup()

    def fake(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(FAKE.format(log=self.log, body=body), encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def report(self, *paths: str, saved: dict[str, str] | None = None) -> dict[str, Any]:
        saved = saved or {}
        args = argparse.Namespace(
            paths=list(paths), no_external_linters=True,
            zizmor_json=saved.get("zizmor"), actionlint_json=saved.get("actionlint"),
        )
        return run_scanners.build_report(args, self.repo)

    def test_nothing_installed(self) -> None:
        report = self.report()
        self.assertEqual({k: v["status"] for k, v in report["tools"].items()}, {"zizmor": "not installed", "actionlint": "not installed"})
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["scope"], [".github/workflows/bad.yml", ".github/workflows/ci.yml"])

    def test_both_run_and_skipped_files_are_reported(self) -> None:
        finding = json.dumps([zizmor_finding("unpinned-uses", 1)])
        stderr = ZIZMOR_STDERR.replace("\n", "\\n")
        self.fake("zizmor", f"printf '{stderr}' >&2\necho '{finding}'")
        lint = json.dumps([{"message": "m", "filepath": ".github/workflows/bad.yml", "line": 1, "column": 0, "kind": "syntax-check"}])
        self.fake("actionlint", f"echo '{lint}'\nexit 1")
        report = self.report()
        zizmor, actionlint = report["tools"]["zizmor"], report["tools"]["actionlint"]
        self.assertEqual((zizmor["status"], zizmor["version"], zizmor["skipped_files"]), ("ran", "9.9.9", [".github/workflows/bad.yml"]))
        self.assertEqual((actionlint["status"], actionlint["version"], actionlint["exit_code"]), ("ran", "8.8.8", 1))
        self.assertEqual([(f["tool"], f["gha_id"]) for f in report["findings"]], [("actionlint", "GHA-HYG-002"), ("zizmor", "GHA-SEC-001")])
        calls = self.log.read_text(encoding="utf-8")
        self.assertIn("--offline", calls)
        self.assertNotIn("--fix", calls)
        self.assertEqual(zizmor["command"][0], "zizmor")  # no absolute path in the output

    def test_failures(self) -> None:
        self.fake("zizmor", "echo 'boom' >&2\nexit 1")
        self.fake("actionlint", "echo 'not json'\nexit 1")
        tools = self.report()["tools"]
        self.assertEqual((tools["zizmor"]["status"], tools["zizmor"]["error"]), ("failed", "boom"))
        self.assertEqual(tools["actionlint"]["status"], "failed")
        self.assertIn("not JSON", tools["actionlint"]["error"])

    def test_no_inputs_and_no_workflows(self) -> None:
        self.fake("zizmor", "exit 3")
        self.fake("actionlint", "echo '[]'")
        tools = self.report("nothing-here")["tools"]
        self.assertEqual((tools["zizmor"]["status"], tools["zizmor"]["error"]), ("skipped", "no workflow or action files in scope"))
        self.assertEqual(tools["actionlint"]["status"], "skipped")

    def test_zizmor_that_audited_nothing_has_failed(self) -> None:
        # zizmor exits 3 when it could parse none of the files in scope; that
        # must never read as a clean scan.
        self.fake("zizmor", "echo 'fatal: no audit was performed' >&2\nexit 3")
        self.fake("actionlint", "echo '[]'")
        zizmor = self.report()["tools"]["zizmor"]
        self.assertEqual(zizmor["status"], "failed")
        self.assertIn("none of the 2 file(s)", zizmor["error"])
        self.assertEqual(zizmor["skipped_files"], [".github/workflows/bad.yml", ".github/workflows/ci.yml"])

    def test_missing_or_broken_output_is_a_failure(self) -> None:
        cases = {
            ("zizmor", ""): "printed no output",
            ("zizmor", "echo garbage"): "not JSON",
            ("actionlint", ""): "printed no output",
            ("actionlint", "echo '[]'\nexit 3"): None,  # exit 3: actionlint itself failed
            ("actionlint", "echo '[]'\nexit 1"): "listed none",
            ("actionlint", "echo '{}'"): "not a JSON list",
        }
        for (tool, body), message in cases.items():
            with self.subTest(tool=tool, body=body):
                self.fake("zizmor", "echo '[]'")
                self.fake("actionlint", "echo '[]'")
                self.fake(tool, body)
                status = self.report()["tools"][tool]
                self.assertEqual(status["status"], "failed")
                if message:
                    self.assertIn(message, status["error"])

    def test_timeout(self) -> None:
        self.fake("zizmor", "echo '[]'")
        with mock.patch.object(run_scanners, "run_command", side_effect=subprocess.TimeoutExpired("zizmor", 1)):
            status, raw = run_scanners.run_zizmor(["."], [], self.repo)
        self.assertEqual((status["status"], raw), ("failed", []))
        self.assertIn("timed out", status["error"])

    def test_saved_output_mode_runs_nothing(self) -> None:
        self.fake("zizmor", "exit 7")
        saved = self.repo.parent / "z.json"
        saved.write_text(json.dumps([zizmor_finding("artipacked", 2)]), encoding="utf-8")
        report = self.report(saved={"zizmor": str(saved)})
        self.assertEqual(report["tools"]["zizmor"]["status"], "from file")
        self.assertEqual(report["tools"]["zizmor"]["source"], "z.json")
        self.assertEqual(report["tools"]["actionlint"]["status"], "not run")
        self.assertEqual(report["findings"][0]["gha_id"], "GHA-SEC-007")
        self.assertFalse(self.log.exists())

    def test_empty_or_invalid_saved_output_is_a_failure(self) -> None:
        for content, message in (("", "empty"), ("{}", "JSON list"), ("not json", "Expecting value")):
            with self.subTest(content=content):
                saved = self.repo.parent / "z.json"
                saved.write_text(content, encoding="utf-8")
                report = self.report(saved={"zizmor": str(saved)})
                self.assertEqual(report["tools"]["zizmor"]["status"], "failed")
                self.assertIn(message, report["tools"]["zizmor"]["error"])
                self.assertEqual(report["findings"], [])

    def test_unreadable_saved_findings_are_counted(self) -> None:
        saved = self.repo.parent / "z.json"
        saved.write_text(json.dumps([{**zizmor_finding("artipacked", 2), "locations": []}, 7]), encoding="utf-8")
        report = self.report(saved={"zizmor": str(saved)})
        self.assertEqual(report["unparsed"], {"zizmor": 2, "actionlint": 0})

    def test_the_review_writes_nothing(self) -> None:
        self.fake("zizmor", "echo '[]'")
        self.fake("actionlint", "echo '[]'")
        before = sorted(p.as_posix() for p in self.repo.rglob("*"))
        self.report()
        self.assertEqual(sorted(p.as_posix() for p in self.repo.rglob("*")), before)


if __name__ == "__main__":
    unittest.main()
