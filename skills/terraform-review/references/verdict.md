# Severity and verdict

## Severity

| Severity | Meaning |
| --- | --- |
| critical | Applying this exposes data or admin access to anyone, or destroys data that cannot be recovered, with no further step. |
| high | One condition away from compromise or data loss (a leaked credential, an insider, a later destroy), or the apply will fail. |
| medium | Weakens a defence, widens the damage if something else goes wrong, or wastes real money. |
| low | Hardening, tidiness or a small cost. |
| info | An observation; no action needed. |

Use the severity rule of each check in the `checks-*.md` files and
`plan-impact.md`. When a rule depends on something the files do not show,
such as the environment, use the rule's default and say which assumption
you made.

## Verdict

Apply the rules in order. The first one that matches decides the verdict,
and the report names it.

1. **Block**: at least one critical finding.
2. **Fix first**: at least one high finding.
3. **Fix first**: at least one medium finding in TFR-SEC or TFR-PLAN.
4. **OK**: anything else (no findings, only low or info findings, or
   medium TFR-REL, TFR-COST or TFR-HYG findings). List the follow-ups.

Count only rows in the findings table. Items under "Scanner findings not
raised" do not count. A row counts at its own severity, however many
lines it lists.

The verdict covers only what was reviewed. When a file could not be read,
a scanner failed or the plan was incomplete, say so on the `Not checked:`
line; never upgrade the verdict to OK because something was not checked.
