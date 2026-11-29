---
status: accepted
date: 2026-02-03
decision-makers: platform team
---

# Store Terraform state in S3 with a DynamoDB lock table

## Context and Problem Statement

Terraform state for example-app lives on one engineer's laptop. Two people
cannot safely run Terraform at the same time, and the state is not backed
up.

## Decision Drivers

- State is shared and backed up
- Concurrent runs cannot corrupt state
- No new vendor or account

## Considered Options

- S3 backend with a DynamoDB lock table
- HCP Terraform
- State files committed to the repository

## Decision Outcome

Chosen option: "S3 backend with a DynamoDB lock table", because it keeps
state in our own AWS account, supports locking and needs no new vendor.

### Consequences

- Good, because state is versioned in a private S3 bucket.
- Bad, because we run and pay for an extra DynamoDB table.

### Confirmation

Every root module declares the `s3` backend; reviewers reject local state.

## Pros and Cons of the Options

### S3 backend with a DynamoDB lock table

- Good, because it uses services we already run.
- Bad, because the lock table is one more resource to manage.

### HCP Terraform

- Good, because it adds run history and policy checks.
- Bad, because it adds a vendor and a new login for every engineer.

### State files committed to the repository

- Good, because it needs no infrastructure.
- Bad, because it has no locking and exposes secrets in state.

## More Information

The bucket and table are created by the `bootstrap/` root module.
