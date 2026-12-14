<!--
HOW TO USE
1. Replace the values in "Inputs" below (once).
2. Paste everything between BEGIN PROMPT and END PROMPT into a NEW OpenCode session, in the
   project where the model-validation skill is installed.
3. The agent does ONE milestone per session and records progress in
   docs/roadmap/PROGRESS.md inside the skill repo. When a milestone is done and you've
   merged it, open a new session and paste the SAME prompt again: it picks up the next one.
4. Milestone order: M0 versioning gate → M1 checks in code → M2 AWS account discovery →
   M3 validation profiles and router. (The headless runner and portal are deferred; see the end.)
-->

----- BEGIN PROMPT -----

# Model-validation skill roadmap: M0–M3

## Inputs
- Skill repository clone: `<<SKILL_REPO_PATH or "find it">>`
- Default branch of the skill repo: `<<main or "find it">>`

## 0. How to work through this document (read first, every session)

1. Open `docs/roadmap/PROGRESS.md` in the skill repo.
   - If it doesn't exist, create it from **Appendix A**, then work on **M0**.
   - Otherwise, work on the **first milestone whose status isn't `done`**. If a milestone is
     `in-progress`, continue it from where PROGRESS.md says it stopped.
2. Start by summarising, in at most 8 lines: the current state from PROGRESS.md, the milestone
   you're about to work on, and anything recorded as blocked or waiting on me. Then wait for my "go".
3. Every milestone follows the same cycle:
   **Discovery (read only) → STOP: proposal + questions → Build → Verify → Release (Appendix B)
   → update PROGRESS.md → STOP.**
   Each step marked **STOP** means: show me what's asked, then wait for my explicit approval.
4. **Never start the next milestone in the same session**, even if there's context left.
5. If the context is getting long in the middle of a milestone, write the exact state to
   PROGRESS.md (done, in progress, next step, open decisions) so a new session can continue.
6. Whenever the repo differs from what this document assumes, **the repo wins**. Adapt the
   design, and record the difference under "Deviations" in PROGRESS.md.

## 1. What already exists (check this during M0 discovery)

- **The skill:** SKILL.md describes a validation of a model run's scores and risk-group
  distributions and of its explanatory features (PSI, ±1 SE rules, investigation of
  deviations), ending in a report with a GO / NO GO for distribution. The deterministic steps
  are currently written **in prose** in SKILL.md.
- **The knowledge base, in the same repo:**
  - `registry/`: one yaml per model (tables, documentation links, development and deployment
    repos, etc.). Assessment history is **no longer** stored here.
  - `assessments/`: one file per assessment. This layout came from the completed "phase 7"
    migration, which moved history out of the registry yaml.
  - `playbooks/`: lessons that apply across models.
  - The folder names may differ: see `kb-sync/kb-sync.env` → `KB_DIRS`.
- **kb-sync** (`kb-sync/`): replaces the old `gh`-based hooks.
  - `kb_sync.py` has the commands `login | logout | pull | push | mark-complete | status | mirror`.
  - `hooks/kb-pull.sh` runs at session start and `hooks/kb-push.sh` after each turn.
  - Configuration is in `kb-sync.env`. Per-user state lives in `~/.config/mv-skill/` (token file,
    `status.json`, completion marker, lock). Tests are in `kb-sync/tests/`.
  - Only the knowledge-base folders are committed, with the `kb:` prefix. Nothing is committed
    until the skill runs `mark-complete`. The hooks do nothing unless the checkout is on the
    default branch. git runs over HTTPS with each user's token, stored through a repo-scoped
    credential helper.
- **The installer** copies or wires the skill into the OpenCode project structure, wires the
  hooks, offers `kb_sync.py login`, and runs `aws configure sso` when no cached AWS credentials
  are found.
- **Environment:** AWS SageMaker Studio; OpenCode with Claude through a Bedrock gateway. The
  `gh` CLI is blocked. Commits to `.github/workflows/` are blocked. Changes reach the default
  branch only through PRs (gitflow). AWS access is through SSO (usually only one account
  configured) or `sagemaker-execution-role`. Data is in Athena/Glue.

## 2. Hard rules (apply in every milestone)

1. **Credentials.**
   - Never ask for, accept, print or read GitHub tokens, passwords or AWS credentials.
   - Never run `kb_sync.py login` or `logout`, `gh`, any `git credential …` command,
     `aws configure sso`, or `aws sso login`. You may tell me the command so I run it myself.
   - Never read or print `~/.config/mv-skill/git-credentials`, `~/.aws/credentials`, or the
     contents of `~/.aws/sso/cache/`. Scripts you write may read the SSO cache internally
     (M2), but they must never print, log or return a token.
2. **Git.**
   - One branch per milestone: `feat/m<N>-<slug>`, created from the up-to-date default branch.
   - Commit on that branch.
   - Never push, open PRs, tag or merge: give me the commands and I'll run them.
   - Never touch `.github/workflows/`.
3. **Knowledge-base data.**
   - Never edit existing files under `assessments/`: they're historical records.
   - Change files under `registry/` or `playbooks/` only through a migration script that I've
     approved, and that is committed and has tests.
4. **AWS is read-only.**
   - Athena: `SELECT` only, always with partition filters. Before any query that could scan
     more than about 10 GB, show it to me with an estimate and wait.
   - Other services: only Describe/List/Get calls. No writes to any AWS resource, except S3
     paths I approve explicitly.
   - Never pull row-level customer data into the conversation. Aggregate in SQL.
5. **Dependencies.** Prefer the Python standard library and packages already installed (check
   in discovery). Ask before adding any new package, and say why it's needed.
6. **Config files.** Merge into them, never overwrite: SKILL.md, the installer, the OpenCode
   config, `kb-sync.env`. Keep a backup outside git before editing each one.
7. **The skill must keep working after every milestone.** Each milestone ends with a release
   through the versioning gate built in M0 (Appendix B).
8. **Tests.** Every script you write gets tests that run offline. The existing
   `kb-sync/tests` must keep passing.
9. **Reporting.** For every deviation from this document, state what you changed and why, in
   chat and in PROGRESS.md.

---

## M0: Versioning and upgrade gate

**Goal.** Every user runs a compatible version of the skill. Compatible updates install
themselves. Breaking updates need an explicit "yes": declining leaves the user in **read-only
mode** (the report is produced but nothing is published). Data in an old format can never
reach the shared knowledge base. The repo gets clear release conventions.

### M0.1 Discovery (read only), then STOP
Report:
1. How the installer puts the skill into OpenCode: **copy or symlink**, the destination paths,
   and whether the installed OpenCode version follows symlinks for skill files. Test that with a
   throwaway symlinked file in a temp folder, not the real skill.
2. Whether the pull hook can re-run the installer without prompts. Which installer steps are
   interactive?
3. Where a version number could already exist (SKILL.md frontmatter, README, tags:
   `git tag -l`), and the repo's commit history around the phase-7 migration.
4. Whether the phase-7 migration script is in the repo. Where it is and what it does.
5. Whether PyYAML is importable in the Python the hooks use (needed for the schema validator).
6. Every place in SKILL.md and the kb-sync code that reads or writes the knowledge base.

Propose: the first version number (e.g. `2.0.0`, given the phase-7 layout), the `kb_schema`
values (`1` = history inside the registry yaml, `2` = `assessments/` files), the install mode
(symlink, or copy with auto-reinstall), and your open questions.

Point out this consequence explicitly: with a symlink install, every successful pull is also an
upgrade, **breaking releases included**. `UPGRADE-REQUIRED` then only appears when the clone
can't move forward (a failed pull, local edits, a copy-mode install). Ask me whether that's
acceptable, or whether breaking releases should be held back until confirmed. Holding them
back would mean pinning the skill code to a release tag while still pulling the
knowledge-base data; outline how you'd do that, but don't build it unless I ask. **STOP.**

### M0.2 Build

**a) `compat.yaml` at the repo root**, changed only by releases:
```yaml
skill_version: 2.0.0        # semver of this release
kb_schema: 2                # knowledge-base layout version
min_skill_version: 2.0.0    # oldest installed version allowed to WRITE to the knowledge base
```
It's the single source of truth for the version. If SKILL.md frontmatter also carries a
version, the release checklist keeps the two in step.

**b) A record of the installed version.** The installer writes
`~/.config/mv-skill/installed.json`: `{version, commit, installed_at, install_mode, paths}`.
Prefer a **symlink** install if OpenCode supports it, so that every pull is also an upgrade.
Otherwise copy, and make the installer support
`--upgrade --non-interactive`: no prompts, idempotent, no credential steps.

**c) Version gate in `kb_sync.py pull`.** Steps after the git pull:
- If the pull changed anything under `kb-sync/`, **re-exec once** (`os.execv`), so the gate
  logic of the new code runs. Guard it with an environment flag so it can never loop.
- Read `compat.yaml` from `origin/<default>` and compare it with `installed.json`:
  - Same version → `OK`.
  - Installed version below `skill_version` but at least `min_skill_version` (a compatible
    update) → run the installer's upgrade path automatically → status
    **`UPDATED <from> → <to>`**.
  - Installed version below `min_skill_version` (a breaking update) → don't upgrade
    automatically → status **`UPGRADE-REQUIRED <from> → <to>`**.
  - `installed.json` missing (an install from before the gate) → treat it as a compatible
    update once and run the upgrade path. This lets existing users bootstrap automatically.
- The status line always shows the installed skill version.

**d) A new `kb_sync.py upgrade` command.** It runs the installer's
`--upgrade --non-interactive`, updates `installed.json`, and prints "Start a new OpenCode
session to load vX". It never prompts for credentials.

**e) Read-only mode.**
- `mark-complete` refuses while the status is `UPGRADE-REQUIRED`, and records `READ-ONLY`.
- `push` refuses to commit when the installed version is below `min_skill_version`. Check this
  before committing, and again after the fetch inside `sync()`. If the minimum went up in the
  meantime, keep the local commit, don't push, and set the status to `UPGRADE-REQUIRED`.

**f) Schema validator** (`kb-sync/schema/`), run by `push` before it commits.
- It checks changed files against the current `kb_schema`. For schema 2:
  - registry yaml files contain no assessment-history keys;
  - assessment files follow the path pattern and have the required fields. Derive both from
    the real files, and confirm them with me.
- On a violation: commit nothing, set the status to `INVALID-KB-CHANGES`, and list the files and
  the reasons.
- If PyYAML isn't available, check paths only, and say so in the status.

**g) Migration runner** (`migrations/NNN_<slug>.py`).
- Each migration exposes `applies(repo, paths) -> bool` and `migrate(repo, paths) -> list[changed]`.
- `push` runs pending migrations on **local, uncommitted** old-format changes before
  validating, so a straggler's work is converted rather than lost.
- Turn the phase-7 logic into `migrations/002_split_history.py`, so that an analysis written
  by an old client after the upgrade gets converted automatically.
- Applied migrations are recorded in the commit trailer `Migration:`.

**h) Commit trailers.** `kb_sync` adds `Skill-Version: <installed>` and
`KB-Schema: <n>` to every commit it makes.

**i) SKILL.md.** Extend the existing "Knowledge-base sync check" section:
- `UPDATED` → mention it in the report header.
- `UPGRADE-REQUIRED` → ask me: *"This skill is vA; the shared knowledge base now needs vB
  (see CHANGELOG). Upgrade now?"*
  - Yes → run `kb_sync.py upgrade`, then tell me to start a new session.
  - No → continue in **read-only mode**: the report starts with the banner
    `READ-ONLY: produced with skill vA (minimum vB); not published`, and `mark-complete` must
    not be run.
- `INVALID-KB-CHANGES` → show the list and don't continue publishing.

**j) Release conventions.**
- `CHANGELOG.md` in "Keep a Changelog" format, with an **"Upgrade notes"** subsection for every
  major version: data changes, migrations, the new `min_skill_version`.
- `CONTRIBUTING.md` (or a "Releasing" section in the README) that documents:
  - semver rules: patch = fix; minor = compatible; **major = `min_skill_version` raised or
    `kb_schema` changed**;
  - Conventional Commits (`feat!:` / `BREAKING CHANGE:`), plus the trailers `KB-Schema:` and
    `Migration:`;
  - annotated tags `vX.Y.Z` on default-branch merges;
  - the **expand / contract** rule: every data-layout change ships in two releases. First, read
    both formats and write the new one. Then, once everyone has the first release, raise
    `min_skill_version` and drop the old reader.
- Add a backfill entry to the CHANGELOG for the phase-7 change, described as `kb_schema` 1 → 2.

### M0.3 Verify
- Extend `kb-sync/tests` with two-clone scenarios:
  - compatible auto-upgrade;
  - breaking → `UPGRADE-REQUIRED`;
  - `push` blocked below the minimum, with the commit kept locally;
  - `mark-complete` refused in read-only mode;
  - a straggler's old-format change converted by migration 002;
  - a validator violation → nothing committed;
  - trailers present;
  - `installed.json` missing → bootstrap;
  - re-exec after a self-update.
- Test the installer's `--upgrade --non-interactive` in a throwaway clone.
- Run every test, then `kb_sync.py status`. Show the results.

### M0.4 Release
Follow Appendix B. In the hand-over, tell me what users need to do. In principle nothing: the
next pull updates kb-sync, re-execs, and bootstraps `installed.json`. Flag any case where that
won't hold.

---

## M1: Deterministic checks in code

**Goal.** Every deterministic step of the validation runs as tested Python and SQL and
produces a versioned `results.json` with a **provisional verdict**. The LLM then concentrates
on investigation, applying playbooks, interpretation and writing.

### M1.1 Discovery (read only), then STOP
1. **An inventory of the deterministic steps in SKILL.md.** One row per step:
   - step / metric (PSI on scores, PSI per risk group, ±1 SE rule, feature distribution
     checks, volumes, missing values, anything else);
   - the exact current wording (quote it);
   - inputs (tables and columns from the registry, the comparison period / baseline definition);
   - the formula and its details (binning, handling of empty bins / epsilon, weighting);
   - thresholds and the GO / WARN / NO GO consequence.

   List every **ambiguity** in the prose as a question for me. The code will make each one
   explicit.
2. How the skill runs Athena queries today (CLI, boto3, awswrangler, pyathena?), and which
   Python packages exist (pandas, numpy, matplotlib, …).
3. Which past assessments in `assessments/` contain enough recorded numbers to use for a
   **parity test**. Propose at least 5, covering different models and at least one NO GO.

Propose the package layout and the `results.json` contract below, adapted to what you found.
**STOP.**

### M1.2 Build
- **Package `checks/`** at the repo root (or the name we agree):
  - `checks/metrics.py`: pure, documented functions (`psi`, `csi`, `se_band_check`, …). No I/O.
  - `checks/queries/*.sql`: SQL templates whose parameters come from the registry. Aggregation
    happens in Athena; return only binned or aggregated results.
  - `checks/rules.py` + `checks/defaults.yaml`: verdict rules as data (rule id, metric,
    thresholds, severity). Optional per-model overrides go under a `checks:` key in the model's
    registry yaml. That's an **optional** key, so it's a compatible change: document it and
    don't bump `kb_schema`.
  - `checks/run.py --model <id> --ref-date <YYYY-MM-DD> --out <dir> [--profile <aws profile>]`:
    a non-interactive CLI. Every input comes from arguments or the registry, nothing from prompts.
  - `checks/charts.py`: charts written as files, which the report references.
- **The `results.json` contract**, documented in `checks/schema/results.schema.json`:
  - `results_schema_version`, `skill_version`, `git_commit`, `generated_at`;
  - inputs (model, ref date, baseline definition, tables, Athena `QueryExecutionId`s for audit);
  - `metrics` (by metric, segment and feature);
  - `rules` (id, value, threshold, outcome pass | warn | fail);
  - `provisional_verdict` (GO | GO-WITH-WARNINGS | NO-GO) with the rule ids behind it;
  - `coverage`: what couldn't be computed and why (M2 fills in the access details).

  Keep this contract stable: M3 and a later headless runner will build on it.
- **SKILL.md changes:**
  - Replace the prose for each deterministic step with: "Run `checks/run.py …`, then read
    `results.json`."
  - Every number in the report must be **quoted from `results.json`**, never computed by the LLM.
  - Keep, and improve where needed, the prose about investigation, applying playbooks and
    interpretation.
  - The verdict policy: the rules produce the provisional verdict. The LLM may make it
    stricter, with a stated reason. Only a person can turn a rule-based NO-GO into a GO, and the
    report then records an "Override" section with who and why. The final sign-off stays on the
    existing approval platform.

### M1.3 Verify, then STOP before switching SKILL.md over
- Unit tests with hand-computed values for every metric, plus edge cases (empty bins, a
  category missing on one side, a single bin, zero volume).
- **Parity test:** re-run `checks/run.py` for the assessments I chose, and produce a table of
  recorded number vs recomputed number vs verdict. Explain every difference: a code bug, an
  ambiguity in the old prose (state which interpretation you chose), or data that has changed
  since.
- Show me the parity table. **STOP** until I approve. Only then switch SKILL.md over.

### M1.4 Release
Appendix B. Propose minor or major, depending on whether anything forces `min_skill_version` up.

---

## M2: Discovering AWS accounts and roles through SSO

**Goal.** From one SSO login, know every account and role the user can use, generate the AWS
profiles, map each resource the skill needs to its account, use the right identity for each
one, and give every gap a specific fix in the report.

### M2.1 Discovery (read only), then STOP
1. `aws --version` (v2 required), and whether `aws sso login --use-device-code` is supported.
2. The structure of `~/.aws/config`: legacy per-profile `sso_start_url`, or an `[sso-session]`
   block? Report the SSO start URL and region **without any tokens**, and the profile the skill
   uses today.
3. How the skill and the installer choose an AWS profile today.
4. Which registry fields already identify AWS resources per model (Athena/Glue tables, S3
   locations, Glue jobs, Step Functions, log groups), and which of them carry account IDs
   (ARNs do; S3 bucket names don't).
5. Whether the default credentials (`sagemaker-execution-role`) can already reach other
   accounts: run a harmless `sts get-caller-identity`, plus Describe calls on 2–3 known
   resources.

Propose the design below, adapted to what you found. **STOP.**

### M2.2 Build
- **`aws-access/discover.py`:**
  - Finds the newest valid SSO access token for the configured start URL in
    `~/.aws/sso/cache/`. It reads the token **internally only**, never printing, logging or
    returning it.
  - Lists accounts and roles: `aws sso list-accounts` / `list-account-roles`, or the boto3
    `sso` client.
  - Writes the profiles into `~/.aws/config` **inside a managed block only**
    (`# BEGIN mv-skill managed profiles` … `# END …`), making a backup first, and never
    changing anything outside the block. The block contains an `[sso-session mv-skill]`
    (start URL + region, scope `sso:account:access`), unless an existing `sso-session` can be
    reused, plus one profile per account and role, named `mv-<account_id>-<role>`.
  - Writes `~/.config/mv-skill/aws-access.json`: accounts (id, name), roles, profile names,
    `discovered_at`, `token_expires_at`.
  - If the token is missing or expired, it prints the exact command for me to run myself
    (`aws sso login --sso-session <name> --use-device-code`) and exits cleanly.
- **Registry: a `resources:` list per model**, an optional key (compatible change). Each entry:
  `type` (athena-table | glue-table | s3-location | glue-job | step-function | log-group | …),
  `arn` or `name`, `account_id`, `region`, `purpose` (source | scoring | logs | …), `owner_team`,
  `access_request` (link or instructions).
  - Fill it in for existing models through an approved migration: account IDs taken from ARNs;
    for the rest, ask me.
  - Extend new-model onboarding in SKILL.md to collect these fields.
- **`aws-access/check.py --model <id>`, the access matrix.** For each resource it tries the
  identities in order: the default credentials (execution role), then the matching SSO
  profile(s), each with a cheap read-only test call (`glue get-table`,
  `states describe-state-machine`, `logs describe-log-groups --log-group-name-prefix`,
  `s3api head-bucket`, …). Outcome per resource:
  - `ok (identity used)`
  - `login-needed` (assigned, token expired)
  - `not-assigned` (no role in that account)
  - `denied` (a role exists but lacks permission)
  - `unknown-account`

  It writes JSON, which `checks/run.py` puts into `results.json.coverage` and which tells it
  the profile to use for each resource.
- **The report's "Coverage" section** (SKILL.md and the report template): what wasn't checked,
  and the exact fix for each item, using `owner_team` and `access_request` for `not-assigned`.
- **The installer and the pull hook:**
  - the installer runs `discover.py` after SSO is set up;
  - the pull hook refreshes discovery at most once a day, only when the token is valid, and
    never prompts.
- **`sagemaker-execution-role` is the first identity tried.** Record which identity worked for
  each resource, so that the permission list for a future dedicated skill role can be built
  from it. Write that list to `docs/roadmap/role-permissions.md`.

### M2.3 Verify
- Offline tests with recorded or fake `aws sso` responses:
  - the managed block is written idempotently, and content outside it is left byte-for-byte as it was;
  - an expired token is handled;
  - every access-matrix outcome is produced;
  - no token value ever appears in stdout, logs or JSON. Add a test that greps for it.
- A live run of `discover.py` and `check.py` for 2 models. Show the matrix, with no secrets.

### M2.4 Release
Appendix B.

---

## M3: Validation profiles and the router

**Goal.** Go from "model output tables" to **classes of tables**, each with its own match rules,
checks, verdict policy and report template. Classes inherit from `_base`, so adding a class
means overriding only what differs. Start with two classes: `model-output` (today's behaviour,
unchanged) and `feature-table` (the source tables of our credit risk models).

### M3.1 Discovery (read only), then STOP
1. Split the M1 code and SKILL.md into what's specific to model output and what's generic.
2. Ask me which Glue databases or tables are the feature sources for our credit risk models.
   Then sample their **metadata only** (Glue table parameters, naming, columns, partitioning)
   to find rules that identify them.
3. Check whether AWS Glue Data Quality is reachable through read-only APIs, without creating
   any ruleset. Report it as an option for later.
4. Look at how the registry and `assessments/` would hold entities that aren't models:
   `registry/` holding both kinds with an `entity_type`, or a separate folder? Propose one.

Propose the profile schema, the merge rules, the router logic, and the first `feature-table`
check suite. **STOP.**

### M3.2 Build
- **`profiles/`:**
  ```
  profiles/_base/profile.yaml     defaults: generic checks, verdict policy, report sections
  profiles/_base/report.md.j2
  profiles/model-output/profile.yaml   extends: _base  (behaviour identical to M1)
  profiles/feature-table/profile.yaml  extends: _base
  ```
  The `profile.yaml` schema (document it in `profiles/README.md`): `name`, `extends`,
  `priority`, `match` (rules), `checks` (check ids from the library, with parameters),
  `verdict` (how rule outcomes map to GO / GO-WITH-WARNINGS / NO-GO), `report` (template,
  sections), `investigation_hints` (prose for the LLM).
  - Merge rules: maps deep-merge; lists merge by `id`; `remove: [ids]` drops inherited items.
- **The check library**, extending `checks/`, adds generic checks:
  - freshness (latest partition vs expected cadence);
  - volume vs history (bands from the history, ±k SE or %);
  - schema drift vs the last validated run (Glue table versions);
  - null-rate drift;
  - key uniqueness;
  - drift per column (PSI for numeric and categorical columns);
  - simple business rules (ranges, allowed values) declared in the profile or registry.
- **The router, `checks/route.py --table <db.table>`**, deterministic:
  1. an explicit `profile:` in the registry wins;
  2. otherwise the match rules, by `priority`. Two matches at the same priority → ask me;
  3. no match → the LLM proposes a class with its reasons, I confirm, and the choice is saved
     to the registry so the question is never asked twice.
- **Running by profile:** `checks/run.py` takes `--entity`/`--table`, resolves the profile,
  runs its checks and writes `results.json` with a new `profile` field.
  - Bump `results_schema_version` and keep the old fields: expand, not contract.
- **Reports from templates:** the code renders each profile's template from `results.json`.
  The LLM fills only the sections marked as narrative. That keeps the format stable.
- **Lineage:**
  - Each model's registry entry gets an optional `upstream:` list of feature tables.
  - When a model is validated, the report shows the latest verdict of each upstream table.
  - A failing feature table flags its dependent models in its own report.
- **SKILL.md:**
  - The first step becomes routing.
  - The flow is described per profile.
  - Onboarding asks for the profile when the router can't decide.
- **Optional, propose only:** exporting a profile's checks as Glue Data Quality DQDL rules, so
  data producers can run the same checks in their own pipelines.

### M3.3 Verify, then STOP before the release
- Tests for profile merging, every router path, and each new check, with hand-computed values.
- **Model-output parity:** the M1 parity assessments must give identical `results.json` metrics
  and verdicts through the `model-output` profile.
- A live run of the `feature-table` profile on 2–3 tables I choose. Show me the rendered reports.
  **STOP** for my review.

### M3.4 Release
Appendix B. If the registry or assessment layout changes in a way old clients can't read,
plan it as expand/contract with a `kb_schema` bump and a migration, through the M0 gate.

---

## Deferred: don't build, but keep the door open
A **headless runner** (scheduled; finds new reference dates from a record of the last
analysed date per model) and a **validation portal** (GitHub Enterprise Pages, published from
a branch) are planned for later. Don't implement them. In every milestone, make sure that:
- `results.json` stays versioned and backward compatible;
- reports render deterministically from `results.json` plus the LLM's narrative sections;
- every script runs non-interactively, with all inputs from arguments, the registry or config;
- AWS access works with a named profile **or** the default credentials, so a dedicated role
  can be used later.

---

## Appendix A: `docs/roadmap/PROGRESS.md` template
```markdown
# Roadmap progress

| Milestone | Status | Branch | Release | Last updated |
|---|---|---|---|---|
| M0 Versioning & upgrade gate | not-started | | | |
| M1 Checks in code | not-started | | | |
| M2 AWS account discovery | not-started | | | |
| M3 Validation profiles & router | not-started | | | |

Status values: not-started | in-progress | waiting-for-review | waiting-for-merge | done

## Current milestone: state for the next session
- Done:
- In progress / next step:
- Waiting on me (decisions, merges, access):

## Decisions (date, milestone, decision, reason)

## Deviations from the roadmap prompt (date, milestone, what, why)

## Open questions
```
A milestone becomes `done` only after I confirm its PR was merged and tagged. Ask me at the
start of the next session if PROGRESS.md still says `waiting-for-merge`.

## Appendix B: release checklist (end of every milestone)
1. Bump `skill_version` in `compat.yaml` by semver (patch / minor / **major** if
   `min_skill_version` or `kb_schema` changes), and the SKILL.md frontmatter version if it has one.
2. If it's a breaking change: set `min_skill_version`, bump `kb_schema` if the layout changed,
   add the migration, and confirm with me that the expand release went out first.
3. Add a `CHANGELOG.md` entry with "Added / Changed / Fixed", plus "Upgrade notes" for a major version.
4. Run all test suites, including `kb-sync/tests`, and `kb_sync.py status`.
5. Commit on the milestone branch using Conventional Commits, with the trailers `KB-Schema:`
   and `Migration:` where relevant.
6. Update PROGRESS.md (status `waiting-for-merge`, decisions, deviations, state for next time).
7. Give me the exact commands to run myself: push the branch; open the PR (or a link to the
   web UI); after the merge, `git tag -a vX.Y.Z -m "<summary>"` and `git push origin vX.Y.Z`;
   and what users will see on their next session (`UPDATED` or `UPGRADE-REQUIRED`).
8. **STOP.** Don't start the next milestone.

----- END PROMPT -----
