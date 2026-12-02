# Hygiene checks (TFR-HYG)

Format as in [checks-security.md](checks-security.md). These rarely break
anything on their own; they decide whether the next change is safe.

| ID | Check |
| --- | --- |
| TFR-HYG-001 | No tags and no provider `default_tags` |
| TFR-HYG-002 | Terraform or provider version unconstrained |
| TFR-HYG-003 | Module source not pinned |
| TFR-HYG-004 | No remote backend for a shared root module |
| TFR-HYG-005 | Variable without a type or a needed validation |
| TFR-HYG-006 | Other lint finding |

## TFR-HYG-001: No tags and no provider `default_tags`

- **Look for:** a root module whose `provider "aws"` block has no
  `default_tags` and whose resources have no `tags`.
- **Severity:** low. **Where:** the provider block (one row per root
  module).
- **Why:** nobody can tell from the bill or the console who owns a
  resource or what it is for, and cost allocation does not work.
- **Fix:**

  ```hcl
  default_tags {
    tags = {
      Application = "example-app"
      Environment = var.environment
      Owner       = "platform-team"
    }
  }
  ```

- **Not a finding:** modules (not root modules) without a provider block.

## TFR-HYG-002: Terraform or provider version unconstrained

- **Look for:** a root module's `terraform` block without
  `required_version`, or a provider in `required_providers` without
  `version`.
- **Severity:** medium. **Where:** the `terraform` block.
- **Why:** the next `terraform init` can pick a new major provider
  version with breaking changes, and different machines plan differently.
- **Fix:** `required_version = ">= 1.11"` and
  `version = "~> 6.0"`, and commit `.terraform.lock.hcl`.
- **Not a finding:** constraints declared in another file of the same
  module (often `versions.tf`). A lock file alone does not count.

## TFR-HYG-003: Module source not pinned

- **Look for:** `module` sources from git without `?ref=` (or with a
  branch), and registry modules without `version`.
- **Severity:** medium. **Where:** the module block.
- **Why:** whoever controls the default branch controls what your next
  apply runs. A pushed change, or a compromise of that repository, lands
  in your infrastructure unreviewed.
- **Fix:** `?ref=` a tag or, better, a commit SHA; `version = "5.1.2"`
  for registry modules.
- **Not a finding:** local paths (`./modules/x`).

## TFR-HYG-004: No remote backend for a shared root module

- **Look for:** a root module with resources but no `backend` block (or
  `cloud` block), in production or shared by a team.
- **Severity:** medium. **Where:** the `terraform` block.
- **Why:** state lives on one laptop: no locking, no history, and lost if
  the laptop is. Two people applying at once corrupt it.
- **Fix:** an S3 backend with locking:

  ```hcl
  backend "s3" {
    bucket       = "example-app-terraform-state"
    key          = "prod/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
  }
  ```

- **Not a finding:** a bootstrap module that creates the state bucket and
  says so; backends configured with `-backend-config` (an empty
  `backend "s3" {}` block counts as configured).

## TFR-HYG-005: Variable without a type or a needed validation

- **Look for:** `variable` blocks without `type`; variables whose value
  must be one of a fixed set (environment names, tiers) or a format (CIDR,
  ARN) with no `validation`.
- **Severity:** low. **Where:** the variable block.
- **Why:** a typo such as `environment = "prd"` passes silently and
  switches production-only settings off.
- **Fix:**

  ```hcl
  type = string
  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "The environment must be dev, staging or prod."
  }
  ```

- **Not a finding:** free-form strings such as descriptions or names.

## TFR-HYG-006: Other lint finding

- **Look for:** tflint findings not mapped elsewhere: unused variables or
  locals, deprecated syntax, invalid argument values (an instance type
  that does not exist).
- **Severity:** high for invalid values (apply will fail); low otherwise.
- **Why:** dead code misleads readers; invalid values fail mid-apply.
- **Fix:** what the rule says.
