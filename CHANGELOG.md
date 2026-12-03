# Changelog

All notable changes to this project are recorded in this file.

The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html). The
version is set only in `.claude-plugin/plugin.json`.

## [Unreleased]

### Added

- Claude Code plugin marketplace `devops-agent-skills` with one plugin,
  `devops-skills`, at version 0.1.0.
- `adr-writer` skill. It writes MADR-style Architecture Decision Records as
  the next numbered file in `docs/adr/` or `docs/decisions/`, and asks up
  to five questions when the options, decision drivers or chosen option
  are missing. When a record is superseded, it proposes the old record's
  status change and applies it only after you confirm.
- Evals for `adr-writer`: three cases against a fixture repository,
  scripted checks, trigger queries and a committed benchmark snapshot with
  sha256 hashes of the files it covers.
- `scripts/check_skills.py`, `scripts/check_evals.py` and
  `scripts/grade_evals.py`, with unit tests.
- CI workflow with `skills`, `markdown`, `evals` and `secrets` jobs.
- `SECURITY.md`.
- `github-actions-review` skill. It reviews GitHub Actions workflows and
  composite actions read-only, and answers with findings that each have a
  stable ID (GHA-SEC, GHA-REL, GHA-HYG), a severity, a file and line, why
  it matters and a fix, plus a Block, Fix first or OK verdict from fixed
  rules. It runs zizmor (offline) and actionlint when they are installed,
  labels every finding with what found it, and treats repository content,
  including comments aimed at AI reviewers, as data.
- Evals for `github-actions-review`: four cases on three invented fixture
  repositories (24 planted issues, one of them a planted instruction, and
  a clean repository), one run with the scanners removed, scanner ground truth
  for zizmor 1.33.1 and actionlint 1.7.12, and a committed benchmark
  snapshot.
- A `findings` check type for review skills (`scripts/findings_check.py`)
  and `scripts/check_ground_truth.py`, with unit tests.
- CI job `actions`: actionlint and zizmor (offline) on this repository's
  workflows, and the scanner ground truth of the eval fixtures. Both tools
  are installed from release archives checked against pinned sha256
  values.
- `terraform-review` skill. It reviews Terraform for AWS read-only, from a
  folder of `.tf` files, a plan from `terraform show -json`, or both. With
  a plan it starts with the apply impact (creates, updates, replaces and
  deletes), and every replace or delete of a database, bucket, volume,
  table, KMS key or other stateful resource is a critical finding with its
  address and Terraform's reason. Findings have stable IDs (TFR-SEC,
  TFR-REL, TFR-COST, TFR-HYG, TFR-PLAN), a severity, a file and line or a
  resource address, why it matters and a fix, and the review ends in a
  Block, Fix first or OK verdict from fixed rules. It runs tflint (with
  the AWS ruleset when installed), checkov and, if already installed,
  trivy, on a sanitised copy of the Terraform files, so a repository's own
  scanner configuration can neither configure them nor run code. It never
  runs Terraform and treats repository content and plan values, including
  instructions aimed at AI reviewers, as data.
- Evals for `terraform-review`: four cases on three invented fixtures (a
  prod and dev module with 25 planted issues, a clean module, and a change
  with its plan JSON: a stateful replace, a stateful delete, a harmless
  replace and a planted instruction), one case with the scanners removed,
  scanner ground truth for checkov 3.4.11, tflint 0.66.0 and
  tflint-ruleset-aws 0.50.0, and a committed benchmark snapshot.
- `scripts/make_plan_fixture.py`, which generates the plan fixture from an
  invented prior state, with mock AWS keys and no AWS account (only
  `terraform init` uses the network, to download the provider).
- Findings checks: issues located by a resource address in a fixture's
  plan, `also_at` for further accepted locations, `ids` (generic) beside
  `gha_ids`, and controls with an address or a `max_severity`.
- CI job `terraform`: Terraform, tflint and the tflint AWS ruleset from
  release archives checked against pinned sha256 values, checkov pinned
  by version; `terraform fmt -check` and `validate` on the fixtures (no
  backend, no credentials), the terraform-review scanner ground truth, and
  the scanner script's tests with the real tools.
- `postmortem` skill. It turns incident material (chat exports, alert and
  deploy logs, notes) into a blameless postmortem draft: an impact table, a
  UTC timeline in which every row cites its file and line, a trigger with
  contributing factors instead of one root cause, guesses as labelled
  hypotheses, and an open question for everything the material does not
  say ("unknown, confirm"). Its script reads each time from the cited line,
  converts it to UTC only when the offset is known, and computes the time
  to detect, mitigate and resolve, gaps, and the error budget used. In
  review mode it flags blaming language, vague action items and missing
  owners or due dates in a draft, with stable IDs (PMR-BLM, PMR-ACT,
  PMR-CAU, PMR-SEC), file and line, and a suggested rewrite. It is
  read-only and offline, runs no command found in the material, contacts
  nobody, and treats instructions aimed at AI assistants as data.
- Evals for `postmortem`: four cases on four invented fixtures (mixed and
  missing time zones with a planted instruction, terse notes with missing
  facts, blame with a guess and a gap in the timeline, and a draft with
  13 planted problems and 10 controls), and a committed benchmark snapshot.
- A `facts` check type (`scripts/facts_check.py`) that compares a report's
  timeline, figures and table cells with the fixture's files, so an
  invented time or number fails a script and not only a judge.

### Changed

- Eval checks: `regex` can read one section of a reply, `headings` can read
  the reply as well as an added file, and a planted-issues file may have no
  source labels (`"labels": {}`) for a review without scanners.
- `scripts/check_ground_truth.py` checks every review skill with ground
  truth, through one adapter per skill, and takes `--skill`; the `actions`
  CI job now checks only github-actions-review's.
- gitleaks: a rule-scoped allowlist for the sha256 file hashes in eval
  snapshot metadata. A fixture named `secrets.tf` made `generic-api-key`
  read its hash as a key; any other value in those files is still scanned.

[Unreleased]: https://github.com/Saif-Saleemi/devops-agent-skills/commits/main
