"""Tests for hooks/prompt_cues.py (UserPromptSubmit decision-cue detection)."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "hooks"))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import prompt_cues  # noqa: E402

SECRET = "sk-ant-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"


def run_main(prompt):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        prompt_cues.main({"prompt": prompt, "hook_event_name": "UserPromptSubmit", "cwd": "/tmp"})
    return buf.getvalue()


class CueDetection(unittest.TestCase):
    def test_positives(self):
        cases = {
            "From now on use pnpm for every install": "from now on",
            "Please always run the linter before committing": "always",
            "We decided to keep the old API for clients": "we decided",
            "Leave the src/legacy folder alone please": "leave ... alone",
            "Don't ever push directly to main": "don't ever",
            "Decision: we ship on Fridays only": "decision:",
            "Use httpx instead of requests here": "instead of",
            "We use tabs in the Go code": "we use",
            "Keep the feature flag off until the launch": "until",
            "Make sure the migrations are reversible": "make sure",
        }
        for prompt, label in cases.items():
            with self.subTest(prompt=prompt):
                got, is_retire = prompt_cues.find_cue(prompt)
                self.assertEqual(got, label)
                self.assertFalse(is_retire)

    def test_retire_cues_win(self):
        for prompt, label in {
            "We no longer need to always use npm": "no longer",
            "The freeze is not in effect anymore, go ahead": "not anymore",
            "Forget what I said about the staging server": "forget",
            "Stop doing the manual version bump please": "stop doing",
        }.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(prompt_cues.find_cue(prompt), (label, True))
                out = json.loads(run_main(prompt))
                ctx = out["hookSpecificOutput"]["additionalContext"]
                self.assertTrue(ctx.index("retire") < ctx.index("record"))

    def test_case_insensitive(self):
        self.assertEqual(prompt_cues.find_cue("FROM NOW ON use the new client")[0], "from now on")

    def test_negatives(self):
        for prompt in [
            "Can you fix the failing test in utils",
            "What does this function return exactly",
            "Add a button to the settings page",
            "The forever loop in worker.py is slow",       # 'never'/'forget' only inside words
            "Refactor the preferences screen layout now",   # 'prefer' inside 'preferences'
            "Check the alwaysOn flag in config.ts",
        ]:
            with self.subTest(prompt=prompt):
                self.assertEqual(prompt_cues.find_cue(prompt), (None, False))
                self.assertEqual(run_main(prompt), "")

    def test_short_and_slash_prompts_are_silent(self):
        for prompt in ["never mind", "always", "do not", "/never-say-it-twice:remember from now on always use pnpm",
                       "  /compact we decided to always do this", "", None, 42]:
            with self.subTest(prompt=prompt):
                self.assertEqual(run_main(prompt), "")

    def test_output_shape(self):
        out = json.loads(run_main("From now on we always deploy from the release branch"))
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "UserPromptSubmit")
        self.assertIn("/never-say-it-twice:remember", hso["additionalContext"])
        self.assertIn("cue: 'from now on'", hso["additionalContext"])
        self.assertNotIn("permissionDecision", hso)

    def test_prompt_never_echoed(self):
        prompt = "From now on use the key %s for staging, never the prod one" % SECRET
        out = run_main(prompt)
        self.assertTrue(out)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("staging", out)
        # 'leave ... alone' spans arbitrary text; the label, not the span, is shown
        out = run_main("leave password=hunter2-%s alone in the config" % SECRET)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("hunter2", out)


class ViaRunSh(unittest.TestCase):
    def _run(self, payload, raw=None):
        with tempfile.TemporaryDirectory() as proj:
            env = dict(os.environ, CLAUDE_PLUGIN_ROOT=ROOT, CLAUDE_PROJECT_DIR=proj)
            p = subprocess.run([os.path.join(ROOT, "hooks", "run.sh"), "prompt_cues"],
                               input=raw if raw is not None else json.dumps(payload),
                               capture_output=True, text=True, env=env, timeout=20)
            self.assertEqual(p.returncode, 0)
            self.assertFalse(os.path.exists(os.path.join(proj, ".claude")))  # this hook writes nothing
            return p.stdout

    def test_cue_via_run_sh(self):
        out = self._run({"prompt": "We agreed to never touch the billing tables", "cwd": "/tmp"})
        self.assertIn("cue: 'never'", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_bad_input_is_silent(self):
        self.assertEqual(self._run(None, raw="not json"), "")
        self.assertEqual(self._run(None, raw=""), "")
        self.assertEqual(self._run(None, raw="[1,2]"), "")


if __name__ == "__main__":
    unittest.main()
