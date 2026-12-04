# Harness reference

Read this when choosing checks, rerunning bootstrap, migrating a 1.x project, or debugging the runner. The runner is `scripts/harness.py`, copied from `assets/harness.py` (Python 3.8+, standard library only). Commands print short text. Exit 0 means success, 1 means refused or checks failed, 2 means invalid input or unreadable state. `python3 scripts/harness.py -h` lists the commands.

## Files in a bootstrapped repository

| File | Written by | Purpose |
|---|---|---|
| `AGENTS.md` | project part: agent and user; block between the harness markers: `bootstrap.py install` | Loaded by the coding agent every session: short entry point, project rules, link to workflow |
| `docs/PROJECT.md` | agent and user | Users, scope, domain, R-/A-/Q- rows |
| `docs/RESEARCH.md` | agent, discovery tier 1+ | V- facts with sources, alternatives, what was not researched |
| `docs/ARCHITECTURE.md` | agent, only with 2+ deployable parts or boundaries the code does not make obvious | Components, data flow, ownership |
| `docs/tasks/F001.json` | runner only | One file per task from `start` on: state, must-not-change list, evidence, reviews, notes. Two branches never edit the same file |
| `docs/config.json` | agent | Checks, review paths, delivery settings, optional `fingerprintPaths` |
| `docs/install.json` | `bootstrap.py install` | Hashes of installed content, for safe reruns |
| `scripts/check-docs.py` | installer | Local Markdown links, file size, template slots left in AGENTS.md and PROJECT.md; included in new check registries |
| `docs/runs/` | runner, gitignored | Logs of checks that did not pass; `events.jsonl`, one line per command with its duration |

## Checks

```json
{"schemaVersion": 2, "checks": [
  {"id": "lint", "argv": ["npm", "run", "lint"], "required": true, "precommit": true},
  {"id": "unit", "argv": ["npm", "run", "test"], "required": true,
   "paths": ["src/*", "test/*", "package.json", "package-lock.json"]},
  {"id": "e2e", "argv": ["npx", "playwright", "test"], "timeoutSeconds": 600},
  {"id": "startup", "argv": ["node", "scripts/smoke.mjs"], "wrapup": true}
],
 "review": {"paths": ["src/billing/*", "migrations/*"]}}
```

- `python3 scripts/harness.py check` runs required checks locally and in CI; `check ID` runs selected checks without editing task state. No required checks is an error for `check`. `check --since REF` is for pull requests: it skips the required checks whose `paths` match no file changed since REF, and runs all of them when REF cannot be read. Keep one full `check` on every push to the base branch.
- `"taskLines": 400` (optional, top level): `verify` says so when a task changed more lines than that, and suggests a split. It refuses nothing.
- The installed docs check fails a Markdown file over 40,000 bytes and says to move one area into its own file.
- Prefer `cwd` plus `pnpm run e2e` over filters or optional or recursive commands. `validate` reports an invalid registry.
- `argv` runs without a shell. Use `["sh", "-c", "..."]` only for pipes or `&&`.
- `required: true` checks run on every verify and in CI; they catch regressions. Other checks run only for tasks that list them with `--check`.
- `paths` (file globs; `*` also matches `/`): a required check with `paths` runs in `verify` only when a file the task changed matches, and is not run again while the matching files and the config are as they were when it passed. List every file the check reads, manifests and lockfiles included. A check without `paths` always runs; keep it that way for integration and environment-dependent checks. `check` runs every required check; `check --since REF` skips the ones whose `paths` the change does not touch.
- `wrapup: true` checks run at session end, for example a startup smoke test. `wrapup` runs no other check.
- `precommit: true` checks run before every commit through the pre-commit hook. Use only fast checks that read files and do not change them (for example `prettier --check`, not `--write`).
- Optional: `cwd` (default `.`), `timeoutSeconds` (default 900). A timeout kills the check's whole process group. Do not cache integration or environment-dependent test outcomes.
- Take commands from the repository first (package scripts, Makefile, CI steps). A check whose tool is not installed yet fails with `missing-command`; the task that sets the tool up makes it pass.

| Stack | Typical checks |
|---|---|
| Web app on Node | `npm run lint`; `npx tsc --noEmit`; `npx vitest run`; `npm run build`; `npx playwright test` with `webServer` in the Playwright config, so each test starts and stops its own app on a dynamic port |
| Node service or library | `npm test` or `node --test`; an HTTP smoke test that listens on port 0 |
| Python | `ruff check .`; `mypy` when configured; `pytest -q` or `python -m unittest` |
| Go | `go vet ./...`; `go test ./...` (use `httptest` for HTTP) |
| Rust | `cargo clippy -- -D warnings`; `cargo test` |

A web project gets one browser smoke test in the walking skeleton; add browser tests only for flows where a break is costly. Keep traces or screenshots on failure (Playwright `trace: 'retain-on-failure'`); their paths appear in the check log. Write check failure messages that say what to fix, not only what broke.

## Evidence, must-not-change, and review

- `verify` records each check's result with hashes of the task, the config and the files. Any later edit makes the evidence stale, and `done` asks for `verify` again. A passing task is flagged only when its definition changes.
- `verify` also scans the lines the task added and refuses debug leftovers, comments that narrate the code or the change, silenced lint or skipped tests, a broad `except`/`catch` that ignores the error, more new tests than the task allows (a `fix` task: one; other types: one per acceptance line; `test` tasks: no limit), and new notes, plan, summary or decision documents.
- **Must-not-change.** Entries without spaces that contain `/`, `*` or `.` are file globs: `verify` fails when a matching path changed since `start`. Other entries are shown to the agent and the reviewer.
- **Review.** A task needs one when it changed a file on `review.paths`, or was added with `--review`. It covers the changed files on review paths (for a `--review` task that changed none, every changed file) and stays valid until one of them changes. The runner cannot prove the reviewer was independent: use a subagent or a new session that did not write the code.

## Delivery: branch, pull request, merge

`docs/config.json` may set `"delivery": {"mode": "pr", "base": "main", "merge": "squash", "checksWaitSeconds": 90}`. Without it, the runner requires pull-request delivery and an `origin` remote, into the default branch origin reports (else `main`). `"mode": "local"` keeps finished work local. In local mode the runner does not coordinate branches: two branches that each add a task give it the same id, so work on one branch. There a task that is blocked and started again counts every commit made since it first started as its own change, so its checks and review can cover more than it changed. `"autoPublish": true` records that agents may commit, push and open pull requests without asking each time; `status` prints it. Merging still needs `autoMerge`.

With pull requests:
- **`start`:** fetches origin. It refuses while the tree has uncommitted work, another task is active or verified in this working tree, a dependency is not merged, or `origin/<base>` has no `docs/config.json` yet (merge the harness first). A pending pull request of another task does not block it. It reconciles the local and fetched task queues against their common ancestor, preserving independent changes and refusing conflicts. Otherwise it creates `<type>/<id>-<words>` from `origin/<base>`, where the type comes from `add --type` (feat, fix, refactor, perf, docs, test, build, ci, chore). It also installs the git hooks (see "Git hooks").
- **`verify` and `done`:** refuse on any branch except the task's own.
- **`done`:** commits the passing state, pushes, opens the pull request (title from the first task commit's subject, body from the commit bodies and the checks that passed), waits at most `checksWaitSeconds` for checks, and counts the task merged only when GitHub says so. It merges only with explicitly authorized `autoMerge: true`. While anything is pending, it prints what to do and `done ID` continues.
- **No checks:** delivery stays pending. Skipped, cancelled, unknown and failed results fail delivery.
- **Another clone or worktree:** until the merge, a task's record lives on its branch. `status` lists task branches this working tree does not show: those checked out in another worktree as in progress there, the others with the command to switch to one. `start` refuses a task that already has a branch elsewhere.
- **Parallel work:** each worktree works on one task. Tasks wait in the repository's shared git folder until `start`, so every worktree sees the same queue and `git add -A` cannot take a queued task into another task's branch. Ids come from the tasks here, on origin's base branch and in branch names; a queued task whose number another clone used first is renumbered at `start`, with a note.
- **First push:** when origin has no base branch yet, `start` refuses and prints the one allowed direct push, `HARNESS_BASE_PUSH=1 git push -u origin <base>`, for the harness commit. Bootstrap makes that push, or creates the GitHub repository with `gh repo create --push`. Every task, the walking skeleton included, then goes through a pull request.
- **GitHub CLI:** `gh` must be installed and logged in. Without it, `done` pushes the branch and stops with the fix.

Limits:
- The hooks protect every clone when husky runs them, and otherwise only clones where `start` or `hook install` ran. `--no-verify` skips them. Turn on branch protection for the base branch in the GitHub settings to enforce the rule on the server.
- Merge state is read from `docs/tasks/` on `origin/<base>`.
- Tasks queued after the harness reached the base branch are local to this clone until they start. Tasks queued at bootstrap are committed with the harness.
- Late external check suites may appear after other checks pass. Require every mandatory suite in branch protection; the runner cannot infer which unreported external suites should exist.

## Git hooks

`start` and `reopen` install two hooks, and `hook install` does the same by hand:
- **pre-commit** runs the checks marked `"precommit": true` and stops the commit when one fails, printing the log tail.
- **pre-push** stops pushes to the base branch when delivery uses pull requests. `HARNESS_BASE_PUSH=1` allows the one direct push of the harness commit.

Where they go:
- **husky runs the hooks** (`core.hooksPath` is `.husky/_` or `.husky`): the runner adds `python3 scripts/harness.py hook pre-commit` to the end of `.husky/pre-commit` and `... hook pre-push` to the top of `.husky/pre-push`, keeping what is there. These files are committed, so every clone that runs `npm install` gets the hooks.
- **no hook manager:** small scripts in this clone's `.git/hooks/`. A hook there that the harness did not write is kept, and `start` prints the line to add to it.
- **another hook manager** in `core.hooksPath`: `start` prints the two lines to add to it.

The runner's delivery commit runs hooks too. Corrupt harness state fails hooks instead of silently disabling them.

## Session end and growth

- `wrapup --note "done / next"` runs the `wrapup: true` checks, the added-line scan on uncommitted work, and lists uncommitted work. The next `status` shows the result.
- Keep `docs/PROJECT.md` about the current state: replace rows that changed, and delete closed questions and wrong assumptions after updating what depended on them; git keeps the history. When it passes about 300 lines, move a whole area (for example one product domain) into `docs/<area>.md` and leave a one-line link in PROJECT.md.
- `docs/runs/` holds only logs of checks that did not pass and `events.jsonl`; both can be deleted at any time.

## Rerunning bootstrap

Run `python3 <skill>/scripts/bootstrap.py install ROOT` again, with `--dry-run` first on a repository you did not bootstrap. It updates `scripts/harness.py`, `scripts/check-docs.py` and the AGENTS.md block only when they are unchanged since the last install, and reports `conflict` otherwise. Existing registries are kept: add the docs check through normal configuration review if upgrading. It never changes existing task files, `docs/config.json`, or other user docs. Removed managed instructions stay removed across repeated installs. Malformed markers, unreadable files and symlink destinations are conflicts. Existing delivery settings and explicit authorization remain unchanged; do not infer `autoMerge` from old defaults.

## Migrating from harness-bootstrap 1.x

1. Run `install --dry-run`, then `install`, and merge the upgraded runner into the base branch before starting a task: `start` refuses while the base branch has the earlier runner. An old runner (`scripts/harness-runner.mjs`, `cmd/harness`) is reported, not deleted. A 1.x runner at `scripts/harness.py` shows as a conflict: move it aside and rerun.
2. A `docs/tasks.json` of version 1 or 2 is read as is. The first write turns it into one file per task under `docs/tasks/` and removes it; with pull requests that change reaches the base branch through the first task's pull request, so merge open task branches first, and merge that first pull request before starting a second task: `start` refuses until then. A task that another clone queued and never committed stays in that clone's old `docs/tasks.json`: after pulling the upgrade, queue it again with `add` and delete the old file. Verified tasks need `verify` again; passing tasks stay passing. Archived tasks in `docs/archive/ID.json` still satisfy dependencies.
3. Move decisions and next steps that are still true from `docs/handoff.json`, `docs/SESSION_HANDOFF.md` and `docs/PLAN.md` into R- or Q- rows or task notes, then delete those files. `status` reminds you while they exist.
4. RELIABILITY, SECURITY, TECH_DEBT and CHANGE documents are no longer generated. Keep the ones with real project rules and link them from AGENTS.md; open debt items become tasks.
5. Delete the old runner's instructions from AGENTS.md, keep your own project notes, and commit.
