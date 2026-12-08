# Bash write guard: fourth review round

## Their words

(No new message from the person. A fourth automated security review of the pushed commit flagged three tokenizer differentials in solution/lib/bashwrite.py: the global backslash-newline removal, comments interacting with that removal, and a `$(...)` scan inside double quotes that was not quote-aware.)

## What I did

- I removed the global backslash-newline replace. The tokenizer now drops a backslash-newline pair only where bash does (unquoted text and inside double quotes), so `echo \\` followed by a new line is an escaped backslash and the next line is its own command, and a comment ends at the raw newline.
- I added a quote-aware scanner for the end of a `$(...)` inside double quotes: it tracks single and double quotes, escapes, backticks, comments and nested substitutions, so a quoted `)` inside the substitution no longer ends it early. An unterminated substitution is parsed to the end of the command.
- I checked one of my own test expectations against bash itself: inside `$(...)`, `\"` is an escaped quote, so the first bare `)` really closes the substitution and the rest stays quoted text. The parser agrees with bash; I changed the test to the nested-double-quote form, which is the real bypass shape, and kept the escaped form as a negative case.
- Added tests for escaped backslashes before a newline, comments before a newline, continuations inside quotes, and the quote-aware substitution scan. 143 tests pass, ./check reports All good, plugin validation passes. Committed and pushed.

## Files changed

- solution/lib/bashwrite.py
- solution/tests/test_bash_writes.py

## Where it stands

Done. Line continuations and substitutions are handled where bash handles them, and the one disputed case was settled by running bash.
