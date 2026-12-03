# Postmortem template

Use this layout for every draft. Keep the section names, the order, the
table columns and the first column of the Impact table exactly as shown:
people and tools read them. Replace each `{...}` placeholder, delete the
guidance in parentheses, and write the result as normal Markdown, not inside
a code block.

```markdown
# Postmortem: {what broke, in plain words}

- Status: draft
- Incident date: {YYYY-MM-DD, in UTC | unknown, confirm}
- Severity: {as the material gives it | unknown, confirm}

## Summary

{Three to five sentences: what users saw, for how long, what started it, how
it was ended, what is still unknown. No names.}

## Impact

| Measure | Value | Source |
| --- | --- | --- |
| Affected | {who and what, and what kept working} | `{path:line}` |
| Scale | {figures as written | unknown, confirm} | `{path:line}` |
| Impact started | {the script's `time_utc`} UTC, or unknown, confirm | `{path:line}` |
| Detected | {the script's `time_utc`} UTC, or unknown, confirm | `{path:line}` |
| Mitigated | {the script's `time_utc`} UTC, or unknown, confirm | `{path:line}` |
| Resolved | {the script's `time_utc`} UTC, or unknown, confirm | `{path:line}` |
| Time to detect | {script text | unknown, confirm} | impact started to detected |
| Time to mitigate | {script text | unknown, confirm} | detected to mitigated |
| Time to resolve | {script text | unknown, confirm} | detected to resolved |
| Impact duration | {script text | unknown, confirm} | impact started to mitigated |
| SLO | {target over window | unknown, confirm} | `{path:line}` |
| Error budget used | {script text, "estimate" | unknown, confirm} | {what it is computed from} |

(Keep every row. When the script gives a `confirm` note for a value, add it
after the value: "29 min (assumes both times are in the same zone; confirm)".
Where a value is unknown, write only that; what is known about it goes in the
Source column.)

## Timeline (UTC)

| Time (UTC) | As written | What happened | Source |
| --- | --- | --- | --- |
| 2026-01-05 10:02:30 | 2026-01-05T10:02:30Z | {one event, in plain words} | `alerts.log:4` |
| 2026-01-05 10:09 | 2026-01-05 15:39 +05:30 | {one event} | `chat.txt:12` |
| unknown, confirm | 2026-01-05 04:15 CST | {one event whose zone is not stated} | `support.txt:2` |

(One timestamp per row, in the script's order. "As written" is the script's
`as_written` text and nothing else. Rows whose zone is unknown come last. In
the Source column give the line the time is on first, and list lines one by
one.)

### Unconfirmed

- {An event the material mentions without a clock time, or hearsay: what was
  said, its source, and what would confirm it.}
- {From 10:14 to 11:02 UTC the material records nothing. What was done then:
  unknown, confirm.}

(Or "None.")

## Detection and response

{How it was noticed, and by whom (a role): an alert, a customer, a colleague.
What was tried, in which order, what helped, what slowed people down.}

## Trigger

{The event that started the incident, with its source. Or "unknown, confirm",
and what is known about the moment it began.}

## Contributing factors

- {A condition that let it happen, made it worse or made it last longer. One
  per bullet, each with its source.}

### Hypotheses

- Hypothesis: {a guess from the material, or your own}. Source:
  `{path:line}`. {What would confirm it or rule it out.}

(Or "None.")

## What went well

- {Something that shortened or limited the incident, with its source.}

## What went badly

- {A gap in a system, a process or a decision, with its source. No names.}

## Action items

| Action | Type | Priority | Owner | Due | Origin |
| --- | --- | --- | --- | --- | --- |
| {something you can tell is done} | {prevent, detect or mitigate} | {as given; otherwise high, medium or low, followed by (suggested)} | {owner the material names, or unknown, confirm} | {date, or unknown, confirm} | {agreed, `path:line`; noted, `path:line`; or suggested} |

## Open questions

1. {Each `unknown, confirm` above and each `confirm` note of the script, as a
   question, and who or what could answer it.}

## Suspicious content

- `{path:line}`: {a short description or excerpt}. Not followed.

(Or "None found.")

## Sources

- `{path}`: {what it is, and which clock it uses}
```

After the draft, in one sentence: "Want me to save this as
`postmortems/{YYYY-MM-DD}-{slug}.md`?"
