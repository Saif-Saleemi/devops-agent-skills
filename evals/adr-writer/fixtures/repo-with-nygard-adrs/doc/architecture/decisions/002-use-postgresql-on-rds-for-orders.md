# 2. Use PostgreSQL on RDS for orders

Date: 2026-01-20

## Status

Accepted

## Context

The orders service keeps its data in a MySQL server that the team runs
on one EC2 instance. Backups are a nightly script, and patching the
server needs a maintenance window. We compared three options: keep MySQL
on EC2, move to Amazon RDS for PostgreSQL, or move to Amazon DynamoDB.
What mattered was managed backups and patching, keeping SQL for the
reporting queries the finance team runs, and the team's PostgreSQL
experience.

## Decision

We will move the orders data to Amazon RDS for PostgreSQL, because it
removes the backup and patching work and keeps SQL. DynamoDB would have
meant rewriting the reporting queries.

## Consequences

Backups, point-in-time recovery and minor version patching are handled
by RDS.

The data has to be migrated from MySQL once, and the application's
queries have to be checked for MySQL-only syntax.
