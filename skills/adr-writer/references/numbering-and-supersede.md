# Numbering and superseding: edge cases

Read this when the ADR folder or its numbering is not the simple case of
one `docs/adr/` folder with `0001-*.md` style files, or when an old ADR has
to be superseded.

## Contents

- [Choosing the folder](#choosing-the-folder)
- [Working out the next number](#working-out-the-next-number)
- [Filenames](#filenames)
- [Repository templates and existing style](#repository-templates-and-existing-style)
- [Superseding an ADR](#superseding-an-adr)
- [Other status changes](#other-status-changes)

## Choosing the folder

Check in this order and stop at the first match:

1. A folder the user names.
2. `docs/adr/`
3. `docs/decisions/` (the MADR default)
4. Another folder that already holds numbered ADR files, such as `doc/adr/`
   (the adr-tools default) or `docs/architecture/decisions/`. A quick search
   for files named like `0001-*.md` finds these.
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

- Pattern: `NNNN-short-kebab-title.md`.
- Lowercase ASCII letters, digits and single hyphens. Drop punctuation and
  words such as "a", "the" and "of" where the title stays clear without
  them.
- About 3 to 8 words, phrased as the decision:
  `0004-use-s3-native-state-locking.md` rather than
  `0004-terraform-locking-discussion.md`.
- Never overwrite an existing file. If the name is taken, the number is
  wrong: recompute it.

## Repository templates and existing style

If the ADR folder contains its own template (for example `template.md` or
`adr-template.md`), use that template instead of the bundled one, because
the team chose it. Keep the bundled template's rules about not inventing
facts and about consequences.

If the existing ADRs use another style, such as Michael Nygard's sections
(Status, Context, Decision, Consequences), still use the MADR-style
template unless the user asks otherwise, and mention the difference in
your reply.

## Superseding an ADR

The new ADR records the link and the old ADR's status edit is only
proposed. Changing an accepted record is a decision for the team, and the
new ADR might itself still be under discussion.

### In the new ADR

Directly under the title:

```markdown
Supersedes [ADR-0002](0002-store-terraform-state-in-s3-with-dynamodb-locking.md).
```

The link is relative to the new file, so a file in the same folder is just
its filename. Also say in Context and Problem Statement what changed since
the old decision was made.

### Proposed edit to the old ADR (front matter style)

Show the change as a diff and ask the user to confirm it:

```diff
-status: accepted
+status: "superseded by ADR-0004"
```

Quote the new value, because YAML values that contain spaces and digits
are easier to read and safer when quoted. Leave the rest of the old record
as it is: it is history.

### Proposed edit to the old ADR (Nygard style)

When the status is a section rather than front matter:

```diff
 ## Status

-Accepted
+Superseded by [ADR-0004](0004-use-s3-native-state-locking.md)
```

### After the user confirms

Apply exactly the edit you proposed, then show the changed line. If the new
ADR is still `proposed`, recommend leaving the old status alone until the
new ADR is accepted.

## Other status changes

The same rule applies to any change to an existing ADR, such as marking it
`deprecated` or `rejected`: propose the edit, explain why, and apply it only
after the user confirms.
