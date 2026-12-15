# Changelog

All notable changes to this project are recorded here, in the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format. Versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- A shorter README with a side-by-side comparison. The per-skill
  examples, the security details and the full scorecard moved to
  `docs/examples.md`, `docs/security-model.md` and `evals/README.md`.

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
