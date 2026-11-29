---
name: adr-writer
description: Writes Architecture Decision Records (ADRs) in a MADR-style format and saves each one as the next numbered Markdown file in the repository (docs/adr/ or docs/decisions/). Use this skill whenever someone wants to record, write up or document a technical or architecture decision, create an ADR or decision record, compare options for a design choice in a durable doc, or replace or supersede an earlier ADR, even if they never say "ADR" (for example "write down why we picked X over Y"). It asks focused questions first when the options or decision drivers are missing.
license: MIT
---

# ADR writer

An Architecture Decision Record captures one decision: the problem, the
options the team weighed, the drivers that tipped the choice, and the
consequences. People read it months later to learn why the system looks the
way it does, so it has to record the decision the team actually made. A
polished ADR built on options or reasons nobody discussed is worse than no
ADR, because it looks authoritative.

Work through the four steps below in order.

## Step 1: Check the inputs, and ask if they are missing

You need these from the user (or from files they point you to):

1. **Context**: what situation forces a decision now.
2. **At least two options** that were considered. Keeping the current setup
   counts as an option when the user names it.
3. **Decision drivers**: the criteria used to choose, such as cost, team
   skills, compliance, latency or operational load.
4. **The chosen option**, or the one being proposed.

If any of 2, 3 or 4 is missing, or the context is too thin to write two
honest sentences about, do not write the ADR yet. Reply with focused
questions instead and stop there. No file and no draft in that turn:

- Ask at most 5 questions, numbered, each answerable in a sentence or two.
- Ask about the missing options and drivers first, then anything else.
- You may suggest likely candidates inside a question ("Did you also
  consider a managed queue such as Amazon SQS, or a broker you run
  yourselves?"). Suggestions help the user answer quickly; they are not
  facts about the decision.
- Say in one line that you will write the ADR once you have the answers.

Status, date, decision-makers, consulted and informed are optional. If the
status is not given, use `proposed`; use `accepted` only when the user says
the decision is made or accepted. Mention the default in your reply so the
user can correct it. Do not ask a question only to learn the status.

## Step 2: Find the ADR folder and the next number

1. From the repository root, look for `docs/adr/` first, then
   `docs/decisions/` (MADR's default). Use the first one that exists. If the
   user names a folder, use theirs.
2. If neither exists, look briefly for an existing folder of numbered ADR
   files elsewhere (for example `doc/adr/`, which adr-tools uses). If you
   find one, use it and say so. Otherwise create `docs/adr/` and start at
   `0001`.
3. The next number is the highest existing `NNNN-*.md` number plus one,
   zero-padded to 4 digits. Use the maximum, not a count of files, because
   numbers have gaps when records are deleted. Files that do not start with
   a number (`README.md`, `template.md`, `index.md`) are not ADRs.
4. The filename is `NNNN-short-kebab-title.md`: lowercase letters, digits
   and hyphens, about 3 to 8 words, phrased as the decision (for example
   `0004-use-managed-prometheus-for-metrics.md`). Never overwrite an
   existing file.

Edge cases such as both folders existing, 3-digit numbering or a repo-local
template are covered in
[references/numbering-and-supersede.md](references/numbering-and-supersede.md).
Read it when the folder or numbering is anything other than the simple case.

## Step 3: Write the ADR from the template

Start from [assets/adr-template.md](assets/adr-template.md). Fill in every
section and delete the HTML guidance comments and any placeholder you could
not fill.

- **Front matter**: `status` as decided in Step 1; `date` is today in
  `YYYY-MM-DD`. Fill `decision-makers`, `consulted` and `informed` only
  with the people, roles or teams the user named, and delete each line the
  user gave nothing for. Inventing names puts words in people's mouths.
- **Title**: a short phrase naming the problem and the chosen solution.
- **Context and Problem Statement**: two to four sentences from the user's
  input.
- **Decision Drivers**: one bullet per driver the user gave.
- **Considered Options**: one bullet per option. Use the same option names
  everywhere in the document so readers can follow them.
- **Decision Outcome**: `Chosen option: "<name>", because ...`, tying the
  reason to the drivers. Under it, **Consequences** has at least one
  `Good, because ...` and one `Bad, because ...` bullet, since every real
  decision has a cost. **Confirmation** says how the team will check that
  the decision is implemented and still holds. If the user gave no method,
  suggest a concrete one and label it as a suggestion.
- **Pros and Cons of the Options**: one subsection per option, with
  `Good, because ...`, `Neutral, because ...` and `Bad, because ...`
  bullets.
- **More Information**: related ADRs, follow-up work, assumptions the team
  still has to confirm, and when to revisit the decision.

Keep the record short enough to read in about five minutes. Two to four
bullets per option and per consequence list usually cover what matters.
Implementation detail such as migration steps or runbooks belongs in the
issue or pull request that does the work; at most, point to it under More
Information. A long ADR buries the reasoning it exists to preserve.

Stay close to what the user told you. Pros and cons may draw on
well-established properties of an option (a managed service removes
patching work, for example), but do not invent figures, measurements,
dates, names, prices or incidents. Where you had to assume something, say
so under More Information rather than stating it as fact.

Write the file, then reply briefly with:

- the path of the new file,
- a two- or three-line summary of the decision,
- any defaults or assumptions you used (such as status `proposed`),
- for a superseding ADR, the proposed status edit described below.

## Step 4: Superseding an earlier ADR

When the new decision replaces an existing ADR, or the user says it does:

1. Read the old ADR to confirm which record it is and how its status is
   written.
2. In the new ADR, keep the line under the title that reads
   `Supersedes [ADR-NNNN](NNNN-old-title.md).`, using a relative link to the
   old file. Mention the old ADR in Context as well.
3. **Do not edit the old ADR yourself.** Changing the status of an accepted
   record is the team's call, so propose the exact one-line change and ask
   the user to confirm it:

   ```diff
   -status: accepted
   +status: "superseded by ADR-0004"
   ```

   Apply it only after the user confirms, in a later turn. If the new ADR is
   only `proposed`, say that the old record should stay as it is until the
   new one is accepted.

If you notice that the new decision contradicts an accepted ADR the user did
not mention, point it out and ask whether the new ADR supersedes it. Still
write the new ADR, because the user's inputs are complete.

Old ADRs without front matter, for example a `## Status` section with
`Accepted` under it, need an equivalent edit in their own format. The
reference file has examples.
