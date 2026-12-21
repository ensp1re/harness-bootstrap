---
name: harness-bootstrap
description: Turn a project idea, a written spec, or an existing repository into a working harness for coding agents - focused discovery scaled to uncertainty, a compact invariant-only project brief, optional ephemeral delta specs, a small task queue with real checks, an initialized walking skeleton, and a bundled runner that tracks tasks, verification evidence, reviews, session handoff, and delivery through pull requests with verified checks and explicit merge authorization. Use when someone wants to start a project with coding agents ("I have an idea for a website", "set up this repo so agents can build it", "bootstrap the harness"), define a large or unclear new feature for a repository that already has the harness, shrink bloated docs in an existing harness repo, rerun or upgrade an existing harness, or migrate a harness-bootstrap 1.x project. Not for implementing tasks that are already queued; the repository's AGENTS.md covers that.
---
# Harness Bootstrap

The result: a fresh agent session in the repository runs one command, learns what to do next, finishes one task end to end with proof, delivers it through a pull request with merge authorization kept separate, and leaves small, truthful state the next session can trust. Bootstrap ends with the project defined, the harness installed and delivered, a new project initialized, and the next tasks queued. Build product features only if the user asked for that as well.

A bootstrapped repository gets: `AGENTS.md` (short map plus the harness block, ≤ 80 lines / 4 KB), `docs/PROJECT.md` (product brief, scope, `INV-` invariants, `EXT-` external constraints, active `Q-` blockers, ≤ 150 lines / 8 KB), optional ephemeral `docs/changes/<slug>.md` for an active large feature (deleted in the last task), `docs/tasks/` (one file per task), `docs/config.json`, `scripts/check-docs.py`, and the runner `scripts/harness.py`. Details: [references/harness.md](references/harness.md).

`<skill>` below means the directory that contains this file.

## 1. Inspect

Run `python3 <skill>/scripts/bootstrap.py inspect <repo>`. Read the instruction files it lists (AGENTS.md, CLAUDE.md, CONTRIBUTING) and the README. Existing project rules win over this skill's defaults.

Pick the mode:
- **Idea**: no code and no spec. Focused discovery.
- **Spec**: the request or docs already define users, behavior, interface, and checkable results. Discovery tier 0.
- **Existing code**: the code is the truth about current behavior. Discover only the requested next work and what the code cannot tell.
- **Feature**: the harness is installed and the user asks for a large or unclear new feature. Run steps 2–4 for that feature only (writing an ephemeral `docs/changes/<slug>.md` if multi-task), queue the tasks as in step 5.6, then step 7. Do not commit the documents: `start` moves them to the branch of the first task. The feature's last task deletes the change file.
- **Rerun / Garden**: the harness or 1.x files are present, or `docs/` is bloated or drifted. Follow "Rerunning bootstrap", "Doc gardening", or "Migrating" in [references/harness.md](references/harness.md), then continue at step 4 for anything new.

If `python3` is missing, stop and report it as a blocker with the install command for the platform. Do not generate a runner in another language unless the user asks for one.

## 2. Discover

In Idea and Feature modes, and for Existing code when the requested work is not defined yet, read [references/discovery.md](references/discovery.md) and follow it. Skip it for Spec and Rerun unless the request changes what the product should do. It sets the research depth from uncertainty and stakes, the budget, when to stop, and when to ask the user. Ask at most 3 questions, once, each with a recommended default. The stack is your decision, written in the AGENTS.md Stack line, not a question.

## 3. Define (keep docs small and truthful)

Write `docs/PROJECT.md` from [the template](assets/templates/PROJECT.md.tmpl) (hard cap: ≤ 150 lines / 8 KB; no prose line over 240 chars). Fill in or delete every `<slot>` and delete empty sections: `scripts/check-docs.py` fails on leftover slots, oversized files, long single-line table rows, answered questions left in `Open questions`, and dead repo file paths.

Follow these anti-bloat and anti-hallucination rules:
- **Code, schemas, and tests are the behavioral spec.** Never write an `R-` Given/When/Then table in `PROJECT.md`, a `RESEARCH.md` citation dump, or prose mirrors of routes, types, SQL schemas, or design tokens (no `docs/api.md` or `docs/ENDPOINTS.md` copying `openapi.yaml`). Put a 1-line file pointer in `AGENTS.md` instead.
- **Keep only durable invariants in `PROJECT.md`.** `INV-` bullets hold non-obvious rules code or tests alone do not explain *why* (1–2 short lines each). `EXT-` bullets hold hard third-party limits, fees, legal rules, or pinned keys with a source URL and checked date. Research summaries and alternatives go in your bootstrap report, not checked into the repo forever.
- **Never invent unrequested requirements.** Do not fabricate personas, edge cases, or numeric thresholds the user did not ask for. Real unknowns become `Q-` bullets (at most 3), and are **deleted** as soon as they are answered.
- **Use ephemeral delta specs for large active features.** When a new feature spans 3+ tasks or has tricky boundaries, write `docs/changes/<slug>.md` from [the change template](assets/templates/CHANGE.md.tmpl) (Added / Modified / Removed, ≤ 80 lines), and **delete it in the feature's last task**, promoting only durable rules into `PROJECT.md` Invariants.
- **No decision log or gratuitous architecture doc.** The stack goes in `AGENTS.md`; why a change happened goes in its commit message and pull request. Write `docs/ARCHITECTURE.md` only for two or more deployable parts or trust boundaries the code does not show (≤ 200 lines / 12 KB).

## 4. Plan the queue

- One task is one observable behavior that a single session can finish, with 1–5 concrete acceptance lines stored **only** in the task (`--accept`) and `--ref` pointing to any governing `INV-`, `EXT-`, or `Q-` IDs. Once a task merges, its automated test is the permanent spec. Split anything bigger. Give it `--type` (feat, fix, refactor, docs, test, chore, ...); it names the task's branch and pull request.
- Give a task `--keep` entries for what must not change while it is built: file globs such as `public/*` (the runner fails `verify` when they change) or behaviors such as "the public response shape" (shown to the agent and the reviewer).
- Review follows the change, not the task: step 5 lists the paths where a wrong change is costly, and the runner requires an independent review when a task changes one. Use `--review` only when the user asks for a review of a task that touches none. Visual design and wording get a screenshot and the user's look, not a reviewer.
- New project: F001 is the walking skeleton. It scaffolds the chosen stack, adds one passing example of every check the project will use (for a web app: unit, build, and a browser smoke test), and a CI workflow that runs the required checks on pull requests. In a Node project it also installs husky so every clone gets the git hooks: `npm install --save-dev husky`, `npx husky init && rm .husky/pre-commit`, then `python3 scripts/harness.py hook install`. Step 6 builds F001.
- Existing code: if the current checks fail, F001 makes them pass before any feature.
- Order by dependency. Put code that tests the riskiest assumption early.
- Queue 3–8 tasks for the first release. Later ideas stay as 1-line bullets under `Out` in `PROJECT.md`, not in the queue. Behavior that already exists and works needs no task.

## 5. Install and configure

1. Run `python3 <skill>/scripts/bootstrap.py install <repo>`. Add `--claude` when the user works in Claude Code. On a repository that already has a harness or legacy files, run with `--dry-run` first. Report conflicts; never overwrite them.
2. Put the checks in `docs/config.json` (see "Checks" in [references/harness.md](references/harness.md)). Take commands from package scripts, Makefile, and CI. Required checks are the fast regression suite (including `docs` via `scripts/check-docs.py`). Give a check `"paths"` (globs of every file it reads, manifests and lockfiles included) when its result depends only on those files: `verify` then skips it for changes that touch none of them and does not run it again while they are unchanged. Leave `paths` off integration and environment-dependent checks. A task names a check with `--check` only when the required checks do not prove it; do not create a test per task. Web interfaces get a browser smoke test, unless project rules forbid the tooling: then use HTTP-level tests and note the gap in your report. Use dynamic ports for parallel browser fixtures. Mark a startup smoke check `"wrapup": true` so every session end proves the app still starts; `wrapup` runs nothing else. Mark the fast read-only checks (format check, lint, typecheck, docs) `"precommit": true`. CI installs the same dependencies and reads that same registry: on a pull request it runs `python3 scripts/harness.py check --since origin/<base>` (fetch the base branch first); on a push to the base branch it runs `python3 scripts/harness.py check`. Cache dependencies only, not integration-test outcomes. Use `cwd` and an explicit package script; missing scripts must fail.
3. Delivery: `install` writes `"delivery": {"mode": "pr", ...}`. Every finished task ships through a pull request; `done` waits for the owner to merge unless automatic merge was explicitly authorized (`delivery.autoMerge`: `"low-risk"` for tasks that need no review, `true` for all), and pushes to the base branch are blocked (see "Delivery" in [references/harness.md](references/harness.md)). Check `gh auth status --active`; a missing or logged-out `gh` is a delivery blocker to report. Recommend branch protection for the base branch in GitHub settings; changing it is the user's decision. Use `"mode": "local"` only when the user wants no pull requests. Ask the user once whether agents may commit, push and open pull requests without asking each time; record a yes as `"autoPublish": true`, so `status` tells every session. In the same question, offer `"autoMerge": "low-risk"`; it needs review paths (point 4).
4. Review paths: put in `"review": {"paths": [...]}` the globs where a wrong change is costly or cannot be undone by a revert: money movement, auth and permissions, secrets, migrations and data deletion, public API or SDK formats, input parsing at trust boundaries, CI and deploy config, `scripts/harness.py` and `docs/config.json`. Leave out everything else; line count is not a reason.
5. Above the harness block in `AGENTS.md`, fill in [the AGENTS template](assets/templates/AGENTS.md.tmpl) as a short map (≤ 60 lines / 4 KB). Keep only commands, stack, pointers to source/schemas/tests, and rules an agent would break without being told; delete the rest. In a monorepo, put package-specific rules in that package's own `AGENTS.md`. When `AGENTS.md` already exists, keep its rules and add only what is missing.
6. Queue the tasks: `python3 scripts/harness.py add "<behavior>" --type feat --accept "..." --after F00n --ref INV-n`, adding `--keep` and `--check` where step 4 and this step say. Never write the files in `docs/tasks/` by hand.

## 6. Deliver the harness and initialize

Commit and publish only within the user's authorization. Creating a repository and merging are separate actions; a request to open a PR does not authorize merge. Keep `autoMerge: false` unless the user authorizes automatic merge, for low-risk tasks or for all. Missing `origin`, `gh`, login or CI is a blocker, never permission to switch to local delivery. Use `"mode": "local"` only when the user chooses local delivery.

- **New project, or no GitHub remote yet, with repository creation and push authorized:**
  ```sh
  git init -b main                                      # only when there is no repository yet
  git add AGENTS.md docs scripts/harness.py scripts/check-docs.py .gitignore   # plus CLAUDE.md when created
  git commit -m "chore: add agent harness"
  HARNESS_BASE_PUSH=1 gh repo create <folder name> --private --source . --remote origin --push
  ```
  The repository is private, under the account `gh` uses, and named after the folder, unless the user chose another owner, name or visibility. If the name is taken, stop and ask which repository to use. When origin exists but is empty, push the same commit with `HARNESS_BASE_PUSH=1 git push -u origin main`. This push is the only direct push to the base branch.
- **Existing repository with an origin base branch:** deliver the harness through a pull request:
  ```sh
  git switch -c chore/agent-harness
  git add AGENTS.md docs scripts/harness.py scripts/check-docs.py .gitignore   # plus CLAUDE.md when created
  git commit -m "chore: add agent harness"
  git push -u origin chore/agent-harness
  gh pr create --base <base> --title "chore: add agent harness" --body "<what bootstrap set up>"
  gh pr checks --watch
  # Wait for the owner to merge, or merge only when explicitly authorized.
  ```
  Run `python3 scripts/harness.py check` and record the baseline. Queue fixes for unrelated failures. Confirm GitHub reports MERGED before continuing work that depends on the harness reaching the base branch.

A new project's F001 then runs through the task loop like every later task, following what `status` prints: `start F001` creates its branch, and `done F001 --proof ...` opens its pull request and waits for checks and an authorized merge.

If tools cannot be installed (no network, missing runtime), do not start F001: leave it ready and report why. Prove a new check by running its command directly. If blocked, preserve the actual task state and report the blocker. Do not reset evidence or weaken authorization just to finish bootstrap.

## 7. Validate and report

Run `python3 scripts/harness.py validate`, `python3 scripts/check-docs.py`, and `python3 scripts/harness.py wrapup --note "<what bootstrap set up; the next task>"`.

Report briefly:
- the mode and discovery tier, plus any research findings or alternatives that shaped scope (keep research prose here, not in `docs/`);
- questions asked, and the defaults in use;
- files created, updated, pruned, or in conflict;
- checks, the initialization or baseline result, and the wrapup result;
- delivery: the GitHub repository (created or existing, and its visibility), pull requests into which base branch, the harness pull request or first push, `gh` status, the git hooks, and whether branch protection is on;
- the queue and its next task;
- anything unverified or blocked.

Stop here unless the user also asked you to build. If they did, run `python3 scripts/harness.py status` and follow it.

## Rules that prevent known failures

- Never invent facts, requirements, check results, or links. Unknowns become `Q-` bullets (max 3), deleted once answered.
- One home for each kind of state: tasks, acceptance criteria, evidence and notes in `docs/tasks/` through the runner; durable invariants, external constraints, and open blockers in `docs/PROJECT.md` (≤ 8 KB); temporary feature deltas in `docs/changes/` (deleted in the last task); check and delivery settings in `docs/config.json`. Do not create plan, handoff, status, decision, research, or changelog documents; inside a task, `verify` refuses new ones.
- Never mirror code, OpenAPI/SQL schemas, types, or design tokens in Markdown; point to the source file instead.
- Never overwrite user content. Edit existing docs surgically, and delete stale or answered text rather than appending.
- After the harness commit, the base branch changes only through merged pull requests.
- Research subagents only for tier 3, on separate topics. One agent writes the docs and runs the harness.

Changing this skill: see [docs/evaluation.md](docs/evaluation.md).
