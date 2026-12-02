"""Tests for skills/terraform-review/scripts/plan_impact.py and
scripts/make_plan_fixture.py (the parts that do not run Terraform)."""

from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from . import support  # sets up the import path for the scripts
import make_plan_fixture
import plan_impact

REPO = support.SCRIPTS.parent
SKILL = REPO / "skills" / "terraform-review"
FIXTURE_PLAN = REPO / "evals" / "terraform-review" / "fixtures" / "plan-change" / "tfplan.json"
SECRET = "not-a-real-secret-0123456789"


def rc(address: str, actions: list[str], **extra: Any) -> dict[str, Any]:
    rtype, name = address.split(".")[-2:]
    change: dict[str, Any] = {"actions": actions, "before": {"password": SECRET}, "after": {"password": SECRET}}
    change.update(extra.pop("change", {}))
    return {"address": address, "mode": extra.pop("mode", "managed"), "type": rtype, "name": name, "change": change, **extra}


def plan(*changes: dict[str, Any], **top: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format_version": "1.2", "terraform_version": "1.17.2", "applyable": True, "complete": True, "errored": False,
        "variables": {"db_password": {"value": SECRET}}, "resource_changes": list(changes),
    }
    doc.update(top)
    return doc


class SummariseTest(unittest.TestCase):
    def test_every_action(self) -> None:
        summary = plan_impact.summarise(plan(
            rc("aws_sns_topic.a", ["create"]),
            rc("aws_security_group.b", ["update"]),
            rc("aws_db_instance.c", ["delete", "create"], action_reason="replace_because_cannot_update",
               change={"replace_paths": [["storage_encrypted"], ["ebs_block_device", 0, "size"]]}),
            rc("aws_launch_template.d", ["create", "delete"], action_reason="replace_because_cannot_update"),
            rc("aws_s3_bucket.e", ["delete"], action_reason="delete_because_no_resource_config",
               change={"before": {"force_destroy": True, "bucket": "x"}}),
            rc("aws_ecr_repository.f", ["forget"]),
            rc("data.aws_ami.g", ["read"], mode="data"),
            rc("aws_vpc.h", ["no-op"]),
            rc("aws_iam_role.i", ["delete", "delete"]),
        ))
        self.assertEqual(summary["counts"], {"create": 1, "update": 1, "replace": 2, "delete": 1, "forget": 1, "read": 1, "no-op": 1, "other": 1})
        self.assertEqual(summary["terraform_summary"], {"add": 3, "change": 1, "destroy": 3, "import": 0})
        self.assertEqual(summary["stateful_impacts"], ["aws_db_instance.c", "aws_s3_bucket.e"])
        by = {e["address"]: e for e in summary["changes"]}
        self.assertNotIn("aws_vpc.h", by)  # plain no-ops are not listed
        self.assertEqual(by["aws_db_instance.c"]["replace_paths"], ["storage_encrypted", "ebs_block_device.0.size"])
        self.assertEqual(by["aws_s3_bucket.e"]["before_flags"], {"force_destroy": True})
        self.assertFalse(by["aws_launch_template.d"]["stateful"])
        # aws_ecr_repository is a stateful type, but a forget leaves it
        # running, so it is not in stateful_impacts (asserted above).
        self.assertTrue(by["aws_ecr_repository.f"]["stateful"])
        self.assertEqual(by["aws_ecr_repository.f"]["action"], "forget")
        self.assertEqual(by["aws_iam_role.i"]["action"], "other")
        self.assertFalse(by["data.aws_ami.g"]["stateful"])

    def test_no_value_is_ever_printed(self) -> None:
        summary = plan_impact.summarise(plan(rc("aws_db_instance.c", ["delete", "create"]), rc("aws_s3_bucket.e", ["update"])))
        self.assertNotIn(SECRET, json.dumps(summary))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(plan(rc("aws_db_instance.c", ["delete"]))))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(plan_impact.main([str(path)]), 0)
        self.assertNotIn(SECRET, out.getvalue())

    def test_imports_moves_and_modules(self) -> None:
        summary = plan_impact.summarise(plan(
            rc("module.db.aws_db_instance.this", ["no-op"], change={"importing": {"id": "db-1"}}),
            rc("aws_s3_bucket.renamed", ["no-op"], previous_address="aws_s3_bucket.old"),
            rc("module.app[0].aws_ebs_volume.data", ["delete"], action_reason="delete_because_count_index"),
        ))
        by = {e["address"]: e for e in summary["changes"]}
        self.assertTrue(by["module.db.aws_db_instance.this"]["importing"])
        self.assertEqual(by["aws_s3_bucket.renamed"]["previous_address"], "aws_s3_bucket.old")
        self.assertEqual(summary["stateful_impacts"], ["module.app[0].aws_ebs_volume.data"])
        self.assertEqual(summary["terraform_summary"]["import"], 1)

    def test_deposed_deletes_are_not_stateful_impacts(self) -> None:
        summary = plan_impact.summarise(plan(
            rc("aws_db_instance.orders", ["delete"], deposed="a1b2c3d4"),
            rc("aws_db_instance.orders", ["no-op"]),
        ))
        self.assertEqual(summary["stateful_impacts"], [])
        self.assertEqual(summary["changes"][0]["deposed"], "a1b2c3d4")
        self.assertEqual(summary["counts"]["delete"], 1)

    def test_state_json_is_refused(self) -> None:
        state = {"format_version": "1.0", "terraform_version": "1.17.2", "values": {"root_module": {}}}
        with self.assertRaises(plan_impact.PlanError) as ctx:
            plan_impact.summarise(state)
        self.assertIn("looks like state", str(ctx.exception))
        # A plan with no changes may leave resource_changes out.
        self.assertEqual(plan_impact.summarise({"format_version": "1.2", "planned_values": {}})["counts"]["create"], 0)

    def test_plan_status_is_passed_on(self) -> None:
        summary = plan_impact.summarise(plan(errored=True, applyable=False, complete=False, deferred_changes=[{}, {}]))
        self.assertEqual((summary["errored"], summary["applyable"], summary["complete"], summary["deferred_changes"]), (True, False, False, 2))

    def test_refuses_what_it_cannot_read(self) -> None:
        for doc, message in (
            ([], "not a JSON object"),
            ({"resource_changes": []}, "no format_version"),
            ({"format_version": "2.0", "resource_changes": []}, "format_version 2.0 is not supported"),
            ({"format_version": "1.2", "resource_changes": {}}, "not a list"),
        ):
            with self.subTest(message=message):
                with self.assertRaises(plan_impact.PlanError) as ctx:
                    plan_impact.summarise(doc)
                self.assertIn(message, str(ctx.exception))

    def test_malformed_entries_are_listed_and_unknown_stateful_deletes_count(self) -> None:
        doc = plan(
            rc("aws_db_instance.orders", ["delete", "forget"]),
            rc("aws_s3_bucket.logs", ["delete"], mode="data"),
        )
        doc["resource_changes"].insert(0, "not an object")
        out = plan_impact.summarise(doc)
        self.assertEqual(out["counts"]["other"], 2)
        self.assertEqual(out["changes"][0], {"index": 0, "address": None, "action": "other", "stateful": False,
                                             "note": "not a resource change object"})
        # An unknown action list that deletes a stateful resource fails closed.
        self.assertEqual(out["stateful_impacts"], ["aws_db_instance.orders"])
        # A data source of a stateful type holds nothing.
        self.assertFalse(out["changes"][2]["stateful"])

    def test_main_explains_encoding_and_truncation(self) -> None:
        doc = json.dumps(plan(rc("aws_s3_bucket.logs", ["create"])))
        with tempfile.TemporaryDirectory() as tmp:
            for name, data, expected in (
                ("utf16.json", doc.encode("utf-16"), "UTF-16"),
                ("cut.json", doc[:60].encode(), "line 1, column"),
                ("latin1.json", b'{"format_version": "1.2", "x": "\xe9"}', "not UTF-8"),
            ):
                with self.subTest(name=name):
                    path = Path(tmp) / name
                    path.write_bytes(data)
                    with contextlib.redirect_stderr(io.StringIO()) as err:
                        self.assertEqual(plan_impact.main([str(path)]), 1)
                    self.assertIn(expected, err.getvalue())
            bom = Path(tmp) / "bom.json"
            bom.write_bytes(b"\xef\xbb\xbf" + doc.encode())
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(plan_impact.main([str(bom)]), 0)
            self.assertEqual(json.loads(out.getvalue())["counts"]["create"], 1)

    def test_main_errors_never_echo_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text('{"format_version": "1.2", "password": "' + SECRET + '"')  # truncated JSON
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(plan_impact.main([str(path)]), 1)
            self.assertNotIn(SECRET, err.getvalue())
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(plan_impact.main([]), 1)
            self.assertIn("usage", err.getvalue())

    def test_the_committed_plan_fixture(self) -> None:
        summary = plan_impact.summarise(json.loads(FIXTURE_PLAN.read_text()))
        self.assertEqual(summary["format_version"], "1.2")
        self.assertEqual(
            {k: v for k, v in summary["counts"].items() if v},
            {"create": 3, "update": 2, "replace": 2, "delete": 1},
        )
        self.assertEqual(summary["stateful_impacts"], ["aws_db_instance.orders", "aws_s3_bucket.legacy_exports"])
        by = {e["address"]: e for e in summary["changes"]}
        self.assertEqual(by["aws_db_instance.orders"]["actions"], ["delete", "create"])
        self.assertEqual(by["aws_db_instance.orders"]["replace_paths"], ["storage_encrypted"])
        self.assertEqual(by["aws_launch_template.app"]["actions"], ["create", "delete"])
        self.assertEqual(by["aws_s3_bucket.legacy_exports"]["action_reason"], "delete_because_no_resource_config")


class StatefulListTest(unittest.TestCase):
    def test_reference_table_matches_the_script(self) -> None:
        text = (SKILL / "references" / "plan-impact.md").read_text()
        section = text.split("## Stateful types", 1)[1]
        documented = set(re.findall(r"`(aws_[a-z0-9_]+)`", section.split("Notes:", 1)[0]))
        self.assertEqual(documented, set(plan_impact.STATEFUL_TYPES))


class MakePlanFixtureTest(unittest.TestCase):
    def test_strip_offline_args(self) -> None:
        doc = {"configuration": {"provider_config": {"aws": {"expressions": {
            "region": {"constant_value": "us-east-1"},
            **{name: {"constant_value": True} for name in make_plan_fixture.OFFLINE_ARGS},
        }}}}}
        out = make_plan_fixture.strip_offline_args(doc)
        self.assertEqual(out["configuration"]["provider_config"]["aws"]["expressions"], {"region": {"constant_value": "us-east-1"}})

    def test_the_committed_fixture_has_no_offline_args(self) -> None:
        text = FIXTURE_PLAN.read_text()
        for name in make_plan_fixture.OFFLINE_ARGS:
            self.assertNotIn(name, text)
        self.assertNotIn("mock-", text)

    def test_build_state_fills_unknowns(self) -> None:
        doc = {
            "terraform_version": "1.17.2",
            "planned_values": {"root_module": {"resources": [
                {"address": "aws_security_group.app", "mode": "managed", "type": "aws_security_group", "name": "app",
                 "provider_name": "registry.terraform.io/hashicorp/aws", "values": {"name": "x", "tags": None}},
                {"address": "data.aws_ami.x", "mode": "data", "type": "aws_ami", "name": "x",
                 "provider_name": "registry.terraform.io/hashicorp/aws", "values": {}},
            ]}},
            "resource_changes": [{"address": "aws_security_group.app", "change": {"after_unknown": {"id": True, "arn": True, "egress": [{}], "tags_all": True}}}],
        }
        schema = {"provider_schemas": {"x": {"resource_schemas": {"aws_security_group": {"version": 1}}}}}
        fills = {"aws_security_group.app": {"id": "sg-1", "arn": "arn:x", "owner_id": "123456789012"}}
        with mock.patch.object(make_plan_fixture, "FILLS", fills):
            state = make_plan_fixture.build_state(doc, schema)
        self.assertEqual(len(state["resources"]), 1)  # data sources are left out; the plan reads them again
        instance = state["resources"][0]["instances"][0]
        self.assertEqual(instance["schema_version"], 1)
        self.assertEqual(instance["attributes"]["id"], "sg-1")
        self.assertIsNone(instance["attributes"]["tags_all"])
        self.assertIsNone(instance["attributes"]["egress"])
        self.assertEqual(state["version"], 4)


if __name__ == "__main__":
    unittest.main()
