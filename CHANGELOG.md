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

[Unreleased]: https://github.com/Saif-Saleemi/devops-agent-skills/commits/main
