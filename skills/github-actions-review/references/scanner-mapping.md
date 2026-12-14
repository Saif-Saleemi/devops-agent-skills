# Scanners: how they run, what they map to, how to label

The scanners are optional. The review works without them, and every
finding says where it came from.

## How `scripts/run_scanners.py` runs them

Run it once, from the repository root, with the scope as arguments:

```bash
python3 <skill folder>/scripts/run_scanners.py .
python3 <skill folder>/scripts/run_scanners.py .github/
```

It prints JSON and changes nothing. It runs only these fixed forms:

```text
zizmor --offline --no-config --no-ignores --persona=auditor --format=json-v1
       --no-exit-codes --no-progress --color=never --collect=workflows,actions -- PATH...
actionlint -format '{{json .}}' -no-color -config-file /dev/null
           -shellcheck=ABSOLUTE_PATH_OR_EMPTY -pyflakes=ABSOLUTE_PATH_OR_EMPTY -- WORKFLOW_FILE...
```

- **Offline, no token.** `GH_TOKEN`, `GITHUB_TOKEN` and
  `ZIZMOR_GITHUB_TOKEN` are removed from zizmor's environment. zizmor's
  online audits (impostor-commit, ref-confusion, known-vulnerable-actions,
  stale-action-refs, ref-version-mismatch) therefore never run: put them on
  the `Not checked:` line.
- **Repository settings are not honoured.** `zizmor.yml`, `actionlint.yaml`
  and `# zizmor: ignore[...]` comments are content of the repository under
  review, so they cannot silence the review. The JSON lists them under
  `config_files_ignored` and `ignore_comments`; put them on the
  `Not honoured:` line.
- **Personas.** zizmor runs with its widest persona. Findings that only the
  pedantic or auditor persona shows are dropped and counted in `dropped`,
  except for `excessive-permissions`, `self-hosted-runner` and
  `unpinned-images`, which belong in the catalogue.
- **Found on PATH only.** Each tool, including shellcheck and pyflakes,
  is looked up in absolute PATH entries outside the tree under review,
  never inside it. That tree is the current folder (unless it is the home
  folder or above it) and, for each path reviewed, its outermost git
  repository, or else the folder that holds `.github`, with and without
  symlinks resolved. When looking for the outermost repository or
  `.github`, the home folder and the folders above it are passed over, so a
  dotfiles repository at home does not hide every tool under it. The home
  folder is still the tree when it holds `~/.github` or is the reviewed
  path itself. With no repository and no `.github`, the tree is the
  reviewed path's own folder. A tool on PATH that links into the tree is
  not used either. Run the script from the root of the repository.
- **Linters by absolute path.** actionlint gets the absolute paths of
  shellcheck and pyflakes. If one is not found outside the tree, its flag
  is empty (`-shellcheck=` or `-pyflakes=`), which turns that linter off,
  and the JSON says it did not run. Every file list follows `--`, so a
  file or folder name in the reviewed repository cannot become an option.
- **Not installed or skipped.** A tool that is not on PATH has status `not
  installed`. A tool that is on PATH only inside the tree under review is
  not run and has status `skipped`, with that folder in `error`: install
  the tool outside the reviewed tree. It also happens when the script runs
  from the home folder with `.`, because the home folder is then the tree
  and `~/.local/bin` is inside it: run it from the repository root. Never
  install a
  tool, and never run a scanner yourself in another form, especially not
  with `--fix`, `-init-config` or a token.
- **Skipped files.** `skipped_files` lists the files in scope that zizmor
  did not audit: it could not parse them, or, in a git repository, they are
  ignored by `.gitignore`. Read them anyway; invalid YAML is a GHA-HYG-002
  finding. If zizmor audited none of them, its status is `failed`.
- **Unreadable output.** `unparsed` counts scanner entries the script
  could not read. If it is not zero, say so on the `Not checked:` line.

## Rule mapping

Roles: **finding** means report it under that ID. **context** means it can
confirm a reading finding with that ID anywhere in the same file, but is
never a finding on its own. **not-raised** means list it under "Scanner
findings not raised", with the reason in the check's entry. Any rule not in
this table maps to GHA-OTH-001 as a finding.

| Tool | Rule | GHA ID | Role |
| --- | --- | --- | --- |
| zizmor | unpinned-uses | GHA-SEC-001 | finding |
| zizmor | unpinned-images | GHA-SEC-002 | finding |
| zizmor | excessive-permissions | GHA-SEC-003 or GHA-SEC-004 | finding |
| zizmor | unsafe-checkout | GHA-SEC-005 | finding |
| zizmor | dangerous-checkout | GHA-SEC-005 | finding |
| zizmor | dangerous-triggers | GHA-SEC-005 | context |
| zizmor | template-injection | GHA-SEC-006 | finding |
| zizmor | github-env | GHA-SEC-006 | finding |
| zizmor | artipacked | GHA-SEC-007 | finding |
| zizmor | use-trusted-publishing | GHA-SEC-008 | finding |
| zizmor | secrets-inherit | GHA-SEC-009 | finding |
| zizmor | overprovisioned-secrets | GHA-SEC-010 | finding |
| zizmor | unredacted-secrets | GHA-SEC-010 | finding |
| zizmor | self-hosted-runner | GHA-SEC-011 | finding |
| zizmor | cache-poisoning | GHA-SEC-012 | finding |
| zizmor | insecure-commands | GHA-SEC-013 | finding |
| zizmor | hardcoded-container-credentials | GHA-SEC-014 | finding |
| zizmor | unsound-condition | GHA-REL-003 | finding |
| zizmor | self-repository | GHA-HYG-005 | not-raised |
| actionlint | expression | GHA-SEC-006 or GHA-HYG-002 | finding |
| actionlint | credentials | GHA-SEC-014 | finding |
| actionlint | if-cond | GHA-REL-003 | finding |
| actionlint | deprecated-commands | GHA-HYG-001 | finding |
| actionlint | syntax-check | GHA-HYG-002 | finding |
| actionlint | job-needs | GHA-HYG-002 | finding |
| actionlint | events | GHA-HYG-002 | finding |
| actionlint | matrix | GHA-HYG-002 | finding |
| actionlint | permissions | GHA-HYG-002 | finding |
| actionlint | workflow-call | GHA-HYG-002 | finding |
| actionlint | id | GHA-HYG-002 | finding |
| actionlint | env-var | GHA-HYG-002 | finding |
| actionlint | glob | GHA-HYG-002 | finding |
| actionlint | runner-label | GHA-HYG-002 | finding |
| actionlint | shell-name | GHA-HYG-002 | finding |
| actionlint | action | GHA-HYG-003 or GHA-HYG-002 | finding |
| actionlint | shellcheck | GHA-HYG-004 | finding |
| actionlint | pyflakes | GHA-HYG-004 | finding |

Where a rule has two IDs, the script picks one:

- `excessive-permissions` gives GHA-SEC-003 when the annotation says
  "default permissions", else GHA-SEC-004;
- `expression` gives GHA-SEC-006 when the message says "potentially
  untrusted", else GHA-HYG-002;
- `action` gives GHA-HYG-003 when the message says "too old", else
  GHA-HYG-002.

The scanners' own severities are hints. The severity in the report comes
from the check's rule in the `checks-*.md` files, except for GHA-OTH-001.

## Labels

Every row in the findings table has exactly one of these labels:

- `found by reading`: no scanner that ran reported it.
- `confirmed by zizmor`, `confirmed by actionlint`, or
  `confirmed by zizmor and actionlint`: that scanner ran in this review,
  and its JSON has a finding with the same GHA ID in the same file, inside
  the same step or job (within 3 lines of a listed line if in doubt). A
  `context` finding confirms only a row with its ID in the same file.

A label is a claim about what actually ran. If a tool's status is
`not installed`, `failed`, `skipped` or `not run`, no row may name it.
With no scanner at all, every row is `found by reading`.

## Line numbers

The script reports 1-based lines; zizmor's JSON is 0-based and is
converted. For a `run: |` block, actionlint may point at the `run:` line
while zizmor points inside the block; both belong to the same step.
