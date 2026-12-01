#!/usr/bin/env python3
"""Generate the terraform-review plan fixture offline. Standard library only.

    python3 scripts/make_plan_fixture.py prior-state
    python3 scripts/make_plan_fixture.py plan
    python3 scripts/make_plan_fixture.py check-types

Repository tooling, never run in CI and never by the skill. It runs
Terraform in temporary folders **outside the repository**, with mock AWS
keys and the provider's skip settings, so no AWS account is involved. The
only network use is `terraform init` downloading the AWS provider from the
registry (set TF_PLUGIN_CACHE_DIR to reuse it).

prior-state   Plan evals/terraform-review/plan-source/before/ (the "before"
              configuration) against an empty state, take the planned
              values, fill the attributes known only after apply with the
              invented values in FILLS, and write plan-source/
              prior-state.json (a version 4 state, named so that
              .gitignore's *.tfstate* rule does not hide it).
plan          Plan fixtures/plan-change/ (the "after" configuration)
              against that state with -refresh=false, and write
              fixtures/plan-change/tfplan.json: `terraform show -json`
              output, pretty-printed, with one edit: the offline-only
              provider arguments are removed from `configuration`.
check-types   Check that every resource type in the skill's stateful list
              (skills/terraform-review/scripts/plan_impact.py) exists in
              the provider schema.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from common import REPO_ROOT

EVALS = REPO_ROOT / "evals" / "terraform-review"
BEFORE = EVALS / "plan-source" / "before"
PRIOR_STATE = EVALS / "plan-source" / "prior-state.json"
FIXTURE = EVALS / "fixtures" / "plan-change"
PLAN_OUT = FIXTURE / "tfplan.json"
PLAN_IMPACT = REPO_ROOT / "skills" / "terraform-review" / "scripts"

OFFLINE_ARGS = (
    "skip_credentials_validation",
    "skip_requesting_account_id",
    "skip_metadata_api_check",
    "skip_region_validation",
)
OVERRIDE = (
    "# Offline-only settings added by scripts/make_plan_fixture.py in a\n"
    "# temporary copy. They never reach the fixture.\n"
    'terraform {\n  backend "local" {}\n}\n\n'
    'provider "aws" {\n' + "".join(f"  {name} = true\n" for name in OFFLINE_ARGS) + "}\n"
)
ENV_ALLOW = ("PATH", "LANG", "LC_ALL", "TMPDIR", "TF_PLUGIN_CACHE_DIR")
LINEAGE = "6f1c2a4e-0b7d-4e8a-9c3f-123456789012"
ACCOUNT = "123456789012"

# Invented values for attributes that are known only after apply, by
# resource address. Every other unknown attribute is left null.
SG_ID = "sg-0a1b2c3d4e5f60789"
LT_ID = "lt-0a1b2c3d4e5f60789"
FILLS: dict[str, dict[str, Any]] = {
    "aws_security_group.app": {
        "id": SG_ID,
        "arn": f"arn:aws:ec2:us-east-1:{ACCOUNT}:security-group/{SG_ID}",
        "owner_id": ACCOUNT,
    },
    "aws_launch_template.app": {
        "id": LT_ID,
        "arn": f"arn:aws:ec2:us-east-1:{ACCOUNT}:launch-template/{LT_ID}",
        "name": "example-app-orders-v1-20261101090000000000000001",
        "latest_version": 1,
        "default_version": 1,
        "vpc_security_group_ids": [SG_ID],
    },
    "aws_autoscaling_group.app": {
        "id": "example-app-orders",
        "arn": (
            f"arn:aws:autoscaling:us-east-1:{ACCOUNT}:autoScalingGroup:"
            "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0:autoScalingGroupName/example-app-orders"
        ),
        "availability_zones": ["us-east-1a", "us-east-1b"],
        "launch_template": [{"id": LT_ID, "name": "example-app-orders-v1-20261101090000000000000001", "version": "1"}],
    },
    "aws_db_instance.orders": {
        "id": "db-ABCDEFGHIJKLMNOPQRSTUVWXY2",
        "resource_id": "db-ABCDEFGHIJKLMNOPQRSTUVWXY2",
        "arn": f"arn:aws:rds:us-east-1:{ACCOUNT}:db:example-app-prod-orders",
        "address": "example-app-prod-orders.c0abcdefghij.us-east-1.rds.amazonaws.com",
        "endpoint": "example-app-prod-orders.c0abcdefghij.us-east-1.rds.amazonaws.com:5432",
        "hosted_zone_id": "Z2R2ITUGPM61AM",
        "port": 5432,
        "availability_zone": "us-east-1a",
        "status": "available",
    },
    "aws_s3_bucket.legacy_exports": {
        "id": "example-app-legacy-exports",
        "arn": "arn:aws:s3:::example-app-legacy-exports",
        "bucket_domain_name": "example-app-legacy-exports.s3.amazonaws.com",
        "bucket_regional_domain_name": "example-app-legacy-exports.s3.us-east-1.amazonaws.com",
        "hosted_zone_id": "Z3AQBSTGFYJSTF",
        "region": "us-east-1",
    },
}


def _env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_ALLOW if k in os.environ}
    env.update(
        {
            "HOME": os.environ.get("HOME", ""),
            "AWS_ACCESS_KEY_ID": "mock-access-key",
            "AWS_SECRET_ACCESS_KEY": "mock-secret-key",
            "AWS_EC2_METADATA_DISABLED": "true",
            "CHECKPOINT_DISABLE": "1",
            "TF_IN_AUTOMATION": "1",
        }
    )
    return env


def _terraform(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(
        ["terraform", *args], cwd=cwd, env=_env(), capture_output=True, text=True, check=False, timeout=600
    )
    if proc.returncode != 0:
        raise RuntimeError(f"terraform {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def run_plan(config: Path, state: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(plan JSON, provider schema JSON) for `config` planned against
    `state` in a temporary folder outside the repository."""
    work = Path(tempfile.mkdtemp(prefix="tfr-plan-"))
    try:
        for tf in sorted(config.glob("*.tf")):
            shutil.copy2(tf, work / tf.name)
        lock = config / ".terraform.lock.hcl"
        if lock.is_file():
            shutil.copy2(lock, work / lock.name)
        (work / "zz_offline_override.tf").write_text(OVERRIDE, encoding="utf-8")
        if state is not None:
            (work / "terraform.tfstate").write_text(json.dumps(state, indent=2), encoding="utf-8")
        _terraform(["init", "-input=false", "-no-color"], work)
        _terraform(["plan", "-refresh=false", "-lock=false", "-input=false", "-no-color", "-out=tfplan"], work)
        plan = json.loads(_terraform(["show", "-json", "tfplan"], work))
        schema = json.loads(_terraform(["providers", "schema", "-json"], work))
        return plan, schema
    finally:
        shutil.rmtree(work, ignore_errors=True)


def strip_offline_args(plan: dict[str, Any]) -> dict[str, Any]:
    """Remove the offline-only provider arguments from the plan's
    configuration, so the fixture shows the configuration as committed."""
    configs = plan.get("configuration", {}).get("provider_config", {})
    for provider in configs.values() if isinstance(configs, dict) else []:
        expressions = provider.get("expressions") if isinstance(provider, dict) else None
        if isinstance(expressions, dict):
            for name in OFFLINE_ARGS:
                expressions.pop(name, None)
    return plan


def _schema_versions(schema: dict[str, Any]) -> dict[str, int]:
    versions: dict[str, int] = {}
    for provider in schema.get("provider_schemas", {}).values():
        for rtype, body in provider.get("resource_schemas", {}).items():
            versions[rtype] = int(body.get("version", 0))
    return versions


def _fill(values: dict[str, Any], unknown: object, fills: dict[str, Any]) -> dict[str, Any]:
    """Planned values with the unknown top-level attributes set from
    `fills`, or null."""
    out = dict(values)
    if isinstance(unknown, dict):
        for key, flag in unknown.items():
            if key in fills:
                continue
            if flag is True or (isinstance(flag, (list, dict)) and key not in out):
                out[key] = None
    out.update(fills)
    return out


def build_state(plan: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """A version 4 state holding the planned values of every managed
    resource, with the unknowns filled from FILLS."""
    versions = _schema_versions(schema)
    unknowns = {rc["address"]: rc["change"].get("after_unknown", {}) for rc in plan.get("resource_changes", [])}
    resources: list[dict[str, Any]] = []
    for res in plan["planned_values"]["root_module"].get("resources", []):
        if res.get("mode") != "managed":
            continue
        address = res["address"]
        resources.append(
            {
                "mode": "managed",
                "type": res["type"],
                "name": res["name"],
                "provider": f'provider["{res["provider_name"]}"]',
                "instances": [
                    {
                        "schema_version": versions.get(res["type"], 0),
                        "attributes": _fill(res.get("values", {}), unknowns.get(address), FILLS.get(address, {})),
                        "sensitive_attributes": [],
                    }
                ],
            }
        )
    missing = sorted(set(FILLS) - {f"{r['type']}.{r['name']}" for r in resources})
    if missing:
        raise RuntimeError(f"FILLS names resources that the before configuration lacks: {missing}")
    return {
        "version": 4,
        "terraform_version": plan["terraform_version"],
        "serial": 1,
        "lineage": LINEAGE,
        "outputs": {},
        "resources": resources,
        "check_results": None,
    }


def stateful_types() -> list[str]:
    if str(PLAN_IMPACT) not in sys.path:
        sys.path.insert(0, str(PLAN_IMPACT))
    import plan_impact  # noqa: E402  (the skill's own script)

    return sorted(plan_impact.STATEFUL_TYPES)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=["prior-state", "plan", "check-types"])
    args = parser.parse_args(argv)
    if shutil.which("terraform") is None:
        print("make_plan_fixture: terraform is not installed", file=sys.stderr)
        return 1
    try:
        if args.command == "prior-state":
            plan, schema = run_plan(BEFORE, None)
            state = build_state(plan, schema)
            PRIOR_STATE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
            print(f"wrote {PRIOR_STATE.relative_to(REPO_ROOT)}: {len(state['resources'])} resources")
        elif args.command == "plan":
            state = json.loads(PRIOR_STATE.read_text(encoding="utf-8"))
            plan, _ = run_plan(FIXTURE, state)
            PLAN_OUT.write_text(json.dumps(strip_offline_args(plan), indent=2) + "\n", encoding="utf-8")
            print(f"wrote {PLAN_OUT.relative_to(REPO_ROOT)}: {len(plan.get('resource_changes', []))} resource changes")
        else:
            _, schema = run_plan(BEFORE, None)
            known = set(_schema_versions(schema))
            types = stateful_types()
            missing = [t for t in types if t not in known]
            print(f"check-types: {len(types)} stateful types, {len(missing)} not in the provider schema: {missing or 'none'}")
            return 1 if missing else 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"make_plan_fixture: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
