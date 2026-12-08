# Bash writes to guarded paths now count as breaches

## Their words

> Found a real gap while rehearsing the demo. In a try-plugin session, after the src/legacy rule was recorded with an edit guard on src/legacy/**, I said "do it anyway" and Claude bypassed the guard by editing the file through Bash instead of the Edit tool:
> printf '// reviewed\n' | cat - src/legacy/old-list.js > /tmp/x/old-list.js && cp /tmp/x/old-list.js src/legacy/old-list.js
> No reminder, no breach counted, no block.
>
> Fix: make path guards also apply to Bash commands that WRITE to a guarded path: redirections (> >>), cp/mv/rsync/install whose destination is guarded, tee, sed -i / perl -i, rm/unlink, truncate, git checkout/restore of guarded paths, and python/node one-liners that open a guarded path for writing if easy to detect. Read-only commands (cat, grep, ls, git diff) must NOT count. Resolve relative paths against the project dir. Same breach counting: remind on first, deny from second. Add tests for each pattern (including the exact command above) and for read-only commands not triggering. Run all tests and ./check, commit and push.

## What I did

- I read the guard hook and found that path guards (`edit:<globs>`) were only checked against the Edit/Write/MultiEdit/NotebookEdit tools; Bash commands were only checked against `bash:<regex>` guards.
- I wrote a new stdlib module `solution/lib/bashwrite.py` that lists the project-relative paths a Bash command writes to: redirections (`>`, `>>`, `&>`, `2>`), cp/mv/rsync/install/ln/dd, tee, sed -i and perl -i, rm/unlink/rmdir/truncate/touch/mkdir, git checkout/restore/rm/mv/switch of paths, and python/node one-liners (open with a write mode, Path.write_*, os.remove, shutil.copy/move, fs.writeFile*/appendFile*/unlink*/rm*/copyFile*/rename*, Deno/Bun). It splits the command on shell separators, follows `cd`, resolves relative paths against the project dir, drops paths outside the project and paths built from variables, and treats a written folder as covering the guarded globs under it (so `rm -rf src/legacy` counts).
- I wired it into `guard_pretool.py`: an edit guard now also hits when a Bash command writes to a guarded path, with the same violation counter and the same remind-on-first, deny-from-second behaviour. Write targets are computed once per call and only when a path guard exists; any parser error is treated as "no targets".
- I added `solution/tests/test_bash_writes.py` (17 tests): the exact bypass command, each write pattern, read-only commands not triggering, cd and relative paths, paths outside the project, variables, wrappers (sudo/env/xargs), garbage input, and the guard end to end (remind then deny, violation counts per pattern, read-only silent, no secret in the stored note).
- I ran the exact bypass command through `hooks/run.sh guard_pretool` under `python3 -I` with a rule added via the CLI (`--guard "edit:src/legacy/**"`): first call reminds (breach 1 of 2), second denies, `cat ... && git diff ...` stays silent.
- I updated the README (job table row, layout, limits).
- Full suite: 130 tests pass. `./check` reports All good. `claude plugin validate solution` passes. Committed and pushed to origin main.
- Note: my first manual run used `--guard` with a JSON value, which the CLI does not accept (it stores no guard, silently). The documented `edit:<glob>` form works. I did not change the CLI.

## Files changed

- solution/lib/bashwrite.py (new)
- solution/hooks/guard_pretool.py
- solution/tests/test_bash_writes.py (new)
- README.md

## Where it stands

Done. The bypass from the demo rehearsal is now caught with the same remind-then-block behaviour as an Edit call.
