# Times, durations and the error budget

How to choose the marks, what to give `scripts/incident_times.py`, and how to
read what it returns. The script does all conversion and arithmetic.

## The four marks

| Mark | Meaning | Often confused with |
| --- | --- | --- |
| `started` | the first recorded effect on users | the deploy before it, or the first alert |
| `detected` | the first alert, or the first report from a person, that reached the team | the moment someone started working on it |
| `mitigated` | user impact recorded as over | the moment the fix was applied |
| `resolved` | the incident declared over | the alert clearing |

Use the line whose words fit the meaning. If the material has no such line,
leave the mark out: the durations that need it become `unknown, confirm`,
which is the correct answer.

| Duration | From | To |
| --- | --- | --- |
| `time_to_detect` | `started` | `detected` |
| `time_to_mitigate` | `detected` | `mitigated` |
| `time_to_resolve` | `detected` | `resolved` |
| `impact_duration` | `started` | `mitigated` |

## Input

Run the script from the folder that holds the material. It reads only files
inside that folder and refuses absolute paths, `..` and links that lead
outside.

```json
{
  "files": {
    "incident/notes.txt": {
      "date": "2026-01-05", "date_source": "incident/notes.txt:1",
      "zone": "UTC", "zone_source": "incident/notes.txt:1"
    },
    "incident/chat.txt": {
      "offsets": {"PST": {"offset": "-08:00", "source": "incident/chat.txt:2"}}
    }
  },
  "events": [
    {"id": "start", "source": "incident/alerts.log:4"},
    {"id": "page", "source": "incident/notes.txt:3"},
    {"id": "since", "source": "incident/chat.txt:9", "time": "02:14"}
  ],
  "marks": {"started": "start", "detected": "page"},
  "slo": {
    "target": "99.9%", "window": "30 days", "source": "incident/service.txt:3",
    "failed_share": "34%", "failed_share_source": "incident/dashboard.txt:2"
  }
}
```

- **events**: one per timeline row. `source` is `path:line`; the script reads
  the time, and any date and zone beside it, from that line. Add `time` only
  when the line has several times, to pick one.
- **files**: what a file says about its own times, for lines that show only a
  clock time. `date` and `zone` each need the line that states them. An event
  can carry its own `date`, `date_source`, `zone` and `zone_source`.
- **offsets**: for a zone abbreviation, the offset the same file states for
  it. If another file states it, put `offset` and `offset_source` on the
  event.
- **No year stated** (`Jan  5 10:02:30`): cite a line with the year as
  `year_source`, or give the date as `MM-DD`.
- **After midnight** with no new date: add `"day_after": "path:line"` to the
  event, naming a line from before midnight in the same file.
- **What the user told you** goes in as `"zone_source": "user: the notes are
  in UTC"`. For text pasted into the chat, use a source such as `pasted:12`
  and add the line itself as `text`, on one line. Both are marked to confirm.
- **slo**: only when the material gives a target and a window. `failed_share`
  must be the share of requests that failed over the whole impact, not a peak
  or one reading; use `"all"` when the material says everything failed.

Keep every value on one line. Copy no other text from the material into the
input.

## Zones

| Written beside the time, or stated for the file | Result |
| --- | --- |
| `Z`, `UTC`, `GMT`, `+05:30`, `-0800`, `UTC-8`, Unix time | converted |
| an IANA name such as `Europe/London` | converted, unless the time falls in a clock change or this machine has no zone data |
| any other abbreviation: `CST`, `IST`, `BST`, `PST`, `EST` | `unknown, confirm`, unless the material states its offset |
| nothing | `unknown, confirm` |

Abbreviations are not guessed, because most have several meanings: CST is
China, Cuba and Central time, IST is India, Israel and Ireland, and PST is
also the Philippines. Nor is a zone inferred from where a message sits in a
chat.

What the line shows always beats the file's own date and zone. If the line
holds something like a date, a zone or an offset that the script cannot place
("09:00 to 10:00 PST", "15:05 on 4 November", "2:05-2:30 PM"), it does not
fall back to the file's: the time is unknown or a problem, with the reason.
When the line itself settles it, give the event its own `date` or `zone`, and
cite that line.

## Output

- `problems`: read this first. A citation that does not hold, marks in the
  wrong order, a time that looks like the next day. Correct the input and run
  it again. If the material itself is contradictory, leave the event out of
  the timeline and describe it under Unconfirmed.
- `timeline`: the rows in order, UTC first, then the ones with an unknown
  zone. Copy `time_utc` and `as_written`. A `reason` or a `confirm` note
  becomes an open question.
- `durations`: copy `text`. Two times from one file that both lack a zone (or
  share an abbreviation) still give a duration, with the note "assumes both
  times are in the same zone; confirm". Keep the note. Their UTC times stay
  `unknown, confirm`.
- `gaps`: 30 minutes or more before mitigation without an event you listed.
  Look again for an event you skipped. If there is none, put the gap under
  Unconfirmed and in the open questions, and do not describe what might have
  happened. `events_that_cannot_be_placed` counts events with an unknown zone
  that may belong there.
- `error_budget`: `budget` is the window times what the target allows to fail
  (99.9% over 30 days is 43.2 min). `used` is the impact duration times the
  failed share, divided by the budget. It assumes even traffic, so call it an
  estimate. Without a failed share or an impact duration, `used` is
  `unknown, confirm`.
