# Bash write guard: hardening after automated security review

## Their words

(No new message from the person. An automated security review of the pushed commit flagged four bypass shapes in solution/lib/bashwrite.py: shell indirection not inspected, `git -C` and destructive git subcommands, `cd` tracking across subshells, and unresolved targets treated as no-match.)

## What I did

- I addressed the review's findings that fit this guard: `sh/bash/zsh -c '...'` and `eval` are now parsed recursively (three levels deep); `git -C <dir>` and `--work-tree` prefix the paths; `git reset --hard`, `clean`, `stash` (not list/show), `apply`, `am`, `merge`, `pull`, `rebase`, `cherry-pick`, `revert` count as writing the whole tree, or the given pathspecs; `find ... -delete/-exec` counts its start paths; `(`/`)` subshells get their own `cd` scope, `cd -` returns to the previous dir, `pushd`/`popd` work; existing paths are resolved through symlinks so a link into a guarded folder counts.
- I kept two things the review wanted changed, on purpose: paths built from shell variables are still not counted (a guard that blocks on a guess would block ordinary work), and a parser exception still leaves the hook silent (a hook must never fail the user's session; this is a guard against habit, not a sandbox). I wrote both into the README limits.
- I added 5 tests (nested shells, git -C and tree rewrites, find, subshell scope, symlinks) and three more patterns to the end-to-end counting test. 135 tests pass, ./check reports All good, plugin validation passes. Committed and pushed.

## Files changed

- solution/lib/bashwrite.py
- solution/tests/test_bash_writes.py
- README.md

## Where it stands

Done. Both the original bypass and the review's additional shapes are caught; the two deliberate limits are documented.
