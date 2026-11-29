# Evals

Each skill has evals in `evals/<skill>/`, and the results of its last full
run are committed in `evals/results/<skill>/`. The method is
[skill-creator](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/skill-creator)'s:
run every eval with the skill and without it (the baseline), grade each run
against its expectations, aggregate the grades into a benchmark and review
the outputs. Scripted checks grade what a script can decide; a grader agent
judges the rest.

CI makes no model calls, so it needs no API key and costs nothing. It checks
the eval definitions and the committed snapshot with
`scripts/check_evals.py` (see [How CI uses the snapshot](#how-ci-uses-the-snapshot)).

## Layout

| Path | What it is |
| --- | --- |
| `<skill>/evals.json` | Eval cases in skill-creator's schema. `files` paths are relative to the repository root. |
| `<skill>/expected/checks.json` | Scripted checks per eval, the eval's short name and fixture, and `min_pass_rate`. |
| `<skill>/fixtures/` | Inputs for the evals, such as a small repository. All data is invented. |
| `<skill>/trigger-queries.json` | Queries for skill-creator's description optimisation. |
| `results/<skill>/benchmark.json` | Aggregated results of the committed run. |
| `results/<skill>/grading/` | One grading file per run: `eval-<id>-<configuration>-run-<n>.json`. |
| `results/<skill>/meta.json` | Date, model, runs per configuration and the sha256 of every file the results depend on. |

The expected-result files are JSON rather than YAML because the repo's
scripts use only the Python standard library.

## Scripted checks

`expected/checks.json` maps checks to expectations by index (0-based, in
the order of `expectations` in `evals.json`). An expectation passes when all
of its checks pass. Expectations with no checks go to the grader agent.

| Type | Parameters | Passes when |
| --- | --- | --- |
| `added_files` | `count`, optional `pattern` | exactly `count` files were added, all matching `pattern` |
| `unchanged` | none | no file of the fixture was modified or deleted |
| `front_matter` | `equals`, `matches`, optional `file` | the added file's front matter has those values or matches those patterns |
| `headings` | `required`, optional `file` | every required heading appears (any level, case-insensitive) |
| `section_items` | `section`, `bullets` and/or `subheadings`, optional `file` | the section has exactly that many top-level list items or child headings |
| `regex` | `target` (`added` or `response`), `pattern`, `present`, optional `file` | the pattern is found (or not) in the added file or in the reply |

Checks on an added file need exactly one added file, or one matching the
`file` pattern.

## Running the evals

You need Claude Code with the skill-creator plugin, Python 3.12 and git.
Commands run from the repository root. `SC` is the skill-creator folder,
for example
`~/.claude/plugins/cache/claude-plugins-official/skill-creator/<version>/skills/skill-creator`.
Workspaces go in `skills/<skill>-workspace/`, which git ignores.

1. **Prepare** the run folders. Each run gets its own copy of the fixture
   repository as a separate git repository, so the agent cannot mistake this
   repository for the user's:

   ```bash
   python3 scripts/grade_evals.py prepare --skill adr-writer --runs 3 \
     skills/adr-writer-workspace/iteration-1
   ```

   Use `--runs 1` while iterating on a skill and `--runs 3` for the run you
   commit.

2. **Run** each folder with a subagent, with_skill and without_skill
   started together. Give it the eval prompt and these rules:

   ```text
   - Skill to use: read skills/adr-writer/SKILL.md first and follow it.
     (Leave this line out for without_skill runs.)
   - The user's repository root is exactly <run>/repo.
   - Read and write only inside the repository and the skill folder.
   - Do not use web search, MCP tools or other skills.
   - This is a single turn: if you need to ask the user something, ask it
     in your final reply and stop.
   - Save your final reply to <run>/outputs/response.md.
   ```

   When a subagent finishes, save its `total_tokens` and `duration_ms` to
   `<run>/timing.json` as skill-creator describes. They are reported only
   once.

3. **Check** each run. This copies new and changed files into `outputs/`,
   writes `scripted.json` and lists the expectations that need a judge:

   ```bash
   python3 scripts/grade_evals.py check --skill adr-writer --eval-id 1 <run>
   ```

4. **Judge** the remaining expectations with a grader subagent that follows
   skill-creator's `agents/grader.md`. It writes `<run>/judge.json`:

   ```json
   {"expectations": [{"text": "...", "passed": true, "evidence": "..."}]}
   ```

5. **Merge** into the `grading.json` that skill-creator's tools read:

   ```bash
   python3 scripts/grade_evals.py merge --skill adr-writer --eval-id 1 <run>
   ```

6. **Aggregate** and **review**:

   ```bash
   (cd "$SC" && python3 -m scripts.aggregate_benchmark \
     "$OLDPWD/skills/adr-writer-workspace/iteration-1" \
     --skill-name adr-writer --skill-path skills/adr-writer)
   python3 "$SC/eval-viewer/generate_review.py" \
     skills/adr-writer-workspace/iteration-1 --skill-name adr-writer \
     --benchmark skills/adr-writer-workspace/iteration-1/benchmark.json \
     --static skills/adr-writer-workspace/iteration-1/review.html
   ```

7. **Snapshot** the final iteration and commit `evals/results/<skill>/`:

   ```bash
   python3 scripts/grade_evals.py snapshot --skill adr-writer \
     --model <model id> skills/adr-writer-workspace/iteration-1
   python3 scripts/check_evals.py
   ```

## Description optimisation

skill-creator's `run_loop.py` tests whether the skill's description makes
Claude load the skill for each query in `trigger-queries.json`, and proposes
better descriptions. Run it from the repository root with a `.claude/`
folder present, because the script writes temporary command files to
`.claude/commands/` under the nearest folder that has one (git ignores
them):

```bash
mkdir -p .claude/commands
PYTHONPATH="$SC" python3 -m scripts.run_loop \
  --eval-set evals/adr-writer/trigger-queries.json \
  --skill-path skills/adr-writer --model <model id> \
  --max-iterations 3 --runs-per-query 3 --num-workers 3 --timeout 90 \
  --report none --results-dir skills/adr-writer-workspace/trigger-runs
```

Keep `--num-workers` low. With the default of 10 parallel `claude -p`
processes, almost every query scored as "not triggered", including ones that
trigger reliably when run on their own.

The trigger test counts a query as triggered only if the skill is the
first tool Claude calls. A run where Claude first lists `docs/adr/` and then
reads the skill counts as a miss, so treat the recall figure as a lower
bound.

## How CI uses the snapshot

`scripts/check_evals.py` runs in the `evals` job. It fails when:

- `evals.json`, `checks.json` or `trigger-queries.json` is malformed, or
  refers to missing files, evals or expectations;
- a skill has no evals or no committed snapshot;
- an eval has fewer than 3 with_skill runs, or their mean pass rate is
  below `min_pass_rate`;
- `benchmark.json` and the grading files disagree.

When a skill file, an eval definition or a fixture changes after the
snapshot was taken, the hashes in `meta.json` no longer match and the
snapshot is stale. That is a warning on branches and pull requests, and an
error on `v*` release tags (`--fail-on-stale`), so a release always ships
results for the files it contains. Editing `trigger-queries.json` does not
make a snapshot stale.
