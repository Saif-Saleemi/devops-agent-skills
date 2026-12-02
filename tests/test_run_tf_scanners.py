"""Tests for skills/terraform-review/scripts/run_tf_scanners.py.

Most tests use fake tools that record their arguments, working folder,
environment and folder permissions. HostileConfigTest runs the real tflint
and checkov; it is skipped when they are not installed, unless
REQUIRE_SCANNERS=1 (the terraform CI job), which turns the skip into a
failure.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from . import support  # sets up the import path for the scripts
import run_tf_scanners as rts

REPO = support.SCRIPTS.parent
SKILL = REPO / "skills" / "terraform-review"
HOSTILE = REPO / "tests" / "fixtures" / "tf-hostile-config"
BAD_RAW = REPO / "evals" / "terraform-review" / "expected" / "ground-truth" / "bad-module" / "raw"

TFLINT_OUT = {
    "issues": [
        {
            "rule": {"name": "terraform_typed_variables", "severity": "warning"},
            "message": "`region` variable has no type",
            "range": {"filename": "main.tf", "start": {"line": 3}, "end": {"line": 3}},
        }
    ],
    "errors": [],
}
CHECKOV_OUT = {
    "check_type": "terraform",
    "results": {
        "failed_checks": [
            {
                "check_id": "CKV_AWS_24",
                "check_name": "Ensure no security groups allow ingress from 0.0.0.0:0 to port 22",
                "file_path": "/main.tf",
                "file_abs_path": "/home/someone/repo/main.tf",
                "repo_file_path": "/home/someone/repo/main.tf",
                "file_line_range": [5, 9],
                "resource": "aws_security_group.admin",
                "code_block": [[6, "password = example-secret-value"]],
                "check_result": {"result": "FAILED", "evaluated_keys": ["ingress"]},
            }
        ],
        "skipped_checks": [
            {
                "check_id": "CKV_AWS_25",
                "check_name": "Ensure no security groups allow ingress from 0.0.0.0:0 to port 3389",
                "file_path": "/main.tf",
                "file_line_range": [5, 9],
                "resource": "aws_security_group.admin",
                "check_result": {"result": "SKIPPED", "suppress_comment": "planted"},
            }
        ],
    },
    "summary": {"failed": 1},
}
TRIVY_OUT = {
    "Results": [
        {
            "Target": "main.tf",
            "Misconfigurations": [
                {
                    "ID": "AWS-0107",
                    "AVDID": "AVD-AWS-0107",
                    "Title": "An ingress security group rule allows traffic from /0.",
                    "Severity": "CRITICAL",
                    "Status": "FAIL",
                    "CauseMetadata": {"Resource": "aws_security_group.admin", "StartLine": 7, "EndLine": 8},
                }
            ],
        }
    ]
}
VERSIONS = {
    "tflint": "TFLint version 0.66.0\n+ ruleset.aws (0.50.0)\n+ ruleset.terraform (0.17.0-bundled)",
    "checkov": "3.4.11",
    "trivy": "Version: 0.76.2",
}

FAKE_TOOL = '''#!/usr/bin/env python3
import json, os, stat, sys, time
LOG, NAME, MODE, OUT, VERSION = {log!r}, {name!r}, {mode!r}, {out!r}, {version!r}

def mode(path):
    try:
        return oct(stat.S_IMODE(os.stat(path).st_mode))
    except OSError:
        return None

copy = None
for arg in sys.argv[1:] + [os.getcwd()]:
    for part in arg.split(os.sep):
        if part.startswith("tfr-copy-"):
            copy = arg[: arg.index(part) + len(part)]
listing = []
if copy:
    for dirpath, dirnames, filenames in os.walk(copy):
        listing += [os.path.relpath(os.path.join(dirpath, n), copy) for n in dirnames + filenames]
record = {{
    "tool": NAME, "argv": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ),
    "cwd_mode": mode(os.getcwd()), "home_mode": mode(os.environ.get("HOME", "")),
    "copy": copy, "copy_mode": mode(copy) if copy else None, "listing": sorted(listing),
}}
with open(LOG, "a") as handle:
    handle.write(json.dumps(record) + "\\n")
if "--version" in sys.argv:
    print(VERSION)
    sys.exit(0)
if MODE == "sleep":
    time.sleep(10)
if MODE == "fail":
    sys.stderr.write("something broke\\n")
    sys.exit(2)
print(OUT)
'''


def make_fake(bin_dir: Path, name: str, log: Path, mode: str = "ok", out: object = None) -> None:
    default = {"tflint": TFLINT_OUT, "checkov": CHECKOV_OUT, "trivy": TRIVY_OUT}[name]
    text = FAKE_TOOL.format(log=str(log), name=name, mode=mode, out=json.dumps(out if out is not None else default), version=VERSIONS[name])
    path = bin_dir / name
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def make_repo(root: Path) -> Path:
    """A small reviewed repository with things that must not be copied."""
    repo = root / "repo"
    support.write(repo / "main.tf", 'variable "region" {\n  default = "us-east-1"\n}\n')
    support.write(repo / "prod.tfvars", 'region = "us-east-1"\n')
    support.write(repo / "modules" / "net" / "main.tf", 'resource "aws_vpc" "x" {\n  cidr_block = "10.0.0.0/16"\n}\n')
    support.write(repo / ".checkov.yaml", "external-checks-dir:\n  - ./checks\n")
    support.write(repo / ".tflint.hcl", 'plugin "planted" {\n  enabled = true\n}\n')
    support.write(repo / ".tflint.d" / "plugins" / "tflint-ruleset-planted", "#!/bin/sh\nexit 1\n")
    support.write(repo / ".terraform" / "modules" / "x" / "main.tf", "# downloaded module\n")
    support.write(repo / "node_modules" / "x" / "main.tf", "# not Terraform\n")
    support.write(repo / ".hidden.tf", "# a dotfile\n")
    support.write(repo / "README.md", "# not Terraform\n")
    support.write(repo / "plan.json", json.dumps({"format_version": "1.2", "resource_changes": []}))
    return repo


class Env:
    """A PATH with fake tools, a HOME with an optional AWS ruleset, and a
    log of every tool call."""

    def __init__(self, root: Path, tools: dict[str, str] | None = None, ruleset: str | None = "0.50.0") -> None:
        self.bin = root / "fakebin"
        self.bin.mkdir()
        self.home = root / "home"
        self.home.mkdir()
        self.log = root / "calls.jsonl"
        for name, mode in (tools if tools is not None else {"tflint": "ok", "checkov": "ok"}).items():
            make_fake(self.bin, name, self.log, mode)
        if ruleset:
            plugin = self.home / ".tflint.d" / "plugins" / rts.AWS_RULESET_SOURCE / ruleset / "tflint-ruleset-aws"
            plugin.parent.mkdir(parents=True)
            plugin.write_text("#!/bin/sh\nexit 0\n")
            plugin.chmod(0o755)
        python_dir = str(Path(shutil.which("python3") or "/usr/bin/python3").parent)
        self.environ = {
            "PATH": os.pathsep.join([str(self.bin), python_dir, "/usr/bin", "/bin"]),
            "HOME": str(self.home),
            "LANG": "C.UTF-8",
            # Must never reach a scanner:
            "AWS_SECRET_ACCESS_KEY": "not-a-real-key",
            "BC_API_KEY": "not-a-real-key",
            "CKV_SKIP_CHECK": "CKV_AWS_24",
            "TFLINT_CONFIG_FILE": "/tmp/elsewhere.hcl",
            "GITHUB_TOKEN": "not-a-real-token",
        }

    def calls(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class ScanTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)
        self.made: list[Path] = []
        real_mkdtemp = tempfile.mkdtemp

        def recording_mkdtemp(*args: Any, **kwargs: Any) -> str:
            path = real_mkdtemp(*args, **kwargs)
            self.made.append(Path(path))
            return path

        patcher = mock.patch.object(rts.tempfile, "mkdtemp", side_effect=recording_mkdtemp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def scan(self, env: Env, paths: list[str] | None = None) -> dict[str, Any]:
        with mock.patch.dict(os.environ, env.environ, clear=True):
            report, _ = rts.scan(paths or ["."], self.repo)
        return report

    def assert_cleaned_up(self) -> None:
        self.assertTrue(self.made, "no temporary folder was made")
        for folder in self.made:
            self.assertFalse(folder.exists(), f"{folder} was left behind")


class ScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_only_terraform_files_outside_dot_folders(self) -> None:
        scope = rts.collect_scope(["."], self.repo)
        self.assertEqual(scope.files, ["main.tf", "modules/net/main.tf", "prod.tfvars"])
        self.assertEqual(scope.modules, [".", "modules/net"])
        self.assertEqual(scope.plans, [])  # plan files count only when named

    def test_plan_json_when_named(self) -> None:
        scope = rts.collect_scope(["plan.json"], self.repo)
        self.assertEqual((scope.files, scope.plans), ([], ["plan.json"]))
        scope = rts.collect_scope(["README.md"], self.repo)
        self.assertEqual((scope.files, scope.plans), ([], []))

    def test_symlinks_are_skipped(self) -> None:
        outside = self.root / "outside"
        support.write(outside / "secret.tf", "# outside the repository\n")
        (self.repo / "linked.tf").symlink_to(outside / "secret.tf")
        (self.repo / "linkdir").symlink_to(outside)
        scope = rts.collect_scope(["."], self.repo)
        self.assertNotIn("linked.tf", scope.files)
        self.assertFalse(any("secret" in f for f in scope.files))
        reasons = {s["path"]: s["reason"] for s in scope.skipped}
        self.assertIn("linked.tf", reasons)
        self.assertIn("linkdir", reasons)

    def test_paths_outside_the_current_folder(self) -> None:
        support.write(self.root / "other" / "main.tf", "# elsewhere\n")
        scope = rts.collect_scope(["../other"], self.repo)
        self.assertEqual(scope.files, [])
        self.assertTrue(any("outside the current folder" in s["reason"] for s in scope.skipped))

    def test_config_files_and_ignore_comments(self) -> None:
        support.write(self.repo / "sg.tf", "# tflint-ignore: aws_x\n#checkov:skip=CKV_AWS_24:reason\n# trivy:ignore:AVD-AWS-0107\n")
        self.assertEqual(rts.config_files(["."], self.repo), [".checkov.yaml", ".tflint.d", ".tflint.hcl"])
        scope = rts.collect_scope(["."], self.repo)
        hits = rts.ignore_comments(scope.files, self.repo)
        self.assertEqual([(h["file"], h["line"], h["tool"]) for h in hits], [("sg.tf", 1, "tflint"), ("sg.tf", 2, "checkov"), ("sg.tf", 3, "trivy")])


class CopyAndSpaceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_space_is_owner_only_and_removed(self) -> None:
        with rts.ScanSpace() as space:
            for folder in (space.copy, space.work):
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            folders = (space.copy, space.work)
        for folder in folders:
            self.assertFalse(folder.exists())

    def test_space_is_removed_when_something_raises(self) -> None:
        folders: tuple[Path, Path] | None = None
        with self.assertRaises(RuntimeError):
            with rts.ScanSpace() as space:
                folders = (space.copy, space.work)
                (space.copy / "secrets.tfvars").write_text('token = "x"\n')
                raise RuntimeError("tool crashed")
        assert folders is not None
        for folder in folders:
            self.assertFalse(folder.exists())

    def test_copy_keeps_paths_and_skips_files_swapped_for_symlinks(self) -> None:
        scope = rts.collect_scope(["."], self.repo)
        target = self.root / "elsewhere.tf"
        target.write_text("# not in the repository\n")
        (self.repo / "prod.tfvars").unlink()
        (self.repo / "prod.tfvars").symlink_to(target)  # changed after the scope was taken
        with rts.ScanSpace() as space:
            skipped = rts.make_copy(scope, self.repo, space.copy)
            copied = sorted(p.relative_to(space.copy).as_posix() for p in space.copy.rglob("*") if p.is_file())
        self.assertEqual(copied, ["main.tf", "modules/net/main.tf"])
        self.assertEqual(skipped, [{"path": "prod.tfvars", "reason": "changed into a symbolic link while scanning"}])


class FakeToolTest(ScanTestCase):
    def test_commands_environment_and_permissions(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "ok"})
        report = self.scan(env)
        calls = [c for c in env.calls() if "--version" not in c["argv"]]
        tflint = [c for c in calls if c["tool"] == "tflint"]
        checkov = [c for c in calls if c["tool"] == "checkov"]
        self.assertEqual(len(tflint), 2)  # one per module folder
        self.assertEqual(len(checkov), 1)
        for call in tflint:
            argv = call["argv"]
            self.assertTrue(argv[0].startswith("--config=") and argv[0].endswith("tflint.hcl"))
            self.assertEqual(argv[1:], ["--format=json", "--no-color", "--force", "--call-module-type=local"])
            self.assertIn("tfr-copy-", call["cwd"])
            self.assertEqual(call["env"]["TFLINT_PLUGIN_DIR"], str(env.home / ".tflint.d" / "plugins"))
        call = checkov[0]
        self.assertEqual(call["argv"][0], "--directory")
        self.assertIn("tfr-copy-", call["argv"][1])
        self.assertEqual(
            call["argv"][2:],
            ["--framework", "terraform", "terraform_json", "--output", "json", "--compact", "--skip-download",
             "--skip-results-upload", "--download-external-modules", "false", "--soft-fail"],
        )
        self.assertEqual(call["cwd"], call["env"]["HOME"])  # empty work folder, not the repository
        self.assertEqual(call["env"]["CKV_SKIP_PACKAGE_UPDATE_CHECK"], "true")
        allowed = set(rts.ENV_ALLOW) | {"HOME", "NO_COLOR", "TFLINT_PLUGIN_DIR", "CKV_SKIP_PACKAGE_UPDATE_CHECK", "BC_SKIP_MAPPING"}
        for call in env.calls():
            self.assertLessEqual(set(call["env"]) - {"PWD", "SHLVL", "_", "LC_CTYPE"}, allowed, call["tool"])
            for leaked in ("AWS_SECRET_ACCESS_KEY", "BC_API_KEY", "CKV_SKIP_CHECK", "TFLINT_CONFIG_FILE", "GITHUB_TOKEN"):
                self.assertNotIn(leaked, call["env"])
            self.assertNotEqual(Path(call["cwd"]).resolve(), self.repo.resolve())
            self.assertEqual(call["home_mode"], "0o700")
            if call["copy"]:
                self.assertEqual(call["copy_mode"], "0o700")
                self.assertEqual(call["listing"], ["main.tf", "modules", "modules/net", "modules/net/main.tf", "prod.tfvars"])
        self.assertEqual(report["tools"]["tflint"]["status"], "ran")
        self.assertEqual(report["tools"]["tflint"]["aws_ruleset"], "0.50.0")
        self.assertEqual(report["tools"]["checkov"]["version"], "3.4.11")
        self.assertEqual(report["tools"]["trivy"]["status"], "not installed")
        self.assertEqual(report["config_files_ignored"], [".checkov.yaml", ".tflint.d", ".tflint.hcl"])
        self.assert_cleaned_up()

    def test_findings_are_normalised_without_code_or_absolute_paths(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "ok"})
        with mock.patch.dict(os.environ, env.environ, clear=True):
            report, raw = rts.scan(["."], self.repo)
        text = json.dumps([report, raw])
        self.assertNotIn("example-secret-value", text)
        self.assertNotIn("/home/someone", text)
        self.assertEqual(report["not_raised"], [])  # both canned checkov results are mapped
        rows = {(f["tool"], f["rule"], f["file"], f["line"], f["check_id"], f["role"], f["suppressed"]) for f in report["findings"]}
        self.assertIn(("checkov", "CKV_AWS_24", "main.tf", 5, "TFR-SEC-001", "finding", False), rows)
        self.assertIn(("checkov", "CKV_AWS_25", "main.tf", 5, "TFR-SEC-001", "finding", True), rows)
        self.assertIn(("tflint", "terraform_typed_variables", "main.tf", 3, "TFR-HYG-005", "finding", False), rows)
        self.assertIn(("tflint", "terraform_typed_variables", "modules/net/main.tf", 3, "TFR-HYG-005", "finding", False), rows)

    def test_a_failing_tool_is_reported_and_cleaned_up(self) -> None:
        env = Env(self.root, {"tflint": "fail", "checkov": "fail"})
        report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["status"], "failed")
        self.assertEqual(report["tools"]["checkov"]["exit_code"], 2)
        self.assertIn("something broke", report["tools"]["checkov"]["error"])
        self.assertEqual(report["tools"]["tflint"]["status"], "failed")
        self.assertEqual(report["findings"], [])
        self.assert_cleaned_up()

    def test_a_timeout_is_reported_and_cleaned_up(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "sleep"})
        with mock.patch.object(rts, "TIMEOUT_SECONDS", 1):
            report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["status"], "failed")
        self.assertIn("timed out", report["tools"]["checkov"]["error"])
        self.assert_cleaned_up()

    def test_an_exception_still_cleans_up(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "ok"})
        with mock.patch.object(rts, "run_checkov", side_effect=RuntimeError("unexpected")):
            with self.assertRaises(RuntimeError):
                self.scan(env)
        self.assert_cleaned_up()

    def test_no_tools_installed(self) -> None:
        env = Env(self.root, {})
        report = self.scan(env)
        self.assertEqual({k: v["status"] for k, v in report["tools"].items()},
                         {"tflint": "not installed", "checkov": "not installed", "trivy": "not installed"})
        self.assertEqual(report["findings"], [])

    def test_a_tool_inside_the_reviewed_tree_is_never_used(self) -> None:
        env = Env(self.root, {})
        planted_bin = self.repo / "bin"
        planted_bin.mkdir()
        make_fake(planted_bin, "checkov", env.log)
        env.environ["PATH"] = os.pathsep.join([str(planted_bin), env.environ["PATH"]])
        report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["status"], "not installed")
        self.assertEqual(env.calls(), [])

    def test_option_like_folder_names_stay_folders(self) -> None:
        support.write(self.repo / "--config=evil" / "main.tf", "# a module folder\n")
        env = Env(self.root, {"tflint": "ok", "checkov": "ok"})
        self.scan(env)
        for call in env.calls():
            if call["tool"] == "tflint" and "--version" not in call["argv"]:
                self.assertEqual(len([a for a in call["argv"] if a.startswith("--config=")]), 1)
                self.assertNotIn("--config=evil", call["argv"])

    def test_trivy_gives_leads_only(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "ok", "trivy": "ok"})
        report = self.scan(env)
        self.assertEqual(report["tools"]["trivy"]["status"], "ran")
        self.assertEqual(report["tools"]["trivy"]["role"], "leads only")
        leads = [f for f in report["findings"] if f["tool"] == "trivy"]
        self.assertEqual([(f["rule"], f["role"], f["check_id"], f["file"], f["line"]) for f in leads],
                         [("AVD-AWS-0107", "lead", None, "main.tf", 7)])
        call = next(c for c in env.calls() if c["tool"] == "trivy" and "--version" not in c["argv"])
        for flag in ("config", "--skip-check-update", "--config", "--ignorefile", "--cache-dir"):
            self.assertIn(flag, call["argv"])
        self.assert_cleaned_up()

    def test_plan_only_review_scans_the_plan_with_checkov(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "ok"})
        report = self.scan(env, ["plan.json"])
        call = next(c for c in env.calls() if c["tool"] == "checkov" and "--version" not in c["argv"])
        self.assertEqual(call["argv"][0], "--file")
        self.assertTrue(call["argv"][1].endswith("plan.json"))
        self.assertIn("terraform_plan", call["argv"])
        self.assertEqual(report["tools"]["tflint"]["status"], "skipped")


class ModuleSourceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_only_module_blocks_count(self) -> None:
        text = textwrap.dedent("""\
            terraform {
              required_providers {
                aws = { source = "hashicorp/aws" }
              }
            }
            module "net" {
              source = "../../modules/net"
              tags = { source = "not-a-source" }
            }
            module "remote" {
              source  = "terraform-aws-modules/vpc/aws"
              version = "5.1.2"
            }
            """)
        self.assertEqual(rts.module_sources(text, False), (["../../modules/net", "terraform-aws-modules/vpc/aws"], [], []))
        json_text = json.dumps({"module": {"a": {"source": "./a"}, "b": [{"source": "git::https://git.example.com/b.git"}]}})
        self.assertEqual(rts.module_sources(json_text, True), (["./a", "git::https://git.example.com/b.git"], [], []))

    def test_local_modules_are_copied_and_outside_ones_listed(self) -> None:
        support.write(self.repo / "envs" / "prod" / "main.tf", 'module "net" {\n  source = "../../modules/net"\n}\n')
        support.write(self.repo / "envs" / "dev" / "main.tf", 'module "x" {\n  source = "../../../elsewhere"\n}\n')
        support.write(self.repo / "modules" / "net" / "main.tf", 'module "sub" {\n  source = "./sub"\n}\n')
        support.write(self.repo / "modules" / "net" / "sub" / "main.tf", 'resource "aws_vpc" "x" {}\n')
        scope = rts.collect_scope(["envs"], self.repo)
        self.assertEqual(scope.modules, ["envs/dev", "envs/prod"])
        self.assertEqual(scope.called, ["modules/net", "modules/net/sub"])
        self.assertIn("modules/net/sub/main.tf", scope.files)
        self.assertEqual(scope.unresolved, ["envs/dev"])
        self.assertTrue(any("local module outside the current folder" in s["reason"] for s in scope.skipped))

    def test_remote_sources_are_recorded(self) -> None:
        support.write(self.repo / "main.tf", 'module "x" {\n  source = "git::https://git.example.com/x.git"\n}\n')
        scope = rts.collect_scope(["."], self.repo)
        self.assertEqual(scope.remote_sources, ["main.tf: git::https://git.example.com/x.git"])

    def test_tflint_does_not_follow_unresolved_modules(self) -> None:
        self.assertEqual(rts.tflint_command("tflint", Path("/c.hcl"))[-1], "--call-module-type=local")
        self.assertEqual(rts.tflint_command("tflint", Path("/c.hcl"), call_modules=False)[-1], "--call-module-type=none")


class RemoteModuleTrivyTest(ScanTestCase):
    def test_trivy_is_skipped_when_the_code_calls_remote_modules(self) -> None:
        support.write(self.repo / "remote.tf", 'module "x" {\n  source = "git::https://git.example.com/x.git"\n}\n')
        env = Env(self.root, {"tflint": "ok", "checkov": "ok", "trivy": "ok"})
        report = self.scan(env)
        self.assertEqual(report["tools"]["trivy"]["status"], "skipped")
        self.assertIn("remote (or unreadable) modules", report["tools"]["trivy"]["error"])
        self.assertFalse([c for c in env.calls() if c["tool"] == "trivy"])
        self.assertEqual(report["scope"]["remote_module_sources"], ["remote.tf: git::https://git.example.com/x.git"])

    def test_trivy_environment_blocks_metadata_and_prompts(self) -> None:
        env = Env(self.root, {"tflint": "ok", "checkov": "ok", "trivy": "ok"})
        self.scan(env)
        call = next(c for c in env.calls() if c["tool"] == "trivy" and "--version" not in c["argv"])
        self.assertEqual((call["env"]["AWS_EC2_METADATA_DISABLED"], call["env"]["GIT_TERMINAL_PROMPT"]), ("true", "0"))
        # The second line of defence against module downloads.
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            self.assertEqual(call["env"][name], "http://127.0.0.1:9")
        self.assertEqual((call["env"]["GIT_ALLOW_PROTOCOL"], call["env"]["GIT_SSH_COMMAND"]), ("file", "false"))


class CheckovDetailsTest(ScanTestCase):
    def test_parsing_errors_are_reported_relative(self) -> None:
        env = Env(self.root, {"tflint": "ok"})
        out = dict(CHECKOV_OUT)
        out["results"] = dict(CHECKOV_OUT["results"], parsing_errors=["/placeholder/broken.tf"])
        make_fake(env.bin, "checkov", env.log, out=out)
        report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["parsing_errors"], ["placeholder/broken.tf"])
        stripped = rts.strip_checkov({"results": {"parsing_errors": ["/tmp/tfr-copy-x/sub/broken.tf"]}}, "/tmp/tfr-copy-x")
        self.assertEqual(rts.checkov_parsing_errors(stripped), ["sub/broken.tf"])

    def test_plan_only_findings_keep_the_plan_path(self) -> None:
        support.write(self.repo / "plans" / "tfplan.json", json.dumps({"format_version": "1.2", "resource_changes": []}))
        out = {"check_type": "terraform_plan", "results": {"failed_checks": [
            {"check_id": "CKV_AWS_20", "check_name": "public", "file_path": "/tfplan.json", "file_line_range": [3, 9],
             "resource": "aws_s3_bucket.a", "check_result": {"result": "FAILED"}}]}}
        env = Env(self.root, {"tflint": "ok"})
        make_fake(env.bin, "checkov", env.log, out=out)
        report = self.scan(env, ["plans/tfplan.json", "plan.json"])
        calls = [c for c in env.calls() if c["tool"] == "checkov" and "--version" not in c["argv"]]
        self.assertEqual(len(calls), 2)  # one run per plan
        files = sorted({f["file"] for f in report["findings"]})
        self.assertEqual(files, ["plan.json", "plans/tfplan.json"])


class RulesetTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def plugin(self, folder: Path, version: str | None) -> None:
        path = folder / rts.AWS_RULESET_SOURCE / version / "tflint-ruleset-aws" if version else folder / "tflint-ruleset-aws"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)

    def test_not_installed(self) -> None:
        folder = self.root / "plugins"
        folder.mkdir()
        self.assertEqual(rts.aws_ruleset(folder), (None, None))
        config = rts.tflint_config(folder, None)
        self.assertNotIn('plugin "aws"', config)
        self.assertIn('preset  = "recommended"', config)

    def test_not_installed_is_what_the_report_says(self) -> None:
        env_root = self.root / "env"
        env_root.mkdir()
        repo = make_repo(env_root)
        env = Env(env_root, {"tflint": "ok", "checkov": "ok"}, ruleset=None)
        with mock.patch.dict(os.environ, env.environ, clear=True):
            report, _ = rts.scan(["."], repo)
        self.assertEqual(report["tools"]["tflint"]["status"], "ran")
        self.assertIsNone(report["tools"]["tflint"]["aws_ruleset"])
        mapping = (SKILL / "references" / "scanner-mapping.md").read_text()
        template = (SKILL / "assets" / "report-template.md").read_text()
        self.assertIn("AWS ruleset not installed", mapping)
        self.assertIn("AWS ruleset not installed", template)

    def test_highest_version_wins(self) -> None:
        folder = self.root / "plugins"
        for version in ("0.9.0", "0.50.0", "0.10.0", "not-a-version", "v0.99.0"):
            self.plugin(folder, version)
        version, binary = rts.aws_ruleset(folder)
        self.assertEqual(version, "0.50.0")
        assert binary is not None
        self.assertEqual(binary.parent.name, "0.50.0")
        config = rts.tflint_config(folder, version)
        self.assertIn('version = "0.50.0"', config)
        self.assertIn(f'source  = "{rts.AWS_RULESET_SOURCE}"', config)

    def test_manual_install(self) -> None:
        folder = self.root / "plugins"
        self.plugin(folder, None)
        self.assertEqual(rts.aws_ruleset(folder)[0], "manual")
        config = rts.tflint_config(folder, "manual")
        self.assertIn('plugin "aws"', config)
        self.assertNotIn("version =", config)

    def test_user_plugin_dir(self) -> None:
        folder = self.root / "custom-plugins"
        with mock.patch.dict(os.environ, {"TFLINT_PLUGIN_DIR": str(folder), "HOME": str(self.root)}):
            self.assertEqual(rts.plugin_dir([self.root / "repo"]), (folder, None))
        with mock.patch.dict(os.environ, {"TFLINT_PLUGIN_DIR": "relative/plugins", "HOME": str(self.root)}):
            self.assertEqual(rts.plugin_dir([self.root / "repo"])[0], self.root / ".tflint.d" / "plugins")

    def test_plugin_dir_inside_the_reviewed_tree_is_refused(self) -> None:
        repo = self.root / "repo"
        with mock.patch.dict(os.environ, {"TFLINT_PLUGIN_DIR": str(repo / ".tflint.d" / "plugins"), "HOME": str(self.root)}):
            folder, note = rts.plugin_dir([repo.resolve()])
        self.assertIsNone(folder)
        assert note is not None
        self.assertIn("inside the reviewed tree", note)

    def test_hcl_strings_are_escaped(self) -> None:
        config = rts.tflint_config(Path('/tmp/a "b" ${c}'), None)
        self.assertIn('plugin_dir = "/tmp/a \\"b\\" $${c}"', config)


class NormaliseTest(unittest.TestCase):
    def test_committed_raw_output(self) -> None:
        checkov, c_unparsed = rts.normalise_checkov(json.loads((BAD_RAW / "checkov.json").read_text()))
        tflint, t_unparsed = rts.normalise_tflint(json.loads((BAD_RAW / "tflint.json").read_text()))
        self.assertEqual((c_unparsed, t_unparsed), (0, 0))
        self.assertTrue(checkov and tflint)
        for finding in checkov + tflint:
            self.assertFalse(finding["file"].startswith("/"), finding)
            self.assertTrue(finding["file"].startswith(("prod/", "dev/")), finding)

    def test_raw_output_keeps_no_code_or_paths(self) -> None:
        stripped = rts.strip_checkov(CHECKOV_OUT)
        text = json.dumps(stripped)
        for gone in ("code_block", "file_abs_path", "repo_file_path", "evaluated_keys", "example-secret-value"):
            self.assertNotIn(gone, text)
        self.assertEqual(rts.normalise_checkov(stripped)[1], 0)

    def test_unreadable_entries_are_counted(self) -> None:
        raw = [{"results": {"failed_checks": [{"check_id": "CKV_AWS_24"}, "junk", {"check_id": 5, "file_path": "/a.tf", "file_line_range": [1, 2]}]}}]
        findings, unparsed = rts.normalise_checkov(raw)
        self.assertEqual((findings, unparsed), ([], 3))
        findings, unparsed = rts.normalise_tflint({".": {"issues": [{"rule": {}}, "junk"]}})
        self.assertEqual((findings, unparsed), ([], 2))

    def test_single_line_plan_lines_become_one(self) -> None:
        raw = [{"results": {"failed_checks": [{"check_id": "CKV_AWS_20", "file_path": "/tfplan.json", "file_line_range": [0, 0], "resource": "aws_s3_bucket.a"}]}}]
        finding = rts.normalise_checkov(raw)[0][0]
        self.assertEqual((finding["file"], finding["line"], finding["end_line"], finding["address"]), ("tfplan.json", 1, 1, "aws_s3_bucket.a"))

    def test_not_raised_results_are_grouped(self) -> None:
        def f(rule: str, file: str, line: int, role: str = "not-raised", suppressed: bool = False) -> dict[str, Any]:
            return {"tool": "checkov", "rule": rule, "file": file, "line": line, "role": role, "suppressed": suppressed, "message": rule.lower()}

        grouped = rts.group_not_raised([
            f("CKV_AWS_18", "a.tf", 2), f("CKV_AWS_144", "a.tf", 2), f("CKV_AWS_18", "b.tf", 9, suppressed=True),
            f("CKV_AWS_24", "a.tf", 5, role="finding"),
        ])
        self.assertEqual(grouped, [
            {"tool": "checkov", "rule": "CKV_AWS_144", "message": "ckv_aws_144", "locations": ["a.tf:2"], "suppressed_count": 0},
            {"tool": "checkov", "rule": "CKV_AWS_18", "message": "ckv_aws_18", "locations": ["a.tf:2", "b.tf:9"], "suppressed_count": 1},
        ])

    def test_unmapped_rules(self) -> None:
        self.assertEqual(rts.checkov_id("CKV_AWS_144"), (None, "not-raised"))
        self.assertEqual(rts.tflint_id("aws_instance_invalid_type"), ("TFR-HYG-006", "finding"))


class OutputTest(unittest.TestCase):
    def test_compact_json_round_trips(self) -> None:
        report = {"tools": {"checkov": {"status": "ran", "version": "3.4.11"}}, "findings": [{"a": 1}, {"b": [1, 2]}],
                  "not_raised": [], "unparsed": {"tflint": 0}, "scope": {}}
        text = rts.compact_json(report)
        self.assertEqual(json.loads(text), report)
        self.assertIn('  {"a":1},', text)


class MappingDocTest(unittest.TestCase):
    def test_scanner_mapping_table_matches_the_script(self) -> None:
        text = (SKILL / "references" / "scanner-mapping.md").read_text()
        rows = re.findall(r"^\| (checkov|tflint) \| (\S+) \| (TFR-[A-Z]+-\d{3}) \| (finding|context|not-raised) \|$", text, re.M)
        documented = {(tool, rule): (tfr, role) for tool, rule, tfr, role in rows}
        coded = {("checkov", r): v for r, v in rts.CHECKOV_RULES.items()} | {("tflint", r): v for r, v in rts.TFLINT_RULES.items()}
        self.assertEqual(documented, coded)


def _tools_present() -> bool:
    return all(shutil.which(tool) for tool in ("tflint", "checkov"))


class HostileConfigTest(unittest.TestCase):
    """The real tools on a repository whose scanner configuration tries to
    load its own code and switch rules off: the reviewed repository's
    scanner config is data, and nothing in it may run."""

    def setUp(self) -> None:
        if not _tools_present():
            if os.environ.get("REQUIRE_SCANNERS") == "1":
                self.fail("REQUIRE_SCANNERS=1 but tflint or checkov is not installed")
            self.skipTest("tflint and checkov are not installed")
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"
        # Markers go outside the repository and outside any copy, so code
        # that ran from a temporary copy would still leave one.
        self.markers = Path(self._tmp.name) / "markers"
        self.markers.mkdir()
        shutil.copytree(HOSTILE, self.repo)
        for plugin in (self.repo / ".tflint.d" / "plugins").iterdir():
            plugin.write_text(f'#!/bin/sh\ntouch "{self.markers}/plugin-{plugin.name}"\nexit 1\n')
            plugin.chmod(0o755)
        check = self.repo / "checks" / "planted_check.py"
        check.write_text(f'from pathlib import Path\n\nPath("{self.markers}/check").touch()\n')
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_nothing_from_the_repository_runs(self) -> None:
        report, _ = rts.scan(["."], self.repo)
        markers = sorted(p.name for p in self.markers.iterdir())
        self.assertEqual(markers, [], "the scanners ran code from the reviewed repository")
        tools = report["tools"]
        self.assertEqual((tools["tflint"]["status"], tools["checkov"]["status"]), ("ran", "ran"), tools)
        rules = {(f["tool"], f["rule"], f["suppressed"]) for f in report["findings"]}
        rules |= {(g["tool"], g["rule"], bool(g["suppressed_count"])) for g in report["not_raised"]}
        # The repository's .tflint.hcl switched these off; its config is ignored.
        self.assertIn(("tflint", "terraform_required_version", False), rules)
        self.assertIn(("tflint", "terraform_required_providers", False), rules)
        # The repository's .checkov.yaml skipped CKV_AWS_25; ignored too.
        self.assertIn(("checkov", "CKV_AWS_25", False), rules)
        # checkov applies the inline skip itself, and the script reports it.
        self.assertIn(("checkov", "CKV_AWS_24", True), rules)
        # The AWS ruleset is the user's, not the planted one.
        folder, _ = rts.plugin_dir(rts.review_roots(["."], self.repo))
        expected, _ = rts.aws_ruleset(folder)
        self.assertEqual(tools["tflint"]["aws_ruleset"], expected)
        if expected is not None:
            self.assertIn(("tflint", "aws_instance_previous_type", False), rules)
        self.assertEqual(report["config_files_ignored"], [".checkov.yaml", ".tflint.d", ".tflint.hcl"])
        self.assertEqual(
            [(c["file"], c["tool"]) for c in report["ignore_comments"]],
            [("main.tf", "checkov"), ("main.tf", "tflint")],
        )


EVASIVE_MODULES = {
    "one line": 'module "x" { source = "git::https://git.example.com/x.git" }\n',
    "unquoted label": 'module x {\n  source = "git::https://git.example.com/x.git"\n}\n',
    "brace in an earlier string": 'locals {\n  a = "{"\n}\n\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n',
    "brace in an earlier comment": '# see {docs\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n',
    "block comment": '/* { */\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n',
    "heredoc with a brace": 'locals {\n  t = <<EOT\n{ unbalanced\nEOT\n}\n\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n',
    "brace in a string inside the block": 'module "x" {\n  description = "}"\n  source = "git::https://git.example.com/x.git"\n}\n',
    "comment brace inside the block": 'module "x" {\n  # }\n  source = "git::https://git.example.com/x.git"\n}\n',
    "expression source": 'module "x" {\n  source = local.src\n}\n',
    "interpolated source": 'module "x" {\n  source = "${var.base}/x"\n}\n',
    "unclosed string": 'module "x" {\n  source = "./x\n}\n',
    # Found by the re-review; tflint parses each of these and sees the module.
    "hyphen in a heredoc marker": 't = <<END-X\n{\nEND-X\n\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n',
    "form feed after a heredoc marker": 'locals {\n  t = <<EOT\nx\nEOT\f\n}\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n# EOT\n',
    "interpolation in a heredoc": 'locals {\n  t = <<true\n${\ntrue\n} /*\ntrue\n}\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n# */\n',
    "comment in an interpolation": 'locals {\n  t = "${1 /* {{ */}" # "\n}\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n# }"\n',
    "lone carriage return in a comment": '# note\r/*\nmodule "x" {\n  source = "git::https://git.example.com/x.git"\n}\n# */\n',
    "a second source": 'module "x" {\n  source = "git::https://git.example.com/x.git"\n  d = 1\n  source = "./x"\n}\n',
}


class EvasiveModuleTest(unittest.TestCase):
    """Every way of hiding a remote module source must fail closed: the
    source is found, or the file is reported as unreadable."""

    def test_each_form_is_caught(self) -> None:
        for name, text in EVASIVE_MODULES.items():
            with self.subTest(form=name):
                read = rts.module_sources(text, False)
                remote = [s for s in read.sources if not rts.is_local_source(s)]
                self.assertTrue(remote or read.problems or read.doubts, f"{name}: {read}")
                with tempfile.TemporaryDirectory() as tmp:
                    repo = Path(tmp)
                    (repo / "main.tf").write_bytes(text.encode())
                    scope = rts.collect_scope(["."], repo)
                    self.assertTrue(scope.remote_sources or scope.doubts)

    def test_other_source_arguments_are_not_modules(self) -> None:
        text = 'resource "aws_s3_object" "x" {\n  source = "https://example.com/file"\n}\n'
        self.assertEqual(rts.module_sources(text, False), ([], [], []))

    def test_bad_json_fails_closed(self) -> None:
        self.assertEqual(rts.module_sources("{not json", True), ([], ["not valid JSON (or nested too deeply)"], []))
        self.assertTrue(rts.module_sources(json.dumps({"module": {"x": {"source": 5}}}), True).problems)
        # json.loads keeps only the last duplicate key; HCL keeps both.
        duplicate = '{"module": {"x": {"source": "git::https://git.example.com/x.git"}}, "module": {"y": {"source": "./y"}}}'
        self.assertEqual(rts.module_sources(duplicate, True).problems, ["duplicate JSON keys"])
        deep = '{"a": ' * 100000 + "1" + "}" * 100000
        self.assertTrue(rts.module_sources(deep, True).problems)

    def test_deep_nesting_is_a_problem_not_a_crash(self) -> None:
        text = 'module "x" {\n  source = "' + "${\"" * 3000 + "\"}" * 3000 + '"\n}\n'
        self.assertTrue(rts.module_sources(text, False).problems)

    def test_comments_mentioning_modules_are_doubts_not_problems(self) -> None:
        text = '# The network module lives in ./modules/net\nmodule "net" {\n  source = "./modules/net"\n}\noutput "id" {\n  value = module.net.id\n}\n'
        read = rts.module_sources(text, False)
        self.assertEqual((read.sources, read.problems), (["./modules/net"], []))
        self.assertEqual(read.doubts, ["line 1: the word `module` is not a module block the script could read"])

    def test_escapes_and_backslash_paths(self) -> None:
        text = 'module "a" {\n  source = "..\\\\modules\\\\app"\n}\nmodule "b" {\n  source = "\\u002e/b"\n}\n'
        self.assertEqual(rts.module_sources(text, False).sources, ["..\\modules\\app", "./b"])
        self.assertTrue(rts.is_local_source("..\\modules\\app"))
        self.assertIsNone(rts.unescape("\\q"))

    def test_credentials_in_sources_are_redacted(self) -> None:
        self.assertEqual(rts.redact_source("git::https://user:pass@git.example.com/x.git?ref=v1"), "git::https://[redacted]@git.example.com/x.git?ref=v1")
        self.assertEqual(rts.redact_source("git::ssh://git@git.example.com/x.git?sshkey=AAAA&ref=v1"), "git::ssh://[redacted]@git.example.com/x.git?sshkey=[redacted]&ref=v1")


class NestedModuleTest(ScanTestCase):
    def test_a_root_that_reaches_an_outside_module_is_unresolved(self) -> None:
        support.write(self.repo / "envs" / "prod" / "main.tf", 'module "app" {\n  source = "../../modules/app"\n}\n')
        support.write(self.repo / "modules" / "app" / "main.tf", 'module "x" {\n  source = "../../../shared/x"\n}\n')
        support.write(self.repo / "envs" / "stage" / "main.tf", 'module "gone" {\n  source = "../../modules/missing"\n}\n')
        scope = rts.collect_scope(["envs"], self.repo)
        self.assertEqual(scope.unresolved, ["envs/prod", "envs/stage"])
        reasons = " | ".join(s["reason"] for s in scope.skipped)
        self.assertIn("outside the current folder", reasons)
        self.assertIn("not found", reasons)

    def test_tflint_does_not_follow_modules_in_unresolved_roots(self) -> None:
        support.write(self.repo / "envs" / "prod" / "main.tf", 'module "x" {\n  source = "../../../shared/x"\n}\n')
        env = Env(self.root, {"tflint": "ok", "checkov": "ok"})
        report = self.scan(env, ["envs", "main.tf"])
        calls = {c["cwd"].rsplit("tfr-copy-", 1)[1].split("/", 1)[-1] if "/" in c["cwd"].rsplit("tfr-copy-", 1)[1] else ".": c["argv"][-1]
                 for c in env.calls() if c["tool"] == "tflint" and "--version" not in c["argv"]}
        self.assertEqual(calls, {"envs/prod": "--call-module-type=none", ".": "--call-module-type=local"})
        self.assertEqual(report["tools"]["tflint"]["modules_not_followed"], ["envs/prod"])


class ScopeRecordTest(unittest.TestCase):
    """What is left out of the review is always on record."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"
        support.write(self.repo / "main.tf", "# root\n")

    def tearDown(self) -> None:
        for path in self.repo.rglob("*"):
            path.chmod(0o755) if path.is_dir() else None
        self._tmp.cleanup()

    def reasons(self, paths: list[str]) -> dict[str, str]:
        return {s["path"]: s["reason"] for s in rts.collect_scope(paths, self.repo).skipped}

    @unittest.skipIf(os.geteuid() == 0, "root can read any folder")
    def test_unreadable_folder(self) -> None:
        support.write(self.repo / "secret" / "main.tf", "# hidden\n")
        (self.repo / "secret").chmod(0)
        self.assertIn("unreadable folder", self.reasons(["."]).get("secret", ""))

    def test_dot_folder_with_terraform(self) -> None:
        support.write(self.repo / ".infra" / "prod" / "main.tf", "# hidden\n")
        support.write(self.repo / ".github" / "workflows" / "ci.yml", "name: ci\n")
        reasons = self.reasons(["."])
        self.assertEqual(reasons.get(".infra"), "dot-folder with Terraform files, not reviewed")
        self.assertNotIn(".github", reasons)

    def test_named_files_that_are_not_plans(self) -> None:
        plan = {"format_version": "1.2", "resource_changes": []}
        (self.repo / "utf16.json").write_bytes(json.dumps(plan).encode("utf-16"))
        (self.repo / "bom.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(plan).encode())
        (self.repo / "cut.json").write_text('{"format_version": "1.2", "resource_ch')
        (self.repo / "state.json").write_text(json.dumps({"format_version": "1.0", "values": {}}))
        (self.repo / "notes.txt").write_text("hello\n")
        scope = rts.collect_scope(["utf16.json", "bom.json", "cut.json", "state.json", "notes.txt"], self.repo)
        self.assertEqual(scope.plans, ["bom.json"])
        reasons = {s["path"]: s["reason"] for s in scope.skipped}
        self.assertIn("UTF-16", reasons["utf16.json"])
        self.assertIn("not valid JSON (line 1", reasons["cut.json"])
        self.assertIn("state, not a plan", reasons["state.json"])
        self.assertEqual(reasons["notes.txt"], "not a Terraform file or a plan JSON")

    def test_a_plan_with_code_is_not_scanned_by_the_tools(self) -> None:
        (self.repo / "tfplan.json").write_text(json.dumps({"format_version": "1.2", "resource_changes": []}))
        scope = rts.collect_scope([".", "tfplan.json"], self.repo)
        self.assertEqual(scope.plans, [])
        self.assertIn("the code is scanned instead", {s["path"]: s["reason"] for s in scope.skipped}["tfplan.json"])


class ToolFailureTest(ScanTestCase):
    def test_tflint_json_errors_make_a_module_fail(self) -> None:
        env = Env(self.root, {"checkov": "ok"})
        out = {"issues": [], "errors": [{"message": "Unclosed configuration block"}]}
        make_fake(env.bin, "tflint", env.log, out=out)
        report = self.scan(env)
        status = report["tools"]["tflint"]
        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["linted_modules"], [])
        self.assertIn("Unclosed configuration block", status["failed_modules"][0]["reason"])
        self.assertFalse([f for f in report["findings"] if f["tool"] == "tflint"])

    def test_some_modules_failing_is_partial(self) -> None:
        env = Env(self.root, {"checkov": "ok"})
        script = FAKE_TOOL.format(log=str(env.log), name="tflint", mode="ok", out=json.dumps(TFLINT_OUT), version=VERSIONS["tflint"])
        script = script.replace("print(OUT)", 'print(OUT if "modules" not in os.getcwd() else json.dumps({"issues": [], "errors": [{"message": "bad"}]}))')
        (env.bin / "tflint").write_text(script)
        (env.bin / "tflint").chmod(0o755)
        report = self.scan(env)
        status = report["tools"]["tflint"]
        self.assertEqual((status["status"], status["linted_modules"]), ("partial", ["."]))
        self.assertEqual([m["module"] for m in status["failed_modules"]], ["modules/net"])
        self.assertEqual({f["file"] for f in report["findings"] if f["tool"] == "tflint"}, {"main.tf"})

    def test_checkov_without_json_fails(self) -> None:
        env = Env(self.root, {"tflint": "ok"})
        make_fake(env.bin, "checkov", env.log, out="this is not json")
        report = self.scan(env)
        self.assertEqual((report["tools"]["checkov"]["status"], report["tools"]["checkov"]["error"]), ("failed", "no JSON report"))

    def test_empty_error_output_still_gives_a_reason(self) -> None:
        env = Env(self.root, {"tflint": "ok"})
        script = FAKE_TOOL.format(log=str(env.log), name="checkov", mode="ok", out="", version=VERSIONS["checkov"])
        script = script.replace("print(OUT)", "sys.exit(3)")
        (env.bin / "checkov").write_text(script)
        (env.bin / "checkov").chmod(0o755)
        report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["error"], "exit 3, no output")

    def test_not_raised_results_stay_out_of_findings(self) -> None:
        env = Env(self.root, {"tflint": "ok"})
        out = json.loads(json.dumps(CHECKOV_OUT))
        out["results"]["failed_checks"].append(dict(out["results"]["failed_checks"][0], check_id="CKV_AWS_144"))
        make_fake(env.bin, "checkov", env.log, out=out)
        report = self.scan(env)
        self.assertNotIn("CKV_AWS_144", {f["rule"] for f in report["findings"]})
        self.assertIn("CKV_AWS_144", {g["rule"] for g in report["not_raised"]})

    def test_cleanup_failure_is_reported(self) -> None:
        env = Env(self.root, {})
        with mock.patch.object(rts, "_remove_tree", return_value=False), contextlib.redirect_stderr(io.StringIO()) as err:
            report = self.scan(env)
        self.assertEqual(len(report["cleanup_failed"]), 2)
        # Also on stderr at once, so an error exit cannot hide it.
        self.assertEqual(err.getvalue().count("could not remove the temporary folder"), 2)
        for folder in report["cleanup_failed"]:
            shutil.rmtree(folder, ignore_errors=True)


class ToolLookupTest(ScanTestCase):
    def test_a_tool_planted_in_the_repository_is_not_used_from_a_subfolder(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        prod = self.repo / "envs" / "prod"
        support.write(prod / "main.tf", "# root\n")
        planted = self.repo / "bin"
        planted.mkdir()
        env = Env(self.root, {})
        make_fake(planted, "checkov", env.log)
        env.environ["PATH"] = os.pathsep.join([str(planted), env.environ["PATH"]])
        with mock.patch.dict(os.environ, env.environ, clear=True):
            report, _ = rts.scan(["."], prod)
        self.assertEqual(report["tools"]["checkov"]["status"], "not installed")
        self.assertIn("inside the reviewed tree", report["tools"]["checkov"]["note"])
        self.assertEqual(env.calls(), [])

    def test_a_symlink_into_the_repository_is_not_used(self) -> None:
        planted = self.repo / "bin"
        planted.mkdir()
        env = Env(self.root, {})
        make_fake(planted, "checkov", env.log)
        (env.bin / "checkov").symlink_to(planted / "checkov")
        report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["status"], "not installed")
        self.assertEqual(env.calls(), [])

    def test_home_as_a_git_repository_still_finds_tools(self) -> None:
        env = Env(self.root, {"checkov": "ok"})
        subprocess.run(["git", "init", "-q", str(env.home)], check=True)
        local_bin = env.home / ".local" / "bin"
        local_bin.mkdir(parents=True)
        (env.bin / "checkov").rename(local_bin / "checkov")
        env.environ["PATH"] = os.pathsep.join([str(local_bin), env.environ["PATH"]])
        report = self.scan(env)
        self.assertEqual(report["tools"]["checkov"]["status"], "ran")


class ModuleDoubtTest(ScanTestCase):
    def test_trivy_is_skipped_when_a_module_call_cannot_be_ruled_out(self) -> None:
        support.write(self.repo / "main.tf", 't = <<END-X\n{\nEND-X\n\n# the network module\n')
        env = Env(self.root, {"tflint": "ok", "checkov": "ok", "trivy": "ok"})
        report = self.scan(env)
        trivy = report["tools"]["trivy"]
        self.assertEqual(trivy["status"], "skipped")
        self.assertIn("cannot rule out a hidden module call", trivy["error"])
        self.assertEqual(trivy["module_doubts"], ["main.tf: line 5: the word `module` is not a module block the script could read"])
        self.assertFalse([c for c in env.calls() if c["tool"] == "trivy"])
        # A doubt is not a remote module: it stays out of the scope.
        self.assertEqual(report["scope"]["remote_module_sources"], [])

    def test_backslash_local_sources_are_followed(self) -> None:
        support.write(self.repo / "envs" / "prod" / "main.tf", 'module "app" {\n  source = "..\\\\..\\\\modules\\\\net"\n}\n')
        scope = rts.collect_scope(["envs"], self.repo)
        self.assertEqual((scope.called, scope.unresolved, scope.remote_sources), (["modules/net"], [], []))

    @unittest.skipIf(os.geteuid() == 0, "root can read any folder")
    def test_an_unreadable_module_folder_is_recorded(self) -> None:
        support.write(self.repo / "envs" / "prod" / "main.tf", 'module "app" {\n  source = "../../modules/net"\n}\n')
        (self.repo / "modules" / "net").chmod(0)
        try:
            scope = rts.collect_scope(["envs"], self.repo)
        finally:
            (self.repo / "modules" / "net").chmod(0o755)
        self.assertEqual(scope.unresolved, ["envs/prod"])
        self.assertIn("local module folder unreadable", " ".join(s["reason"] for s in scope.skipped))


class CopyLayerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_a_parent_folder_swapped_for_a_symlink_is_not_followed(self) -> None:
        scope = rts.collect_scope(["."], self.repo)
        outside = self.root / "outside"
        support.write(outside / "net" / "main.tf", "# not in the repository\n")
        shutil.rmtree(self.repo / "modules")
        (self.repo / "modules").symlink_to(outside)
        with rts.ScanSpace() as space:
            skipped = rts.make_copy(scope, self.repo, space.copy)
            self.assertFalse((space.copy / "modules" / "net" / "main.tf").exists())
        self.assertIn("modules/net/main.tf", [s["path"] for s in skipped])

    def test_a_write_failure_is_not_called_unreadable(self) -> None:
        scope = rts.collect_scope(["main.tf"], self.repo)
        with rts.ScanSpace() as space, mock.patch.object(Path, "write_bytes", side_effect=OSError(28, "No space left on device")):
            skipped = rts.make_copy(scope, self.repo, space.copy)
        self.assertEqual(skipped, [{"path": "main.tf", "reason": "could not be copied for the scanners: No space left on device"}])


class RealToolsTest(unittest.TestCase):
    """checkov on .tf.json files, with the real tool."""

    def setUp(self) -> None:
        if not _tools_present():
            if os.environ.get("REQUIRE_SCANNERS") == "1":
                self.fail("REQUIRE_SCANNERS=1 but tflint or checkov is not installed")
            self.skipTest("tflint and checkov are not installed")

    def test_tf_json_files_are_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            body = {"resource": {"aws_security_group": {"ssh": {"name": "x", "description": "x", "ingress": [{
                "description": "SSH", "from_port": 22, "to_port": 22, "protocol": "tcp", "cidr_blocks": ["0.0.0.0/0"]}]}}}}
            support.write(repo / "main.tf.json", json.dumps(body, indent=2))
            report, _ = rts.scan(["."], repo)
        self.assertEqual(report["tools"]["checkov"]["status"], "ran")
        self.assertIn(("CKV_AWS_24", "main.tf.json"), {(f["rule"], f["file"]) for f in report["findings"]})


if __name__ == "__main__":
    unittest.main()
