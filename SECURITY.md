# Security policy

## Supported versions

Fixes go into the `main` branch and the next release. Older releases are
not patched.

## Reporting a vulnerability

Please do not report security problems in public issues or pull requests.

Report them privately through GitHub: open the repository's **Security**
tab and choose **Report a vulnerability**. If that button is not shown,
open an issue that asks for a private way to get in touch, and leave out
any details of the problem.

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
  skills-ref to a commit, and Claude Code, pyright, gitleaks, actionlint
  and zizmor to exact versions. The dependencies of skills-ref, Claude
  Code and pyright are resolved at install time. The gitleaks, actionlint
  and zizmor archives are checked
  against sha256 values pinned in the workflow.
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
