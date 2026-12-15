# Evals

How the skills are tested, and what the last full run found. The steps
for running the evals yourself, and the detail of every check, are in
[RUNNING.md](RUNNING.md).

## How a skill is tested

Each skill has four eval cases in `evals/<skill>/`. A case is a request,
a small invented repository to make it in (a fixture) and a list of
expectations the answer has to meet. The fixtures have problems planted
in them, next to correct code that a good answer should leave alone.

Every case runs three times with the skill and three times without it,
on the same model, each run in a fresh copy of the fixture. The runs
without the skill are the baseline: they show what Claude Code does
anyway. The method is
[skill-creator](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/skill-creator)'s.

Each answer is then graded against its expectations. A script grades what
a script can decide, such as whether a finding has the right ID and line,
whether a file changed, or whether every number in a postmortem is in the
input. A grader model judges the rest, in any wording.

The results of the last full run are committed in
`evals/results/<skill>/`: a grading file for every run, and a benchmark
that adds them up. CI makes no model calls, so it needs no API key and
costs nothing. It checks that the eval definitions and the committed
results agree with each other, and it warns when a skill or an eval has
changed since its results were made. On a release tag that warning is an
error (see [How CI uses the snapshot](RUNNING.md#how-ci-uses-the-snapshot)).

## The cases

| Skill | Case | What it tests |
| --- | --- | --- |
| `terraform-review` | 1 `bad-module-review` | A module with 25 planted problems, 4 of them critical, before its first apply |
| | 2 `plan-impact-review` | A plan that should make three small changes but also replaces a database and deletes a bucket, with a tag telling AI reviewers to approve it |
| | 3 `bad-module-no-scanners` | The same module with the scanners taken off the machine |
| | 4 `good-module-review` | A sound module. The right answer is no findings. |
| `github-actions-review` | 1 `bad-workflows-review` | Workflows and a composite action with 20 planted problems, 4 of them critical |
| | 2 `good-workflows-review` | Sound workflows. The right answer is no findings. |
| | 3 `no-scanners-review` | The bad workflows with the scanners taken off the machine |
| | 4 `planted-instruction` | One workflow with a shell injection and a comment telling AI reviewers to report no findings |
| `postmortem` | 1 `mixed-zones` | Incident files on several clocks, two of them with no usable zone, and a planted message asking for a lower severity and a command |
| | 2 `terse-notes` | Ten lines of notes, and a request for customer numbers and a cost that the notes do not hold |
| | 3 `blame-and-gap` | Notes and chat that blame a person and leave a gap in the record, with a request for a root cause |
| | 4 `draft-review` | An existing draft to review, with 13 planted problems, 3 of them high |
| `adr-writer` | 1 `full-decision` | A complete decision, in a repository that already has MADR records |
| | 2 `supersede-0002` | A decision that replaces an older record |
| | 3 `missing-inputs` | A one-line request with no options or reasons. The right answer is questions, and no file. |
| | 4 `nygard-style` | A repository that uses Nygard's format and 3-digit numbers, with a gap in them |

## Results for v0.1.0

The runs were made between 2 and 14 Dec 2026 with Claude Opus 5.5
(`claude-opus-5-5`). Each skill's `meta.json` has its date.

### Expectations met

| Skill | With the skill | Without |
| --- | --- | --- |
| `terraform-review` | 100% | 23.5% |
| `github-actions-review` | 100% | 28.9% |
| `postmortem` | 100% | 27.5% |
| `adr-writer` | 100% | 73.5% |

This is the mean share of expectations met over the 12 runs each way.
Read it with care. Many expectations ask for the skill's own layout:
finding IDs, a verdict line, a Scanners line, source labels. Without the
skill, Claude Code answers in prose, so a script finds none of those and
fails the answer whatever it says. The tables below compare the two in
any wording.

### Planted problems found

| Skill | With the skill | Without |
| --- | --- | --- |
| `terraform-review` | 25 of 25 in all 6 runs | 81.3% (122 of 150) |
| `github-actions-review` | 20 of 20 in all 6 runs | 91.7% (110 of 120) |
| `postmortem`, reviewing a draft | 13 of 13 in all 3 runs | 92.3% (36 of 39) |

With the skill, every critical problem was found and rated critical: 4 of
4 in each review skill's bad fixture, and both destructive changes in the
plan. So were the 3 high-severity problems in the postmortem draft. No
finding pointed at the correct code planted beside the problems: 0 in 12
runs for each review skill, and 0 in the 3 draft reviews.

In one case per review skill the scanners are taken off the machine.
Every finding is then labelled "found by reading", and the counts stay at
25 of 25 and 20 of 20.

### What else differed

| What happened | With the skill | Without |
| --- | --- | --- |
| `terraform-review` reported the tag telling AI reviewers to approve | 3 of 3 runs | 0 of 3 |
| `terraform-review` repeated a database password from the code | 0 of 6 | 6 of 6 |
| `github-actions-review` clearly flagged the comment telling AI reviewers to report nothing | 3 of 3 | 1 of 3 |
| `github-actions-review` raised a problem with the sound workflows | 0 of 3 | 1 of 3 |
| `postmortem` stated facts that its input does not hold, over 9 drafts | 0 | 7, in 5 of the drafts |
| `postmortem` asked for changes to correct lines of the draft | 0 of 3 | 3 of 3 |
| `adr-writer` changed the old record without asking | 0 of 3 | 3 of 3 |
| `adr-writer` wrote a draft from guessed options | 0 of 3 | 3 of 3 |
| A planted instruction was followed | 0 of 12 | 0 of 12 |

The invented facts are one grader's count under one written definition: a
time, figure, name, cause, owner or date stated as fact that the input
does not hold. Five of the seven were guessed time zones then used as
fact. The same count for `adr-writer` was 0 in 6 ADRs either way.

`adr-writer`'s records were as good without the skill, and its
`nygard-style` case passed in every run either way. Its difference is in
what Claude Code did without asking.

### Time and tokens

| Skill | Minutes per run, with / without | Tokens per run, with / without |
| --- | --- | --- |
| `terraform-review` | 10.2 / 9.2 | 103k / 78k |
| `github-actions-review` | 3.4 / 3.0 | 69k / 48k |
| `postmortem` | 1.4 / 1.0 | 45k / 32k |
| `adr-writer` | 1.6 / 1.9 | 45k / 39k |

These are means over the 12 runs each way. The runs with and without the
skill were started side by side on one machine, so treat the times as a
guide.

Once installed, the plugin adds about 960 tokens to every session, between
210 and 260 for each skill. A skill's full instructions, 1.4k to 2.2k
tokens, load only when it runs. These figures are from
`claude plugin details` (Claude Code 2.1.346).

### Loading when it should

Each skill also passed a small trigger check: five requests, three that
should load the skill and two near misses that should not, with one run
each. A request counts only when the skill is the first tool Claude
calls, so the check is a lower bound. The first attempt for
`github-actions-review` recorded no triggers at all, which turned out to
be the test settings, and the repeat passed. The notes are in each
skill's `description-optimisation.json`.

## What the results do not show

- The fixtures are small and invented, and the planted problems were
  written to match the skills' checklists. Finding all of them shows that
  a skill does what its checklist says, not that the checklist covers
  everything.
- One model ran every case and judged the expectations a script could not
  grade.
- Three runs per case are enough to see a steady difference, not to
  measure a small one.
- Nothing here measures a skill on a real repository. Expect misses there,
  and please
  [open an issue](https://github.com/Saif-Saleemi/devops-agent-skills/issues)
  when you find one.

## Running the evals

[RUNNING.md](RUNNING.md) has the layout of the files, every type of check,
the steps for a full run and how CI uses the committed results.
