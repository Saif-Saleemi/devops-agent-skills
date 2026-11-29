# Severity and verdict

## Severity

| Severity | Meaning |
| --- | --- |
| critical | Anyone who can open a pull request, issue or comment can run code with the repository's secrets or a write token, with no further step. |
| high | One more condition away from compromise or a secret leak (a moved tag, a leaked key, an insider), or a workflow that GitHub will not run. |
| medium | Weakens a defence or widens the damage if something else goes wrong. |
| low | Hardening with little direct risk. |
| info | An observation; no action needed. |

Use the severity rule of each check in the `checks-*.md` files. When a rule
depends on something the files do not show, such as repository visibility,
pick the rule's default and say which assumption you made.

## Verdict

Apply the rules in order. The first one that matches decides the verdict,
and the report names it.

1. **Block**: at least one critical finding.
2. **Fix first**: at least one high finding.
3. **Fix first**: at least one medium finding in GHA-SEC or GHA-OTH.
4. **OK**: anything else (no findings, only low or info findings, or
   medium GHA-REL or GHA-HYG findings). List the follow-ups.

Count only rows in the findings table. Items under "Scanner findings not
raised" do not count. A row counts at its own severity, however many lines
it lists.

The verdict covers only what was reviewed. When a file could not be read or
parsed, or a scanner failed, say so on the `Not checked:` line; never
upgrade the verdict to OK because something was not checked.
