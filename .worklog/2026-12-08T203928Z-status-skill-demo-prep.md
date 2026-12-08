# Status skill, demo prep, submission text

## Their words

Great work. Two things, then we're done:

1. Add the /never-say-it-twice:status skill (lists active, retired and stale rules with why/who/when/where, plus lessons). Keep it small, test it, run ./check, commit and push. Skip the cue false-positive tuning.

2. Prepare everything for my demo video (max 3 min, screen recording, on a project of my own, no client code):
   - Create a clean demo project folder outside this repo (small, realistic, e.g. a tiny Node/TS app with a src/legacy folder and a test script) and commit it there.
   - Give me an exact recording script: what I type in each session, in order, and what should appear on screen, covering: recording a decision with who/when/why, recall in a new session, a scoped rule showing up only in its folder, a reminder then a block on repeat breach, a failure turning into a lesson, a rule retiring when its condition is met, and opening memory.json + the CLAUDE.md block to show what was kept and where. Keep it under 3 minutes.
   - Give me the exact ./try-plugin command to start each session.

3. Write the "Full description" for the hackathon submission form (about 150–250 words, plain English, based on the README), and confirm the answers: does ./check pass (yes/no) and does the plugin call a model or the network (yes/no).

Keep the work log as usual.

## What I did

1. I added a `status` command to the store CLI (lessons, active rules, stale and retired rules with why/who/when/where and the end reason, breach counts, failed commands not yet explained), a small skills/status/SKILL.md that runs it, a unit test, and a README mention. 113 tests pass, plugin validates, ./check is All good; committed and pushed to main.

2. I created a small Node demo project (shoplist: a shopping-list module, a config module whose tests require APP_ENV=test, a src/legacy folder, node's built-in test runner, its own CLAUDE.md) in a folder next to this repo, outside it, and committed it there in its own git repo. I verified that `npm test` fails with a clear APP_ENV error and `APP_ENV=test npm test` passes, so the failure-to-lesson moment is deterministic. The recording script, the try-plugin commands, the submission description and the yes/no answers are in my reply.

## Files changed

README.md, solution/lib/store.py, solution/skills/status/SKILL.md, solution/tests/test_store.py (plus the demo project in its own repository outside this one)

## Where it stands

Done. Left for them: record the video following the script, submit the form.
