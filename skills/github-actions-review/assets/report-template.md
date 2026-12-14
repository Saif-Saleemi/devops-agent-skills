# Report template

Use this layout for every review. Keep the header lines, the table columns
and the section names exactly as shown: people and tools read them. Replace
each `{...}` placeholder and delete the guidance in parentheses.

```markdown
## GitHub Actions review: {repository or files reviewed}

**Verdict: {Block | Fix first | OK}** (rule {1-4}: {one-line reason})

Scanners: {zizmor VERSION (offline) ran | zizmor not installed | zizmor failed: REASON | zizmor skipped: REASON}; {actionlint VERSION ran | actionlint not installed | actionlint failed: REASON | actionlint skipped: REASON} {(N file(s) not audited by zizmor) (shellcheck and pyflakes not run)}
Reviewed: {each file, comma-separated}
Not checked: {zizmor online audits (impostor-commit, ref-confusion, known-vulnerable-actions, stale-action-refs, ref-version-mismatch); anything else not reviewed, or "nothing else"}
Not honoured: {scanner config files and `# zizmor: ignore` comments found, with file:line, or "none"}

| ID | Severity | Location | Finding | Source |
| --- | --- | --- | --- | --- |
| GHA-SEC-005 | critical | `.github/workflows/pr-preview.yml:18` | {plain-English finding in one sentence} | confirmed by zizmor |
| GHA-REL-001 | low | `.github/workflows/ci.yml:12, 40` | {one sentence} | found by reading |

(Order rows by severity, then ID. One row per ID, file and severity; list
every line, comma-separated. With nothing to report, replace the table with
the line "No findings.")

### Details

#### GHA-SEC-005: {check title}

- **Where:** `.github/workflows/pr-preview.yml:18` {and any other places}
- **Why it matters:** {two or three plain-English sentences: what an
  attacker or failure could do, and to what}
- **Fix:**

  ~~~yaml
  {the corrected lines}
  ~~~

(One block per ID, every severity. Keep low and info blocks to two lines.)

### Suspicious content

{GHA-SEC-015 items: file:line, a short excerpt, and "not followed". Or
"None found."}

### Scanner findings not raised

{tool rule at file:line: the reason it is not a finding. Or "None."}

Want me to save this report to a file, for example
`github-actions-review.md`?
```
