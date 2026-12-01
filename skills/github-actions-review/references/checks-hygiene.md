# Hygiene checks (GHA-HYG) and other scanner findings (GHA-OTH)

Severity words are defined in [verdict.md](verdict.md). Most of these come
from actionlint; read for them yourself when it is not installed.

## GHA-HYG-001: Deprecated workflow command

- **Look for:** `::set-output`, `::save-state`, `::set-env` or `::add-path`
  in `run:`.
- **Severity:** low. If `ACTIONS_ALLOW_UNSECURE_COMMANDS` is set, report
  GHA-SEC-013 instead of `set-env` and `add-path`.
- **Why:** GitHub has deprecated these commands; steps that rely on them
  can stop working without warning.
- **Fix:** `echo "path=dist/app.tgz" >> "$GITHUB_OUTPUT"`, and the same
  pattern with `GITHUB_STATE`, `GITHUB_ENV` or `GITHUB_PATH`.

## GHA-HYG-002: Workflow error

- **Look for:** what actionlint reports as syntax, schema, job graph,
  expression or type errors. Read for the common ones too: invalid YAML,
  unknown keys, `needs:` naming a job that does not exist, an invalid
  trigger or permission scope, an undefined `matrix`, `steps`, `needs` or
  `inputs` property, and unknown GitHub-hosted runner labels.
- **Severity:** high when GitHub rejects the workflow or the job cannot
  start (for example `needs: [biuld]`); medium when it runs with a wrong
  value (an undefined property is an empty string, so
  `node-version: ${{ matrix.nodee }}` silently uses a default).
- **Why:** a rejected workflow never runs, so the checks it was meant to
  enforce quietly stop.
- **Fix:** correct the name or the expression; show the corrected line.

## GHA-HYG-003: Action on a runtime GitHub no longer supports

- **Look for:** actionlint's "the runner of ... action is too old", or a
  major version you know runs on Node 12 or 16 (for example
  `actions/checkout@v2`).
- **Severity:** medium.
- **Fix:** move to the current major version, pinned by SHA.

## GHA-HYG-004: shellcheck or pyflakes issue in a script

- **Look for:** what actionlint reports through shellcheck or pyflakes.
  They run only when `external_linters` in actionlint's status shows them
  as true; otherwise put shellcheck and pyflakes on the `Not checked:` line.
- **Severity:** low, unless the issue is also a security check above.

## GHA-HYG-005: Same-repository action referenced with `./`

zizmor's `self-repository` audit suggests GitHub's `uses: $/...` form
instead of `uses: ./...`. actionlint 1.7.12 rejects `$/...` as an invalid
action reference, so following the advice today breaks actionlint.

- **Report it:** under "Scanner findings not raised", with that reason. It
  is not a finding while the two tools disagree.

## GHA-OTH-001: Scanner finding outside this catalogue

- **Use for:** a zizmor or actionlint finding with no mapping in
  [scanner-mapping.md](scanner-mapping.md), after you have read the line and
  agree with it. Name the scanner rule in the Finding column.
- **Severity:** zizmor high, medium, low and informational become high,
  medium, low and info; actionlint becomes low.
- **If reading shows the scanner is wrong:** list it under "Scanner
  findings not raised" with the reason.
