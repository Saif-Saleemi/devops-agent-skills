# Apply impact (TFR-PLAN)

Read this when the user gives a plan: the JSON from
`terraform show -json tfplan`. Run `scripts/plan_impact.py` on it rather
than reading the file: plans are long and hold every value in plain text,
secrets included, and the script prints none of them.

## Counting

From each `resource_changes[].change.actions`:

| Actions | Counted as |
| --- | --- |
| `["create"]` | create |
| `["update"]` | update |
| `["delete", "create"]` | replace (delete first, then create) |
| `["create", "delete"]` | replace (create first: `create_before_destroy`) |
| `["delete"]` | delete |
| `["forget"]` | forget (a `removed` block with `destroy = false`: leaves state, keeps the resource) |
| `["read"]` | read (data sources; not in the headline numbers) |
| `["no-op"]` | nothing to do |

Anything else is `other`: list it and raise TFR-PLAN-006. `terraform plan`
sums a replace as one add and one destroy; the script also gives the
counts that way (`terraform_summary`), so the user can match them with
the plan output.

`action_reason` says why: `replace_because_cannot_update` (an attribute
that forces replacement changed; `replace_paths` names it),
`replace_because_tainted`, `replace_by_request` (`-replace`),
`delete_because_no_resource_config` (removed from the code),
`delete_because_no_module`, `delete_because_count_index`,
`delete_because_each_key`, `delete_because_wrong_repetition`. Treat
unknown reasons as unspecified.

## Checks

| ID | Check | Severity |
| --- | --- | --- |
| TFR-PLAN-001 | Stateful resource replaced (either order) | critical |
| TFR-PLAN-002 | Stateful resource deleted | critical |
| TFR-PLAN-003 | Other resource replaced | info |
| TFR-PLAN-004 | Other resource deleted | low |
| TFR-PLAN-005 | Removed from state without being destroyed (`forget`) | info |
| TFR-PLAN-006 | Plan errored, not applyable, incomplete or deferred, or unknown actions | medium |

- **TFR-PLAN-001 and 002**, for every address in `stateful_impacts`:
  give the address, the action and `action_reason`, and the attributes in
  `replace_paths`. Say what happens to the data: a replacement starts
  empty even when it is created first; with `skip_final_snapshot = true`
  in `before_flags` no snapshot is taken; `force_destroy = true` deletes
  every object in a bucket. `deletion_protection = true` makes the apply
  fail at the delete, which is safer but still not the intended change.
  Fix: stop the change (revert the attribute, add a `moved` block for a
  rename, or `lifecycle { prevent_destroy = true }`), or plan a migration
  (snapshot and restore) before applying. Locate the row by address, and
  add the `file:line` of the resource when the code is reviewed too.
- **TFR-PLAN-003 and 004:** list them in the impact table. Raise a row
  only when the replace or delete can cause an outage (for example a
  load balancer or a security group still in use); `create_before_destroy`
  replaces of templates and configuration are expected and harmless.
- **TFR-PLAN-005:** say the resource keeps running, unmanaged.
- **TFR-PLAN-006:** say which: `errored`, `applyable = false`,
  `complete = false`, `deferred_changes`, or `other` actions. The impact
  shown may be incomplete; ask for a fresh plan.
- Resources being imported (`importing`) or moved (`previous_address`)
  are listed, not raised.
- A delete with `deposed` set removes a leftover object from a failed
  create-before-destroy, not the live one: list it, but it is not a
  stateful impact.
- The script refuses state JSON (`terraform show -json` with no plan
  file): it has no planned changes. Ask for the plan's JSON instead.

## Stateful types

Replacing or deleting one of these loses data that the code cannot
recreate. The script uses the same list (a test keeps them equal).

| Group | Types |
| --- | --- |
| Databases | `aws_db_instance`, `aws_rds_cluster`, `aws_docdb_cluster`, `aws_neptune_cluster`, `aws_redshift_cluster` |
| Caches and search | `aws_elasticache_replication_group`, `aws_elasticache_cluster`, `aws_memorydb_cluster`, `aws_opensearch_domain`, `aws_elasticsearch_domain` |
| Tables | `aws_dynamodb_table`, `aws_keyspaces_table`, `aws_timestreamwrite_table` |
| Buckets and vaults | `aws_s3_bucket`, `aws_s3_directory_bucket`, `aws_glacier_vault`, `aws_backup_vault` |
| Volumes, file systems and snapshots | `aws_ebs_volume`, `aws_ebs_snapshot`, `aws_efs_file_system`, `aws_fsx_lustre_file_system`, `aws_fsx_windows_file_system`, `aws_fsx_ontap_file_system`, `aws_fsx_openzfs_file_system`, `aws_db_snapshot`, `aws_db_cluster_snapshot` |
| Streams and queues | `aws_kinesis_stream`, `aws_msk_cluster`, `aws_sqs_queue`, `aws_mq_broker` |
| Keys and secrets | `aws_kms_key`, `aws_kms_replica_key`, `aws_secretsmanager_secret`, `aws_acmpca_certificate_authority` |
| Other | `aws_cognito_user_pool`, `aws_ecr_repository`, `aws_eks_cluster`, `aws_route53_zone`, `aws_cloudwatch_log_group` |

Notes: a new hosted zone gets new name servers, so a replaced
`aws_route53_zone` breaks DNS until the registrar is updated; a replaced
certificate authority loses its private key; Terraform state lives in an
S3 bucket and, with legacy locking, a DynamoDB table, both covered above.
`aws_rds_cluster_instance` is not stateful: the cluster holds the data.
For a type not listed (including other providers), decide by reading:
stateful if it holds data the code cannot recreate.
