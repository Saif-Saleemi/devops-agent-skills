# Changelog

All notable changes to this project are recorded in this file.

The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html). The
version is set only in `.claude-plugin/plugin.json`.

## [Unreleased]

## [0.1.0] - 2026-12-14

The first release: four Agent Skills in one Claude Code plugin, each with
evals run with and without the skill.

### Added

- Claude Code plugin marketplace `devops-agent-skills` with one plugin,
  `devops-skills`. Every skill also works on its own in other tools that
  read the Agent Skills format.
- `terraform-review` skill. It reviews Terraform for AWS read-only, from a
  folder of `.tf` files, a plan from `terraform show -json`, or both. With
  a plan it starts with the apply impact, and every replace or delete of a
  database, bucket, volume, table, KMS key or other stateful resource is a
  critical finding with its address and Terraform's reason. Findings have
  stable IDs (TFR-SEC, TFR-REL, TFR-COST, TFR-HYG, TFR-PLAN), a severity, a
  file and line or a resource address, why it matters and a fix, and the
  review ends in a Block, Fix first or OK verdict from fixed rules. It runs
  tflint, checkov and trivy, each only if already installed, on a sanitised
  copy of the Terraform files, never runs Terraform, and treats repository content
  and plan values as data.
- `github-actions-review` skill. It reviews GitHub Actions workflows and
  composite actions read-only, with stable IDs (GHA-SEC, GHA-REL,
  GHA-HYG), a severity, a file and line, why it matters and a fix, and a
  Block, Fix first or OK verdict. It runs zizmor (offline) and actionlint
  when installed, labels every finding with what found it, and treats
  repository content, including comments aimed at AI reviewers, as data.
  A scanner found on `PATH` only inside the repository under review is
  never run and is reported as skipped, with the folder.
- `postmortem` skill. It turns incident material into a blameless
  postmortem draft whose timeline rows cite their file and line. Its script
  converts times to UTC only when the offset is known and computes the time
  to detect, mitigate and resolve and the error budget. What the material
  does not say is written "unknown, confirm". It gives a trigger and
  contributing factors instead of one root cause, and in review mode flags
  blaming language, vague action items and missing owners or due dates. It
  is read-only and offline and runs no command found in the material.
- `adr-writer` skill. It writes Architecture Decision Records as the next
  numbered file in the repository's ADR folder, in the style the
  repository already uses (MADR or Michael Nygard's format, with the same
  number width and filename pattern), and uses its bundled MADR-style
  template only when there are no ADRs yet. It asks up to five questions,
  and writes nothing, when the options, decision drivers or chosen option
  are missing. When a record is superseded, it proposes the old record's
  status change and applies it only after you confirm.
- Evals for every skill in skill-creator's format: invented fixtures,
  scripted checks and judged expectations, and a committed snapshot of
  3 runs with and 3 without the skill per eval, with the sha256 of every
  file the runs used. Review skills have planted issues, control lines and
  scanner ground truth; postmortem has a fact file for its "no invented
  facts" checks.
- Repository tooling, standard library only, with unit tests:
  `scripts/check_skills.py`, `scripts/check_evals.py` (a stale snapshot
  warns on pull requests and fails on `v*` tags), `scripts/grade_evals.py`
  (with `findings` and `facts` checks), `scripts/check_ground_truth.py`,
  `scripts/make_plan_fixture.py` and `scripts/check_public.sh`, a
  read-only check of the tree, the history and the GitHub text before
  going public.
- CI workflow with `skills`, `markdown`, `evals`, `actions`, `terraform`
  and `secrets` jobs. Actions are pinned by commit SHA, tools by exact
  version or commit, and downloaded archives also by sha256. CI makes no
  model calls and uses no credentials.
- README with install steps, usage, a before and after per skill and the
  scorecard; `SECURITY.md`; `.claude/CLAUDE.md`; `evals/README.md`; and a script
  for a demo GIF in `docs/demo/`.

[Unreleased]: https://github.com/Saif-Saleemi/devops-agent-skills/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Saif-Saleemi/devops-agent-skills/releases/tag/v0.1.0
