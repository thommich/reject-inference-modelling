// REFERENCE OpenCode plugin that wires the two kb-sync hooks to session events.
//
// If your installer already wires the old gh-based hooks to OpenCode events, keep that
// wiring and only change WHAT it runs (kb-pull.sh / kb-push.sh). Use this file only if
// you have no wiring yet.
//
// <<REPLACE>> Install location: the folder OpenCode loads plugins from in YOUR version
//   (".opencode/plugin/" or ".opencode/plugins/" in the project, or the global
//   "~/.config/opencode/plugin(s)/"). Put it wherever your existing hooks live.
// <<REPLACE>> KB_SYNC_KIT: absolute path of the kb-sync/ folder inside the skill repo clone
//   on SageMaker, e.g. /home/sagemaker-user/<<SKILL_REPO_DIRNAME>>/kb-sync
//   (or export KB_SYNC_KIT in the environment OpenCode starts from).
// <<VERIFY>> Event names ("session.created", "session.idle") and the plugin signature
//   against the OpenCode version installed on SageMaker (`opencode --version` + its docs).
import type { Plugin } from "@opencode-ai/plugin"

const KIT = process.env.KB_SYNC_KIT ?? `${process.env.HOME}/<<SKILL_REPO_DIRNAME>>/kb-sync`

export const KbSync: Plugin = async ({ $ }) => {
  return {
    event: async ({ event }) => {
      if (event.type === "session.created") {
        // start of every session: pull the latest registry/playbooks (+ push leftovers)
        await $`bash ${KIT}/hooks/kb-pull.sh`.quiet().nothrow()
      } else if (event.type === "session.idle") {
        // after every agent turn: commits/pushes ONLY what the skill marked complete;
        // otherwise exits immediately without touching the network
        await $`bash ${KIT}/hooks/kb-push.sh`.quiet().nothrow()
      }
    },
  }
}
