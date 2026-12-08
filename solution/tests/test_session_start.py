import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOLUTION = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SOLUTION, "lib"))
import store  # noqa: E402

_spec = importlib.util.spec_from_file_location("session_start", os.path.join(SOLUTION, "hooks", "session_start.py"))
ss = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ss)

ROOT = "/fake/plugin/root"


class SessionStartTest(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        self._env = os.environ.get("CLAUDE_PROJECT_DIR")
        os.environ["CLAUDE_PROJECT_DIR"] = self.project

    def tearDown(self):
        shutil.rmtree(self.project, ignore_errors=True)
        if self._env is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = self._env

    def touch(self, rel, content=""):
        p = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(content)

    def add(self, text, why="because", who="Gabriel", **kw):
        data = store.load(self.project)
        rule = store.add_rule(data, store.new_rule(text, why, who, when="2026-12-01T10:00:00Z", **kw))
        store.save(self.project, data)
        return rule["id"]

    def status(self, rid):
        return store.get_rule(store.load(self.project), rid)

    def run_hook(self, source="startup"):
        return ss.run_session_start(self.project, source, root=ROOT)

    # --- until ---------------------------------------------------------------

    def test_date_until(self):
        past = self.add("Freeze deploys", until={"type": "date", "value": "2000-01-01"})
        past_iso = self.add("Freeze merges", until={"type": "date", "value": "2000-01-01T00:00:00Z"})
        future = self.add("Use old API", until={"type": "date", "value": "2999-01-01"})
        text = self.run_hook()
        self.assertEqual(self.status(past)["status"], "retired")
        self.assertEqual(self.status(past_iso)["status"], "retired")
        self.assertEqual(self.status(future)["status"], "active")
        self.assertIn("condition met on", self.status(past)["status_reason"])
        self.assertIn("Retired just now", text)

    def test_path_exists_and_missing(self):
        a = self.add("Use the old page", until={"type": "path_exists", "value": "src/new-page.tsx"})
        b = self.add("Keep legacy shims", until={"type": "path_missing", "value": "src/legacy/"})
        self.touch("src/legacy/x.js")
        self.run_hook()
        self.assertEqual(self.status(a)["status"], "active")
        self.assertEqual(self.status(b)["status"], "active")
        self.touch("src/new-page.tsx")
        shutil.rmtree(os.path.join(self.project, "src", "legacy"))
        self.run_hook()
        self.assertEqual(self.status(a)["status"], "retired")
        self.assertIn("src/new-page.tsx now exists", self.status(a)["status_reason"])
        self.assertEqual(self.status(b)["status"], "retired")

    def test_text_in_file(self):
        self.touch("package.json", '{"dependencies": {}}')
        a = self.add("Pin react 17", until={"type": "text_in_file", "value": "react@18", "path": "package.json"})
        b = self.add("Mock the payments", until={"type": "text_not_in_file", "value": "dependencies",
                                                 "path": "package.json"})
        c = self.add("Missing file", until={"type": "text_not_in_file", "value": "x", "path": "nope.txt"})
        self.run_hook()
        for rid in (a, b, c):
            self.assertEqual(self.status(rid)["status"], "active")
        self.touch("package.json", '{"devDeps": "react@18"}')
        self.run_hook()
        self.assertEqual(self.status(a)["status"], "retired")
        self.assertEqual(self.status(b)["status"], "retired")
        self.assertEqual(self.status(c)["status"], "active")

    def test_manual_never_retires(self):
        a = self.add("Hold the redesign", until={"type": "manual", "value": "when PR 12 merges"})
        self.run_hook()
        self.assertEqual(self.status(a)["status"], "active")

    # --- stale ---------------------------------------------------------------

    def test_stale_missing_glob(self):
        self.touch("src/app.py")
        a = self.add("Legacy code is frozen", paths=["src/legacy/**"])
        b = self.add("App code style", paths=["src/**/*.py"])
        text = self.run_hook()
        self.assertEqual(self.status(a)["status"], "stale")
        self.assertIn("src/legacy/**", self.status(a)["status_reason"])
        self.assertEqual(self.status(b)["status"], "active")
        self.assertIn("Possibly stale", text)
        self.assertIn("retire <id>", text)

    def test_stale_missing_backticked_path(self):
        self.touch("src/api/client.ts")
        self.touch("src/components/Button.tsx")
        a = self.add("Never edit `src/old/db.ts` by hand")
        b = self.add("Wrap calls in `src/api/client.ts`; see `Button.tsx`",
                     why="Use `npm run build` and the `and/or` rule; `Next.js` style")
        c = self.add("Until `src/new.ts` exists keep the shim",
                     until={"type": "path_exists", "value": "src/new.ts"})
        self.run_hook()
        self.assertEqual(self.status(a)["status"], "stale")
        self.assertIn("src/old/db.ts no longer exists", self.status(a)["status_reason"])
        self.assertEqual(self.status(b)["status"], "active")
        self.assertEqual(self.status(c)["status"], "active")

    def test_stale_stays_listed_and_not_saved_twice(self):
        a = self.add("Never edit `src/old/db.ts`")
        self.run_hook()
        mtime = os.path.getmtime(store.store_path(self.project))
        text = self.run_hook()
        self.assertEqual(self.status(a)["status"], "stale")
        self.assertIn("Never edit", text)
        self.assertEqual(mtime, os.path.getmtime(store.store_path(self.project)))

    # --- output --------------------------------------------------------------

    def test_output_has_why_who_when_and_sections(self):
        self.touch("src/api/x.ts")
        self.add("Use pnpm, never npm", why="lockfile is pnpm's", who="Gabriel")
        self.add("Run migrations twice", why="flaky CI", kind="lesson", source="failure")
        self.add("Validate input", why="security", paths=["src/api/**"], tasks=["deploy"])
        text = self.run_hook()
        self.assertIn("Project memory (never-say-it-twice)", text)
        self.assertIn("why: lockfile is pnpm's", text)
        self.assertIn("from: Gabriel, 2026-12-01", text)
        self.assertIn("applies: everywhere", text)
        self.assertLess(text.index("Lessons from past failures"), text.index("Rules that apply everywhere"))
        self.assertIn("1 rule applies only to specific paths/tasks", text)
        self.assertIn("src/api/**", text)
        self.assertNotIn("Validate input", text)
        self.assertIn(os.path.join(ROOT, "lib", "store.py"), text)

    def test_empty_store(self):
        text = self.run_hook()
        self.assertEqual(len(text.splitlines()), 2)
        self.assertIn("memory is empty", text)
        self.assertIn("/never-say-it-twice:remember", text)
        self.assertFalse(os.path.exists(store.store_path(self.project)))

    def test_compact_is_shorter(self):
        self.touch("src/api/x.ts")
        self.add("Use pnpm", why="lockfile")
        self.add("Validate input", why="security", paths=["src/api/**"])
        self.add("Never edit `src/gone.ts`")
        full = self.run_hook("startup")
        compact = self.run_hook("compact")
        self.assertLess(len(compact), len(full))
        self.assertIn("Use pnpm", compact)
        self.assertNotIn("Possibly stale", compact)
        self.assertIn("To record a decision", compact)

    def test_truncation_keeps_footer(self):
        for i in range(300):
            self.add("Global rule number %d with some padding text to be long" % i, why="reason %d" % i)
        text = self.run_hook()
        self.assertLessEqual(len(text), 10000)
        self.assertIn("To record a decision", text)
        self.assertIn("[... cut", text)

    def test_main_prints_json(self):
        self.add("Use pnpm", why="lockfile")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ss.main({"source": "startup", "cwd": self.project})
        out = json.loads(buf.getvalue())
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("Use pnpm", out["hookSpecificOutput"]["additionalContext"])

    def test_run_sh_subprocess(self):
        self.add("Use pnpm", why="lockfile")
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=SOLUTION, CLAUDE_PROJECT_DIR=self.project)
        out = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "session_start"],
                             input='{"source":"startup"}', capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(out.returncode, 0)
        ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Use pnpm", ctx)
        self.assertIn(os.path.join(SOLUTION, "lib", "store.py"), ctx)
        bad = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "session_start"],
                             input="not json", capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()
