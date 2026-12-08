# Bash write guard: seventh review round

## Their words

(No new message from the person. A seventh automated security review of the pushed commit flagged three cases in solution/lib/bashwrite.py: the `$'...'` decoder leaning on Python's escape rules instead of bash's digit counts, the separate line-joining pre-pass able to disagree with the tokenizer, and `$$'...'` read as ANSI-C quoting when bash reads it as the PID followed by a plain quote.)

## What I did

- I removed the line-joining pre-pass and folded continuation handling into the tokenizer, so one state machine decides everything. Backslash-newline pairs are skipped inline, including inside multi-character operators and `$(`, via a small look-ahead helper.
- I hand-wrote the `$'...'` decoder to bash's rules: `\x` takes one or two hex digits, `\u` one to four, `\U` one to eight, octal one to three digits, plus `\cX`, `\e` and the simple escapes. Unknown escapes are kept literally, as bash does. No backslash-stripping fallback remains.
- ANSI-C quoting now starts only after an odd run of unescaped `$`, so `$$'x'` is the PID and a plain quote, in both the tokenizer and the substitution scanner.
- I ran each dollar-quote case through bash before asserting it. Two of my first assertions were wrong (one hid a bash syntax error at the end of the command); the tests now state exactly what bash does.
- Added tests for the PID case, escaped dollars, and the decoder's digit counts. 149 tests pass, ./check reports All good, plugin validation passes. Committed and pushed.

## Files changed

- solution/lib/bashwrite.py
- solution/tests/test_bash_writes.py

## Where it stands

Done. The tokenizer is a single lexer that follows bash on continuations, ANSI-C quoting and `$$`, each case checked against bash.
