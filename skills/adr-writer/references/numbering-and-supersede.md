# Numbering, style and superseding

Read this when the repository already has ADRs, when the ADR folder or its
numbering is not the simple case of one `docs/adr/` folder with
`0001-*.md` style files, or when an old ADR has to be superseded.

## Contents

- [Choosing the folder](#choosing-the-folder)
- [Working out the next number](#working-out-the-next-number)
- [Filenames](#filenames)
- [Matching the repository's style](#matching-the-repositorys-style)
- [Superseding an ADR](#superseding-an-adr)
- [Other status changes](#other-status-changes)

## Choosing the folder

Check in this order and stop at the first match:

1. A folder the user names.
2. `docs/adr/`
3. `docs/decisions/` (the MADR default)
4. Another folder that already holds numbered ADR files, such as `doc/adr/`
   (the adr-tools default) or `docs/architecture/decisions/`. A quick search
   for Markdown files whose names start with digits and a hyphen
   (`001-*.md`, `0001-*.md`) finds these.
5. None found: create `docs/adr/` and start at `0001`.

If both `docs/adr/` and `docs/decisions/` exist and hold ADRs, use
`docs/adr/` and tell the user that two folders exist, so they can decide
whether to merge them. Number within the chosen folder only.

## Working out the next number

- Consider only files whose name starts with digits followed by a hyphen,
  such as `0007-use-x.md`. Ignore `README.md`, `index.md`, `template.md`
  and other files without a leading number.
- Take the highest number and add one. Do not count files, because
  deleted or abandoned records leave gaps: with `0001`, `0002` and `0005`
  the next number is `0006`.
- Pad to 4 digits by default. If the existing files use a different width,
  such as `001-*.md`, keep that width so the files still sort correctly.
- If two files share a number (a merge accident), still use the highest
  number plus one, and mention the duplicate to the user.
- Look in subfolders only if the existing ADRs are already organised that
  way.

## Filenames

- Pattern: the one the existing ADRs use; with none,
  `NNNN-short-kebab-title.md`.
- Lowercase ASCII letters, digits and single hyphens. Drop punctuation and
  words such as "a", "the" and "of" where the title stays clear without
  them.
- About 3 to 8 words, phrased as the decision:
  `0004-use-s3-native-state-locking.md` rather than
  `0004-terraform-locking-discussion.md`.
- Never overwrite an existing file. If the name is taken, the number is
  wrong: recompute it.

## Matching the repository's style

A new ADR should look like its neighbours: people read the records side by
side, and tools such as adr-tools parse them. Choose the format in this
order:

1. **A template in the ADR folder** (for example `template.md`,
   `adr-template.md` or `0000-template.md`): use it, because the team chose
   it.
2. **The existing ADRs.** Read the latest one or two by number and copy:
   - the title line: `# Use X for Y` (MADR) or `# 7. Use X for Y` (Nygard,
     as adr-tools writes it);
   - how status and date are written: front matter (`status: accepted`,
     `date: 2026-03-10`), or a `Date: 2026-03-10` line under the title and
     a `## Status` section with `Accepted` under it;
   - the section headings, their order and their level;
   - the number width and the filename pattern.
3. **Neither**: the bundled MADR-style template.

Whatever the format, keep the rules from SKILL.md Step 3 that do not
depend on the template: do not invent facts, and give at least one good and
one bad consequence.

How to tell the two common styles apart:

| Sign | MADR | Nygard |
| --- | --- | --- |
| Front matter | `status`, `date`, often `decision-makers` | none |
| Title line | `# Use X for Y` | `# 7. Use X for Y` |
| Date | `date:` in front matter | `Date: YYYY-MM-DD` line under the title |
| Sections | Context and Problem Statement, Decision Drivers, Considered Options, Decision Outcome, Pros and Cons of the Options, More Information | Status, Context, Decision, Consequences |

A Nygard-style record looks like this:

```markdown
# 7. Short title naming the decision

Date: YYYY-MM-DD

## Status

Accepted

## Context

What forces a decision now, the options the team weighed, and the
drivers used to choose between them.

## Decision

We will use the chosen option, because of the drivers that decided it.

## Consequences

What gets easier and what gets harder, good and bad.
```

A Nygard-style record has no Considered Options or Pros and Cons section.
Name each option and each driver in Context, say in Decision why the
chosen option won over the others, and keep consequences good and bad. Do
not add MADR sections to a Nygard-style repository, or the reverse, unless
the user asks for them.

If the existing ADRs mix styles, follow the most recent ones and tell the
user. Either way, say in your reply which style you matched.

## Superseding an ADR

The new ADR records the link and the old ADR's status edit is only
proposed. Changing an accepted record is a decision for the team, and the
new ADR might itself still be under discussion.

### In the new ADR

Directly under the title:

```markdown
Supersedes [ADR-0002](0002-store-terraform-state-in-s3-with-dynamodb-locking.md).
```

In a Nygard-style record, put the link in the Status section, under the
status word, with the repository's own link text (adr-tools writes
`Supersedes [2. Old title](0002-old-title.md)`).

The link is relative to the new file, so a file in the same folder is just
its filename. Also say in Context and Problem Statement what changed since
the old decision was made.

### Proposed edit to the old ADR (front matter style)

Show the change as a diff and ask the user to confirm it:

```diff
-status: accepted
+status: "superseded by ADR-0004"
```

Quote the new value, as MADR's template does
(`status: "superseded by ADR-0123"`). A plain value parses too, but quoting
keeps the whole value if someone later adds a colon followed by a space (a
plain value then fails to parse) or a space followed by `#` (the rest is
then read as a comment and dropped). Leave the rest of the old record as it
is: it is history.

### Proposed edit to the old ADR (Nygard style)

When the status is a section rather than front matter:

```diff
 ## Status

-Accepted
+Superseded by [4. Use S3 native state locking](0004-use-s3-native-state-locking.md)
```

Use the link text and number width the repository's records already use:
in a repository with 3-digit numbers the link is
`[5. Title](005-title.md)`.

### After the user confirms

Apply exactly the edit you proposed, then show the changed line. If the new
ADR is only `proposed`, the old record stays as it is until the new one is
accepted: show the diff, but do not apply it before then.

## Other status changes

The same rule applies to any change to an existing ADR, such as marking it
`deprecated` or `rejected`: propose the edit, explain why, and apply it only
after the user confirms.
