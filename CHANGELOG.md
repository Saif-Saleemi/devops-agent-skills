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
  repositories (20 planted issues, a clean repository and a planted
  instruction), one run with the scanners removed, scanner ground truth
  for zizmor 1.33.1 and actionlint 1.7.12, and a committed benchmark
  snapshot.
- A `findings` check type for review skills (`scripts/findings_check.py`)
  and `scripts/check_ground_truth.py`, with unit tests.
- CI job `actions`: actionlint and zizmor (offline) on this repository's
  workflows, and the scanner ground truth of the eval fixtures.

### Changed

- CI installs actionlint and zizmor from release archives checked against
  pinned sha256 values.

[Unreleased]: https://github.com/Saif-Saleemi/devops-agent-skills/commits/main
