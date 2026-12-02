# Cost checks (TFR-COST)

Format as in [checks-security.md](checks-security.md). Environment rules
as in [checks-reliability.md](checks-reliability.md): what is right in
production can be waste in development, and the other way round.

| ID | Check |
| --- | --- |
| TFR-COST-001 | Oversized instance or database class outside production |
| TFR-COST-002 | NAT gateway per availability zone outside production |
| TFR-COST-003 | gp2 or io1 volumes where gp3 fits |
| TFR-COST-004 | No lifecycle rule on a log or temporary-data bucket |
| TFR-COST-005 | Previous-generation instance type |

## TFR-COST-001: Oversized instance or database class outside production

- **Look for:** instance types or DB classes of size `8xlarge` or larger,
  or `metal`, in a non-production root module.
- **Severity:** medium. **Where:** the instance or database.
- **Why:** an `m5.8xlarge` costs over 1,000 USD a month on demand; dev
  and test rarely need it running all the time.
- **Fix:** a smaller size, a schedule that stops it out of hours, or Spot.
- **Not a finding:** production; short-lived load-test resources that the
  code creates and destroys with a `count` toggle defaulting to 0.

## TFR-COST-002: NAT gateway per availability zone outside production

- **Look for:** `aws_nat_gateway` with `count` or `for_each` over the
  zones in a non-production root module.
- **Severity:** low. **Where:** the NAT gateway (or its Elastic IPs).
- **Why:** each NAT gateway costs about 30 USD a month before data;
  development can share one.
- **Fix:** one NAT gateway, or `single_nat_gateway = true` in the VPC
  module.
- **Not a finding:** production, where one NAT gateway per zone is the
  correct design.

## TFR-COST-003: gp2 or io1 volumes where gp3 fits

- **Look for:** `type = "gp2"` / `volume_type = "gp2"` on EBS volumes and
  block devices, `storage_type = "gp2"` on RDS; `io1` without a stated
  need for its latency.
- **Severity:** low.
- **Why:** gp3 is about 20% cheaper than gp2 and has a 3,000 IOPS
  baseline at any size.
- **Fix:** `type = "gp3"` (an in-place change for EBS).
- **Not a finding:** `io2`/`io1` with high provisioned IOPS that gp3
  cannot reach.

## TFR-COST-004: No lifecycle rule on a log or temporary-data bucket

- **Look for:** buckets for access logs, exports, builds or other data
  that piles up, with no `aws_s3_bucket_lifecycle_configuration`.
- **Severity:** low. **Where:** the bucket.
- **Why:** storage grows forever and so does the bill.
- **Fix:** expire or transition old objects:

  ```hcl
  expiration {
    days = 90
  }
  ```

- **Not a finding:** buckets of business records that must be kept;
  state buckets (versions are managed separately).

## TFR-COST-005: Previous-generation instance type

- **Look for:** EC2, RDS or ElastiCache types from AWS's previous
  generation list: `t1`, `m1`, `m2`, `m3`, `c1`, `c3`, `cc2`, `cg1`,
  `cr1`, `g2`, `hi1`, `hs1`, `i2`, `r3` (tflint's AWS ruleset reports
  these). `t2`, `m4`, `c4` and `r4` are still current generation.
- **Severity:** low.
- **Why:** older types cost more for less, and some regions no longer
  offer them.
- **Fix:** the current equivalent (`m3.medium` -> `t3.medium` or
  `m7g.medium`).
- **Not a finding:** current-generation types.
