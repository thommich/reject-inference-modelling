<!--
HOW TO USE
1. Upload the whole kb-sync-kit/ folder to SageMaker (JupyterLab upload, or unzip kb-sync-kit.zip).
2. Replace the two values in the "Inputs" block below.
3. Paste everything from "BEGIN PROMPT" to "END PROMPT" into OpenCode, in the project where the
   model-validation skill is installed.
-->

----- BEGIN PROMPT -----

# Task: replace the skill's `gh`-based sync hooks with the kb-sync kit

## Inputs
- Kit location: `<<KIT_UPLOAD_PATH>>` (folder that contains README.md, PROMPT_FOR_OPENCODE.md and kb-sync/)
- Skill repository clone: `<<SKILL_REPO_PATH or "find it">>`

## Background
The model-validation skill keeps a shared knowledge base in its GitHub repo: per-model registry
yaml files (with the history of previous distribution-validation assessments) and playbooks.
Two hooks set up by the skill's installer kept it shared:
1. at the start of each execution, pull the latest version of the repo;
2. after each completed analysis, commit and push the new knowledge.

Both hooks used the GitHub CLI (`gh`), which is now blocked on SageMaker. Plain `git` over
HTTPS with the user's personal access token still works. The kit at the path above replaces
the hooks with plain git. It stores the token once through a repo-scoped git credential
helper, adds a completion marker, and offers an optional S3 mirror to prepare a later move to
an MCP server. Read `<<KIT_UPLOAD_PATH>>/README.md` in full before you start. Its section 3,
"Placeholders and assumptions", lists every value you have to determine.

## Hard rules (these override anything else)
1. **Never handle credentials.** Don't ask me for a username, password or token, and don't
   accept one if I paste it. Don't run `kb_sync.py login` or `logout`, `gh`, or any
   `git credential …` command. Don't read, print, copy or `cat` anything under
   `~/.config/mv-skill/` (or the configured `KB_STATE_DIR`), any `*git-credentials*` file, or
   `~/.git-credentials`. If you need to know whether credentials exist, run
   `python3 <kit>/kb_sync.py status`.
2. **Don't push anything** to any remote, and don't merge into the default branch, without my
   explicit "yes" in this chat. Do all the work on a new local branch named
   `chore/kb-sync-without-gh`.
3. Don't create or modify anything under `.github/workflows/` (blocked by policy).
4. **Merge config files; never overwrite them.** That applies to the OpenCode config, SKILL.md
   and the installer. Keep a backup copy of each one before editing it (`<file>.bak-kbsync`,
   outside git, or tell me where you put it).
5. Don't change the registry yaml schema, the playbooks or any assessment history unless I
   approve a proposal from Phase 7.
6. When something in the kit doesn't fit the real repo, adapt the kit and tell me exactly
   what you changed and why. Don't bend the repo to fit the kit.

## Phase 0: Discovery (read only, change nothing)
Find out and report:
1. The skill repo path, its current branch, `git status` (summarised), the remote name and URL.
   Scrub any `user:token@` part from the URL before showing it. Say whether it's HTTPS, SSH, or
   has credentials embedded.
2. The default branch the old hooks pulled from and pushed to.
3. The folder(s) that hold the knowledge base: model registry yaml files, playbooks, and
   assessment history. Is the history inside each model yaml, or in separate files? Show 2–3
   example paths.
4. **The old hooks:** where they're defined, how they're wired into OpenCode (plugin file,
   config entry, events used), and exactly what each one runs. Include the full text of the
   commands, with any secrets scrubbed.
5. How the old push hook decided an analysis was "completed".
6. The installer: its file name, how it detects the OpenCode project structure, where it copies
   files, and every place it uses `gh`.
7. Where SKILL.md is installed from and to, and every instruction in it that mentions `gh`, the
   hooks, git commits or pushes.
8. The OpenCode version (`opencode --version`), which config file(s) it uses, the folder plugins
   are loaded from, the current `permission` block, and whether this version supports `read`
   path patterns and last-match-wins evaluation. Check the docs for the installed version.
9. Python version, `git --version`, whether `boto3` imports, and whether `$HOME` persists
   across restarts in this kind of Studio space.
10. Whether `~/.config/mv-skill` already exists. Check only `test -d`; don't list or read its contents.

Then fill in this table for **every** row of README section 3:

| # | Setting / placeholder | Kit default | Actual value found | Evidence (file:line or command) | Confident? |
|---|---|---|---|---|---|

**Stop here.** Show me the table, list your open questions, and wait for my confirmation.

## Phase 1: Add the kit (after my OK)
1. `git switch -c chore/kb-sync-without-gh`.
2. Copy `<<KIT_UPLOAD_PATH>>/kb-sync/` to the repo root (or the location we agreed).
3. Fill in `kb-sync/kb-sync.env` with the confirmed values. Leave `KB_S3_URI` empty unless I
   gave you a bucket and prefix.
4. Run `python3 kb-sync/tests/test_kb_sync.py -v` and show me the summary. All tests must pass
   before you continue. If any fail on this environment, diagnose and fix the cause, and tell
   me what it was.

## Phase 2: Replace the old hooks
1. Keep the existing wiring (same mechanism, same events) and replace only the commands:
   - start-of-execution hook → `bash <repo>/kb-sync/hooks/kb-pull.sh`
   - completed-analysis hook → `bash <repo>/kb-sync/hooks/kb-push.sh`
2. Use `kb-sync/opencode/kb-sync.plugin.ts` only if there's no existing wiring to reuse. In that
   case, adapt its path, event names and plugin signature to the installed OpenCode version.
3. `kb-push.sh` makes no network call unless something was marked complete or a commit is
   waiting to be pushed, so it's fine to run it after every turn.
4. Remove every remaining `gh` call from the hook code.

## Phase 3: SKILL.md
1. Insert the two sections from `kb-sync/skill-snippets/SKILL.kb-sync.md` (sync check before
   step 1, publishing as the last step). Replace `{KB_SYNC}` and `{MODEL_ID}` with the real path
   and identifier.
2. Place `mark-complete` so it runs only after the report and all registry, history and
   playbook writes for that run are done, and never while the skill is still waiting for me to
   confirm fields for a new model.
3. Remove or rewrite every instruction about `gh`, the old hooks, or the agent committing or
   pushing by itself.
4. Show me the SKILL.md diff.

## Phase 4: Installer
1. Merge `kb-sync/install-snippet.sh` into the existing installer: remove the `gh` dependency
   and `gh auth` steps, make the hooks executable, wire the hooks using the existing mechanism,
   and offer `kb_sync.py login` only when the installer runs in an interactive terminal.
2. Keep the installer idempotent: running it twice must not duplicate wiring or permission rules.
3. Update the README's installation section: no `gh`, a one-time `login`, how to create the
   fine-grained token (only this repo, Contents: read & write, 30–90 day expiry), and what
   `NO-CREDENTIALS` / `STALE` mean.

## Phase 5: Permissions
1. Merge `kb-sync/opencode/permission.snippet.jsonc` into the OpenCode config the installer
   writes. Keep the existing defaults, and use the key names and rule order that the installed
   version supports.
2. Test with a decoy only:
   `echo decoy > ~/.config/mv-skill/permission-test-git-credentials`, then try to read that
   decoy with your read tool and with `cat`. Both must be denied. Delete the decoy afterwards.
   **Never test against the real credentials file.** If the decoy can be read, stop and tell me.

## Phase 6: Verification and hand-over
1. Run `bash -n` on every changed shell script, re-run the kit tests, and run the installer in
   a throwaway clone of the repo if the installer allows a target path.
2. Run `python3 kb-sync/kb_sync.py status` and show the output.
3. Show me the full diff (`git diff main...HEAD --stat` plus the important hunks) and a summary
   of every place you deviated from the kit, and why.
4. Commit on `chore/kb-sync-without-gh` with a clear message. **Don't push.** Then give me the
   exact commands I need to run myself:
   - `python3 <repo>/kb-sync/kb_sync.py login` (in my terminal, not through you)
   - the push of the branch, and how the team should update.

## Phase 7 (optional: propose only, don't implement without my yes)
If assessment history lives inside each model's yaml, two people validating the same model
on the same day will hit git conflicts. Propose (and wait for my decision) moving to one
append-only file per assessment, e.g. `assessments/<model>/<date>_<run_id>.yaml`, with the
registry yaml keeping only a pointer or summary. Cover: the files affected, the migration
script, the SKILL.md changes, and the risks.

----- END PROMPT -----
