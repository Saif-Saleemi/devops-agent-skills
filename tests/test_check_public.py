"""Tests for scripts/check_public.sh.

Each test builds a small git repository in a temporary folder and runs the
script with fake `gitleaks` and `gh` first on PATH, so no network is used.
Every string that the script must flag is built at runtime: written out
literally, this file would itself be a hit in the repository's history.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from . import support

SCRIPT = support.SCRIPTS / "check_public.sh"
NAME, EMAIL = "Saif", "75223488+Saif-Saleemi@users.noreply.github.com"
WORD = "plon" + "kwisp"          # an invented denylist word
OTHER_WORD = "vex" + "marrow"    # an invented word that never appears
TRAILER = "Co" + "-authored-by: Someone <someone@example.com>"
FOOTER = "Generated with " + "[Cl" + "aude Code](https://example.com/x)"
ROBOT = chr(0x1F916)

FAKE_GITLEAKS = "#!/bin/sh\nexit \"${FAKE_GITLEAKS_RC:-0}\"\n"
FAKE_GH = """#!/bin/sh
case "$1 $2" in
  "auth status") exit "${FAKE_GH_AUTH_RC:-0}" ;;
  "repo view") echo "example-org/example-app" ;;
  "pr list") cat "$FAKE_GH_DIR/pr.txt" 2>/dev/null ;;
  "issue list") cat "$FAKE_GH_DIR/issue.txt" 2>/dev/null ;;
  "api graphql") cat "$FAKE_GH_DIR/graphql.txt" 2>/dev/null ;;
  api*) cat "$FAKE_GH_DIR/api.txt" 2>/dev/null ;;
esac
exit 0
"""


class CheckPublicTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.gh_dir = self.base / "gh"
        self.gh_dir.mkdir()
        for name, body in (("gitleaks", FAKE_GITLEAKS), ("gh", FAKE_GH)):
            path = self.bin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.base / "home"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "FAKE_GH_DIR": str(self.gh_dir),
            "LC_ALL": "C",
        }
        self.git("init", "-q", "-b", "main")
        self.denylist = self.write_denylist(f"# invented words\n{WORD}\n{OTHER_WORD}\n")
        self.commit({"README.md": "# demo\n\nAn invented example-app.\n"}, "chore: initial commit")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------ helpers
    def git(self, *args: str, env: dict[str, str] | None = None) -> str:
        identity = {
            "GIT_AUTHOR_NAME": NAME, "GIT_AUTHOR_EMAIL": EMAIL,
            "GIT_COMMITTER_NAME": NAME, "GIT_COMMITTER_EMAIL": EMAIL,
        }
        result = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
            cwd=self.repo, env={**self.env, **identity, **(env or {})},
            capture_output=True, text=True, check=True,
        )
        return result.stdout

    def commit(self, files: dict[str, str | bytes | None], message: str, env: dict[str, str] | None = None) -> None:
        for rel, content in files.items():
            path = self.repo / rel
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message, env=env)

    def write_denylist(self, text: str, name: str = "denylist.txt") -> Path:
        path = self.base / name
        path.write_bytes(text.encode())
        return path

    def run_check(self, args: tuple[str, ...] = (), denylist: Path | None = None,
                  env: dict[str, str] | None = None, skip_github: bool = True) -> subprocess.CompletedProcess[str]:
        argv = ["bash", str(SCRIPT), "--denylist", str(denylist or self.denylist)]
        if skip_github:
            argv.append("--skip-github")
        return subprocess.run([*argv, *args], cwd=self.repo, env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=120)

    def assert_fails(self, check: str, expected_in_output: str | None = None, *, denylist: Path | None = None,
                     env: dict[str, str] | None = None, skip_github: bool = True) -> str:
        result = self.run_check(denylist=denylist, env=env, skip_github=skip_github)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"FAIL {check}", result.stdout)
        if expected_in_output:
            self.assertIn(expected_in_output, result.stdout)
        return result.stdout

    def assert_clean(self, *, denylist: Path | None = None, skip_github: bool = True) -> str:
        result = self.run_check(denylist=denylist, skip_github=skip_github)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("FAIL", result.stdout)
        return result.stdout

    def assert_setup_error(self, message: str, *, args: tuple[str, ...] = (), denylist: Path | None = None,
                           env: dict[str, str] | None = None, skip_github: bool = True) -> None:
        result = self.run_check(args, denylist=denylist, env=env, skip_github=skip_github)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)

    # ------------------------------------------------------------- setup
    def test_clean_repository_passes(self) -> None:
        out = self.assert_clean()
        self.assertIn("PASS denylist (2 entries)", out)
        self.assertIn("SKIPPED remote refs and GitHub text", out)

    def test_denylist_missing_empty_or_comments_only_fails_closed(self) -> None:
        self.assert_setup_error("denylist not found", denylist=self.base / "nope.txt")
        self.assert_setup_error("no entries", denylist=self.write_denylist(""))
        self.assert_setup_error("no entries", denylist=self.write_denylist("# only a comment\n\n   \r\n"))
        # The default path is under HOME, which has none.
        result = subprocess.run(["bash", str(SCRIPT), "--skip-github"], cwd=self.repo,
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn(".config/devops-agent-skills/denylist.txt", result.stderr)

    def test_denylist_inside_the_repository_is_refused(self) -> None:
        inside = self.repo / "deny.txt"
        inside.write_text(WORD + "\n", encoding="utf-8")
        self.assert_setup_error("outside the repository", denylist=inside)

    def test_crlf_and_blank_lines_in_the_denylist(self) -> None:
        crlf = self.write_denylist(f"\r\n# c\r\n  {WORD}  \r\n\r\n", "crlf.txt")
        self.assert_clean(denylist=self.write_denylist(f"\r\n# c\r\n  {OTHER_WORD}  \r\n\r\n", "crlf-other.txt"))
        self.commit({"notes.md": f"a note about {WORD.upper()}\n"}, "docs: add notes")
        self.assert_fails("denylist", WORD.upper(), denylist=crlf)

    def test_not_a_repository_and_unknown_arguments(self) -> None:
        outside = self.base / "plain"
        outside.mkdir()
        result = subprocess.run(["bash", str(SCRIPT), "--denylist", str(self.denylist), "--skip-github"],
                                cwd=outside, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not inside a git repository", result.stderr)
        self.assert_setup_error("unknown argument: --bogus", args=("--bogus",))

    # ---------------------------------------------------------- denylist
    def test_denylist_hit_in_head(self) -> None:
        self.commit({"docs/team.md": f"Owner: {WORD}\n"}, "docs: add team")
        out = self.assert_fails("denylist", f"Owner: {WORD}")
        self.assertNotIn(OTHER_WORD, out)  # entries without a hit are never printed

    def test_denylist_hit_only_in_history(self) -> None:
        self.commit({"docs/team.md": f"Owner: {WORD}\n"}, "docs: add team")
        self.commit({"docs/team.md": None}, "docs: remove team")
        self.assert_fails("denylist", WORD)

    def test_denylist_hit_in_a_commit_message_and_a_branch_name(self) -> None:
        self.commit({"a.txt": "x\n"}, f"fix: as {WORD} asked")
        self.assert_fails("denylist", f"as {WORD} asked")
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.git("branch", f"feat/{WORD}-work")
        self.assert_fails("denylist", f"refs/heads/feat/{WORD}-work")

    def test_denylist_hit_in_the_oldest_commit_of_a_large_history(self) -> None:
        # More than a pipe buffer of history after the hit: an early-exit
        # grep in a pipe under pipefail would lose it.
        shutil.rmtree(self.repo)
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit({"first.md": f"{WORD}\n"}, "chore: first")
        self.commit({"first.md": None}, "chore: remove first")
        filler = "".join(f"line {i} of invented filler text for the history size\n" for i in range(30000))
        self.commit({"filler.txt": filler}, "chore: add filler")
        self.commit({"filler.txt": filler.replace("filler", "padding")}, "chore: change filler")
        self.assertGreater(len(self.git("log", "-p")), 2_000_000)
        self.assert_fails("denylist", WORD)

    def test_many_hits_still_fail_and_are_cut_at_50(self) -> None:
        # A long hit list must not end the run as an error (exit 2).
        self.commit({"docs/many.md": "".join(f"{WORD} line {i}\n" for i in range(3000))}, "docs: many")
        out = self.assert_fails("denylist", "(first 50 shown)")
        self.assertIn("PASS binaries", out)  # the later checks still ran

    def test_content_added_only_by_a_merge_commit_is_checked(self) -> None:
        # One merge resolution adds the word and a later one removes it, so
        # only the merges' own diffs ever show it.
        for topic, change in (("topic1", {"resolution.md": f"resolved by {WORD}\n"}), ("topic2", {"resolution.md": None})):
            self.git("checkout", "-q", "-b", topic)
            self.commit({f"{topic}.md": f"{topic}\n"}, f"feat: {topic}")
            self.git("checkout", "-q", "main")
            self.git("merge", "-q", "--no-ff", "--no-commit", topic)
            for rel, content in change.items():
                if content is None:
                    (self.repo / rel).unlink()
                else:
                    (self.repo / rel).write_text(content, encoding="utf-8")
            self.git("add", "-A")
            self.git("commit", "-q", "-m", f"Merge branch '{topic}'")
            self.git("branch", "-q", "-D", topic)
        self.assertNotIn(WORD, self.git("log", "--all", "-p"))  # plain log -p shows no merge diff
        self.assert_fails("denylist", f"resolved by {WORD}")

    def test_control_characters_are_not_printed(self) -> None:
        self.commit({"docs/esc.md": f"{WORD} \x1b[2J\x1b]0;title\x07 end\n"}, "docs: esc")
        out = self.assert_fails("denylist", WORD)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)

    # -------------------------------------------------------- identities
    def test_a_foreign_author_fails(self) -> None:
        self.commit({"a.txt": "x\n"}, "feat: a", env={"GIT_AUTHOR_NAME": "Bo", "GIT_AUTHOR_EMAIL": "bo@example.com"})
        self.assert_fails("identities", "author: Bo <bo@example.com>")

    def test_the_github_web_committer_is_allowed_but_not_as_author(self) -> None:
        web = {"GIT_COMMITTER_NAME": "GitHub", "GIT_COMMITTER_EMAIL": "noreply@github.com"}
        self.commit({"a.txt": "x\n"}, "feat: a (#1)", env=web)
        self.assert_clean()
        self.commit({"b.txt": "y\n"}, "feat: b", env={"GIT_AUTHOR_NAME": "GitHub", "GIT_AUTHOR_EMAIL": "noreply@github.com"})
        self.assert_fails("identities", "author: GitHub <noreply@github.com>")

    def test_a_foreign_tagger_fails(self) -> None:
        self.git("tag", "-a", "v0.0.1", "-m", "v0.0.1", env={"GIT_COMMITTER_NAME": "Bo", "GIT_COMMITTER_EMAIL": "bo@example.com"})
        self.assert_fails("identities", "tagger: Bo <bo@example.com>")

    # ------------------------------------------------------- attribution
    def test_attribution_trailer_footer_and_robot(self) -> None:
        self.commit({"a.txt": "x\n"}, f"feat: a\n\n{TRAILER}\n")
        self.assert_fails("attribution", TRAILER)
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "-q", "--prune=now")
        self.commit({"PR.md": f"# PR\n\n{FOOTER}\n"}, "docs: add pr")
        self.assert_fails("attribution", FOOTER)
        self.commit({"PR.md": f"# PR\n\n{ROBOT} done\n"}, "docs: change pr")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.assert_fails("attribution", f"{ROBOT} done")

    def test_attribution_words_in_rules_are_not_flagged(self) -> None:
        self.commit({
            "CLAUDE.md": "# Rules\n\nNo Co-authored-by, Assisted-by or Claude-Session lines, and no\n"
                         "\"Generated with\" footers.\n",
            "evals.json": "the plan, which I generated with `terraform show -json tfplan`\n",
        }, "docs: add rules")
        self.assert_clean()

    # ----------------------------------------------------------- patterns
    def test_each_pattern_hit_and_its_allowed_twin(self) -> None:
        cases = {
            "email": ("contact " + "jo.doe@" + "blorbmail" + ".io", "contact jo@example.com or ops@mail.example.org"),
            "account id": ("account " + "4444" + "55556666", "account 123456789012"),
            "aws key": ("key " + "AK" + "IA" + "QZ" * 8, "key " + "AK" + "IAIOSFODNN7" + "EXAMPLE"),
            "ipv4": ("server " + "8.8" + ".4.4", "subnets 10.0.0.0/16, 192.0.2.10, 0.0.0.0/0 and 172.16.0.1"),
            "internal host": ("db01." + "corp" + " is down", "the corporate network"),
            "url host": ("see https://" + "wiki.blorb" + "corp.io/page", "see https://github.com/example-org/x and https://docs.example.com"),
        }
        for name, (hit, allowed) in cases.items():
            with self.subTest(name):
                self.commit({"case.md": allowed + "\n"}, f"docs: {name} allowed")
                self.assert_clean()
                self.commit({"case.md": hit + "\n"}, f"docs: {name} hit")
                self.assert_fails("patterns", f"{name}: ")
                self.git("reset", "-q", "--hard", "HEAD~2")
                self.git("reflog", "expire", "--expire=now", "--all")
                self.git("gc", "-q", "--prune=now")

    def test_decorators_and_diff_marks_are_not_emails(self) -> None:
        # Joined from lines: in this file's own text no letter may sit right
        # before the "@", or the file would be a hit itself.
        lines = ["import unittest", "", "", "@unittest.skipIf(True, 'x')", "def f():", "    pass", ""]
        self.commit({"t.py": "\n".join(lines)}, "test: add t")
        self.assert_clean()

    # ----------------------------------------------------------- binaries
    def test_binaries_in_head_and_history(self) -> None:
        self.commit({"docs/demo/demo.gif": b"GIF89a\x00\x01\x02"}, "docs: add the demo")
        self.assert_clean()
        self.commit({"img/logo.png": b"\x89PNG\x00\x01"}, "docs: add a logo")
        self.assert_fails("binaries", "img/logo.png")
        self.commit({"img/logo.png": None}, "docs: remove the logo")
        self.assert_fails("binaries", "history binary: img/logo.png")

    def test_a_binary_without_an_image_name(self) -> None:
        self.commit({"tools/blob.dat": b"\x00\x01\x02\x03"}, "chore: add a blob")
        self.assert_fails("binaries", "HEAD binary: tools/blob.dat")

    # ----------------------------------------------------------- gitleaks
    def test_gitleaks_findings_and_failures(self) -> None:
        self.assert_fails("gitleaks", "leaks in history", env={"FAKE_GITLEAKS_RC": "1"})
        self.assert_setup_error("gitleaks failed (3)", env={"FAKE_GITLEAKS_RC": "3"})

    # ------------------------------------------------------------- GitHub
    def make_origin(self) -> Path:
        origin = self.base / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=self.env)
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "main")
        return origin

    def test_github_text_is_checked(self) -> None:
        self.make_origin()
        (self.gh_dir / "pr.txt").write_text("pr#1 title: feat: a\npr#1 body: thanks\n", encoding="utf-8")
        out = self.assert_clean(skip_github=False)
        self.assertIn("PASS remote refs", out)
        self.assertIn("PASS GitHub text", out)
        (self.gh_dir / "pr.txt").write_text(f"pr#1 body: reviewed by {WORD}\n", encoding="utf-8")
        self.assert_fails("GitHub text", f"reviewed by {WORD}", skip_github=False)
        (self.gh_dir / "pr.txt").write_text(f"pr#1 body: {FOOTER}\n", encoding="utf-8")
        self.assert_fails("GitHub text", FOOTER, skip_github=False)
        (self.gh_dir / "pr.txt").write_text("", encoding="utf-8")
        (self.gh_dir / "graphql.txt").write_text("issues#3 edit: mail " + "jo.doe@" + "blorbmail" + ".io\n", encoding="utf-8")
        self.assert_fails("GitHub text", "email: ", skip_github=False)
        (self.gh_dir / "graphql.txt").write_text("", encoding="utf-8")
        (self.gh_dir / "api.txt").write_text("review comment: see https://" + "ci.blorb" + "corp.io/job/1\n", encoding="utf-8")
        self.assert_fails("GitHub text", "url host: ", skip_github=False)

    def test_github_needs_gh_login_and_all_remote_refs(self) -> None:
        self.assert_setup_error("no origin remote", skip_github=False)
        origin = self.make_origin()
        self.assert_setup_error("not logged in", skip_github=False, env={"FAKE_GH_AUTH_RC": "1"})
        # A ref on the remote that this clone has not fetched.
        other = self.base / "other"
        subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, env=self.env)
        identity = {**self.env, "GIT_AUTHOR_NAME": NAME, "GIT_AUTHOR_EMAIL": EMAIL,
                    "GIT_COMMITTER_NAME": NAME, "GIT_COMMITTER_EMAIL": EMAIL}
        (other / "b.txt").write_text("b\n", encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-q", "-m", "feat: b"], ["push", "-q", "origin", "HEAD:refs/pull/1/head"]):
            subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=other, check=True, env=identity)
        self.assert_setup_error("fetch them first", skip_github=False)
        # Present in the object store but reached by no local ref (only
        # FETCH_HEAD): the history checks would not see it, so it still fails.
        self.git("fetch", "-q", "origin", "refs/pull/1/head")
        self.git("cat-file", "-e", self.git("rev-parse", "FETCH_HEAD").strip())
        self.assert_setup_error("not a local ref at the same commit: refs/pull/1/head", skip_github=False)
        self.git("fetch", "-q", "origin", "+refs/pull/*/head:refs/pull/*/head")
        # GitHub's own test merges (refs/pull/N/merge) are not required.
        subprocess.run(["git", "push", "-q", "origin", "HEAD:refs/pull/1/merge"], cwd=other, check=True, env=identity)
        out = self.assert_clean(skip_github=False)
        self.assertIn("1 GitHub test merge(s) skipped", out)


if __name__ == "__main__":
    unittest.main()
