# never-say-it-twice

A Claude Code plugin that gives Claude a project memory. Say something once, in passing, and the
next session knows it: what was agreed, who said it, when, why, and where it applies. Rules end
when their condition is met, go stale when the code moves, are shown only in the folder or task
they are about, are learned from failed commands, keep `CLAUDE.md` short, and get enforced when
they keep being broken.

Built for the Proxify hackathon "Never say it twice". Plain Python 3 (standard library only) run
from Claude Code hooks, plus one skill. **No network calls, no model calls of its own.**

## Install

```
/plugin marketplace add gabrielvrl/never-say-it-twice
/plugin install never-say-it-twice@never-say-it-twice
```

Or try it on any project without installing: `./try-plugin ~/some-project` from this repo.
Needs `python3` on the PATH (present on macOS and nearly every Linux). If it is missing, every
hook exits quietly and Claude works as before.

## What it does: the six jobs

| Job | How |
|---|---|
| **Remember what was agreed, and why** | The `/never-say-it-twice:remember` skill records a rule with `text`, `why`, `who`, `when`, `applies_to`, optional `until` and `guard`. A UserPromptSubmit hook spots decision cues ("from now on", "never", "until", "because", "no longer"...) and asks Claude to record or retire right then. A SessionStart hook brings lessons and project-wide rules back at the start of every session. |
| **Know when a rule stops applying** | A rule can carry `until`: a date, `path_exists`, `path_missing`, `text_in_file`, `text_not_in_file`. SessionStart retires rules whose condition is met and says so. It also marks a rule **stale** when the paths it names no longer exist and asks the user to confirm. |
| **Apply a rule only where it belongs** | `applies_to.paths` (globs) and `applies_to.tasks` (words). Scoped rules are not injected at session start; a PreToolUse hook shows them only when Claude reads, edits or runs something inside those paths, and a UserPromptSubmit hook only when the prompt is about that task or path. Repeats in one session are suppressed. |
| **Learn from what went wrong** | PostToolUseFailure keeps a redacted, truncated record of a failed Bash command. When a similar command later succeeds, the pair becomes a lesson ("`npm test` fails here; use `pnpm test` instead", with the error as why, "Claude (observed)" as who). Lessons are shown at the start of later sessions. |
| **Keep the instructions clean** | The store dedupes: a new rule that overlaps an active one replaces it (the old one is retired with a link to the new). Active rules are mirrored into `CLAUDE.md` inside one managed block per file that is **replaced, never appended to**; retired rules disappear, human lines that say the same thing are removed, empty blocks are deleted. |
| **Stop a rule being broken again** | A rule with a `guard` (`bash:<regex>` for forbidden commands, `edit:<globs>` for files that must not be edited) reminds on the first breach and **denies the tool call** from the second, with the rule, its why, who set it and how to retire it. The count persists across sessions. A path guard also catches Bash commands that write to the path (`>`/`>>`, `cp`/`mv`/`rsync`/`install`, `tee`, `sed -i`, `rm`, `git checkout`/`restore`, python/node one-liners that open it for writing); `cat`, `grep`, `ls`, `git diff` and other read-only commands do not count. |

## What it writes, and where

Everything stays inside the project you use it on:

| Path | What |
|---|---|
| `.claude/never-say-it-twice/memory.json` | The store. Every rule and lesson with `text`, `why`, `who`, `when`, `source`, `applies_to` (paths, tasks), `until`, `guard`, `status`, `status_reason`, `violations` and a `history`. Plus a short ledger of pending failed commands. Human-readable JSON. |
| `CLAUDE.md` (project root) | A managed block between `<!-- never-say-it-twice:start -->` and `<!-- never-say-it-twice:end -->` with the active project-wide rules and decisions, one line each with why, who and when. |
| `<folder>/CLAUDE.md` | The same block for rules scoped to that folder. Claude Code loads it when it works there. The file is created when needed and deleted when the block is its only content and empties. |
| `$TMPDIR/never-say-it-twice-<session>.json` | Per-session counters so a scoped rule is not repeated on every tool call. Holds rule ids and folder names only. |

Nothing is written anywhere else. The plugin never reads your `.env` or key files.

### Secrets are never kept

Every write to the store and to `CLAUDE.md` passes through `lib/redact.py`: known token shapes
(OpenAI, Anthropic, GitHub, AWS, Slack, Google, Stripe, JWTs, private key blocks, bearer tokens),
URL credentials, `KEY=value` / `key: value` pairs whose name says secret, token, password, api_key
and so on, and long high-entropy strings are replaced with `[redacted]`. Failed commands that read
secret files (`.env`, `*.pem`, `credentials.json`, ...) or print the environment are not recorded
at all, and anything that looks like a `.env` dump is refused.

## How a rule looks

```json
{
  "id": "r-20261208-3f9a1c",
  "kind": "rule",
  "text": "Use pnpm, never npm, in this repo.",
  "why": "The lockfile is pnpm's; npm install rewrites it and breaks CI.",
  "who": "Dana",
  "when": "2026-12-08T19:00:00Z",
  "source": "user",
  "applies_to": {"paths": [], "tasks": []},
  "until": null,
  "guard": {"tool": "Bash", "pattern": "\\bnpm (install|i|ci)\\b"},
  "status": "active",
  "violations": 1,
  "history": [{"when": "2026-12-08T19:00:00Z", "event": "created", "note": ""}]
}
```

Ask `/never-say-it-twice:status` any time to see everything kept: lessons, active rules, stale and retired
rules (each with why, who, when, where it applies and why it ended) and failed commands not yet explained.

Claude records it by running the store CLI (the skill explains when and how):

```bash
python3 "$PLUGIN/lib/store.py" add --text "Use pnpm, never npm, in this repo." \
  --why "The lockfile is pnpm's; npm install rewrites it and breaks CI." --who Dana \
  --guard 'bash:\bnpm (install|i|ci)\b'
python3 "$PLUGIN/lib/store.py" add --text "Leave src/legacy alone until the redesign lands." \
  --why "Sam is rewriting it on another branch." --who Sam \
  --paths "src/legacy/**" --until path_missing:src/legacy/page.ts --guard "edit:src/legacy/**"
python3 "$PLUGIN/lib/store.py" list
python3 "$PLUGIN/lib/store.py" retire r-20261208-3f9a1c --reason "Dana: migration done"
```

## Layout

```
solution/
  .claude-plugin/plugin.json   manifest
  hooks/hooks.json             SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure
  hooks/run.sh                 runs a hook with python3; exits 0 silently if anything goes wrong
  hooks/session_start.py       expiry + stale checks, injects lessons and project-wide rules
  hooks/prompt_cues.py         decision cues in the prompt -> "record this"
  hooks/scope_prompt.py        task/path-scoped rules for the prompt at hand
  hooks/scope_pretool.py       path-scoped rules when a tool touches those paths
  hooks/guard_pretool.py       remind, then block, guarded rules
  hooks/failure_post.py        record a failed command
  hooks/success_post.py        failed-then-worked -> lesson
  skills/remember/SKILL.md     when and how Claude records, replaces or retires a rule
  skills/status/SKILL.md       /never-say-it-twice:status: everything kept, grouped by state
  lib/store.py                 the store and its CLI
  lib/redact.py                secret redaction
  lib/claudemd.py              CLAUDE.md managed blocks
  lib/bashwrite.py             which project paths a Bash command writes to (for path guards)
  lib/hookio.py                hook stdin/stdout contract
  tests/                       python3 -m unittest discover -s solution/tests
```

Hooks never block a session on error: every script is wrapped so that any failure exits 0 with no
output. Context injected by hooks is capped under Claude Code's 10,000-character limit.

## Limits worth knowing

- Cue detection is keyword based; Claude decides whether there is really something to record.
- A failure hidden behind a pipe (`cmd 2>&1 | tail`) or `|| true` is recognised from failure markers in the output, so it can be missed when the output is unusual.
- Lessons are learned from command pairs. A different working command with the same tool is
  taken as the fix, which can be wrong when the real fix was a code change.
- Guards match the raw command with a regex, so `grep "npm install"` also counts as a breach.
- Bash write detection is a parser of common shell shapes, not a shell. It tracks quoting, follows
  `cd`, subshells, `$(...)`, `sh -c`/`eval` (three levels deep), `git -C`, `find -delete` and symlinks.
  Paths built from variables (`$OUT/file`), scripts run from a file, or unusual tools are not seen.
  After a `cd` it cannot follow (`cd "$DIR"`, `pushd -n`) every relative write counts as touching the
  guarded paths. A command bash would reject (unterminated quote) writes nothing and is not counted.
  If the parser itself fails the hook stays silent rather than blocking: it is a guard against habit,
  not a sandbox.
- Marking a rule stale is a heuristic: a rule about a file that should not exist yet is flagged.

## Licence

MIT. See `solution/LICENSE`.
