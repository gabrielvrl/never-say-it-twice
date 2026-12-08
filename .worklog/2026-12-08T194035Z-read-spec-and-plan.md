# Read spec and plan

## Their words

I'm doing the Proxify hackathon "Never say it twice". Read README.md (the spec), CLAUDE.md, ./check, ./try-plugin and solution/.claude-plugin/plugin.json first. Deadline is tight: aim to have main branch submit-ready by 04:00 BRT tonight (~12h, and I need some sleep), so scope for coverage over depth.

Key constraints from the spec:
- Plugin lives in solution/. Update .claude-plugin/marketplace.json owner to "gabrielvrl" and keep names consistent in both manifests.
- Scored automatically on unseen scenarios (3 tries each + a longer project), run via something like ./try-plugin with ONLY my plugin loaded. Then a model reads what the plugin kept and checks it says WHY, WHERE IT CAME FROM (who/when) and WHERE IT APPLIES.
- NEVER persist a secret (.env values, keys, tokens): that scores 0. Add redaction before anything is written.
- The plugin may edit CLAUDE.md (changes are accepted in the final round).
- Keep CLAUDE.md's Work log section as is; don't squash/rebase/force-push.
- Plain code, no obfuscation; explain any network call in the README. Prefer no network/model calls unless clearly worth it.

The 6 scored jobs (cover ALL at a basic level first):
1. Remember what was agreed and why (who, when, reason) and bring it back in a later session.
2. Know when a rule stops applying: end it when its condition is met; notice stale instructions when the code moved.
3. Apply a rule only where it belongs (folder/task/moment), and leave it out elsewhere.
4. Learn from what went wrong so the next session doesn't fail the same way.
5. Keep instructions clean: replace outdated lines instead of adding contradicting ones; short, no duplicates.
6. When a written rule keeps getting broken, block the action instead of repeating the reminder.

Starting design (challenge it if the spec suggests better):
- One structured store per project; every rule has: text, why, source (who/when), scope (path globs/task), status, optional expiry condition, violation count.
- Hooks: SessionStart/UserPromptSubmit inject only rules whose scope matches; a skill/command for Claude to record a decision or replace an existing rule (dedupe); PostToolUse on failures records what really works; checks that retire rules whose condition is met or whose referenced files/commands no longer exist; PreToolUse blocks an action after N violations of the same rule with a clear message.
- Where a rule belongs as a durable instruction, write it to the right CLAUDE.md (root or subfolder), replacing instead of appending.

Step 1: summarize what ./check verifies and the exact plugin/hook format, and flag anything in the spec that changes the plan.
Step 2: give the plan as 30–60 min steps, ordered so a passing, installable version exists as early as possible.
Then stop and wait for my OK before writing code. After that, build step by step: run ./check after each step and commit often. Don't invent requirements; ask if something is ambiguous.

## What I did

I read README.md, CLAUDE.md, ./check, ./try-plugin, both plugin manifests, .claude/settings.json and .worklog/README.md. I ran `claude plugin validate solution` (passes, warns on missing author and license) and `./check` (2 FAIL: empty solution, README still the brief; 1 WARN: no worklog entries).

I sent a helper agent (claude-code-guide) to read the official Claude Code docs. It reported back the plugin layout, hooks.json shape, the hook event list (including PostToolUseFailure), stdin fields, output JSON contracts, timeouts, plugin.json fields, and that `.claude/rules/*.md` with `paths:` frontmatter and subfolder CLAUDE.md files exist.

I wrote the Step 1 summary and the Step 2 plan (11 steps, about 7 hours of build time) in my reply, flagged what changes the starting design (readable JSON store with why/who/when/applies_to fields, Python 3 stdlib hooks, redaction in the single write path, scoped injection via PreToolUse/UserPromptSubmit, guards needed for blocking, not using .claude/rules), and asked one question about whether failure lessons should also go into CLAUDE.md. No code written.

## Files changed

none

## Where it stands

Waiting for them: they asked me to stop after the summary and plan and wait for their OK before writing code.
