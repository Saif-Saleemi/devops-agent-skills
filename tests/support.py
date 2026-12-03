"""Builders for the small throwaway repositories the tests run against."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
# Skill scripts with tests here; pyrightconfig.json lists the same folders.
SKILL_SCRIPTS = (
    SCRIPTS.parent / "skills" / "github-actions-review" / "scripts",
    SCRIPTS.parent / "skills" / "terraform-review" / "scripts",
    SCRIPTS.parent / "skills" / "postmortem" / "scripts",
)
for _path in (SCRIPTS, *SKILL_SCRIPTS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import common  # noqa: E402  (needs the path set up above)

SKILL_MD = """---
name: demo
description: Demo skill used by the tests. Use it when testing the checks.
license: MIT
---

# Demo

Fill in [the template](assets/template.md).
"""

EXPECTATIONS: dict[int, list[str]] = {
    1: ["Exactly one file is added", "The reply is polite"],
    2: ["Nothing in the repository changes"],
}


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path: Path, data: Any) -> Path:
    return write(path, json.dumps(data, indent=2) + "\n")


def make_skill(root: Path, name: str = "demo", skill_md: str = SKILL_MD) -> Path:
    skill = root / "skills" / name
    write(skill / "SKILL.md", skill_md)
    write(skill / "assets" / "template.md", "# Template\n")
    return skill


def make_plugin(root: Path, name: str = "demo-plugin") -> None:
    write_json(
        root / ".claude-plugin" / "plugin.json",
        {"name": name, "version": "0.1.0", "author": {"name": "Example"}, "license": "MIT"},
    )
    write_json(
        root / ".claude-plugin" / "marketplace.json",
        {
            "name": "demo-marketplace",
            "owner": {"name": "Example"},
            "plugins": [{"name": name, "source": "./"}],
        },
    )


def evals_document(skill: str = "demo") -> dict[str, Any]:
    fixture = f"evals/{skill}/fixtures/repo"
    return {
        "skill_name": skill,
        "evals": [
            {
                "id": eval_id,
                "prompt": f"Prompt for eval {eval_id}",
                "expected_output": "Something sensible",
                "files": [fixture],
                "expectations": expectations,
            }
            for eval_id, expectations in EXPECTATIONS.items()
        ],
    }


def checks_document(skill: str = "demo") -> dict[str, Any]:
    fixture = f"evals/{skill}/fixtures/repo"
    return {
        "min_pass_rate": 0.9,
        "evals": [
            {
                "id": 1,
                "name": "adds-a-file",
                "fixture": fixture,
                "checks": [
                    {"expectation": 0, "type": "added_files", "pattern": r"^docs/.+\.md$", "count": 1},
                    {"expectation": 0, "type": "unchanged"},
                ],
            },
            {
                "id": 2,
                "name": "changes-nothing",
                "fixture": fixture,
                "checks": [
                    {"expectation": 0, "type": "added_files", "count": 0},
                    {"expectation": 0, "type": "unchanged"},
                ],
            },
        ],
    }


def make_evals(root: Path, skill: str = "demo") -> None:
    base = root / "evals" / skill
    write(base / "fixtures" / "repo" / "README.md", "# Fixture repo\n")
    write_json(base / "evals.json", evals_document(skill))
    write_json(base / "expected" / "checks.json", checks_document(skill))
    write_json(
        base / "trigger-queries.json",
        [
            {"query": "please use the demo skill on this", "should_trigger": True},
            {"query": "unrelated request about something else", "should_trigger": False},
        ],
    )


def grading(expectations: list[str], passed: list[bool]) -> dict[str, Any]:
    items = [
        {"text": text, "passed": ok, "evidence": "seen in output", "method": "script"}
        for text, ok in zip(expectations, passed)
    ]
    n_passed = sum(passed)
    return {
        "expectations": items,
        "summary": {
            "passed": n_passed,
            "failed": len(items) - n_passed,
            "total": len(items),
            "pass_rate": round(n_passed / len(items), 4),
        },
    }


def make_snapshot(
    root: Path,
    skill: str = "demo",
    runs: int = 3,
    failures: dict[int, int] | None = None,
) -> None:
    """Write a consistent committed snapshot for the evals from make_evals().

    `failures` maps an eval id to how many of its with_skill runs fail their
    first expectation. Every without_skill run fails its first expectation.
    """
    failures = failures or {}
    results = root / "evals" / "results" / skill
    bench_runs: list[dict[str, Any]] = []
    for eval_id, expectations in EXPECTATIONS.items():
        for config in ("with_skill", "without_skill"):
            for number in range(1, runs + 1):
                passed = [True] * len(expectations)
                if config == "without_skill" or number <= failures.get(eval_id, 0):
                    passed[0] = False
                data = grading(expectations, passed)
                write_json(results / "grading" / f"eval-{eval_id}-{config}-run-{number}.json", data)
                bench_runs.append(
                    {
                        "eval_id": eval_id,
                        "configuration": config,
                        "run_number": number,
                        "result": {"pass_rate": data["summary"]["pass_rate"]},
                        "expectations": data["expectations"],
                    }
                )
    write_json(results / "benchmark.json", {"metadata": {}, "runs": bench_runs})
    write_json(
        results / "meta.json",
        {
            "skill_name": skill,
            "date": "2026-01-01",
            "model": "example-model",
            "runs_per_configuration": runs,
            "hash_algorithm": "sha256",
            "files": common.hash_files(root, skill),
        },
    )


def make_repo(root: Path) -> Path:
    """A repository that passes check_skills.py and check_evals.py."""
    make_skill(root)
    make_plugin(root)
    make_evals(root)
    make_snapshot(root)
    return root
