---
status: accepted
date: 2026-03-18
decision-makers: platform team
consulted: app team leads
---

# Use GitHub Actions for continuous integration

## Context and Problem Statement

example-app's tests run only on developers' machines. Broken changes reach
the main branch and nobody notices until deployment.

## Decision Drivers

- Runs on every pull request with no servers to maintain
- Works with the existing GitHub repositories
- Free for the current usage

## Considered Options

- GitHub Actions
- A self-hosted Jenkins server
- No CI; keep testing locally

## Decision Outcome

Chosen option: "GitHub Actions", because it runs on every pull request,
needs no servers and fits the current free usage.

### Consequences

- Good, because every change is tested before it merges.
- Bad, because workflows are tied to GitHub.

### Confirmation

Branch protection on `main` requires the CI workflow to pass.

## Pros and Cons of the Options

### GitHub Actions

- Good, because hosted runners need no maintenance.
- Bad, because heavy builds may need paid minutes later.

### A self-hosted Jenkins server

- Good, because it offers full control over the build machines.
- Bad, because someone has to patch and back up the server.

### No CI; keep testing locally

- Good, because it costs nothing.
- Bad, because it is the reason broken changes reach main today.

## More Information

Workflows live in `.github/workflows/`.
