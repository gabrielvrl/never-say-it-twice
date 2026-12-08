---
name: status
description: Show everything never-say-it-twice has kept for this project, grouped by state - lessons, active rules and decisions, possibly stale rules, retired rules (with why, who, when, where each applies, and why it ended) and failed commands not yet explained. Use when the user asks what Claude remembers, knows or has recorded about the project, what rules are in force, what was retired or is stale, or says /never-say-it-twice:status.
---

# Status: what is kept for this project

Run the store CLI and show its output to the user as is (it is already grouped and short):

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" status
```

If `${CLAUDE_PLUGIN_ROOT}` is not an absolute path, use the absolute path of `store.py` printed in
the never-say-it-twice SessionStart context. `--project` may be left out when the shell is at the
project root.

Then, in one or two lines, point out anything that needs a decision from the user:
- rules under "Possibly stale": ask whether to retire (`retire <id> --reason "..."`) or update them;
- failed commands not yet explained: if you know what worked, record a lesson with the
  `/never-say-it-twice:remember` skill (`--kind lesson --source failure`).

The memory file is `.claude/never-say-it-twice/memory.json`; active rules are also mirrored into
the `CLAUDE.md` managed blocks.
