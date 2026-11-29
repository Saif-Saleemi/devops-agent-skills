# devops-agent-skills

Agent Skills for DevOps, SRE and platform work, packaged as a Claude Code
plugin marketplace. Each skill follows the open
[Agent Skills](https://agentskills.io) format, so it should also work in
other tools that support that format.

> **Early days.** One skill is ready: `adr-writer`. `terraform-review` and
> `postmortem` are planned.

| Skill | What it does |
| --- | --- |
| [`adr-writer`](skills/adr-writer/SKILL.md) | Writes MADR-style Architecture Decision Records as the next numbered file in `docs/adr/` (or `docs/decisions/`, or the repository's existing ADR folder). Asks first when the options, decision drivers or chosen option are missing. When a record is superseded, it proposes the old record's status change and applies it only after you confirm. |

## Install

### Claude Code

In a Claude Code session:

```text
/plugin marketplace add Saif-Saleemi/devops-agent-skills
/plugin install devops-skills@devops-agent-skills
```

Or from your shell:

```bash
claude plugin marketplace add Saif-Saleemi/devops-agent-skills
claude plugin install devops-skills@devops-agent-skills
```

On Claude Code 2.1.275 or later you can do both in one step with
`/plugin install devops-skills --marketplace Saif-Saleemi/devops-agent-skills`.

Skills are named after the plugin, so this one is
`/devops-skills:adr-writer`. You can also just ask Claude to write up a
decision, and it loads the skill when it fits.

### Other Agent Skills tools

Copy `skills/adr-writer/` into the folder your tool reads skills from. The
folder is self-contained: `SKILL.md`, a template in `assets/` and a
reference in `references/`.

## adr-writer: before and after

**Before.** A message in a repository that already holds ADRs 0001 to 0003
in `docs/adr/` (abridged):

> Can you write up an ADR for the metrics decision we made this week? [...]
> We looked at three options: (1) run our own Prometheus and Grafana in the
> cluster, (2) Amazon Managed Service for Prometheus with Amazon Managed
> Grafana, (3) a SaaS observability vendor with its own agent. What
> mattered: [...] the budget is roughly $400 a month for dev and prod
> together. We went with option 2 and it's accepted.

**After.** A new file, `docs/adr/0004-use-managed-prometheus-and-grafana-for-metrics.md`.
This excerpt is from one of the eval runs; `[...]` marks cuts:

```markdown
---
status: accepted
date: 2026-11-29
decision-makers: platform team
consulted: app team leads
---

# Use Amazon Managed Service for Prometheus and Managed Grafana for metrics

## Decision Outcome

Chosen option: "Amazon Managed Service for Prometheus with Amazon Managed
Grafana", because it is the only option that meets the hard constraints
together: [...] Fitting the roughly $400 a month budget still has to be
confirmed (see More Information).

### Consequences

- Good, because the app teams keep the PromQL dashboards and alerts they
  already wrote.
- Bad, because cost grows with the number of samples ingested and Grafana
  users, so a new high-cardinality metric can push dev and prod past the
  budget.

### Confirmation

Suggested, since no check was agreed yet: [...]
```

The record also has Context and Problem Statement, Decision Drivers,
Considered Options, Pros and Cons of each option, and More Information. The
skill keeps to what it was told: there was no cost estimate, so it records
budget fit as an assumption rather than a fact.

**When inputs are missing,** it asks instead of guessing, and writes
nothing. Asked "We should just use a message queue for sending order
emails. Write the ADR for it.", it replied (abridged):

> I haven't written the ADR yet. Your message names the direction but not
> what it was weighed against or why. [...]
>
> 1. **What else did you consider?** [...]
> 2. **What are the decision drivers?** [...]
> 3. **Which queue do you mean?** [...]
> 4. **What's prompting this now?** [...]

**When a decision replaces an older one,** the new ADR links to it with
`Supersedes [ADR-0002](0002-...md)`. The skill shows the one-line status
change for the old record and applies it only after you confirm.

## How it is tested

- **Evals.** Three cases run with and without the skill (3 runs each),
  graded by scripted checks plus a grader agent. The results and the hashes
  of the files they cover are committed in
  [evals/results/](evals/results/adr-writer/). See
  [evals/README.md](evals/README.md) for the method and how to re-run it.
- **CI** ([workflow](.github/workflows/ci.yml)): `skills-ref validate`,
  repo rules (`scripts/check_skills.py`), `claude plugin validate --strict`,
  markdownlint, the eval checks (`scripts/check_evals.py`), unit tests,
  pyright and gitleaks. CI makes no model calls.

## Credits

The ADR template is this project's own, but its structure follows
[MADR](https://adr.github.io/madr/) 4.0.0 (Markdown Architectural Decision
Records). The evals use the method and tools of Anthropic's
[skill-creator](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/skill-creator)
plugin.

## License

[MIT](LICENSE)
