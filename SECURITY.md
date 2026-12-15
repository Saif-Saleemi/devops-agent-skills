# Security policy

## Reporting a vulnerability

Please don't report security problems in public issues, pull requests or
discussions. Use GitHub's private vulnerability reporting instead: open
the repository's **Security** tab and choose **Report a vulnerability**,
or go straight to
[the report form](https://github.com/Saif-Saleemi/devops-agent-skills/security/advisories/new).
I aim to reply within a week.

Only the latest release gets fixes.

## What counts

The skills are instructions that an AI agent follows, so a problem can be
in the instructions as well as in the code. For example:

- a skill that leads the agent to change files, run a command or use the
  network when it should not;
- a skill, fixture or eval output that causes a secret to be printed,
  stored or sent anywhere;
- a weakness in the CI workflow or the scripts, such as an unpinned tool
  download.

How the skills and the CI protect themselves, in detail:
[docs/security-model.md](docs/security-model.md).
