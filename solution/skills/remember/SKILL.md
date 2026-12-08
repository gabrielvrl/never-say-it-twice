---
name: remember
description: Record a project rule, decision or lesson in the project memory (who, when, why, where it applies, until when), or retire/replace one that changed. Use when the user states a decision, agreement, preference, rule, constraint or deadline-bound instruction ("from now on", "always", "never", "don't", "we agreed", "until X", "leave X alone", "because ..."), corrects how Claude works, explains why the project does something a certain way, or says a rule no longer applies or has changed. Also use when Claude learns how the project really works after a command or approach failed.
---

# Remember: keep what was agreed, and why

The memory lives in `.claude/never-say-it-twice/memory.json` in the project. It is injected at the
start of every session, so anything recorded here never has to be said twice.

Run the store CLI with Bash (it is plain Python 3):

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" <command> ...
```

If `${CLAUDE_PLUGIN_ROOT}` above is not an absolute path, use the absolute path of `store.py`
printed in the never-say-it-twice SessionStart context instead. `--project` may be left out when
the shell is at the project root.

## When to record

Record right away, in the same turn, without asking permission (it is cheap) when:
- the user states a decision, agreement, preference or rule: "from now on", "always", "never",
  "don't", "we agreed", "we decided", "we use X", "prefer X", "instead of", "make sure";
- an instruction is temporary or bound to a deadline: "until X", "for now", "until the PR lands";
- a constraint is about one folder, file or kind of task ("leave src/legacy alone", "on deploys...");
- the user corrects what Claude did, or explains why the project does something a certain way;
- Claude found out how the project really works after something failed: `--kind lesson
  --source failure` (or `--source observed` if seen without a failure);
- the user says a rule ended or changed ("no longer", "not anymore", "forget that"): retire or
  replace it (see below), do not add a new one.

## What to fill

- `--text` the rule: imperative, one sentence ("Use pnpm, never npm.").
- `--why` the reason, in the person's words. If none was given, ask one short question, or write
  your best inference starting with `inferred:`.
- `--who` the person's name if they told you; otherwise leave it out (git user.name is used).
  When Claude observed it itself: `--who "Claude (observed)"`.
- `--when` defaults to now; set it (ISO 8601) only if the decision was made earlier.
- `--kind rule|decision|lesson` and `--source user|observed|failure`.
- `--paths "src/api/**,prisma/**"` when it applies only to some folders/files.
- `--tasks "deploy,migration"` when it applies only to a kind of work (deploy, migration, tests, release...).
- `--until` when it is temporary: `date:YYYY-MM-DD`, `path_exists:P`, `path_missing:P`,
  `text_in_file:needle@P`, `text_not_in_file:needle@P`, or `manual:words`.
- `--guard` when it should be enforced: `bash:<regex>` for forbidden commands,
  `edit:<glob>,<glob>` for files that must not be edited.

## Keep the instructions clean

1. Before adding, run `list` and read the active rules.
2. If an active rule covers the same topic, pass `--replaces <id>` (the old one is retired with a
   link to the new one). The CLI also auto-replaces a very similar active rule; check its output.
3. When a rule has ended: `retire <id> --reason "..."` (say who ended it and why).
4. Never add a rule that contradicts an active one: replace it. One rule per entry, short text,
   no duplicates.

## Never record secrets

No .env values, API keys, tokens, passwords or connection strings, and nothing copied from secret
files. Describe them instead: "the Stripe key in .env", not the key.

## After recording

Tell the user in one line what was kept and where, e.g.
`Remembered: "Use pnpm, never npm" (why: lockfile is pnpm's) -> .claude/never-say-it-twice/memory.json`.

## Examples

A global rule with why and who:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" add \
  --text "Use pnpm, never npm, in this repo." \
  --why "The lockfile is pnpm's; npm install rewrites it and breaks CI." \
  --who "Dana" --kind rule --source user --guard 'bash:\bnpm (install|i|ci)\b'
```

A path-scoped, temporary rule with an end condition and a guard:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" add \
  --text "Do not edit src/legacy/ while the payments migration runs." \
  --why "Sam is rewriting it on another branch; edits here cause merge conflicts." \
  --who "Sam" --kind decision --paths "src/legacy/**" \
  --until "path_missing:src/legacy/" --guard "edit:src/legacy/**"
```

A lesson learned from a failure:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" add \
  --text "Run tests with 'make test', not 'pytest' directly." \
  --why "pytest alone failed: the Makefile sets DATABASE_URL to the test database first." \
  --who "Claude (observed)" --kind lesson --source failure --tasks "tests"
```

Retiring or replacing:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" list
python3 "${CLAUDE_PLUGIN_ROOT}/lib/store.py" --project "${CLAUDE_PROJECT_DIR}" retire r-20261208-3f9a1c \
  --reason "Dana: the migration is done, src/legacy can be edited again."
```
