# Reliability checks (GHA-REL)

Severity words are defined in [verdict.md](verdict.md).

## GHA-REL-001: Job without `timeout-minutes`

- **Look for:** a job with `runs-on` and no `timeout-minutes`.
- **Location:** the job id line. Put all such jobs of one file in one row.
- **Severity:** low.
- **Not a finding:** a job that calls a reusable workflow with `uses:`; it
  cannot set a timeout.
- **Why:** the default limit is 360 minutes. A hung step holds a runner,
  and a self-hosted runner can stay busy for six hours.
- **Fix:** `timeout-minutes: 15`, or whatever the job's normal run time
  plus a margin is.

## GHA-REL-002: Deploy or release job without concurrency control

- **Look for:** a job that has `environment:` or that deploys or publishes
  (`aws s3 sync`, `kubectl apply`, `terraform apply`, `npm publish` and the
  like), with no `concurrency:` at job or workflow level.
- **Location:** the job id line.
- **Severity:** medium.
- **Why:** two runs can deploy at the same time and finish in the wrong
  order, leaving the older version live.
- **Fix:**

  ```yaml
  concurrency:
    group: deploy-production
    cancel-in-progress: false
  ```

## GHA-REL-003: Condition that is always true or always false

- **Look for:** `if:` with characters around `${{ }}` (including the
  newline a `|` block adds), `if: true`, `if: false`, or an expression that
  can only have one value.
- **Severity:** medium.
- **Why:** `"${{ x }} "` is a non-empty string, so the step always runs;
  safety checks that should skip a step silently do nothing.
- **Fix:** write the expression without `${{ }}`, on one line:
  `if: github.event_name == 'push'`.
