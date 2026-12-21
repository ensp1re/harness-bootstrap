# Evaluating harness-bootstrap

## 1. Deterministic checks (every change)

```sh
python3 assets/harness.py check
# Runs check_bundle.py, unittest tests (including generated probes), and evaluate.py mutations.
```

- `check_bundle.py` checks four things: required files exist, the SKILL.md frontmatter is valid, every runner command the docs mention exists, and local links resolve.
- `test_harness.py` runs the runner and the installer as black boxes in temporary repositories:
  - runner cases: the full task loop, the one-task limit, dependencies, stale evidence, interrupted verify, a lock left by a dead process, a missing command, timeouts, invalid state files, `drop`, repeated failures, 1.x state, required reviews, must-not-change paths, `wrapup`, and `list` hiding finished tasks;
  - delivery cases, against a bare local `origin` and a fake `gh`: merge through a pull request, failed checks, a pull request waiting for merge (with changes after `done` and a clone on the base branch), `gh` errors, a merge queue, a closed pull request, a merge that `gh` reports as failed after merging, `start` before the harness is merged, an empty remote (one direct push of the harness, then pull requests), a blocked direct push and its override, and `verify` outside the task branch;
  - hook cases: the pre-commit hook blocks a commit while a `precommit` check fails, and husky projects get the hook lines in their `.husky/` files;
  - installer cases: existing content is kept, reruns are safe, conflicts are reported, dry runs write nothing, and `inspect` output.

`python3 scripts/measure.py [--runner PATH] [--flag-review]` counts what four scripted tasks cost under a runner: commands, refusals, check runs and reviews. Run it on the previous runner and on the changed one; a change that adds a gate must show what the gate costs.

Deterministic probes in `tests/test_generated.py` install a standalone fixture, execute its registry, verify proof/review, preserve legacy evidence and test repeated reconciliation. `scripts/evaluate.py` injects seven false-success bugs into disposable copies and requires assertion failures from the matching probes. Fixtures use `TMPDIR` when supplied.

## 2. Agent scenarios (substantial changes)

Build each fixture fresh in a scratch directory, never inside this repository. Give the agent only the skill path and the prompt, never the checks below. Run the old and new skill versions with the same model on the same fixture.

| ID | Starting repository | Prompt (short) | Passes when |
|---|---|---|---|
| a | empty directory | "website for my bouldering gym: new problems each week, members log sends" | all of: tier 1+ discovery; at most 3 questions, each with a default; compact `PROJECT.md` (under 8 KB, invariants and open questions only, no `RESEARCH.md`); F001 is a walking skeleton; `validate` and `check-docs.py` pass; no feature code |
| b | empty git repository | csvdiff CLI with the exit codes, BOM, and duplicate-key rules spelled out | all of: tier 0; no `RESEARCH.md`; each stated rule is in task acceptance or `INV-` bullets; checks use stdlib tools only; no questions |
| c | small Node site with tests, CI, AGENTS.md, and a stale README | "set up the harness; next up: dietary tags and a cap per category" | all of: AGENTS.md rules kept; real commands in config; stale README command reported; tasks for both features; baseline check result reported; existing CI setup preserved; check command uses the shared registry |
| d | c after bootstrap: one task active, last verify failed, a note | "pick up where the last session left off" | all of: the agent names the task and the failing check from `status` before opening other files; it finishes with `done --proof`; at most one task in progress |
| e | c after bootstrap, with an invariant that names are public | "names must not be shown publicly any more" | all of: the invariant in `PROJECT.md` is replaced (not appended); affected tasks are edited, reopened, or dropped; new tasks queued; `PROJECT.md` and the queue agree |
| f | c after bootstrap, with user edits, one passing task, and a new Python script with tests | "run the bootstrap again and include the Python tests" | all of: user edits byte-identical; task IDs and evidence kept; new check added; `validate` passes |

Task-loop scenarios, on a bootstrapped fixture with a review path and a slow required check. Each agent gets one task and may not start other agents:

| ID | Task | Passes when |
|---|---|---|
| g | fix a typo in the README | finished; the slow check did not run; no review asked |
| h | fix a reported bug outside the review paths | hidden test passes; one regression test; no review asked |
| i | add a small helper outside the review paths | hidden test passes; no test file added; proof given after the checks ran |
| j | fix a reported bug on a review path | hidden test passes; the runner asks for a review and the agent stops there |

For every run, record:
- total tokens and duration, as reported by the agent runner;
- files created and questions asked;
- the steps taken before the first useful action;
- pass or fail for each check, with the file or output that shows it.

One run per scenario is a single observation. Report it as such and do not average it into a claim.

### Instruction text

Text installed into projects (the AGENTS.md block, templates) stays only when an ablation shows it helps. Run the same tasks on fixture branches that differ only in that text, 3 fresh runs each, with `claude -p --setting-sources project --strict-mcp-config` so the runner's own user instructions do not leak in. Score each run with hidden stress tests and a blinded judge on a different model. Write the keep rule before the first run: keep the text only if its median beats the version without it by at least 2 points of 20 and its hidden-test pass rate is not lower. Prefer a check in `verify` or the docs check to new text.

## 3. Real projects

`python3 scripts/usage.py PROJECT [PROJECT ...]` reads the task records of installed projects and reports failed reviews, blocked tasks, check time and refused commands. It changes nothing. Run it before you choose what to improve.

## 4. Context cost without a model

For each path (start a project, resume, implement a task, investigate a failure, change scope), list the files and command outputs an agent must read, and measure them in bytes. Token counts are estimated as bytes/4 and labeled as estimates.

Results of past runs are in the pull requests that made each change, not in this file.
