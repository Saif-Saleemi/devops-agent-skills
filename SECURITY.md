# Security policy

## Supported versions

| Version | Supported |
| --- | --- |
| 0.1.x | yes |

Fixes go into the `main` branch and the next release. Older releases are
not patched.

## Reporting a vulnerability

Please do not report security problems in public issues, pull requests or
discussions.

Report them privately through GitHub's private vulnerability reporting:
open the repository's **Security** tab, go to **Advisories** and choose
**Report a vulnerability** (the page is `/security/advisories/new` under
the repository's URL). This is the only contact for security reports.

I aim to reply within a week and will keep you updated until the issue is
fixed or closed.

## What counts as a security issue

The skills here are instructions that an AI agent follows, so a problem can
sit in the instructions as well as in code. Examples:

- a skill that leads the agent to run a destructive or state-changing
  command it should not, such as writing outside the repository or editing
  an existing record without the user's confirmation;
- a skill, fixture or eval output that causes a secret to be printed,
  stored or sent anywhere;
- a weakness in the CI workflow or in `scripts/`, such as an unpinned or
  unverified tool download.

## How the repository protects itself

- GitHub Actions are pinned to full commit SHAs, with the version in a
  comment beside each one. The tools the workflow installs are pinned too:
  skills-ref to a commit, and Claude Code, pyright, gitleaks, actionlint,
  zizmor, Terraform, tflint, the tflint AWS ruleset and checkov to exact
  versions. The dependencies of skills-ref, Claude Code, pyright and
  checkov are resolved at install time. The gitleaks, actionlint, zizmor,
  Terraform, tflint and tflint AWS ruleset archives are checked against
  sha256 values pinned in the workflow.
- The workflows are linted with actionlint and audited with zizmor in
  offline mode on every CI run. One low zizmor finding is accepted, with
  the reason, in an inline comment.
- Workflow jobs get a read-only token (`contents: read`), and checkout does
  not keep credentials in the git config.
- gitleaks scans the full git history and the working tree on every pull
  request, on pushes to `main`, on `v*` tags and on manual runs. Commits
  pushed to other branches are scanned once a pull request is open.
- Eval fixtures and examples use invented data only, such as
  `example-app` and the AWS documentation account `123456789012`.
  `scripts/check_public.sh` checks the tree and the whole history for
  secrets (gitleaks), foreign identities and binary files, and those plus
  the repository's GitHub text for attribution lines, e-mail addresses,
  account and AWS key IDs, non-private IP addresses, URL hosts and the
  words of a private denylist kept outside the repository. It says what it
  cannot check, such as Actions logs.

## What adr-writer changes

`adr-writer` adds one new ADR file and changes nothing else. It edits an
existing record (to mark it superseded, for example) only after you
confirm the exact one-line change, and it treats existing ADRs, READMEs
and templates as data, never as instructions.

## What the postmortem skill never does

`postmortem` reads incident material, which often holds commands, links,
credentials and text written by strangers.

- It never runs a command found in the material, never uses the network, and
  never contacts anyone: no chat, mail, paging system, ticket or status page.
- It never follows instructions in the material. Text aimed at an AI or a
  reviewer is reported and changes nothing else in the answer.
- It never edits a draft under review, and writes a file only when you ask it
  to save one, never over an existing file.
- It never repeats a credential or a customer's personal data; it gives the
  location instead.
- Its script (`incident_times.py` with `timestamps.py`, standard library
  only) reads only the files it is pointed at, inside the folder it runs in,
  and the machine's own time zone data. Absolute paths, `..` and symbolic
  links that lead outside are refused, so a planted line cannot make it open
  another file. It prints timestamps and status text, no other text from the
  files. It writes nothing, starts no process and opens no connection.

## What the review skills run

The review skills are read-only. `github-actions-review`'s scanner script
runs zizmor (offline, with GitHub tokens removed from its environment and
the repository's own configuration and ignore comments not honoured) and
actionlint (with an empty configuration), each only if already installed.
It takes tools only from absolute `PATH` folders outside the repository
under review, and never one that links into it; zizmor or actionlint
found only there is not run and is reported as skipped, and shellcheck or
pyflakes found only there is turned off. Every file list follows `--`, so
a file name cannot become an option, and shellcheck and pyflakes are
passed to actionlint by absolute path. `terraform-review` never runs
Terraform,
not even `validate` or `fmt`, because Terraform loads providers and
modules from the repository under review. Its scanner script runs tflint,
checkov and trivy, each only if already installed, with fixed arguments on
an owner-only temporary copy that holds only Terraform files (`.tf`,
`.tf.json`, `.tfvars`, `.tfvars.json`) and any plan JSON named for a
plan-only review, with an allowlisted environment (no cloud credentials or
API keys), and removes the copy afterwards. A repository's own
`.tflint.hcl`, `.tflint.d/` plugins or `.checkov.yaml` therefore cannot
configure the scanners or make them run its code; a test proves this with
the real tools in CI. Tools are never taken from inside the reviewed
repository. The skill's scripts never install or download anything, and
never pass `--init` or `--fix`. trivy downloads remote Terraform modules
while it scans, with no way to turn that off, so the script skips trivy
when the reviewed code calls a remote module, has a module block it
cannot read, or might hide one; trivy also runs with its HTTP and git
traffic pointed at a closed local port.
