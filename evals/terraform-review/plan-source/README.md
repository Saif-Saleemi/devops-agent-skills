# Plan fixture source

Inputs for `fixtures/plan-change/tfplan.json`. Nothing here is real:
names, IDs and ARNs are invented, and the account is the AWS
documentation account 123456789012.

- `before/` is the configuration before the change.
- `prior-state.json` is the state that `before/` would have after an
  apply. It is built from the planned values of `before/`, with invented
  values for the attributes that are known only after apply. The name
  avoids `*.tfstate*`, which `.gitignore` excludes.

Regenerate both with `scripts/make_plan_fixture.py`, from the repository
root:

```bash
python3 scripts/make_plan_fixture.py prior-state
python3 scripts/make_plan_fixture.py plan
```

The script runs Terraform in temporary folders outside the repository,
with mock AWS keys and the provider's skip settings, so no AWS account is
involved. `terraform init` downloads the AWS provider from the registry.
`plan` writes `terraform show -json` output, pretty-printed, with one
edit: the offline-only provider arguments are removed from
`configuration`.
