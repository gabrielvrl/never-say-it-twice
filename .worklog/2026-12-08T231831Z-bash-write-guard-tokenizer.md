# Bash write guard: second review round

## Their words

(No new message from the person. A second automated security review of the pushed commit flagged four more parser differentials in solution/lib/bashwrite.py: a quoted `')'` taken as a subshell close, pushd/popd modelled unlike bash, the recursion cap failing open, and non-existent paths not canonicalised through symlinked parents.)

## What I did

- I replaced the shlex-based tokenizer with a small quote-tracking tokenizer of my own (about 50 lines): single quotes, double quotes with backslash escapes, bare backslashes, fd-prefixed redirects like `2>`. Only a bare `)`, `;`, `|` etc. is an operator now; `echo ')'` or `echo ';'` are words and no longer reset the tracked directory. A stray `)` with no open subshell leaves the directory alone.
- I modelled the directory stack like bash: `popd` on an empty stack stays put, bare `pushd` swaps the two top entries, subshells get their own copy of the stack.
- Nesting deeper than three `sh -c`/`eval` levels now counts as writing the whole project (fails closed) instead of yielding nothing.
- Paths that do not exist yet are canonicalised through their longest existing ancestor, so a new file written through a symlinked folder is caught; both the given and the real form of the project dir are accepted.
- I corrected one of my own earlier tests: a command with an unterminated quote is a bash syntax error, so nothing is written and an empty result is right.
- Added tests for quoted operators, the dir stack, symlinked parent folders, and fail-closed nesting. 138 tests pass, ./check reports All good, plugin validation passes. Committed and pushed.

## Files changed

- solution/lib/bashwrite.py
- solution/tests/test_bash_writes.py

## Where it stands

Done. The guard parses quoting itself now, so quoted text can no longer be mistaken for shell structure.
