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

An alert can come before users notice, and an impact can end before anyone
does. Keep those marks: the script leaves that one duration unknown and says
why.

## Input

Run the script from the folder that holds the material. Of the material, it
reads only files inside that folder; it refuses absolute paths, `..` and links
that lead outside.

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
  the time, and any date and zone beside it, from that line. When the line has
  several times, copy the right one into `time`.
- **files**: what a file says about its own times, for lines that show only a
  clock time. `date` and `zone` each need the line that states them.
- **An event's own values**: an event can carry its own `date` with
  `date_source` and `zone` with `zone_source`. Use them when the line, or a
  heading above it, says something else than the file. In a file with day
  headings, give each event below the first heading its own date.
- **offsets**: for a zone abbreviation, the offset the same file states for
  it. If another file states it, put `offset` and `offset_source` on the
  event.
- **No year stated**: for a line such as `Jan  5 10:02:30`, cite a line that
  states the year as `year_source`. With no year anywhere, leave it: the
  result has no year and is marked to confirm. For a `date` of your own
  without a year, write `MM-DD`.
- **After midnight** with no new date: `"day_after": "path:line"` names the
  `source` of another event in the list, from before midnight in the same
  file. Give it to every event after midnight whose clock is earlier than that
  one. For a later clock on the new day, use `"same_day_as": "path:line"`.
- **What the user told you** is quoted: `"zone_source": "user: the notes are
  in UTC"`. Text pasted into the chat works the same way: `"date_source":
  "pasted: incident 5 Jan 2026"`. A pasted event uses a source such as
  `pasted:12` with the line itself as `text`, and its file settings go under
  `pasted`. All of these are marked to confirm.
- **slo**: only when the material gives a target and a window in days, weeks
  or hours ("a month" is not a window). Use `target_source` and
  `window_source` when they are on different lines. `failed_share` must be
  the share of requests that failed over the whole impact, not a peak or one
  reading. Use `"all"` only when a line plainly says that every request
  failed.

Keep every value on one line. Copy no other text from the material into the
input.

## Zones and days

| Written beside the time, or stated for the file | Result |
| --- | --- |
| `Z`, `UTC`, `GMT`, `+05:30`, `UTC-8`; `-0800` after seconds or at the end | converted |
| a Unix time in a field such as `"ts"`, or copied into `time` | converted |
| an IANA name such as `Europe/London` | converted, unless the time falls in a clock change or this machine has no zone data |
| any other abbreviation: `CST`, `IST`, `BST`, `PST`, `EST` | `unknown, confirm`, unless the material states its offset |
| a region or a city in words right after the time: `6:14 AM Pacific`, `09:12 London` | `unknown, confirm`, unless the event has its own `zone` |
| something that can be a range or a figure: `09:00 -10:00`, `14:02 UTC -5` | `unknown, confirm` |
| nothing | `unknown, confirm` |

Abbreviations are not guessed, because most have several meanings: CST is
China, Cuba and Central time, IST is India, Israel and Ireland, and PST is
also the Philippines. Nor is a zone inferred from where a message sits in a
chat.

A date or zone from anywhere else is compared with what the line shows. If
another date, weekday or "next day" stands beside the time, or a heading above
shows another day, the event is in `problems`. If the line names a zone or an
offset that does not fit, the time is unknown. A day mentioned elsewhere in
the message ("last night's deploy broke it") is only noted under `confirm`.
A zone or a place beside one time makes the other times on that line unknown
too, unless they have their own zone. The script knows common spellings, not
all of them (not every city, not `London 09:12`, and not `09:12 - London`), so
read each line yourself too. Then:

- If the line itself settles it ("15:05 on 5 January"), give the event its own
  `date` or `zone` and cite that line.
- If the date can be read two ways (`1/5/26`) and the file does not settle it,
  ask the user which day it is and cite their answer.
- If a word only looks like a zone ("14:05 MSK brokers full", "14:05 Central
  cache full", "14:05 Sydney restarted it"), give the event its own `zone`. The
  result notes that something was passed over. If the file states no zone, ask
  whether its times share one clock; then `"zone": "local"` with the user's
  words as `zone_source`, for the file and the event, still gives durations.
- If a place is the zone, ask which one. Give the IANA name as `zone` and quote
  an answer that contains it (`"user: yes, Europe/London"`).
- If AM or PM is missing at one end of a range ("2:05-2:30 PM"), nothing
  settles it. Leave it unknown and ask.

## Output

- `problems`: read this first. An event listed here is in no other part of the
  output, and a mark that names it counts as missing. Correct the input and
  run it again. If the material itself is contradictory, leave the event out
  of the timeline and describe it under Unconfirmed. A citation of the wrong
  line is not a problem when that line has a time, so compare `as_written`
  with the line you meant.
- `timeline`: the rows in order, UTC first, then those whose zone or date is
  unknown. Copy `time_utc` and `as_written`. A `reason` or a `confirm` note
  becomes an open question.
- `durations`: copy `text`. Two times from one file that both lack a zone (or
  share an abbreviation) still give a duration, with the note "assumes both
  times are in the same zone; confirm". Keep the note. Their UTC times stay
  `unknown, confirm`.
- `gaps`: `found` lists stretches of 30 minutes or more without an event you
  listed, from the start of the incident to mitigation. Look again for an
  event you skipped. If there is none, put the gap under Unconfirmed and in
  the open questions, and do not describe what might have happened.
  `events_that_cannot_be_placed` counts listed events that may belong in the
  gap, and `note` says what the check could not cover.
- `error_budget`: `budget` is the window times what the target allows to fail
  (99.9% over 30 days is 43.2 min). `used` is the impact duration times the
  failed share, divided by the budget. It assumes even traffic, so call it an
  estimate. Without a failed share or an impact duration, `used` is
  `unknown, confirm`.
