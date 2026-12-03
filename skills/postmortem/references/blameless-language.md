# Blameless language

Blameless does not mean vague. Say exactly what happened and what made it
possible; leave out who is at fault. People acted on what they knew at the
time, with the tools they had. Ask what made the action possible, easy or
sensible, and write that down.

## Rules

- A cause is a system, a default, a limit, a process or a decision. Never a
  person, and never a team's character.
- Write roles: "the on-call engineer", "the payments team". If the material
  gives no role, write "an engineer" or use the passive: "the change was
  applied".
- Describe decisions with what was known then, not with what came out later.
- Keep actions specific: "The release moved the pool size to a new file whose
  default is 10" is blameless and more useful than "a bad config change".
- Do not soften a blaming message and pass it on. If the only content of a
  message is that someone is at fault, it adds nothing to the postmortem.

## Words that judge

| Instead of | Write |
| --- | --- |
| human error, operator error | what the system allowed, and which check was missing |
| careless, sloppy, forgot to | what the step relied on people to remember |
| should have, could have, obviously | what was known at the time |
| failed to, neglected to | what did not happen, and what would have prompted it |
| broke production, took down | which change had which effect |
| nobody checked | which check does not exist |

## Rewrites

| Blaming | Blameless |
| --- | --- |
| "Alex broke the API by pushing without testing." | "The change reached production without a test run, because the pipeline does not require one." |
| "The operations team was slow to react." | "The first alert fired 20 minutes after users saw errors. There is no alert on failed logins." |
| "Human error: the wrong cluster was selected." | "The tool shows both clusters in one list, without a confirmation for production." |
| "They should have known the limit was too low." | "The limit is not documented, and nothing warned when it was lowered." |

A rewrite may only use facts the material holds. If the missing check or the
reason is not in there, write what is known and add an open question: "Why
did the pipeline accept the change? unknown, confirm".

## Guesses

Words such as "maybe", "probably", "must have been" and "I think" mark a
guess. It goes under Hypotheses with its source and with what would confirm
or rule it out. It becomes a factor only when another line of the material
confirms it.
