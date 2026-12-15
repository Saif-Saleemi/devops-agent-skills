# Changelog

All notable changes to this project are recorded here, in the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format. Versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- The README now starts with what the plugin is and a real answer. It
  adds how to check, update and remove the install, what each skill
  needs, an example to try, and a comparison with Claude Code alone that
  leads with the like-for-like numbers.
- The per-skill examples, the security details and the full results are
  in `docs/examples.md`, `docs/security-model.md` and `evals/README.md`.
  `docs/examples.md` also explains how to read a review, and the steps
  for running the evals moved to `evals/RUNNING.md`.

## [0.1.0] - 2026-12-14

First release.

### Added

- `terraform-review`: a read-only review of AWS Terraform and plans that
  starts with what the apply would destroy, with finding IDs and a verdict.
- `github-actions-review`: a read-only security review of GitHub Actions
  workflows, with finding IDs and a verdict.
- `postmortem`: blameless postmortem drafts with a cited timeline and
  computed durations, and reviews of existing drafts.
- `adr-writer`: Architecture Decision Records in the repository's own
  style.
- Evals for every skill, run with and without it, and their results.
- CI: spec and plugin validation, tests, linting, eval checks and secret
  scanning.

[Unreleased]: https://github.com/Saif-Saleemi/devops-agent-skills/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Saif-Saleemi/devops-agent-skills/releases/tag/v0.1.0
