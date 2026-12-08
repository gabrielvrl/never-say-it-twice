# Secret check on the full command

## Their words

(no new message; an automated security review of the last push flagged two points)

## What I did

The review said the masked-failure path checked for secret files only on the stripped command label, and that tool output is persisted. I made the hook check the whole original command for secret files before recording a masked failure, added a test, ran the suite (113 tests pass) and ./check (All good), committed and pushed. The second point I left as is: the stored error is already redacted, capped to a few lines, and quoted as data (not an instruction) when it becomes a lesson.

## Files changed

solution/hooks/success_post.py, solution/tests/test_failure_learning.py

## Where it stands

Done: main is pushed and up to date.
