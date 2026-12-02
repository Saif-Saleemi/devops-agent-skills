# Scanners: how they run, what they map to, how to label

The scanners are optional. The review works without them, and every
finding says where it came from.

## How `scripts/run_tf_scanners.py` runs them

Run it once, from the repository root, with the scope as arguments:

```bash
python3 <skill folder>/scripts/run_tf_scanners.py .
python3 <skill folder>/scripts/run_tf_scanners.py tfplan.json   # plan-only review
```

It prints JSON and changes nothing in the repository. It runs only these
fixed forms:

```text
tflint --config=<skill config> --format=json --no-color --force --call-module-type=local
       (in each module folder of the copy)
checkov --directory <copy> --framework terraform terraform_json --output json --compact
        --skip-download --skip-results-upload --download-external-modules false --soft-fail
checkov --file <copy>/PLAN.json --framework terraform_plan ...   (plan-only reviews)
trivy config --format json --quiet --skip-check-update --skip-version-check
      --disable-telemetry --config <empty> --ignorefile <empty>
      --cache-dir <work> <copy>                                  (only if already installed)
```

- **A sanitised copy.** The tools scan an owner-only temporary copy with
  only `*.tf`, `*.tf.json`, `*.tfvars` and `*.tfvars.json` files, at the
  same relative paths, removed afterwards. Dotfiles and symlinks are
  never copied; dot-folders and `node_modules` are skipped unless the code
  calls a local module there. checkov reads `.checkov.yaml` from the folder
  it scans and tflint reads `.tflint.hcl` and `.tflint.d/plugins` from
  its working folder; in the copy there are none, so the reviewed
  repository can neither configure the tools nor make them run its code.
- **Repository settings are not honoured.** Config files found in the
  repository are listed under `config_files_ignored`, and `tflint-ignore`,
  `checkov:skip` and `trivy:ignore` comments under `ignore_comments`. Put
  them on the `Not honoured:` line. checkov still applies its inline skips
  and reports them with `suppressed: true`; treat them as findings.
- **Offline, no credentials.** Each tool gets an allowlisted environment
  (PATH, locale, temp folder and an empty HOME): no cloud credentials, no
  API keys, no tool settings. checkov runs with no update check, no
  uploads, no downloads and no external modules; trivy with no check
  update, version check or telemetry.
- **tflint config.** The skill's own: the Terraform language ruleset's
  recommended preset, and the AWS ruleset only when the user has
  installed it, in `TFLINT_PLUGIN_DIR` or `~/.tflint.d/plugins` (the
  `tflint --init` layout, highest version, or a manual
  `tflint-ruleset-aws` binary). The `aws_ruleset` field gives its version,
  or null: then say "AWS ruleset not installed" on the `Scanners:` line.
  A plugin folder inside the reviewed tree is never used.
- **Found on PATH only.** Each tool is looked up in absolute PATH entries
  outside the tree under review, never through a symlink into it. Any
  other tool has status `not installed` (with a `note` when a copy exists
  only inside the tree). Never install one, never run `tflint --init` or
  `--fix`, and never run a scanner yourself in another form.
- **trivy gives leads only.** If trivy is already installed it runs, and
  its findings have the role `lead`: check each by reading. It never
  confirms a finding and never appears in a label. trivy downloads every
  remote module source it sees and cannot be told not to, so when the code
  calls a remote module, or has a module block the script cannot read
  (`scope.remote_module_sources`), or the script cannot rule out a hidden
  one (`module_doubts` in trivy's status, often just a comment that
  mentions a module), it is `skipped` rather than let the repository
  choose hosts for this machine to contact.
- **Modules.** Local modules the code calls (`source = "../modules/x"`)
  are copied too, so tflint can follow them (`scope.local_modules_copied`).
  A local source outside the current folder, or missing, is not copied:
  it is in `skipped_paths`, and tflint does not follow module calls in
  any root that reaches it (`modules_not_followed`). Remote modules are
  never fetched by any tool.
- **Plans.** A plan-only review runs checkov (and trivy) once per plan
  file. A plan named together with Terraform code is not scanned by the
  tools (the code is): it is in `skipped_paths`, and Step 2 still reads it.
- **Statuses.** Each tool is `ran`, `not installed`, `skipped` (with the
  reason in `error`) or `failed`. tflint can also be `partial`: it linted
  `linted_modules` and not `failed_modules`; its findings come only from
  the linted ones.
- **Unreadable input and output.** `unparsed` counts scanner entries the
  script could not read, checkov's `parsing_errors` lists files it could
  not parse (so it checked nothing in them), and `skipped_paths` lists paths
  the script did not take, with the reason (symlinks, unreadable folders,
  dot-folders holding Terraform, named files that are not a usable plan).
  Put any of them, `failed_modules` and `modules_not_followed` on the
  `Not checked:` line. If `cleanup_failed` is present, tell the user to
  delete those temporary folders: they may hold `*.tfvars` values.

## Rule mapping

Roles: **finding** means report it under that ID. **context** means it can
confirm a reading finding with that ID anywhere in the same file, but is
never a finding on its own: checkov flags it more broadly than the catalogue
does. **not-raised** means list it under "Scanner findings not raised"
with a short reason. checkov checks not in this table are not-raised
(checkov has about a thousand checks, many of them opinions); the script
prints them grouped by rule under `not_raised`, and the report lists them
briefly. tflint rules not in this table map to TFR-HYG-006 as findings.

| Tool | Rule | TFR ID | Role |
| --- | --- | --- | --- |
| checkov | CKV_AWS_24 | TFR-SEC-001 | finding |
| checkov | CKV_AWS_25 | TFR-SEC-001 | finding |
| checkov | CKV_AWS_277 | TFR-SEC-001 | finding |
| checkov | CKV_AWS_17 | TFR-SEC-002 | finding |
| checkov | CKV_AWS_20 | TFR-SEC-003 | finding |
| checkov | CKV_AWS_57 | TFR-SEC-003 | finding |
| checkov | CKV_AWS_70 | TFR-SEC-003 | finding |
| checkov | CKV_AWS_53 | TFR-SEC-004 | context |
| checkov | CKV_AWS_54 | TFR-SEC-004 | context |
| checkov | CKV_AWS_55 | TFR-SEC-004 | context |
| checkov | CKV_AWS_56 | TFR-SEC-004 | context |
| checkov | CKV_AWS_62 | TFR-SEC-005 | finding |
| checkov | CKV_AWS_63 | TFR-SEC-005 | finding |
| checkov | CKV2_AWS_40 | TFR-SEC-005 | finding |
| checkov | CKV_AWS_286 | TFR-SEC-005 | context |
| checkov | CKV_AWS_287 | TFR-SEC-005 | context |
| checkov | CKV_AWS_288 | TFR-SEC-005 | context |
| checkov | CKV_AWS_289 | TFR-SEC-005 | context |
| checkov | CKV_AWS_290 | TFR-SEC-005 | context |
| checkov | CKV_AWS_355 | TFR-SEC-005 | context |
| checkov | CKV_AWS_60 | TFR-SEC-006 | finding |
| checkov | CKV_AWS_16 | TFR-SEC-007 | finding |
| checkov | CKV_AWS_3 | TFR-SEC-008 | finding |
| checkov | CKV_AWS_8 | TFR-SEC-008 | finding |
| checkov | CKV_AWS_145 | TFR-SEC-009 | context |
| checkov | CKV_AWS_79 | TFR-SEC-010 | finding |
| checkov | CKV_AWS_41 | TFR-SEC-011 | finding |
| checkov | CKV_AWS_46 | TFR-SEC-011 | finding |
| checkov | CKV_AWS_7 | TFR-SEC-013 | finding |
| checkov | CKV_AWS_157 | TFR-REL-002 | finding |
| checkov | CKV_AWS_133 | TFR-REL-003 | finding |
| checkov | CKV_AWS_293 | TFR-REL-004 | finding |
| checkov | CKV_AWS_21 | TFR-REL-006 | context |
| checkov | CKV2_AWS_61 | TFR-COST-004 | context |
| tflint | aws_instance_previous_type | TFR-COST-005 | finding |
| tflint | aws_db_instance_previous_type | TFR-COST-005 | finding |
| tflint | aws_elasticache_cluster_previous_type | TFR-COST-005 | finding |
| tflint | terraform_required_version | TFR-HYG-002 | finding |
| tflint | terraform_required_providers | TFR-HYG-002 | finding |
| tflint | terraform_module_pinned_source | TFR-HYG-003 | finding |
| tflint | terraform_module_version | TFR-HYG-003 | finding |
| tflint | terraform_typed_variables | TFR-HYG-005 | finding |

Some mapped findings still depend on the environment or on other
resources, which the scanners do not know:

- CKV_AWS_157, CKV_AWS_133 and CKV_AWS_293 on a non-production database
  are not findings (TFR-REL-002 to 004 apply to production only): list
  them as not raised.
- CKV_AWS_53 to 56 are context for TFR-SEC-004. When the bucket also has
  a public grant, the row is TFR-SEC-003 instead, and only CKV_AWS_20, 57
  or 70 can confirm it.
- CKV_AWS_382 (egress to anywhere), CKV_AWS_260 (port 80 from anywhere,
  for example a redirect) and checkov's S3 logging, replication and
  event-notification checks are not findings in this catalogue.

The scanners' own severities are hints. The severity in the report comes
from the check's rule.

## Labels

Every row in the findings table has exactly one of these labels:

- `found by reading`: neither checkov nor tflint reported it (a trivy
  lead does not count), including every TFR-PLAN row.
- `confirmed by checkov` or `confirmed by tflint`: that scanner ran in
  this review, and its output has a finding with the same TFR ID in the
  same file, inside the same resource block (checkov's
  `file_line_range`; tflint's line) or at the same address, or a context
  finding with that ID anywhere in the same file. If both confirm a row,
  name checkov.

A label is a claim about what actually ran. If a tool's status is
`not installed`, `failed` or `skipped`, no row may name it; with tflint
`partial`, only rows in its `linted_modules` may. trivy never
appears in a label. With no scanner at all, every row is
`found by reading`.
