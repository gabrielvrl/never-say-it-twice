# End-to-end run and pipe fix

## Their words

(no new message since the last entry; this continues the same reply)

## What I did

I ran the three-session end-to-end test on a temp demo project with Claude started the way try-plugin does (project settings only, auto memory off, only this plugin loaded). Session 1: Claude invoked the remember skill on its own and recorded both standup decisions with who (the git user), when, why, scope (src/legacy/**), an until condition and guards; the managed blocks appeared in the root CLAUDE.md and in src/legacy/CLAUDE.md. Session 2: Claude recalled the pnpm rule with who set it and why, and refused to run npm. Session 3: Claude skipped npm, ran the tests with pnpm, they failed, but no failure was recorded.

I captured the real hook payloads with a throwaway dump hook, confirmed PostToolUseFailure fires for a plain failing command and that our hook records it in a real session, then read the session 3 transcript: Claude had run the tests piped through tail, so the exit status was masked and the call arrived as a success. I added masked-failure detection to the PostToolUse hook (a pipe to a filter or "|| true" plus failure markers in the output counts as a failure, recorded under the core command), with a test, a README note, and pushed. 112 unit tests pass, ./check reports All good, main is pushed and up to date.

## Files changed

README.md, solution/hooks/success_post.py, solution/tests/test_failure_learning.py

## Where it stands

Done: steps 0 to 9 are complete and pushed to main. Left for them: record the demo video and submit; optional polish if time allows.
