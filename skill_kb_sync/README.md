# kb-sync kit: sharing the knowledge base without `gh`

This kit replaces the two `gh`-based hooks of the model-validation skill with plain
`git` over HTTPS. Each user stores a personal access token once. The kit also adds an
optional S3 mirror to prepare the move to an MCP server.

Two ways to use it:
- **Have the OpenCode agent adapt your repo.** Upload this folder to SageMaker and give the
  agent [PROMPT_FOR_OPENCODE.md](PROMPT_FOR_OPENCODE.md). It finds the real values for every
  placeholder, checks them with you, and makes the changes.
- **Adapt it yourself** by following the steps in this README.

---

## 1. How it works

```
             once, by a person, in a terminal
             python3 kb-sync/kb_sync.py login ──► ~/.config/mv-skill/git-credentials (0600)
                                                  + repo-local credential.helper = store --file=…
OpenCode session
 ├─ session start  ─► hooks/kb-pull.sh ─► kb_sync.py pull
 │                      commit + push leftovers ─► git pull --rebase ─► S3 mirror (optional)
 ├─ skill runs: reads `kb_sync.py status` into the report header
 ├─ skill's last step: `kb_sync.py mark-complete --model X --note "GO"`
 └─ after each turn ─► hooks/kb-push.sh ─► kb_sync.py push
                        (no-op unless something was marked complete)
                        commit KB dirs ─► pull --rebase ─► push (3 retries) ─► S3 mirror
```

Design choices:

| Choice | Reason |
|---|---|
| Credential helper `store --file=~/.config/mv-skill/git-credentials`, set in the **repo's own** git config | Used for this repo only. The token never appears in a URL, a command line or an environment variable. The file sits outside the repo, so `git add` can never pick it up |
| `login` refuses to run without a TTY | Only a person can enter the token. The agent can't run it and the token never passes through the chat |
| Expired or revoked token | git erases it from the file automatically. Status then shows `NO-CREDENTIALS` with the login command, and the skill puts that in the report |
| `GIT_TERMINAL_PROMPT=0` on every git call | A hook can never hang waiting on a hidden password prompt |
| Only `KB_DIRS` are committed | The hooks never commit your work in progress on SKILL.md or the scripts |
| Completion marker (`mark-complete`) | When the skill onboards a new model, it pauses to ask you questions. That pause fires `session.idle`, so without the marker a half-filled registry yaml would be pushed |
| Does nothing unless the checkout is on `KB_BRANCH` | When you're developing the skill on a feature branch, the hooks leave the repo alone |
| Rebase conflict: abort and keep the local commit | Nothing is lost. Status shows `STALE` and the message tells you how to resolve it by hand |
| File lock in the state dir | Two OpenCode sessions in the same space can't run a sync at the same time |
| S3 mirror copies only the **published** commit (`origin/main`), with per-file conditional writes and `kb-commit` metadata | A writer whose checkout is behind can never overwrite newer content. Contents are tracked by git blob id, so unchanged files are skipped |
| Every failure is recorded and nothing is raised | A broken sync never breaks a validation run. It shows up in `status` and in the report |

---

## 2. Files

```
kb-sync-kit/
├── README.md                          ← this file
├── PROMPT_FOR_OPENCODE.md             ← prompt for the OpenCode agent
└── kb-sync/                           ← copy this folder into the skill repo root
    ├── kb_sync.py                     login | logout | pull | push | mark-complete | status | mirror
    ├── kb-sync.env                    team config (placeholders marked <<REPLACE>>)
    ├── hooks/kb-pull.sh               start-of-session hook (always exits 0)
    ├── hooks/kb-push.sh               end-of-session / per-turn hook (always exits 0)
    ├── opencode/kb-sync.plugin.ts     reference OpenCode plugin (only if you have no wiring yet)
    ├── opencode/permission.snippet.jsonc  deny rules to merge into the OpenCode config
    ├── iam/sagemaker-execution-role-s3-mirror.json  policy for the optional mirror
    ├── skill-snippets/SKILL.kb-sync.md  sections to paste into SKILL.md
    ├── install-snippet.sh             fragment to merge into the existing installer
    └── tests/test_kb_sync.py          17 offline tests (local bare remote + fake S3)
```

Requirements: `git`, and Python ≥ 3.8 using only the standard library. `boto3` is needed
only for the S3 mirror; it's already in the SageMaker images.

---

## 3. Placeholders and assumptions

These are the assumptions the kit makes about your repo. Each one is either a config value
(change `kb-sync/kb-sync.env`) or a `<<PLACEHOLDER>>` inside a file.

| # | Placeholder / setting | Where | What I assumed | Replace with |
|---|---|---|---|---|
| 1 | Kit location | the whole kit | `kb-sync/` folder at the **skill repo root** | Any folder inside the repo. Without `KB_REPO_DIR` the script finds the repo root itself. If the kit lives **outside** the repo, set `KB_REPO_DIR` |
| 2 | `KB_REPO_DIR` | `kb-sync.env` | empty (auto-detected) | Absolute path of the clone on SageMaker, only if #1 doesn't hold |
| 3 | `KB_DIRS` | `kb-sync.env` | `registry playbooks assessments` | **Your real folder names**, e.g. `models_registry playbooks`. If assessment history lives inside each model's yaml (as you described), you may have no separate assessments folder, so drop it |
| 4 | `KB_BRANCH` | `kb-sync.env` | `main` | Branch the hooks pulled from and pushed to |
| 5 | `KB_REMOTE` | `kb-sync.env` | `origin`, an **HTTPS** URL with no token in it | Your remote name. If the URL contains `user:token@`, clean it (`git remote set-url`) |
| 6 | `KB_STATE_DIR` | `kb-sync.env`, `permission.snippet.jsonc` (`mv-skill`) | `~/.config/mv-skill` | Any folder **outside** the repo. Change it in both files |
| 7 | `KB_S3_URI` | `kb-sync.env` | empty (mirror off) | `s3://<<BUCKET>>/<<PREFIX>>`, once the bucket and IAM permissions exist |
| 8 | `<<BUCKET>>`, `<<PREFIX>>`, `<<KMS_KEY_ARN>>` | `iam/…json` | — | Your bucket and prefix. Drop the KMS statement if the bucket doesn't use SSE-KMS, and drop `DeleteObject` if you'll never run `mirror --prune` |
| 9 | `<<SKILL_REPO_DIRNAME>>` / `KB_SYNC_KIT` | `opencode/kb-sync.plugin.ts` | clone at `~/<<SKILL_REPO_DIRNAME>>` | Absolute path of `kb-sync/` on SageMaker |
| 10 | OpenCode plugin folder | plugin header | `.opencode/plugin/` | Wherever your installer **currently** wires the old hooks. Prefer reusing that wiring |
| 11 | OpenCode events | plugin | `session.created` → pull, `session.idle` → push | Whatever your current hooks use. Check against the installed OpenCode version |
| 12 | OpenCode config file and permission keys | `permission.snippet.jsonc` | `permission.bash` / `permission.read` pattern maps, where the last match wins | Check against the installed version and **merge**, keeping your current defaults |
| 13 | `{KB_SYNC}` | `skill-snippets/SKILL.kb-sync.md` | — | Path of `kb-sync/` as seen from where the agent runs commands |
| 14 | `{MODEL_ID}` | `SKILL.kb-sync.md` | the skill has a model identifier matching the registry file name | The identifier your SKILL.md uses |
| 15 | "Analysis complete" | `SKILL.kb-sync.md` + `KB_REQUIRE_COMPLETE_MARKER=1` | The old push hook fired when an analysis completed | Keep the same meaning. If your old hook pushed after any change, you *can* set `0`, but the half-finished-onboarding risk comes back |
| 16 | Installer | `install-snippet.sh` | `install.sh` at the repo root, `REPO_DIR` variable | Your installer and its variable names. Remove its `gh auth` / `gh` checks |
| 17 | Commit identity | `kb_sync.py login` | Asks for name and email only if `user.email` isn't set | Nothing, unless you need a corporate email format |

Things the kit doesn't assume: it doesn't depend on your yaml schema, report format or
playbook structure. It only syncs folders.

---

## 4. Adapting it by hand

1. **Copy** `kb-sync/` to the repo root. Fill in `kb-sync/kb-sync.env` (table rows 2–7).
2. **Run the tests** on SageMaker. They touch nothing outside a temp folder:
   ```bash
   python3 kb-sync/tests/test_kb_sync.py -v
   ```
3. **Replace the old hooks.** Find where the installer wires the gh-based pull and push
   hooks, keep the wiring, and change only the commands:
   - start of session → `bash <repo>/kb-sync/hooks/kb-pull.sh`
   - end of session / analysis → `bash <repo>/kb-sync/hooks/kb-push.sh`

   If there's no wiring to reuse, install `opencode/kb-sync.plugin.ts` (rows 9–11).
4. **SKILL.md:** paste the two sections from `skill-snippets/SKILL.kb-sync.md` and remove every
   instruction that mentions `gh`, the old hooks, or git pushes done by the agent.
5. **Permissions:** merge `opencode/permission.snippet.jsonc` into the OpenCode config the
   installer writes. Then test with a **decoy**, never the real token file:
   ```bash
   echo decoy > ~/.config/mv-skill/permission-test-git-credentials
   ```
   Ask the agent to `cat` that file. It should be blocked. Delete the decoy afterwards.
6. **Installer:** merge `install-snippet.sh`. Remove the `gh` dependency, make the hooks
   executable, wire them, and offer `login` when the installer runs in a terminal.
7. **Each user, once:** `python3 kb-sync/kb_sync.py login`, using a fine-grained token limited to
   the skill repo with *Contents: Read and write* and a 30–90 day expiry.
8. **Check:** `python3 kb-sync/kb_sync.py status` should show `OK`.
9. **Optional S3 mirror:** attach the IAM policy to the execution role, set `KB_S3_URI`, run
   `python3 kb-sync/kb_sync.py mirror --full` once, and turn on bucket versioning.

---

## 5. Day-to-day operations

| Situation | What you see | What to do |
|---|---|---|
| Token expired or revoked | `status` → `NO-CREDENTIALS`, noted in the report | `python3 kb-sync/kb_sync.py login` in a terminal |
| Two people edited the same yaml line | `status` → `STALE`, message `conflict …` | `git -C <repo> pull --rebase`, resolve, `git rebase --continue`, then `kb_sync.py push` |
| Session closed before the push hook ran | `status` → `UNPUSHED` or uncommitted changes | Nothing. The next session's pull hook publishes it |
| Developing the skill on a feature branch | hooks report `skipped` | Expected. Switch back to `KB_BRANCH` to share knowledge |
| History was rewritten (force-push) | S3 reports `kept-newer` for good files | `kb_sync.py mirror --full --force` |
| Files deleted from the knowledge base | they stay in S3 | `kb_sync.py mirror --full --prune` |
| New space or new Studio app | `NO-CREDENTIALS` | One `login` per space (new Studio gives each space its own volume) |

`status --json` gives the full picture for debugging. It never prints secrets.

---

## 6. Moving to the MCP server later

- The S3 mirror at `KB_S3_URI` is laid out like the repo (`<prefix>/<kb dir>/<file>`). Each
  object records the git blob and commit it came from in its metadata, so the MCP server can
  read it directly.
- When the server is approved: the skill calls MCP tools instead of reading files, the pull
  hook and `mark-complete` are replaced by tool calls, and each user runs
  `kb_sync.py logout` to delete their token from SageMaker.
- In the meantime, git stays the source of truth. The mirror can always be rebuilt with
  `mirror --full`.

## 7. Limits to be aware of

- The token is a plain-text file (mode 0600) on the space's encrypted volume. Admins with
  access to the volume could read it. Keep the token's scope narrow and its expiry short. Tell
  the platform team this is a stopgap until the MCP server is approved.
- The OpenCode deny rules are defence in depth, not a sandbox.
- One completion marker publishes **all** pending knowledge-base changes in that space, which
  matters only if you run two analyses in parallel in the same space.
- What was tested: all 17 offline tests (git flows, conflicts, the stale-writer and race
  rules of the S3 mirror, secret scrubbing). What wasn't: `login` against real GitHub over
  HTTPS, real S3, and the OpenCode plugin and permission syntax. The agent prompt includes
  those checks.
