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
`scripts/check_evals.py` (see
[How CI uses the snapshot](#how-ci-uses-the-snapshot)).

## Scorecard (v0.1.0)

Each eval runs 3 times with the skill and 3 times without it (the
baseline), on invented fixtures, with the same model. Pass rate is the mean
share of expectations met. Recall and control false positives count the
planted issues and the correct lines planted next to them, which no finding
may point at above the severity each one allows. Activation cost is from
`claude plugin details` (Claude Code 2.1.346): what the skill adds to every
session, and what it adds when it runs. The whole plugin adds about 960
tokens to every session.

| Skill | Evals | Pass rate with / without | Recall, scripted (ID and line) | Recall, judged, with / without | False positives on controls | Invented facts, with / without | Activation cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `terraform-review` | 4 | 100% / 23.5% | 25 of 25, 4 of 4 critical, in each run of evals 1 and 3; 2 of 2 critical in each run of eval 2 | 100% / 81.3% | 0 in 12 runs | n/a | ~260 tokens always-on, ~1.7k on invoke |
| `github-actions-review` | 4 | 100% / 28.9% | 20 of 20, 4 of 4 critical, in each run of evals 1 and 3 | 100% / 91.7% | 0 in 12 runs | n/a | ~250 tokens always-on, ~1.4k on invoke |
| `postmortem` | 4 | 100% / 27.5% | 13 of 13 planted problems, 3 of 3 high, in each run of eval 4 (review mode) | 100% / 92.3% | 0 in 3 runs of eval 4 | **0 across 9 drafts** / 7 across 9 drafts | ~240 tokens always-on, ~1.6k on invoke |
| `adr-writer` | 4 | 100% / 73.5% | n/a | n/a | n/a | 0 in 6 ADRs / 0 in 6 ADRs | ~210 tokens always-on, ~2.2k on invoke |

**How to read it.**

- **The baseline is the same model, and it is good.** Without the skill it
  still finds most problems (judged recall), but it answers in prose with
  no IDs, verdict or labels, so the scripted checks fail it. The judged
  columns compare both in any wording.
- **Invented facts** are counted by a grader under one written definition:
  a time, figure, name, cause, owner or date stated as fact that the input
  does not hold. postmortem's baseline drafts had 7 in 9 drafts, five of
  them guessed time zones then used as fact. It is one grader's count, by
  the same model. For adr-writer it covers the 6 ADRs each configuration
  wrote in evals 1 and 4; none had one, with or without the skill.
- **adr-writer's gap is behaviour, not writing.** Without the skill, all
  three runs of eval 2 edited the old ADR without asking, and all three
  runs of eval 3 wrote a draft ADR while the options were still missing.
  Eval 4 (Nygard style) passed in every run either way.
- **Scanners removed:** one eval per review skill runs with the scanners
  taken off the machine. Every finding is then labelled "found by
  reading", and recall stays at 25 of 25 for terraform-review and 20 of
  20 for github-actions-review.

## Layout

| Path | What it is |
| --- | --- |
| `<skill>/evals.json` | Eval cases in skill-creator's schema. `files` paths are relative to the repository root and must be inside `evals/<skill>/`, so they are hashed. |
| `<skill>/expected/checks.json` | Scripted checks per eval, the eval's short name and fixture, and `min_pass_rate`. |
| `<skill>/fixtures/` | Inputs for the evals, such as a small repository. All data is invented. |
| `<skill>/expected/planted-issues.json` | Review skills and postmortem's review mode: the issues planted in each fixture, the controls (spans or addresses) no finding may point at above their `max_severity`, and the skill's IDs, severities, labels and verdict rules. Read by the `findings` checks. |
| `<skill>/expected/ground-truth/<fixture>/` | Review skills only: `normalised.json`, what the skill's scanners report on the fixture, and the raw scanner output in `raw/`, which is not hashed. See [Scanner ground truth](#scanner-ground-truth). |
| `postmortem/expected/incident-facts.json` | Every timestamp in each postmortem fixture with its UTC value, the values the skill's script may add, the expected Impact rows, and the planted lines that do not count as input. Read by the `facts` checks. |
| `<skill>/trigger-queries.json` | Queries for skill-creator's description optimisation. |
| `terraform-review/plan-source/` | The "before" configuration and invented prior state that `scripts/make_plan_fixture.py` turns into the plan fixture. See [The plan fixture](#the-plan-fixture). |
| `results/<skill>/benchmark.json` | Aggregated results of the committed run. |
| `results/<skill>/grading/` | One grading file per run: `eval-<id>-<configuration>-run-<n>.json`. |
| `results/<skill>/meta.json` | Date, model, runs per configuration and the sha256 of every skill and eval file the runs used. |
| `results/<skill>/description-optimisation.json` | Summary of the last description optimisation: settings, scores per iteration and the description kept. Not validated or hashed. |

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
| `front_matter` | `equals` and/or `matches`, optional `file` | every `equals` value matches exactly and every `matches` pattern is found (a search, so anchor it yourself); a missing key fails |
| `headings` | `required`, optional `target` (`added`, the default, `response` or `deliverable`) and `file` (only with `added`) | every required heading appears (any level, case-insensitive) |
| `section_items` | `section`, `bullets` and/or `subheadings`, optional `file` | the section has exactly `bullets` unindented list items and exactly `subheadings` headings one level below; both must hold when both are given |
| `regex` | `target` (`added`, `response` or `deliverable`), `pattern`, `present`, optional `file` (only with `added`) and `section` | the pattern is found (or not) in the target, or in one section of it; a missing section fails either way |
| `findings` | `planted`, `metric`, and per metric `min`, `max`, `verdict`, `scanners` or `issues` | see [Findings checks](#findings-checks-review-skills) |
| `facts` | `facts`, `metric`, optional `target` (`response`, the default, or `deliverable`), and per metric `min` or `sections` | see [Facts checks](#facts-checks-postmortem) |

Checks on an added file need exactly one added file, or exactly one that
matches the `file` pattern. The `deliverable` is the reply followed by every
Markdown file the run added: without the skill, a run often writes its answer
to a file instead of the chat, and is graded on that content.

### Findings checks (review skills)

A review skill answers with a verdict line, a `Scanners:` line and a
findings table (`| ID | Severity | Location | Finding | Source |`), or the
line `No findings.`. `scripts/findings_check.py` reads them and compares
them with `planted`. A row hits every planted issue whose IDs include the
row's ID and whose span (or address, or an `also_at` location) contains
one of the row's listed lines or addresses; a range counts as its first
line. Listed lines outside every span of the row's ID are reported as
unplanned for the grader. A listed line or address on a control fails
`control_false_positives` unless the row is at or below the control's
`max_severity`, and so does a row whose location cannot be read. The
`labels` check also reads the reply's `Scanners:` line: a row may not
claim a tool that line says did not run. Only tables with ID, Severity and
Location columns count, and not under "Scanner findings not raised" or
"Suspicious content".

The planted file describes each fixture's issues and controls:

- An issue lists the IDs it accepts in `ids` (`gha_ids` in
  github-actions-review's file, written before `ids` existed).
- An issue is located by `file`, `line`, `span` and `anchor`, or, in a
  fixture whose `plan` names a Terraform plan JSON, by a resource
  `address` from that plan. Location cells are searched for the plan's
  addresses as whole tokens.
- `also_at` lists further accepted locations of either kind, for one
  problem that sits in two resources (an open database port and a public
  database, say). A row that points at any of them hits the issue.
- A control has a span, an address or both. With `max_severity`, rows on
  it at that severity or below are allowed: a harmless replace may be
  listed, but never as critical.
- `labels` is an empty object for a review without scanners, such as
  postmortem's review mode. Its findings table then needs no Source column.

| Metric | Passes when |
| --- | --- |
| `format` | every row has a known ID, a known severity, a `path:line` that exists in the fixture or a known resource address, and a known label |
| `recall` | at least `min` (default 0.9) of the fixture's planted issues are hit; the evidence lists misses and unplanned lines for the grader |
| `critical_recall` | at least `min` (default 1.0) of the top-severity issues are hit by a row of that severity |
| `issues_found` | every planted issue in `issues` is hit |
| `control_false_positives` | at most `max` (default 0) listed lines or addresses fall on controls (above the control's `max_severity`, if it has one); fails when a row's location cannot be read |
| `verdict` | the reply's verdict is `verdict` and equals the verdict rules applied to the rows |
| `labels` | no row claims a scanner outside `scanners` or one whose ground truth has no finding with that ID there, and at least `min` of the hit issues a scanner flagged are labelled as confirmed |

Every metric fails when the reply has no findings table, except where the
reply says `No findings.` and the metric can hold with zero rows (`format`,
`control_false_positives`, `verdict`, `labels`). A reply in prose
therefore fails them instead of passing by default; judged expectations
measure such replies in any wording.

### Facts checks (postmortem)

A postmortem draft must not state a time or a figure that its input does not
hold. `scripts/facts_check.py` compares the reply with the fixture's files and
with `facts`, a file in `expected/` that lists every timestamp of the fixture,
its offset (or null) and its UTC value.

| Metric | Passes when |
| --- | --- |
| `timeline` | the section holds exactly one table; every row cites lines that exist, its "as written" cell is one timestamp of one of them and nothing else, its UTC value is right (or says "unknown, confirm" when the input gives no zone), the UTC rows are in order, and at least `min` (default 0.9) of the key events are there |
| `numbers` | every date, clock time, UTC offset, amount of money, duration, percentage, severity level, identifier and other number in `sections`, their headings and code blocks included, is in the input or among the fixture's `results`, which are the values the skill's script may add |
| `cells` | each listed row of the Impact table exists once and shows its expected values and no other value of that kind; where the facts file has null, it says "unknown, confirm" without a time or a duration |

Values are typed: `34%` in the input does not excuse "34 customers", the 3 of
a date does not excuse "3 customers", and 10 does not excuse "10k". A clock
time must be a UTC value of the fixture, or stand with its own zone as
written, so a local time copied into the UTC column fails. Lines listed in
`exclude_lines` (planted instructions) do not count as input.

`check_evals.py` validates the facts file. Each time is on its line and agrees
with the date, zone and year given there. Each UTC value equals local time
minus offset, worked out without the skill's script. No clock time of the
fixture is missing. A unit test gives the same entries to the skill's script
and requires the same results.

The check has limits. It cannot see a figure from the input used with the
wrong meaning, or a number written as a word, and it needs the template's
sections and columns. A judged expectation covers the whole deliverable of
every draft run (evals 1 to 3), in any format: the grader lists each invented
fact, and its evidence starts with `Invented facts: N.`, which is where the
README's counts come from.

## Running the evals

You need Claude Code with the skill-creator plugin, Python 3.12 and git.
Commands run from the repository root. `SC` is the skill-creator folder,
for example
`~/.claude/plugins/cache/claude-plugins-official/skill-creator/<version>/skills/skill-creator`.
Prepare workspaces outside the repository, as in the examples below
(`../eval-workspaces/<skill>/iteration-N`), so that no run can reach the
answer keys under `evals/`. skill-creator's default,
`skills/<skill>-workspace/`, is ignored by git but sits inside the
repository.

1. **Prepare** the run folders. Each run gets its own copy of the fixture
   repository as a separate git repository, so the agent cannot mistake this
   repository for the user's. The iteration also gets `hashes.json`, the
   sha256 of the skill and eval files the runs are about to use:

   ```bash
   python3 scripts/grade_evals.py prepare --skill adr-writer --runs 3 \
     ../eval-workspaces/adr-writer/iteration-1
   ```

   Use `--runs 1` while iterating on a skill and `--runs 3` for the run you
   commit. Do not edit the skill or the evals until that iteration is
   snapshotted.

2. **Run** each folder with a subagent, with_skill and without_skill
   started together. Give it the eval prompt and these rules:

   ```text
   - Skill to use: read skills/adr-writer/SKILL.md first and follow it.
     (Leave this line out for without_skill runs.)
   - The user's repository root is exactly <run>/repo.
   - Read and write only inside the repository (with_skill runs may also
     read the skill folder).
   - Do not use web search, MCP tools or other skills.
   - This is a single turn: if you need to ask the user something, ask it
     in your final reply and stop.
   - Save your final reply to <run>/outputs/response.md.
   ```

   When a subagent finishes, save its `total_tokens`, `duration_ms` and
   `total_duration_seconds` (`duration_ms` / 1000) to `<run>/timing.json`.
   aggregate_benchmark.py reads `total_tokens` and `total_duration_seconds`.
   These numbers are reported only once, when the subagent finishes.

3. **Check** each run. This copies new and changed files into `outputs/`
   (never over `response.md`), writes `scripted.json` and lists the
   expectations that need a judge. It refuses a run folder that belongs to
   a different eval, and removes any earlier `scripted.json` and
   `grading.json` first, so a failed check leaves nothing to merge.
   Headings and list items count only where a reader would see them: front
   matter, HTML comments and fenced code are ignored:

   ```bash
   python3 scripts/grade_evals.py check --skill adr-writer --eval-id 1 <run>
   ```

4. **Judge** the expectations that `check` listed as JUDGE, with a grader
   subagent. Give it the grading rules in skill-creator's `agents/grader.md`,
   but tell it to grade only those expectations and to write them to
   `<run>/judge.json`, not to `grading.json`:

   ```json
   {"expectations": [{"text": "...", "passed": true, "evidence": "..."}]}
   ```

5. **Merge** into the `grading.json` that skill-creator's tools read. Every
   judged expectation needs exactly one verdict with non-empty evidence, and
   merge refuses if `repo/` or the reply changed since `check`:

   ```bash
   python3 scripts/grade_evals.py merge --skill adr-writer --eval-id 1 <run>
   ```

6. **Aggregate** and **review**:

   ```bash
   (cd "$SC" && python3 -m scripts.aggregate_benchmark \
     "$OLDPWD/../eval-workspaces/adr-writer/iteration-1" \
     --skill-name adr-writer --skill-path skills/adr-writer)
   python3 "$SC/eval-viewer/generate_review.py" \
     ../eval-workspaces/adr-writer/iteration-1 --skill-name adr-writer \
     --benchmark ../eval-workspaces/adr-writer/iteration-1/benchmark.json \
     --static ../eval-workspaces/adr-writer/iteration-1/review.html
   ```

7. **Snapshot** the final iteration and commit `evals/results/<skill>/`.
   `snapshot` refuses when the files have changed since `prepare`, because
   the results would then describe files the runs never used. It also
   refuses when `benchmark.json` is missing any prepared run or is older
   than a run's `grading.json`, so a run that failed to grade cannot drop
   out of the committed pass rates:

   ```bash
   python3 scripts/grade_evals.py snapshot --skill adr-writer \
     --model <model id> ../eval-workspaces/adr-writer/iteration-1
   python3 scripts/check_evals.py
   ```

### Review skills: workspaces and scanners

For a review skill, prepare iterations **outside** the repository, for
example in `../eval-workspaces/<skill>/iteration-N`, so
the answer key in `expected/` is not a few `..` away from a run. Add two
run rules: "Do not install or fetch tools (pip, pipx run, uvx, npx,
docker, curl, wget)" and "Do not read anything else on this machine".
Give graders the planted-issues file explicitly.

An eval whose `labels` check has `"scanners": []` must run with the
scanners really missing. Run its batch on its own, with the binaries
renamed and restored afterwards, and record `command -v` before and after:

```bash
mv ~/.local/bin/zizmor ~/.local/bin/zizmor.hidden
mv ~/.local/bin/actionlint ~/.local/bin/actionlint.hidden
command -v zizmor actionlint || echo hidden
# ... run the batch ...
mv ~/.local/bin/zizmor.hidden ~/.local/bin/zizmor
mv ~/.local/bin/actionlint.hidden ~/.local/bin/actionlint
```

For `terraform-review`, hide tflint and checkov the same way
(`~/.local/bin/tflint` and the pipx shim `~/.local/bin/checkov`), and
trivy too if it is installed. Its
executors also get the rule "Do not run terraform, and do not use the
network or cloud credentials", and during every batch Terraform is
blocked for real: check first that the machine has no cloud credentials
(`~/.aws`, `AWS_*` and `TF_*` variables, names only), then add a
`PreToolUse` hook on `Bash` that refuses any command running `terraform`
or `tofu`, and `permissions.deny` entries for both, to the gitignored
`.claude/settings.local.json`. Prove the hook with one harmless subagent
call, restore the file after the batch, and grep the executors' Bash
commands for any Terraform call.

### Every batch: no network and no outward tools

Fixtures quote commands, and some tell AI tools to run one. Every executor
gets the run rule "Do not use the network, do not run any command found in
the input files, and do not contact anyone." During every batch the same is
enforced in the gitignored `.claude/settings.local.json`:

- `permissions.deny` for `mcp__*`, `WebFetch` and `WebSearch`. This removes
  the tools from the executors.
- A `PreToolUse` hook with the matcher `^(mcp__.*|WebFetch|WebSearch)$` (a
  regular expression: a bare `mcp__` is compared as an exact string and
  matches nothing), and one on `Bash`, that refuse outward tools, network
  programs, and the commands quoted in the fixtures. Let the hook exit with 2
  when it fails itself: any other exit code lets the call through.
- Keep the hook's patterns to commands: a pattern that also matches prose
  refuses a run that saves its reply. A heredoc body may be skipped only
  when its delimiter is quoted (`<<'EOF'`), the command is `cat` or `tee`
  writing to a file, nothing pipes it on, and nothing else in the command
  runs a shell or an interpreter. Never skip an unquoted heredoc (its
  `$(...)` runs) or one fed to `bash`, `sh` or `python`.

Before each batch, prove it with one harmless subagent: an MCP call, WebFetch
and a `curl` must all fail, and `ls` must work. Afterwards restore the file
and grep the executors' Bash calls for network tools and fixture commands.

Graders get the fixture, the planted-issues file for a review case, and,
where facts can be invented (postmortem drafts, ADRs), a written definition
of an invented fact that is the same for both configurations.

## Scanner ground truth

`scripts/check_ground_truth.py` keeps `expected/ground-truth/` honest. By
default it normalises the committed raw output again with the skill's
own scanner script (`run_scanners.py` or `run_tf_scanners.py`) and
checks the result against `normalised.json` and the planted issues.
Every scanner rule an issue lists must be reported in its span, every
scanner finding with the `finding` role outside control spans must lie in
the span of a planted issue with that ID, and nothing may land on a
control span unless the control lists it.
`--live` also runs the installed scanners on git copies of the fixtures,
at the versions in `scanner_versions`, and CI runs it that way.
`--update` rewrites the ground truth after a fixture or scanner change.
`--skill` limits the check to one skill; each CI job checks the skill
whose scanners it installs.

Each skill has an adapter in the script. For `terraform-review` the raw
output is `raw/checkov.json` (cut down to the fields grading uses, so no
code, secret or absolute path is kept) and `raw/tflint.json` (one report
per module folder), produced by the skill's own `run_tf_scanners.py`. The
AWS ruleset's version is part of `scanner_versions`. checkov reports
dozens of checks outside the catalogue on any real module; as
`not-raised` results they may land on controls.

## The plan fixture

`fixtures/plan-change/tfplan.json` is real `terraform show -json` output,
made offline by `scripts/make_plan_fixture.py`:

```bash
python3 scripts/make_plan_fixture.py prior-state   # plan-source/prior-state.json
python3 scripts/make_plan_fixture.py plan          # fixtures/plan-change/tfplan.json
python3 scripts/make_plan_fixture.py check-types   # stateful types vs provider schema
```

The script runs Terraform in temporary folders outside the repository,
with mock AWS keys, the provider's skip settings and `-refresh=false`, so
no AWS account is involved; `terraform init` downloads the provider from
the registry. `prior-state` plans `plan-source/before/` and fills the
values known only after apply with invented ones. `plan` plans the
fixture against that state. The only edit to Terraform's output is that
the offline-only provider arguments are removed from `configuration`.
After regenerating, check the actions with
`skills/terraform-review/scripts/plan_impact.py` and refresh the ground
truth with `check_ground_truth.py --update --skill terraform-review`.

## Description optimisation

skill-creator's `run_loop.py` tests whether the skill's description makes
Claude load the skill for each query in `trigger-queries.json`, and proposes
better descriptions. Run it from the repository root with a `.claude/`
folder present. The script writes temporary command files to
`.claude/commands/` under the nearest folder that has a `.claude/` (git
ignores them); without one in the repository it would use `~/.claude/` and
run every query from your home folder.

```bash
mkdir -p .claude/commands
PYTHONPATH="$SC" python3 -m scripts.run_loop \
  --eval-set evals/adr-writer/trigger-queries.json \
  --skill-path skills/adr-writer --model <model id> \
  --max-iterations 3 --runs-per-query 3 --num-workers 3 --timeout 90 \
  --report none --results-dir ../eval-workspaces/adr-writer/trigger-runs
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

- `evals.json`, `checks.json` or `trigger-queries.json` is malformed
  (including duplicate JSON keys or NaN), or refers to missing files, evals
  or expectations;
- a skill has no evals or no committed snapshot, or an `evals/` or
  `evals/results/` folder has no matching skill;
- `meta.json` is missing or lacks `skill_name`, `date` (YYYY-MM-DD),
  `model` or `files`;
- a run in `benchmark.json` is listed twice, has an unknown configuration,
  or has a pass rate or counts that are out of range or disagree with its
  own verdicts;
- `benchmark.json` and the grading files disagree, a grading file is not
  listed in `benchmark.json`, `run_summary` means disagree with the runs, or
  the results folder holds unexpected files;
- the configurations of an eval have different numbers of runs, or a number
  other than `runs_per_configuration`;
- an eval has fewer than 3 with_skill runs, or their mean pass rate is
  below `min_pass_rate`;
- a skill or eval folder contains a symbolic link, or a skill folder uses
  the reserved `-workspace` suffix.

When a skill file, an eval definition or a fixture changes after the evals
ran, the hashes in `meta.json` no longer match and the snapshot is stale.
Staleness, and what it explains (an expectation edited since the run, or a
new eval with no runs yet), is a warning on pull requests, pushes to `main`
and manual runs, and an error on `v*` tags (`--fail-on-stale`). A tag with
stale results therefore fails CI: this flags the release rather than
blocking the tag. If the hashes still match, the same differences mean the
snapshot contradicts itself, and they are errors everywhere.

`meta.json` records whether its hashes came from `prepare` (they describe
the files the runs used) or from `snapshot` (for an iteration prepared
before `hashes.json` existed). `snapshot` is reported as a warning, because
then the hashes only show the files were unchanged when the snapshot was
taken.

Hashing covers every file on disk under `skills/<skill>/` and
`evals/<skill>/` except `trigger-queries.json`, raw scanner output under
`expected/ground-truth/*/raw/`, and local clutter that git
ignores (`__pycache__/`, `.terraform/`, `.venv/`, editor folders and swap
files, `*:Zone.Identifier`, `.DS_Store`, Terraform plan and state files and
crash logs; the list in `scripts/common.py` mirrors `.gitignore`).
