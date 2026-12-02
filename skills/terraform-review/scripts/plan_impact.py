#!/usr/bin/env python3
"""Summarise what applying a Terraform plan would do, from the JSON that
`terraform show -json PLANFILE` prints. Standard library only (3.10+).

    python3 plan_impact.py tfplan.json

Part of the terraform-review skill. It reads one file and prints JSON:
counts of creates, updates, replaces, deletes (and forgets and data source
reads), the same counts the way `terraform plan` sums them (a replace is
one add and one destroy), and one entry per change that is not a no-op,
with the address, the actions, Terraform's action_reason, the attribute
paths that forced a replacement, and whether the resource type holds data
(STATEFUL_TYPES). Plain no-ops are left out; imports and moves are kept,
and an entry that is not an object is listed by its index. Deleting a
deposed object (left over from a failed create-before-destroy) is marked
and is not a stateful impact: the live object stays.

It never prints an attribute value: plan files hold every value in plain
text, secrets included, so only addresses, types, action names, reasons,
attribute names and a few booleans (skip_final_snapshot, force_destroy,
deletion_protection) leave this script. It never runs Terraform.

Exit status: 0 on success; 1 when the file cannot be read or is not a
plan in format_version 1.x (Terraform promises that 1.x stays
compatible; a new major version is refused rather than misread). State
JSON (`terraform show -json` without a plan file) is refused too: it has
no planned changes, and reading it as a plan would report that nothing
is destroyed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

# Resource types whose replacement or deletion loses data that code cannot
# recreate. Keep in step with the table in references/plan-impact.md (a
# test compares them).
STATEFUL_TYPES = frozenset(
    {
        # Databases
        "aws_db_instance",
        "aws_rds_cluster",
        "aws_docdb_cluster",
        "aws_neptune_cluster",
        "aws_redshift_cluster",
        # Caches and search
        "aws_elasticache_replication_group",
        "aws_elasticache_cluster",
        "aws_memorydb_cluster",
        "aws_opensearch_domain",
        "aws_elasticsearch_domain",
        # Tables
        "aws_dynamodb_table",
        "aws_keyspaces_table",
        "aws_timestreamwrite_table",
        # Buckets and vaults
        "aws_s3_bucket",
        "aws_s3_directory_bucket",
        "aws_glacier_vault",
        "aws_backup_vault",
        # Volumes, file systems and snapshots
        "aws_ebs_volume",
        "aws_ebs_snapshot",
        "aws_efs_file_system",
        "aws_fsx_lustre_file_system",
        "aws_fsx_windows_file_system",
        "aws_fsx_ontap_file_system",
        "aws_fsx_openzfs_file_system",
        "aws_db_snapshot",
        "aws_db_cluster_snapshot",
        # Streams and queues
        "aws_kinesis_stream",
        "aws_msk_cluster",
        "aws_sqs_queue",
        "aws_mq_broker",
        # Keys and secrets
        "aws_kms_key",
        "aws_kms_replica_key",
        "aws_secretsmanager_secret",
        "aws_acmpca_certificate_authority",
        # Other
        "aws_cognito_user_pool",
        "aws_ecr_repository",
        "aws_eks_cluster",
        "aws_route53_zone",
        "aws_cloudwatch_log_group",
    }
)

# Booleans copied from `before` for stateful entries; they say whether a
# delete takes a final snapshot, empties a bucket, or is blocked.
SAFETY_FLAGS = ("skip_final_snapshot", "force_destroy", "deletion_protection")

ACTIONS: dict[tuple[str, ...], str] = {
    ("create",): "create",
    ("update",): "update",
    ("delete", "create"): "replace",
    ("create", "delete"): "replace",
    ("delete",): "delete",
    ("forget",): "forget",
    ("read",): "read",
    ("no-op",): "no-op",
}
COUNT_KEYS = (*dict.fromkeys(ACTIONS.values()), "other")


class PlanError(ValueError):
    """The input is not a plan this script can read."""


def _path_names(paths: object) -> list[str]:
    """replace_paths as dotted attribute names ("ebs_block_device.0.size").
    Path steps are attribute names and indexes, never values."""
    names: list[str] = []
    for path in paths if isinstance(paths, list) else []:
        if isinstance(path, list):
            names.append(".".join(str(step) for step in path if isinstance(step, (str, int))))
    return names


def _is_stateful_impact(entry: dict[str, Any]) -> bool:
    """True when the change replaces or deletes a live stateful object (not
    a deposed one). Fail closed: an unknown action list that deletes one
    counts as an impact too."""
    if not entry["stateful"] or entry.get("deposed"):
        return False
    if entry["action"] in ("replace", "delete"):
        return True
    return entry["action"] == "other" and "delete" in entry.get("actions", [])


def summarise(plan: object) -> dict[str, Any]:
    """The impact summary of a parsed plan JSON document."""
    if not isinstance(plan, dict):
        raise PlanError("not a JSON object")
    version = plan.get("format_version")
    if not isinstance(version, str) or not version.split(".")[0].isdigit():
        raise PlanError("no format_version: this is not `terraform show -json` output of a plan")
    if version.split(".")[0] != "1":
        raise PlanError(f"format_version {version} is not supported (only 1.x)")
    if "resource_changes" not in plan and "planned_values" not in plan:
        raise PlanError(
            "no resource_changes or planned_values: this looks like state, not a plan; "
            "run `terraform show -json PLANFILE` on a saved plan"
        )
    changes = plan.get("resource_changes", [])
    if not isinstance(changes, list):
        raise PlanError("resource_changes is not a list")
    counts: dict[str, int] = {key: 0 for key in COUNT_KEYS}
    entries: list[dict[str, Any]] = []
    for index, rc in enumerate(changes):
        if not isinstance(rc, dict):
            counts["other"] += 1
            entries.append({"index": index, "address": None, "action": "other", "stateful": False,
                            "note": "not a resource change object"})
            continue
        change: dict[str, Any] = rc["change"] if isinstance(rc.get("change"), dict) else {}
        raw_actions = change.get("actions")
        actions = tuple(a for a in raw_actions if isinstance(a, str)) if isinstance(raw_actions, list) else ()
        action = ACTIONS.get(actions, "other")
        importing = isinstance(change.get("importing"), dict)
        counts[action] += 1
        if action == "no-op" and not importing and not rc.get("previous_address"):
            continue
        rtype = rc.get("type") if isinstance(rc.get("type"), str) else ""
        deposed = rc.get("deposed") if isinstance(rc.get("deposed"), str) else None
        stateful = rc.get("mode") == "managed" and rtype in STATEFUL_TYPES
        entry: dict[str, Any] = {
            "address": rc.get("address"),
            "type": rtype,
            "mode": rc.get("mode"),
            "actions": list(actions),
            "action": action,
            "action_reason": rc.get("action_reason"),
            "replace_paths": _path_names(change.get("replace_paths")),
            "importing": importing,
            "previous_address": rc.get("previous_address"),
            "deposed": deposed,
            "stateful": stateful,
        }
        before = change.get("before")
        if stateful and isinstance(before, dict):
            entry["before_flags"] = {k: before[k] for k in SAFETY_FLAGS if isinstance(before.get(k), bool)}
        entries.append(entry)
    deferred = plan.get("deferred_changes")
    return {
        "format_version": version,
        "terraform_version": plan.get("terraform_version"),
        "applyable": plan.get("applyable"),
        "complete": plan.get("complete"),
        "errored": plan.get("errored"),
        "deferred_changes": len(deferred) if isinstance(deferred, list) else 0,
        "counts": counts,
        # The same counts summed as `terraform plan` prints them: a replace
        # is one add and one destroy (import is counted from the listed
        # changes). Derived, so it helps match the plan output, not check it.
        "terraform_summary": {
            "add": counts["create"] + counts["replace"],
            "change": counts["update"],
            "destroy": counts["delete"] + counts["replace"],
            "import": sum(1 for e in entries if e.get("importing")),
        },
        "stateful_impacts": [e["address"] for e in entries if _is_stateful_impact(e)],
        "changes": entries,
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: plan_impact.py PLAN.json  (the output of `terraform show -json PLANFILE`)", file=sys.stderr)
        return 1
    try:
        raw = Path(args[0]).read_bytes()
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise PlanError(
                "the file is UTF-16 (Windows PowerShell 5.1 writes this); save it as UTF-8, "
                "for example: terraform show -json tfplan | Out-File -Encoding utf8 tfplan.json"
            )
        summary = summarise(json.loads(raw.decode("utf-8-sig")))
    except RecursionError:
        print(f"plan_impact: {args[0]}: JSON nested too deeply", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        # json.JSONDecodeError, UnicodeDecodeError and PlanError are
        # ValueErrors. The message names the problem, never the content.
        if isinstance(exc, OSError):
            reason = str(exc.strerror or exc)
        elif isinstance(exc, json.JSONDecodeError):
            reason = f"not valid JSON ({exc.msg}, line {exc.lineno}, column {exc.colno}); the file may be cut short"
        elif isinstance(exc, UnicodeDecodeError):
            reason = "not UTF-8 text; save the plan JSON as UTF-8"
        else:
            reason = str(exc)
        print(f"plan_impact: {args[0]}: {reason}", file=sys.stderr)
        return 1
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
