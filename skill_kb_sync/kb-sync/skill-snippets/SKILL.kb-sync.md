<!--
Insert the two sections below into the skill's SKILL.md:
  * "Knowledge-base sync check" -> before the first analysis step
  * "Publishing the results"    -> as the last step, after the report and the registry /
                                   assessment-history / playbook updates are written
<<REPLACE>> {KB_SYNC} with the absolute path of kb-sync/ in the skill repo clone on SageMaker
            (or a path relative to wherever SKILL.md is executed from).
<<REPLACE>> {MODEL_ID} wording if the skill calls it something else (model key, slug...).
Remove every instruction that refers to `gh`, the old hooks, or running git push yourself.
-->

## Knowledge-base sync check (run before step 1)

The model registry, the playbooks and the assessment history are shared through git by
automatic hooks. Before starting, run:

```bash
python3 {KB_SYNC}/kb_sync.py status
```

and copy its first line into the report header under **Knowledge-base sync**.

- `OK`: proceed normally.
- `STALE` or `UNPUSHED`: proceed, but state in the report that the registry and playbooks
  may not include colleagues' latest findings.
- `NO-CREDENTIALS`: proceed with the local copy, state it in the report, and tell the user to
  run `python3 {KB_SYNC}/kb_sync.py login` **in their own terminal**.

Rules:
- Never ask the user for a GitHub username, password or token, never accept one in the chat,
  and never run `kb_sync.py login`, `kb_sync.py logout`, `git credential ...`, or read anything
  under `~/.config/mv-skill/`.
- Never run `git push`, `git commit` or `gh` yourself for the knowledge base: the hooks do it.

## Publishing the results (last step)

When the analysis is finished, and the report plus all registry / assessment-history /
playbook updates for this run are written to disk, mark the run complete:

```bash
python3 {KB_SYNC}/kb_sync.py mark-complete --model "{MODEL_ID}" --note "<GO | NO GO>: <one-line reason>"
```

The end-of-session hook then commits and pushes it. Do **not** run `mark-complete` while you
are still waiting for the user to confirm registry fields for a new model: half-finished
registry entries must not be shared.

If the user asks to publish immediately, add `--push` to the command above, then run
`python3 {KB_SYNC}/kb_sync.py status` and report the result.
