# Our features

Features we add on top of upstream Plane CE. Some replace features Plane only
ships in its paid editions.

They are built so upstream merges never conflict with them: our code lives in
files we own, and upstream files get only one-line hooks. See
[MERGE_FROM_UPSTREAM.md](./MERGE_FROM_UPSTREAM.md) for the sync process.

## Where things go

| What                                 | Where                                                            |
| ------------------------------------ | ---------------------------------------------------------------- |
| Models, migrations, tasks, endpoints | `apps/api/plane/features/` (Django app `features`)               |
| API tests                            | `apps/api/plane/tests/contract/features/`                        |
| Web components                       | `apps/web/components/features/`                                  |
| Web API client                       | `apps/web/services/features.service.ts`                          |
| UI strings                           | `packages/i18n/src/locales/<locale>/features.json`, every locale |

Rules:

- **Never add fields to upstream models.** Put per-project settings on
  `ProjectAutomationSettings` (one row per project, `features` app), or add a
  model of our own with a foreign key to upstream's.
- **Call upstream code; don't edit it.** For example, cycle auto-transfer calls
  upstream's `transfer_cycle_issues`.
- **Endpoints live under `.../features/...`** so they can't collide with a
  route upstream adds.
- **Every UI string goes in `features.json` for all 22 locales.** CI's
  `check:sync` fails if any locale is missing a key, and `check:hardcoded`
  fails on hardcoded user-facing strings.
- **New Python, TS and TSX files carry the header in `COPYRIGHT.txt`.** CI's
  Copy Right Check enforces it.

### Hooks in upstream files

These are the only upstream lines we change. An upstream merge may conflict
on them; keep ours alongside theirs.

| File                                                                                               | Hook                                                                         |
| -------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| `apps/api/plane/settings/common.py`                                                                | `"plane.features"` in `INSTALLED_APPS`                                       |
| `apps/api/plane/urls.py`                                                                           | `path("api/", include("plane.features.urls"))`                               |
| `apps/api/plane/celery.py`                                                                         | imports `FEATURES_BEAT_SCHEDULE` and merges it into `app.conf.beat_schedule` |
| `apps/api/migrations_lockfile.txt`                                                                 | the `features:` line, rewritten by `manage.py makemigrations`                |
| `packages/i18n/src/constants/namespaces.ts`                                                        | `"features"` in `NAMESPACES`                                                 |
| `apps/web/app/(all)/[workspaceSlug]/(settings)/settings/projects/[projectId]/automations/page.tsx` | renders `<CycleAutoTransferAutomation />`                                    |

New scheduled tasks go in `FEATURES_BEAT_SCHEDULE` in
`apps/api/plane/features/apps.py`, not in `celery.py`.

## Cycle auto-transfer

Replaces Plane's paid "Auto-transfer Cycle Work items". When a cycle ends,
its incomplete work items (backlog, unstarted and started states) move on
automatically.

**Turning it on:** Project settings → Automations → "Auto-transfer cycle
work items". Only project admins can change it; any project member can see
it. It is hidden when cycles are off for the project.

**Where items go:**

- **The next cycle** (default): the project's earliest cycle that hasn't
  ended yet. This uses upstream's own transfer, so the ended cycle keeps its
  progress snapshot and the activity log reads like a manual transfer. If
  there is no such cycle, items go to the default state instead.
- **The project's default state:** items leave the cycle and move to the
  project's default state (or a backlog state if none is set as default).

**When it runs:** the Celery beat task `features-cycle-auto-transfer` runs
hourly at :15 UTC, so a cycle is handled within an hour of its end date. Each
ended cycle is handled once. `CycleAutoTransfer` records it (target,
destination cycle, number of items moved), and its one-to-one link to the
cycle stops a second run, even when two workers overlap. Archived cycles and
projects are skipped.

Only cycles that end after auto-transfer was turned on are handled, so
turning it on doesn't sweep every cycle that has ever ended. Turning it off
and on again resets that point.

A transfer is all or nothing. If it fails (the next cycle has ended in the
meantime, or the project has no default or backlog state), nothing moves, no
record is written, and the next hourly run tries again.

**Activity:** the activity log credits the cycle's owner, falling back to the
project lead and then the project's creator.

**API:**

- `GET /api/workspaces/<slug>/projects/<project_id>/features/automation-settings/`
- `PATCH` with `{"cycle_auto_transfer": true, "cycle_auto_transfer_target": "next_cycle" | "default_state"}`

With no settings row, everything is off.
