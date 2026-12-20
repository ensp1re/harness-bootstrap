# Discovery: from an idea to a lean definition

Read this when the product is not defined yet: an empty repository, a request that is only an idea, or a change that breaks an earlier invariant. The output is a short `docs/PROJECT.md` (≤ 150 lines / 8 KB) and, only for a large multi-task feature, an ephemeral `docs/changes/<slug>.md` (≤ 80 lines, deleted once its tasks merge). Do **not** create `docs/RESEARCH.md`: report alternatives and background findings to the user in chat, and check into `docs/PROJECT.md` only hard external constraints (`EXT-`) an agent would otherwise get wrong.

## 1. Choose the tier

Use the highest tier whose trigger matches. Budgets are upper limits; stop early as soon as the open decisions are settled.

| Tier | Trigger (any one) | Budget |
|---|---|---|
| 0 Confirm | The request or existing docs already name the users, the behavior, the interface, and a checkable result | no searches |
| 1 Scan | Known kind of product, used by the requester or their own team; no other people's data, no money, no physical risk | 3 searches, 5 pages |
| 2 Map | Outside users; two or more roles; content posted by users; personal data; meeting in person | 8 searches, 12 pages, 2 rounds |
| 3 Deep | Money moves; health, children, legal or safety domain; regulator approval; or a core invariant failed | 20 searches, 30 pages; up to 2 researchers on separate topics, one writer |

## 2. Investigate only what changes code or scope

1. **Core job and smallest release.** Who uses it, the one job that must work end to end first, and what stays out of scope.
2. **External constraints.** APIs, rate limits, fees, protocols, hosting limits, or legal/safety rules that actually constrain the implementation. Prefer primary sources (official docs, specs, laws, pricing pages). Record only code-relevant constraints as `EXT-` bullets in `docs/PROJECT.md` with `[source](<url>)` and `(checked <YYYY-MM-DD>)`.
3. **Key failure modes.** What could lose data, lose money, or break trust. Turn each into a 1-line `INV-` invariant in `docs/PROJECT.md` (and add its path to `review.paths` in `docs/config.json`).
4. **Alternatives (mental check, not a repo file).** Check 2–3 existing products or workarounds to avoid obvious blind spots; mention anything that changed scope in your bootstrap summary, not as a permanent Markdown table.

## 3. Stop

- **Decision test.** Before each search, name the task, invariant, or technical choice it could change. If there is none, skip it.
- **Saturation.** Stop a topic as soon as 2 pages in a row add no new constraint or failure mode.
- **User-only facts.** If the answer depends on something only the user knows (domain, budget, jurisdiction, business model), write a short `Q-` bullet and stop searching.
- **No speculative requirements.** Never invent extra features, secondary personas, or fake numeric thresholds to fill a template.

## 4. Ask the user once

After the first broad round, ask at most 3 questions, in this priority: scope, then legal/privacy/safety, then UX, then technical. Each question gives 2–4 options, marks one as recommended, and states what changes. Ask before researching only when the idea could mean two different products. Do not ask about the stack unless the user has a constraint: choose it and write it in `AGENTS.md`.

If there is no answer, or you run unattended: a non-blocking question stays as a short `Q-` bullet with its default in use. A blocking question becomes a task `"Answer Q-n"` that you `block` with the reason, and dependent tasks list it in `--after`. Delete every `Q-` bullet the moment it is answered.

## 5. Turn findings into tasks and invariants

- **`docs/PROJECT.md`:** 2–3 sentence summary, short `In`/`Out` scope, concise `INV-` invariants (1–2 lines each), any hard `EXT-` constraints, and only unresolved `Q-` blockers. No Given/When/Then tables, no glossary tables, no historical assumptions log.
- **`docs/changes/<slug>.md` (optional):** Only when a feature spans 3+ tasks or changes several boundaries. List `Added` / `Modified` / `Removed` and `Non-goals` in ≤ 80 lines, then delete the file once its tasks merge.
- **Tasks (`docs/tasks/`):** Each task holds its own 1–5 concrete acceptance lines (`--accept`) and `--ref` to any `INV-`/`EXT-`/`Q-` IDs it relies on. Once implemented, automated tests become the permanent specification.
- **Stack:** Keep an existing stack. For a new project pick the most common, well-supported stack that meets the constraints, and write it in `AGENTS.md`.

## 6. Reopen or adjust

When a user changes scope or an `EXT-` constraint breaks (or is older than 6 months at release), edit or delete the affected `INV-`/`EXT-` bullet in `docs/PROJECT.md`, find affected tasks with `list`, and update them with `edit`, `reopen`, or `drop`. Research only the changed topic within one round of the tier's budget.

## 7. New features and mid-task questions

- **Large or unclear new feature** (Feature mode): run sections 1–5 for that feature only (choose the tier from the feature's own risk). Put temporary details in `docs/changes/<slug>.md`, queue tasks, and delete the change file when they merge.
- **Mid-task question:** one short round (at most 3 searches) is fine without leaving the task. A larger unknown or user-only decision becomes a `Q-` bullet or blocks the task.
