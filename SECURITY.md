# Security policy

## Reporting a vulnerability

Please don't report security problems in public issues or pull requests.
Use GitHub's private vulnerability reporting instead: open the
repository's **Security** tab and choose **Report a vulnerability**. I aim
to reply within a week.

Only the latest release (0.1.x) gets fixes.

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
