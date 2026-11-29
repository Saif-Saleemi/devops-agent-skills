---
status: accepted
date: 2026-01-12
decision-makers: platform team
---

# Record architecture decisions as Markdown files in the repository

## Context and Problem Statement

Decisions about example-app are spread across chat threads and meeting
notes. New team members cannot tell why the system looks the way it does,
or which decisions still hold.

## Decision Drivers

- Decisions are easy to find next to the code
- Writing one takes less than an hour
- Reviews use the normal pull request flow

## Considered Options

- MADR-style Markdown files in the repository
- Pages in the team wiki
- Keep deciding in chat and meeting notes

## Decision Outcome

Chosen option: "MADR-style Markdown files in the repository", because they
live next to the code, are reviewed in pull requests and need no extra
tool.

### Consequences

- Good, because every decision has one home and a history in git.
- Bad, because people have to remember to write them.

### Confirmation

Pull request reviewers ask for an ADR when a change alters the
architecture.

## Pros and Cons of the Options

### MADR-style Markdown files in the repository

- Good, because records are versioned with the code they describe.
- Bad, because non-engineers rarely read the repository.

### Pages in the team wiki

- Good, because anyone can edit them.
- Bad, because pages drift from the code and have no review step.

### Keep deciding in chat and meeting notes

- Good, because it costs nothing today.
- Bad, because the reasons are lost within weeks.

## More Information

Records are numbered `NNNN-title.md` in `docs/adr/`.
