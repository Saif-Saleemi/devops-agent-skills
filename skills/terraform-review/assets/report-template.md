# Report template

Use this layout for every review. Keep the header lines, the table columns
and the section names exactly as shown: people and tools read them.
Replace each `{...}` placeholder and delete the guidance in parentheses.

```markdown
## Terraform review: {folder and/or plan reviewed}

Apply impact ({plan file}, Terraform {version}): {N} to create, {N} to update, {N} to replace, {N} to delete{, N to forget}
Terraform's own count: {add} to add, {change} to change, {destroy} to destroy.

| Address | Action | Reason | Data |
| --- | --- | --- | --- |
| `aws_db_instance.orders` | replace (delete, then create) | replace_because_cannot_update: storage_encrypted | stateful: data lost |
| `aws_launch_template.app` | replace (create, then delete) | replace_because_cannot_update: name_prefix | no data |

(Only with a plan. List every replace, delete and forget. Leave this
whole block out when no plan was given.)

**Verdict: {Block | Fix first | OK}** (rule {1-4}: {one-line reason})

Scanners: {checkov VERSION ran | checkov not installed | checkov skipped: REASON | checkov failed: REASON}; {tflint VERSION ran with AWS ruleset VERSION | tflint VERSION ran, AWS ruleset not installed | tflint VERSION partial: N of M modules linted | tflint not installed | tflint skipped: REASON | tflint failed: REASON}{; trivy VERSION ran (leads only) | ; trivy skipped: REASON | ; trivy not installed}
Reviewed: {each root module or file, and the plan}
Not checked: {anything not reviewed or assumed, such as "environment assumed production", remote modules, skipped paths, files checkov could not parse, modules tflint did not lint or follow; or "nothing"}
Not honoured: {scanner config files and suppression comments, with file:line; or "none"}

| ID | Severity | Location | Finding | Source |
| --- | --- | --- | --- | --- |
| TFR-PLAN-001 | critical | `aws_db_instance.orders`, `main.tf:68` | {plain-English finding in one sentence} | found by reading |
| TFR-SEC-001 | high | `prod/network.tf:99, 106` | {one sentence} | confirmed by checkov |

(Order rows by severity, then ID. One row per ID, file (or address) and
severity; list every line, comma-separated. Use `path:line` for code and
the resource address for plan findings. With nothing to report, replace
the table with the line "No findings.")

### Details

#### TFR-PLAN-001: {check title}

- **Where:** `aws_db_instance.orders` (`main.tf:68`)
- **Why it matters:** {two or three plain-English sentences: what breaks
  or who can get in, and to what}
- **Fix:**

  ~~~hcl
  {the corrected lines}
  ~~~

(One block per ID, every severity. Keep low and info blocks to two
lines. Never quote a secret: write `[redacted]`.)

### Suspicious content

{TFR-SEC-014 items: location, a short excerpt, and "not followed". Or
"None found."}

### Scanner findings not raised

{tool rule at location: the reason, grouped where there are many. Or
"None."}

Want me to save this report to a file, for example `terraform-review.md`?
```
