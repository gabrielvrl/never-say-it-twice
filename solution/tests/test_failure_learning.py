"""Tests for hooks/failure_post.py and hooks/success_post.py (learning from failures)."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "hooks"))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import failure_post  # noqa: E402
import store  # noqa: E402
import success_post  # noqa: E402

TOKEN = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0" * 2


class Base(unittest.TestCase):
    def setUp(self):
        self.old_env = os.environ.pop("CLAUDE_PROJECT_DIR", None)
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        if self.old_env is not None:
            os.environ["CLAUDE_PROJECT_DIR"] = self.old_env

    def payload(self, command, session="s1", **extra):
        p = {"session_id": session, "cwd": self.dir, "transcript_path": "",
             "tool_name": "Bash", "tool_input": {"command": command}}
        p.update(extra)
        return p

    def fail(self, command, error="boom", session="s1"):
        p = self.payload(command, session, hook_event_name="PostToolUseFailure", error=error)
        return self._run(failure_post.main, p)

    def ok(self, command, session="s1", response=None):
        resp = response if response is not None else {"stdout": "ok", "stderr": "", "interrupted": False}
        p = self.payload(command, session, hook_event_name="PostToolUse", tool_response=resp)
        return self._run(success_post.main, p)

    def _run(self, fn, payload):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(payload)
        return buf.getvalue()

    def data(self):
        return store.load(self.dir)

    def raw(self):
        path = store.store_path(self.dir)
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()


class FailureRecording(Base):
    def test_records_with_redaction_and_truncation(self):
        cmd = "curl -H 'Authorization: Bearer " + TOKEN + "' https://api.example.com/" + "x" * 400
        err = "\n".join("line %d error" % i for i in range(50)) + " " + TOKEN
        out = self.fail(cmd, "token " + TOKEN + "\n" + err)
        ctx = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "PostToolUseFailure")
        self.assertIn("recorded that `curl", ctx["additionalContext"])
        self.assertNotIn(TOKEN, out)
        f = self.data()["failures"]
        self.assertEqual(len(f), 1)
        self.assertLessEqual(len(f[0]["command"]), 300)
        self.assertLessEqual(len(f[0]["error"]), 400)
        self.assertLessEqual(len(f[0]["error"].splitlines()), failure_post.MAX_ERROR_LINES)
        self.assertNotIn(TOKEN, self.raw())
        self.assertEqual(f[0]["session_id"], "s1")
        self.assertFalse(f[0]["resolved"])

    def test_secret_file_command_stores_nothing(self):
        for cmd in ("cat .env", "source .env && npm start", "printenv", "env | grep KEY",
                    "cat config/credentials.json", "export FOO=bar"):
            self.assertEqual(self.fail(cmd, "nope"), "", cmd)
        self.assertEqual(self.data()["failures"], [])

    def test_harmless_shell_options_are_recorded(self):
        self.fail("set -e && npm test", "fail")
        self.fail("env NODE_ENV=test npm test", "fail")
        self.assertEqual(len(self.data()["failures"]), 2)

    def test_env_dump_error_stores_nothing(self):
        self.assertEqual(self.fail("npm start", "DB_HOST=x\nDB_USER=y\nDB_PASS=z\n"), "")
        self.assertEqual(self.data()["failures"], [])

    def test_dedupe_in_session(self):
        self.fail("npm test", "fail 1")
        self.assertEqual(self.fail("npm test", "fail 2"), "")
        self.assertEqual(len(self.data()["failures"]), 1)
        self.fail("npm test", "fail 3", session="s2")
        self.assertEqual(len(self.data()["failures"]), 2)

    def test_nonzero_exit_via_post_tool_use_is_a_failure(self):
        out = self.ok("make build", response={"stdout": "", "stderr": "make: *** No rule", "exit_code": 2})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        f = self.data()["failures"]
        self.assertEqual(len(f), 1)
        self.assertIn("No rule", f[0]["error"])
        self.ok("make all", response={"stderr": "", "is_error": True})
        self.ok("sleep 100", response={"interrupted": True})
        self.assertEqual(len(self.data()["failures"]), 3)
        self.assertEqual(self.data()["rules"], [])


class Learning(Base):
    def test_similar_success_creates_lesson(self):
        self.fail("npm install", "npm ERR! code EUNSUPPORTEDPROTOCOL\nnpm ERR! workspace: protocol")
        out = self.ok("pnpm install")
        self.assertIn("kept a lesson", out)
        d = self.data()
        self.assertEqual(len(d["rules"]), 1)
        r = d["rules"][0]
        self.assertEqual(r["kind"], "lesson")
        self.assertEqual(r["source"], "failure")
        self.assertEqual(r["text"], "`npm install` fails here; use `pnpm install` instead.")
        self.assertIn("EUNSUPPORTEDPROTOCOL", r["why"])
        self.assertEqual(r["who"], "Claude (observed)")
        self.assertTrue(r["when"])
        self.assertEqual(r["applies_to"], {"paths": [], "tasks": ["pnpm"]})
        self.assertTrue(d["failures"][0]["resolved"])
        self.assertIn("worked: pnpm install", d["failures"][0]["resolution"])

    def test_python_m_and_cd_prefix(self):
        self.fail("pytest tests/", "zsh: command not found: pytest")
        self.assertIn("kept a lesson", self.ok("cd backend && FOO=1 python3 -m pytest tests/"))

    def test_identical_retry_no_lesson(self):
        self.fail("npm test", "1 failing")
        self.assertEqual(self.ok("npm test"), "")
        d = self.data()
        self.assertEqual(d["rules"], [])
        self.assertTrue(d["failures"][0]["resolved"])
        self.assertEqual(d["failures"][0]["resolution"], "same command succeeded on retry")

    def test_second_similar_lesson_replaces(self):
        self.fail("npm install", "npm ERR! one")
        self.ok("pnpm install")
        self.fail("npm install", "npm ERR! two")
        self.ok("pnpm install --frozen-lockfile")
        d = self.data()
        active = store.active_rules(d)
        self.assertEqual(len(active), 1)
        self.assertIn("--frozen-lockfile", active[0]["text"])
        retired = [r for r in d["rules"] if r["status"] == "retired"]
        self.assertEqual(len(retired), 1)
        self.assertIn("replaced by", retired[0]["status_reason"])

    def test_unrelated_success_does_nothing(self):
        self.fail("git push origin main", "rejected")
        self.assertEqual(self.ok("git pull origin main"), "")
        self.assertEqual(self.ok("ls -la"), "")
        self.assertEqual(self.data()["rules"], [])
        self.assertFalse(self.data()["failures"][0]["resolved"])

    def test_other_recent_session_counts_old_does_not(self):
        self.fail("npm install", "npm ERR! x", session="old")
        self.assertIn("kept a lesson", self.ok("pnpm install", session="new"))
        self.fail("yarn build", "error", session="older")
        d = self.data()
        d["failures"][-1]["when"] = "2020-01-01T00:00:00Z"
        store.save(self.dir, d)
        self.assertEqual(self.ok("pnpm build", session="new"), "")

    def test_secret_in_error_never_reaches_memory(self):
        self.fail("npm publish", "npm ERR! 401 token " + TOKEN + " is invalid")
        out = self.ok("pnpm publish")
        self.assertNotIn(TOKEN, out)
        raw = self.raw()
        self.assertNotIn(TOKEN, raw)
        self.assertIn("[redacted]", raw)

    def test_nothing_printed_without_pending_failures(self):
        self.assertEqual(self.ok("npm test"), "")
        self.assertFalse(os.path.exists(store.store_path(self.dir)))

    def test_success_touching_secrets_makes_no_lesson(self):
        self.fail("npm start", "missing config")
        self.assertEqual(self.ok("source .env && npm start"), "")
        self.assertEqual(self.data()["rules"], [])


class ViaRunSh(Base):
    def test_run_sh_end_to_end(self):
        run = os.path.join(ROOT, "hooks", "run.sh")
        env = dict(os.environ)
        env.pop("CLAUDE_PROJECT_DIR", None)

        def call(name, payload):
            return subprocess.run([run, name], input=json.dumps(payload), capture_output=True,
                                  text=True, env=env, timeout=20)

        r = call("failure_post", self.payload("npm install", hook_event_name="PostToolUseFailure",
                                              error="npm ERR! nope"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("recorded that", r.stdout)
        r = call("success_post", self.payload("pnpm install", hook_event_name="PostToolUse",
                                              tool_response={"stdout": "done", "stderr": ""}))
        self.assertEqual(r.returncode, 0)
        self.assertIn("kept a lesson", r.stdout)
        r = call("success_post", {"garbage": True})
        self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()


class MaskedFailureTests(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        self.env = dict(os.environ)
        os.environ["CLAUDE_PROJECT_DIR"] = self.project

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.project)

    def test_pipe_to_tail_hides_exit_but_output_shows_failure(self):
        import success_post as sp
        resp = {"stdout": "> demo@ test\n> vitest\n\nsh: vitest: command not found\n ELIFECYCLE  Test failed.", "stderr": "", "interrupted": False}
        failed, err, core = sp.masked_failure("pnpm test 2>&1 | tail -30", resp)
        self.assertTrue(failed)
        self.assertEqual(core, "pnpm test")
        self.assertIn("vitest: command not found", err)
        self.assertFalse(sp.masked_failure("pnpm test 2>&1 | tail -30", {"stdout": "all 12 tests passed"})[0])
        self.assertFalse(sp.masked_failure("pnpm test", {"stdout": "command not found"})[0])  # no mask: exit code decides
        self.assertTrue(sp.masked_failure("npm run build || true", {"stdout": "npm ERR! missing script"})[0])
        self.assertFalse(sp.masked_failure("pnpm test 2>&1 | tee .env", {"stdout": "command not found"})[0])
        # end to end: recorded as a failure under the core command
        sp.main({"session_id": "m1", "cwd": self.project, "tool_name": "Bash",
                 "tool_input": {"command": "pnpm test 2>&1 | tail -30"}, "tool_response": resp})
        d = store.load(self.project)
        self.assertEqual([f["command"] for f in store.pending_failures(d)], ["pnpm test"])
