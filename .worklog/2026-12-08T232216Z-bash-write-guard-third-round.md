# Bash write guard: third review round

## Their words

(No new message from the person. A third automated security review of the pushed commit flagged: fail-open on an unterminated quote, `$(...)` inside double quotes not parsed, backslash-newline continuations splitting a command, and pushd/popd options not modelled.)

## What I did

- I moved `$(...)` and backtick handling into the tokenizer. Outside quotes they open a nested command in the token stream; inside double quotes their bodies are collected and parsed as commands of their own, so `echo "$(rm src/legacy/old-list.js)"` is caught.
- Backslash-newline pairs are joined before tokenizing, `#` comments run to the end of the line, `$'...'` and `$"..."` are quoted strings, and a bare newline is a command separator inside the tokenizer rather than a textual replacement.
- A directory change the parser cannot follow (`cd "$DIR"`, `cd "$(mktemp -d)"`, `pushd -n`, `popd +1`) now marks the directory as unknown; from then on every relative write counts as touching the guarded paths (fail closed), absolute writes resolve normally, and an absolute `cd` makes the directory known again.
- I kept the unterminated-quote behaviour: bash rejects such a command, so nothing is written and counting it would be a false positive. I wrote that and the unknown-directory rule into the README limits.
- Added tests for substitutions inside quotes, continuations and comments, and the unknown-directory rule. 141 tests pass, ./check reports All good, plugin validation passes. Committed and pushed.

## Files changed

- solution/lib/bashwrite.py
- solution/tests/test_bash_writes.py
- README.md

## Where it stands

Done. The parser now handles the quoting and substitution shapes bash uses; what it cannot follow is treated conservatively and documented.
