"""Tests for scripts/check_public.sh.

Each test builds a small git repository in a temporary folder and runs the
script with fake `gitleaks` and `gh` first on PATH, so no network is used.
The fake `gh` can fail one call at a time, and pipes canned JSON through the
real `jq` when a test gives JSON, so the script's jq programs are tested
too. Every string that the script must flag is built at runtime: written
out literally, this file would itself be a hit in the repository's history.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from collections.abc import Mapping
from typing import Any

from . import support

SCRIPT = support.SCRIPTS / "check_public.sh"
NAME, EMAIL = "Saif", "75223488+Saif-Saleemi@users.noreply.github.com"
IDENTITY = {"GIT_AUTHOR_NAME": NAME, "GIT_AUTHOR_EMAIL": EMAIL, "GIT_COMMITTER_NAME": NAME, "GIT_COMMITTER_EMAIL": EMAIL}
WORD = "plon" + "kwisp"          # an invented denylist word
OTHER_WORD = "vex" + "marrow"    # an invented word that never appears
TRAILER = "Co" + "-authored-by: Someone <someone@example.com>"
FOOTER = "Generated with " + "[Cl" + "aude Code](https://example.com/x)"
ROBOT = chr(0x1F916)
FOREIGN_EMAIL = "jo.doe@" + "blorbmail" + ".io"
HAS_JQ = shutil.which("jq") is not None

FAKE_GITLEAKS = """#!/bin/sh
echo "$*" >> "$FAKE_GITLEAKS_ARGS"
[ -n "$FAKE_GITLEAKS_LOG" ] && printf '%b\\n' "$FAKE_GITLEAKS_LOG"
case "$1" in dir) exit "${FAKE_GITLEAKS_DIR_RC:-${FAKE_GITLEAKS_RC:-0}}" ;; esac
exit "${FAKE_GITLEAKS_RC:-0}"
"""
# Keys: auth, repo, pr, issue, graphql-forced, graphql-pullRequests,
# graphql-issues, and api-<path after repos/OWNER/NAME/> with / as -, such as
# api-pulls-comments, api-actions-runs or api-pulls-1-reviews.
FAKE_GH = """#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
d = os.environ["FAKE_GH_DIR"]
def key():
    if args[:2] == ["auth", "status"]: return "auth"
    if args[:2] == ["repo", "view"]: return "repo"
    if args[:2] == ["pr", "list"]: return "pr"
    if args[:2] == ["issue", "list"]: return "issue"
    if args[:2] == ["api", "graphql"]:
        query = next((a for a in args if a.startswith("query=")), "")
        if "timelineItems" in query: return "graphql-forced"
        return "graphql-" + ("pullRequests" if "pullRequests(" in query else "issues")
    path = next(a for a in args[1:] if not a.startswith("-")).split("?")[0]
    return "api-" + "-".join(path.split("/")[3:])
k = key()
if k in os.environ.get("FAKE_GH_FAIL", "").split(","):
    print("fake gh: " + k + " failed", file=sys.stderr)
    sys.exit(1)
if k == "auth": sys.exit(0)
if k == "repo":
    print("example-org/example-app")
    sys.exit(0)
jq = args[args.index("--jq") + 1] if "--jq" in args else None
if jq and os.path.exists(os.path.join(d, k + ".json")):
    with open(os.path.join(d, k + ".json")) as handle:
        sys.exit(subprocess.run(["jq", "-r", jq], stdin=handle).returncode)
if os.path.exists(os.path.join(d, k + ".txt")):
    sys.stdout.write(open(os.path.join(d, k + ".txt")).read())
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
        self.leaks_args = self.base / "gitleaks-args.txt"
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
            "FAKE_GITLEAKS_ARGS": str(self.leaks_args),
            "LC_ALL": "C",
        }
        self.git("init", "-q", "-b", "main")
        self.denylist = self.write_denylist(f"# invented words\n{WORD}\n{OTHER_WORD}\n")
        self.commit({"README.md": "# demo\n\nAn invented example-app.\n"}, "chore: initial commit")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------ helpers
    def git(self, *args: str, env: dict[str, str] | None = None, cwd: Path | None = None) -> str:
        result = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
            cwd=cwd or self.repo, env={**self.env, **IDENTITY, **(env or {})},
            capture_output=True, text=True, check=True,
        )
        return result.stdout

    def commit(self, files: Mapping[str, str | bytes | None], message: str, env: dict[str, str] | None = None) -> None:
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

    def forget_commits(self, count: int) -> None:
        """Drop the last commits and every trace of them from the history."""
        self.git("reset", "-q", "--hard", f"HEAD~{count}")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "-q", "--prune=now")

    def write_denylist(self, text: str, name: str = "denylist.txt") -> Path:
        path = self.base / name
        path.write_bytes(text.encode())
        return path

    def gh_json(self, key: str, data: Any) -> None:
        (self.gh_dir / f"{key}.json").write_text(json.dumps(data), encoding="utf-8")

    def gh_text(self, key: str, text: str) -> None:
        (self.gh_dir / f"{key}.txt").write_text(text, encoding="utf-8")

    def run_check(self, args: tuple[str, ...] = (), denylist: Path | None = None, env: dict[str, str] | None = None,
                  skip_github: bool = True, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        argv = ["bash", str(SCRIPT), "--denylist", str(denylist or self.denylist)]
        if skip_github:
            argv.append("--skip-github")
        return subprocess.run([*argv, *args], cwd=cwd or self.repo, env={**self.env, **(env or {})},
                              capture_output=True, text=True, timeout=120)

    def assert_fails(self, check: str, expected_in_output: str | None = None, *, denylist: Path | None = None,
                     env: dict[str, str] | None = None, skip_github: bool = True) -> str:
        result = self.run_check(denylist=denylist, env=env, skip_github=skip_github)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"FAIL {check}", result.stdout)
        if expected_in_output:
            self.assertIn(expected_in_output, result.stdout)
        return result.stdout

    def assert_clean(self, *, denylist: Path | None = None, skip_github: bool = True,
                     env: dict[str, str] | None = None) -> str:
        result = self.run_check(denylist=denylist, skip_github=skip_github, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("FAIL", result.stdout)
        return result.stdout

    def assert_setup_error(self, message: str, *, args: tuple[str, ...] = (), denylist: Path | None = None,
                           env: dict[str, str] | None = None, skip_github: bool = True) -> None:
        result = self.run_check(args, denylist=denylist, env=env, skip_github=skip_github)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)

    def make_origin(self) -> Path:
        origin = self.base / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=self.env)
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "main")
        self.git("fetch", "-q", "origin")
        return origin

    def clone_and_push(self, origin: Path, files: dict[str, str], refspec: str) -> tuple[str, Path]:
        """Push a new commit to origin from another clone; return its SHA and the clone."""
        other = self.base / f"other-{len(list(self.base.glob('other-*')))}"
        subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, env=self.env)
        for rel, content in files.items():
            (other / rel).write_text(content, encoding="utf-8")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-q", "-m", "feat: other", cwd=other)
        self.git("push", "-q", "origin", f"HEAD:{refspec}", cwd=other)
        return self.git("rev-parse", "HEAD", cwd=other).strip(), other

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

    def test_a_relative_denylist_path_is_read_from_the_callers_folder(self) -> None:
        self.commit({"sub/note.md": f"{WORD}\n"}, "docs: note")
        shutil.copy(self.denylist, self.base / "rel.txt")
        result = subprocess.run(["bash", str(SCRIPT), "--denylist", "../../rel.txt", "--skip-github"],
                                cwd=self.repo / "sub", env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("FAIL denylist", result.stdout)

    def test_crlf_and_blank_lines_in_the_denylist(self) -> None:
        crlf = self.write_denylist(f"\r\n# c\r\n  {WORD}  \r\n\r\n", "crlf.txt")
        self.assert_clean(denylist=self.write_denylist(f"\r\n# c\r\n  {OTHER_WORD}  \r\n\r\n", "crlf-other.txt"))
        self.commit({"notes.md": f"a note about {WORD.upper()}\n"}, "docs: add notes")
        self.assert_fails("denylist", WORD.upper(), denylist=crlf)

    def test_a_non_ascii_entry_matches_in_any_case(self) -> None:
        name = "Zo" + chr(0xEB)  # an invented name with an accent
        self.commit({"team.md": f"Owner: {name.upper()}\n"}, "docs: team")
        self.assert_fails("denylist", "Owner: ", denylist=self.write_denylist(name + "\n", "accent.txt"))

    def test_not_a_repository_shallow_clones_and_unknown_arguments(self) -> None:
        outside = self.base / "plain"
        outside.mkdir()
        result = self.run_check(cwd=outside)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not inside a git repository", result.stderr)
        self.assert_setup_error("unknown argument: --bogus", args=("--bogus",))
        self.commit({"a.txt": "a\n"}, "feat: a")
        shallow = self.base / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", self.repo.as_uri(), str(shallow)], check=True, env=self.env)
        result = self.run_check(cwd=shallow)
        self.assertEqual(result.returncode, 2)
        self.assertIn("shallow clone", result.stderr)

    def test_replace_refs_and_grafts_are_refused(self) -> None:
        # They make git show other objects than the ones GitHub has.
        first = self.git("rev-parse", "HEAD").strip()
        self.commit({"b.md": "b\n"}, "feat: b")
        self.git("replace", self.git("rev-parse", "HEAD").strip(), first)
        self.assert_setup_error("replace refs or grafts")
        self.git("replace", "-d", self.git("rev-parse", "HEAD").strip())
        self.assert_clean()
        grafts = Path(self.git("rev-parse", "--git-path", "info/grafts").strip())
        (self.repo / grafts if not grafts.is_absolute() else grafts).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / grafts if not grafts.is_absolute() else grafts).write_text(first + "\n", encoding="utf-8")
        self.assert_setup_error("replace refs or grafts")

    def test_a_ref_to_a_blob_is_refused(self) -> None:
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo, env=self.env,
                              input=f"{WORD}\n", capture_output=True, text=True, check=True).stdout.strip()
        self.git("tag", "loose", blob)
        self.assert_setup_error("refs that are not commits")

    # ---------------------------------------------------------- denylist
    def test_denylist_hit_in_head(self) -> None:
        self.commit({"docs/team.md": f"Owner: {WORD}\n"}, "docs: add team")
        out = self.assert_fails("denylist", f"Owner: {WORD}")
        self.assertNotIn(OTHER_WORD, out)  # entries without a hit are never printed

    def test_denylist_hit_only_in_history(self) -> None:
        self.commit({"docs/team.md": f"Owner: {WORD}\n"}, "docs: add team")
        self.commit({"docs/team.md": None}, "docs: remove team")
        self.assert_fails("denylist", WORD)

    def test_denylist_hit_in_a_commit_message_a_branch_and_a_tag(self) -> None:
        self.commit({"a.txt": "x\n"}, f"fix: as {WORD} asked")
        self.assert_fails("denylist", f"as {WORD} asked")
        self.forget_commits(1)
        self.git("branch", f"feat/{WORD}-work")
        self.assert_fails("denylist", f"refs/heads/feat/{WORD}-work")
        self.git("branch", "-q", "-D", f"feat/{WORD}-work")
        self.git("tag", "-a", "v0.0.1", "-m", f"Release notes thanking {WORD}")
        self.assert_fails("denylist", f"tag: Release notes thanking {WORD}")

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

    def test_the_root_commit_is_read_whatever_the_git_config(self) -> None:
        shutil.rmtree(self.repo)
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "log.showRoot", "false")
        self.commit({"root.md": f"{WORD}\n"}, "chore: root")
        self.commit({"root.md": None, "b.md": "b\n"}, "chore: b")
        self.assertNotIn(f"+{WORD}", self.git("log", "-p"))  # hidden without --root
        self.assert_fails("denylist", f"+{WORD}")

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
            self.commit(change, f"Merge branch '{topic}'")
            self.git("branch", "-q", "-D", topic)
        self.assertNotIn(WORD, self.git("log", "--all", "-p"))  # plain log -p shows no merge diff
        self.assert_fails("denylist", f"resolved by {WORD}")

    def test_a_nul_byte_neither_hides_a_file_nor_passes_as_text(self) -> None:
        # Git reads a file with a NUL after its first 8000 bytes as text; grep
        # would call it binary and print nothing.
        body = "x" * 9000 + "\0" + f"\nOwner: {WORD}\nmail {FOREIGN_EMAIL}\n"
        self.commit({"docs/late-nul.md": body}, "docs: late nul")
        out = self.assert_fails("denylist", f"Owner: {WORD}")
        self.assertIn("FAIL patterns", out)
        self.assertIn("FAIL binaries", out)
        self.assertIn("HEAD NUL byte: docs/late-nul.md", out)
        self.commit({"docs/late-nul.md": None}, "docs: remove it")
        out = self.assert_fails("binaries", "history NUL byte in commit")
        self.assertIn(f"Owner: {WORD}", out)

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
    def test_attribution_trailer_footer_robot_and_tag_message(self) -> None:
        self.commit({"a.txt": "x\n"}, f"feat: a\n\n{TRAILER}\n")
        self.assert_fails("attribution", TRAILER)
        self.forget_commits(1)
        self.commit({"PR.md": f"# PR\n\n{FOOTER}\n"}, "docs: add pr")
        self.assert_fails("attribution", FOOTER)
        self.forget_commits(1)
        self.commit({"PR.md": f"# PR\n\n{ROBOT} done\n"}, "docs: add pr")
        self.assert_fails("attribution", f"{ROBOT} done")
        self.forget_commits(1)
        self.git("tag", "-a", "v0.0.2", "-m", f"v0.0.2\n\n{TRAILER}")
        self.assert_fails("attribution", f"tag: {TRAILER}")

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
            "email": ("contact " + FOREIGN_EMAIL, "contact jo@example.com or ops@mail.example.org"),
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
                self.forget_commits(2)

    def test_allowlists_are_anchored(self) -> None:
        # Values that only start like allowed ones are still hits.
        for name, hit in {
            "url host": "see https:" + "//github.com." + "blorb" + "corp.io/x",
            "email": "mail jo@example.com." + "blorb" + "corp.io",
            "ipv4": "server " + "104.16" + ".0.1",
        }.items():
            with self.subTest(name):
                self.commit({"case.md": hit + "\n"}, f"docs: {name}")
                self.assert_fails("patterns", f"{name}: ")
                self.forget_commits(1)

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

    def test_a_binary_without_an_image_name_and_an_allowed_name_elsewhere(self) -> None:
        self.commit({"tools/blob.dat": b"\x00\x01\x02\x03"}, "chore: add a blob")
        self.assert_fails("binaries", "HEAD binary: tools/blob.dat")
        self.forget_commits(1)
        # Only the exact path is allowed, not one that ends like it.
        self.commit({"x/docs/demo/demo.gif": b"GIF89a\x00"}, "chore: other gif")
        self.assert_fails("binaries", "x/docs/demo/demo.gif")

    # ----------------------------------------------------------- gitleaks
    def test_gitleaks_findings_and_failures(self) -> None:
        self.assert_fails("gitleaks", "leaks in history", env={"FAKE_GITLEAKS_RC": "99"})
        self.assert_fails("gitleaks", "leaks in the HEAD tree", env={"FAKE_GITLEAKS_DIR_RC": "99"})
        # gitleaks exits 1 for its own errors, and 0 after logging some.
        self.assert_setup_error("gitleaks failed (1)", env={"FAKE_GITLEAKS_RC": "1"})
        self.assert_setup_error("gitleaks failed (0)", env={"FAKE_GITLEAKS_LOG": "10:00AM ERR git failed"})
        # Coloured as gitleaks writes it, even into a file.
        for level in ("ERR", "FTL"):
            with self.subTest(level):
                coloured = "\\033[90m10:00AM\\033[0m \\033[31m" + level + "\\033[0m \\033[1m[git] fatal"
                self.assert_setup_error("gitleaks failed (0)", env={"FAKE_GITLEAKS_LOG": coloured})

    def test_gitleaks_uses_the_configuration_from_head(self) -> None:
        self.commit({".gitleaks.toml": "[extend]\nuseDefault = true\n"}, "chore: gitleaks config")
        self.assert_clean()
        calls = self.leaks_args.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertIn("/tree/.gitleaks.toml", call)
            self.assertIn("--gitleaks-ignore-path", call)
        self.assertTrue(calls[1].startswith("dir "))

    # ------------------------------------------------------------- GitHub
    def test_github_text_is_checked(self) -> None:
        self.make_origin()
        self.gh_text("pr", "pr#1 title: feat: a\npr#1 body: thanks\n")
        out = self.assert_clean(skip_github=False)
        self.assertIn("PASS remote refs", out)
        self.assertIn("INFO not checked: Actions logs", out)
        for key, line, check in (
            ("pr", f"pr#1 body: reviewed by {WORD}\n", "denylist"),
            ("pr", f"pr#1 body: {FOOTER}\n", "attribution"),
            ("graphql-issues", f"issues#3 edit: mail {FOREIGN_EMAIL}\n", "patterns"),
            ("api-pulls-comments", "review comment: see https:" + "//ci.blorb" + "corp.io/job/1\n", "patterns"),
            ("api-actions-runs", f"actions run 7 title: deploy for {WORD}\n", "denylist"),
        ):
            with self.subTest(key=key, check=check):
                self.gh_text(key, line)
                self.assert_fails(check, line.split(": ", 1)[0], skip_github=False)
                (self.gh_dir / f"{key}.txt").unlink()

    @unittest.skipUnless(HAS_JQ, "jq is not installed")
    def test_the_jq_programs_on_github_json(self) -> None:
        self.make_origin()
        self.gh_json("pr", [{"number": 1, "title": "feat: a", "body": None},
                            {"number": 2, "title": "feat: b", "body": f"line one\nthanks {WORD}"}])
        self.gh_json("api-pulls-2-reviews", [{"body": f"approved, {FOOTER}"}])
        self.gh_json("api-releases", [{"tag_name": "v0.1.0", "name": "v0.1.0", "body": f"Notes\n{TRAILER}"}])
        result = self.run_check(skip_github=False)
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertIn(f"pr#2 body: thanks {WORD}", out)
        self.assertIn(f"pr#2 review: approved, {FOOTER}", out)
        self.assertIn(f"release v0.1.0 body: {TRAILER}", out)
        # Edit history cut off by the query's page sizes stops the check.
        node = {"number": 3, "userContentEdits": {"totalCount": 21, "nodes": [{"diff": "old"}]},
                "comments": {"totalCount": 0, "nodes": []}}
        self.gh_json("graphql-issues", {"data": {"repository": {"issues": {"nodes": [node]}}}})
        self.assert_setup_error("check those items by hand", skip_github=False)

    def test_a_nul_byte_in_github_text_hides_nothing(self) -> None:
        self.make_origin()
        self.gh_text("pr", f"pr#1 title: t\npr#1 body: \0 reviewed by {WORD}\n"
                           f"pr#1 body: \0 mail {FOREIGN_EMAIL}\npr#1 body: \0 {TRAILER}\n")
        out = self.assert_fails("denylist", f"reviewed by {WORD}", skip_github=False)
        self.assertIn("FAIL patterns", out)
        self.assertIn("FAIL attribution", out)

    @unittest.skipUnless(HAS_JQ, "jq is not installed")
    def test_the_jq_programs_for_issues_comments_and_actions(self) -> None:
        self.make_origin()
        for key, data, expected in (
            ("issue", [{"number": 4, "title": "t", "body": f"one\nfrom {WORD}"}], f"issue#4 body: from {WORD}"),
            ("api-issues-comments", [{"body": f"thanks {WORD}"}], f"issue comment: thanks {WORD}"),
            ("api-pulls-comments", [{"body": f"nit, {WORD}"}], f"review comment: nit, {WORD}"),
            ("api-comments", [{"body": f"see {WORD}"}], f"commit comment: see {WORD}"),
            ("api-actions-runs", {"workflow_runs": [{"id": 9, "head_sha": self.git("rev-parse", "HEAD").strip(),
                                                     "display_title": f"deploy {WORD}", "head_branch": "main"}]},
             f"actions run 9 title: deploy {WORD}"),
        ):
            with self.subTest(key):
                self.gh_json(key, data)
                self.assert_fails("denylist", expected, skip_github=False)
                (self.gh_dir / f"{key}.json").unlink()

    @unittest.skipUnless(HAS_JQ, "jq is not installed")
    def test_the_jq_programs_for_commits_github_still_serves(self) -> None:
        origin = self.make_origin()
        gone, other = self.clone_and_push(origin, {"d.txt": "d\n"}, "refs/heads/scratch")
        self.git("push", "-q", "origin", ":refs/heads/scratch", cwd=other)
        head = self.git("rev-parse", "HEAD").strip()
        forced = {"data": {"repository": {"pullRequests": {"nodes": [{"number": 5, "timelineItems": {
            "totalCount": 1, "nodes": [{"beforeCommit": {"oid": gone}, "afterCommit": {"oid": head}}]}}]}}}}
        self.gh_json("graphql-forced", forced)
        self.assert_setup_error(f"pr#5 force-pushed {gone}", skip_github=False)
        forced["data"]["repository"]["pullRequests"]["nodes"][0]["timelineItems"] = {"totalCount": 101, "nodes": []}
        self.gh_json("graphql-forced", forced)
        self.assert_setup_error("check_public-truncated: pr#5 force pushes", skip_github=False)
        (self.gh_dir / "graphql-forced.json").unlink()
        self.gh_json("api-actions-runs", {"workflow_runs": [{"id": 3, "head_sha": gone, "display_title": "ci", "head_branch": "x"}]})
        self.assert_setup_error(f"actions run 3 commit {gone}", skip_github=False)
        (self.gh_dir / "api-actions-runs.json").unlink()
        # A pull request with more comments than one query reads.
        node = {"number": 2, "userContentEdits": {"totalCount": 0, "nodes": []},
                "comments": {"totalCount": 51, "nodes": []}}
        self.gh_json("graphql-pullRequests", {"data": {"repository": {"pullRequests": {"nodes": [node]}}}})
        self.assert_setup_error("check those items by hand", skip_github=False)

    def test_more_than_1000_issues_stop_the_check(self) -> None:
        self.make_origin()
        self.gh_text("issue", "".join(f"issue#{i} title: t\n" for i in range(1, 1002)))
        self.assert_setup_error("more than 1000 issues", skip_github=False)

    def test_every_gh_call_that_fails_stops_the_check(self) -> None:
        self.make_origin()
        self.gh_text("pr", "pr#1 title: feat: a\n")
        for key in ("repo", "pr", "issue", "api-pulls-1-reviews", "api-pulls-comments", "api-issues-comments",
                    "api-comments", "api-releases", "graphql-pullRequests", "graphql-issues", "graphql-forced",
                    "api-actions-runs"):
            with self.subTest(key=key):
                self.assert_setup_error("failed", skip_github=False, env={"FAKE_GH_FAIL": key})

    def test_more_than_1000_pull_requests_stop_the_check(self) -> None:
        self.make_origin()
        self.gh_text("pr", "".join(f"pr#{i} title: t\n" for i in range(1, 1002)))
        self.assert_setup_error("more than 1000 prs", skip_github=False)

    def test_github_needs_gh_login_and_all_remote_refs(self) -> None:
        self.assert_setup_error("no origin remote", skip_github=False)
        origin = self.make_origin()
        self.assert_setup_error("not logged in", skip_github=False, env={"FAKE_GH_FAIL": "auth"})
        self.clone_and_push(origin, {"b.txt": "b\n"}, "refs/pull/1/head")
        self.assert_setup_error("fetch them first", skip_github=False)
        # Present in the object store but reached by no local ref (only
        # FETCH_HEAD): the history checks would not see it, so it still fails.
        self.git("fetch", "-q", "origin", "refs/pull/1/head")
        self.git("cat-file", "-e", self.git("rev-parse", "FETCH_HEAD").strip())
        self.assert_setup_error("not a local ref at the same commit: refs/pull/1/head", skip_github=False)
        self.git("fetch", "-q", "origin", "+refs/pull/*/head:refs/pull/*/head")
        # GitHub's own test merges (refs/pull/N/merge) are not required.
        self.clone_and_push(origin, {"m.txt": "m\n"}, "refs/pull/1/merge")
        out = self.assert_clean(skip_github=False)
        self.assertIn("1 GitHub test merge(s) skipped", out)

    def test_a_stale_branch_and_an_annotated_tag_on_github(self) -> None:
        origin = self.make_origin()
        self.git("tag", "-a", "v0.1.0", "-m", "v0.1.0")
        self.git("push", "-q", "origin", "v0.1.0")
        out = self.assert_clean(skip_github=False)
        self.assertIn("remote refs (4 listed", out)  # HEAD, main, the tag and its peeled commit
        # A web merge moved main on GitHub; the local copy is stale.
        self.clone_and_push(origin, {"c.txt": "c\n"}, "refs/heads/main")
        self.assert_setup_error("not a local ref at the same commit: refs/heads/main", skip_github=False)
        self.git("fetch", "-q", "origin")
        self.assert_clean(skip_github=False)

    def test_force_pushed_heads_and_actions_commits_must_be_reachable(self) -> None:
        origin = self.make_origin()
        gone, other = self.clone_and_push(origin, {"d.txt": "d\n"}, "refs/heads/scratch")
        self.git("fetch", "-q", "origin", "refs/heads/scratch")  # here, but in FETCH_HEAD only
        self.git("push", "-q", "origin", ":refs/heads/scratch", cwd=other)
        self.git("fetch", "-q", "--prune", "origin")
        self.gh_text("graphql-forced", f"pr#5 force-pushed {gone}\n")
        self.assert_setup_error(f"pr#5 force-pushed {gone}", skip_github=False)
        (self.gh_dir / "graphql-forced.txt").unlink()
        self.gh_text("api-actions-runs", f"actions run 9 commit {gone}\nactions run 9 title: ci\n")
        self.assert_setup_error(f"actions run 9 commit {gone}", skip_github=False)
        self.git("update-ref", f"refs/keep/{gone}", gone)
        out = self.assert_clean(skip_github=False)
        self.assertIn("1 force-push and Actions commit(s) reached", out)


if __name__ == "__main__":
    unittest.main()
