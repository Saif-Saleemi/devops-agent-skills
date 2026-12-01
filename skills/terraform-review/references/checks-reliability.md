# Reliability checks (TFR-REL)

Format as in [checks-security.md](checks-security.md). Several checks
apply only in production. Work out each root module's environment from
its folder name, an `environment` or `env` variable or local, or tags
(`Environment = "dev"`). If nothing says, assume production and say so on
the `Not checked:` line.

| ID | Check |
| --- | --- |
| TFR-REL-001 | Production workload in a single availability zone |
| TFR-REL-002 | Production database not Multi-AZ |
| TFR-REL-003 | Automated backups turned off |
| TFR-REL-004 | Database deletion safeguards off in production |
| TFR-REL-005 | State bucket or lock table without `prevent_destroy` |
| TFR-REL-006 | Versioning off on the state bucket |

## TFR-REL-001: Production workload in a single availability zone

- **Look for:** an `aws_autoscaling_group` whose `vpc_zone_identifier` or
  `availability_zones` covers one zone; a load balancer, ECS service or
  EKS node group on subnets in one zone; all of a module's subnets in one
  zone.
- **Severity:** medium. **Where:** the resource that is pinned to one zone.
- **Why:** a single zone outage, which AWS has every year, takes the
  whole service down.
- **Fix:** spread across at least two zones:

  ```hcl
  vpc_zone_identifier = [aws_subnet.private_a.id, aws_subnet.private_b.id]
  ```

- **Not a finding:** non-production; deliberately single-zone resources
  such as an EBS volume or a bastion.

## TFR-REL-002: Production database not Multi-AZ

- **Look for:** `multi_az = false` or missing on a production
  `aws_db_instance`; an Aurora cluster with one instance.
- **Severity:** medium.
- **Why:** a host or zone failure means downtime until a restore finishes.
- **Fix:** `multi_az = true` (an in-place change, with a short failover).
- **Not a finding:** non-production databases; read replicas.

## TFR-REL-003: Automated backups turned off

- **Look for:** `backup_retention_period = 0` on a production database
  (RDS, Aurora, DocumentDB); `point_in_time_recovery` off on a production
  DynamoDB table that holds business data.
- **Severity:** high.
- **Why:** there is no point-in-time recovery. A bad migration or a
  deleted table cannot be undone.
- **Fix:** `backup_retention_period = 7` or more.
- **Not a finding:** non-production; read replicas.

## TFR-REL-004: Database deletion safeguards off in production

- **Look for:** on a production database, `skip_final_snapshot = true`
  and `deletion_protection = false` (or missing).
- **Severity:** high when `skip_final_snapshot = true` (a destroy or a
  forced replacement deletes the data with no snapshot); medium when only
  `deletion_protection` is off. **Where:** the database block; one row.
- **Why:** one mistaken `terraform destroy`, a renamed resource or an
  attribute that forces replacement is enough to lose the data.
- **Fix:**

  ```hcl
  deletion_protection       = true
  skip_final_snapshot       = false
  final_snapshot_identifier = "example-app-orders-final"
  ```

- **Not a finding:** non-production databases.

## TFR-REL-005: State bucket or lock table without `prevent_destroy`

- **Look for:** the S3 bucket and DynamoDB table that hold Terraform state
  (named or described as state or locks, or used by a `backend "s3"`),
  managed in the same configuration without
  `lifecycle { prevent_destroy = true }`.
- **Severity:** medium. **Where:** the bucket or table.
- **Why:** a destroy of this stack would delete the state of every stack
  that uses the bucket, leaving their resources unmanaged.
- **Fix:** add `prevent_destroy`. DynamoDB locking is deprecated; S3
  backends can use `use_lockfile = true` instead.
- **Not a finding:** state buckets managed in another configuration.

## TFR-REL-006: Versioning off on the state bucket

- **Look for:** a state bucket without `aws_s3_bucket_versioning` set to
  `Enabled`.
- **Severity:** medium.
- **Why:** a corrupted or overwritten state file cannot be recovered.
- **Fix:** enable versioning, with a lifecycle rule for old versions.
- **Not a finding:** other buckets (versioning there is a judgement call,
  not a finding).
