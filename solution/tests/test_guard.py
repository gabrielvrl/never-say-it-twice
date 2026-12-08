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

_spec = importlib.util.spec_from_file_location("guard_pretool", os.path.join(SOLUTION, "hooks", "guard_pretool.py"))
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

NPM_GUARD = {"tool": "Bash", "pattern": r"\bnpm (install|i)\b"}
LEGACY_GUARD = {"tool": "Edit|Write", "paths": ["src/legacy/**"]}


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        self._saved = {k: os.environ.get(k) for k in ("CLAUDE_PROJECT_DIR", "NSIT_BLOCK_AFTER", "CLAUDE_PLUGIN_ROOT")}
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        os.environ["CLAUDE_PLUGIN_ROOT"] = "/fake/root"
        os.environ.pop("NSIT_BLOCK_AFTER", None)

    def tearDown(self):
        shutil.rmtree(self.project, ignore_errors=True)
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def add(self, text, guard_spec, why="the lockfile is pnpm's", who="Gabriel", **extra):
        data = store.load(self.project)
        rule = store.new_rule(text, why, who, when="2026-12-01T10:00:00Z", guard=guard_spec)
        rule.update(extra)
        store.add_rule(data, rule)
        store.save(self.project, data)
        return rule["id"]

    def rule(self, rid):
        return store.get_rule(store.load(self.project), rid)

    def call(self, tool, **tool_input):
        payload = {"session_id": "s", "cwd": self.project, "hook_event_name": "PreToolUse",
                   "tool_name": tool, "tool_input": tool_input, "tool_use_id": "t"}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            guard.main(payload)
        out = buf.getvalue().strip()
        return json.loads(out) if out else None

    def bash(self, command):
        return self.call("Bash", command=command)

    # --- Bash guard -------------------------------------------------------------

    def test_bash_reminds_then_denies(self):
        rid = self.add("Use pnpm, never npm, in this repo.", NPM_GUARD)
        out = self.bash("npm install lodash")
        hso = out["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        self.assertIn("breach 1 of 2", hso["additionalContext"])
        self.assertIn("Use pnpm", hso["additionalContext"])
        self.assertIn("retire " + rid, hso["additionalContext"])

        out = self.bash("npm i left-pad")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        reason = hso["permissionDecisionReason"]
        self.assertIn("Use pnpm, never npm", reason)
        self.assertIn("the lockfile is pnpm's", reason)
        self.assertIn("Gabriel", reason)
        self.assertIn("2026-12-01", reason)
        self.assertIn("broken 2 times", reason)
        self.assertIn("retire " + rid, reason)
        self.assertLess(len(reason), 700)

        # stays blocked
        out = self.bash("npm install")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_never_allow(self):
        self.add("Use pnpm", NPM_GUARD)
        for _ in range(3):
            out = self.bash("npm install")
            self.assertNotEqual(out["hookSpecificOutput"].get("permissionDecision"), "allow")

    def test_non_matching_and_echo_pass_silently(self):
        rid = self.add("Use pnpm", NPM_GUARD)
        self.assertIsNone(self.bash("pnpm install"))
        self.assertIsNone(self.bash("echo 'never run npm install here'"))
        self.assertIsNone(self.bash("# npm install"))
        self.assertEqual(self.rule(rid)["violations"], 0)

    def test_violations_persisted_with_history(self):
        rid = self.add("Use pnpm", NPM_GUARD)
        self.bash("npm install lodash")
        self.bash("npm install lodash")
        with open(store.store_path(self.project)) as f:
            raw = json.load(f)
        r = [x for x in raw["rules"] if x["id"] == rid][0]
        self.assertEqual(r["violations"], 2)
        events = [h for h in r["history"] if h["event"] == "violated"]
        self.assertEqual(len(events), 2)
        self.assertIn("npm install lodash", events[0]["note"])

    def test_note_never_holds_a_secret(self):
        token = "abcDEF123456" + "ghiJKL789012" + "mnoPQR"
        guard_spec = {"tool": "Bash", "pattern": r"\bcurl\b"}
        rid = self.add("Use the api client, not curl", guard_spec)
        out = self.bash('curl -H "Authorization: Bea' + 'rer ' + token + '" https://api.example.com')
        with open(store.store_path(self.project)) as f:
            raw = f.read()
        self.assertNotIn(token, raw)
        self.assertNotIn(token, json.dumps(out))
        note = [h for h in self.rule(rid)["history"] if h["event"] == "violated"][0]["note"]
        self.assertIn("curl", note)

    def test_secret_file_command_not_echoed(self):
        rid = self.add("Never cat env files", {"tool": "Bash", "pattern": r"\bcat\b"})
        out = self.bash("cat .env")
        self.assertNotIn(".env", json.dumps(out).replace("env files", ""))
        note = [h for h in self.rule(rid)["history"] if h["event"] == "violated"][0]["note"]
        self.assertEqual(note, "")

    def test_long_command_shown_truncated(self):
        self.add("Use pnpm", NPM_GUARD)
        cmd = "npm install " + " ".join("pkg%d" % i for i in range(100))
        out = self.bash(cmd)
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn(cmd, ctx)
        self.assertNotIn("pkg99", ctx)

    # --- Edit guard -------------------------------------------------------------

    def test_edit_guard_blocks_after_threshold(self):
        rid = self.add("Do not touch src/legacy; it is frozen", LEGACY_GUARD, why="being deleted next sprint")
        self.assertIsNone(self.call("Edit", file_path=os.path.join(self.project, "src/new/a.py")))
        out = self.call("Edit", file_path=os.path.join(self.project, "src/legacy/a.py"))
        self.assertIn("breach 1 of 2", out["hookSpecificOutput"]["additionalContext"])
        out = self.call("Write", file_path="src/legacy/b.py")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("being deleted next sprint", out["hookSpecificOutput"]["permissionDecisionReason"])
        out = self.call("MultiEdit", file_path=os.path.join(self.project, "src/legacy/c.py"))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        out = self.call("NotebookEdit", notebook_path=os.path.join(self.project, "src/legacy/n.ipynb"))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIsNone(self.call("Edit", file_path=os.path.join(self.project, "src/new/a.py")))
        self.assertEqual(self.rule(rid)["violations"], 4)

    def test_edit_guard_ignores_bash_and_vice_versa(self):
        self.add("Frozen", LEGACY_GUARD)
        self.add("Use pnpm", NPM_GUARD)
        self.assertIsNone(self.bash("vim src/legacy/a.py"))
        self.assertIsNone(self.call("Edit", file_path=os.path.join(self.project, "npm install")))

    # --- thresholds -------------------------------------------------------------

    def test_env_threshold(self):
        os.environ["NSIT_BLOCK_AFTER"] = "3"
        self.add("Use pnpm", NPM_GUARD)
        self.assertIn("breach 1 of 3", self.bash("npm i")["hookSpecificOutput"]["additionalContext"])
        self.assertIn("breach 2 of 3", self.bash("npm i")["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.bash("npm i")["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_bad_env_threshold_falls_back(self):
        os.environ["NSIT_BLOCK_AFTER"] = "lots"
        self.add("Use pnpm", NPM_GUARD)
        self.assertIn("breach 1 of 2", self.bash("npm i")["hookSpecificOutput"]["additionalContext"])

    def test_rule_threshold_overrides_env(self):
        os.environ["NSIT_BLOCK_AFTER"] = "5"
        self.add("Use pnpm", NPM_GUARD, block_after=1)
        self.assertEqual(self.bash("npm i")["hookSpecificOutput"]["permissionDecision"], "deny")

    # --- several rules ----------------------------------------------------------

    def test_several_rules_combined(self):
        a = self.add("Use pnpm", NPM_GUARD)
        b = self.add("No installs on Fridays", {"tool": "Bash", "pattern": r"install"}, block_after=1)
        out = self.bash("npm install")
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("No installs on Fridays", hso["permissionDecisionReason"])
        self.assertEqual(self.rule(a)["violations"], 1)
        self.assertEqual(self.rule(b)["violations"], 1)

    def test_several_reminders_combined(self):
        self.add("Use pnpm", NPM_GUARD)
        self.add("Ask before installing", {"tool": "Bash", "pattern": r"install"})
        ctx = self.bash("npm install")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Use pnpm", ctx)
        self.assertIn("Ask before installing", ctx)

    # --- robustness ---------------------------------------------------------------

    def test_malformed_regex_skipped(self):
        bad = self.add("Broken", {"tool": "Bash", "pattern": "npm (install"})
        good = self.add("Use pnpm", NPM_GUARD)
        out = self.bash("npm install")
        self.assertIn("Use pnpm", out["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("Broken", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.rule(bad)["violations"], 0)
        self.assertEqual(self.rule(good)["violations"], 1)

    def test_malformed_guards_skipped(self):
        for g in ({"tool": "Bash"}, {"tool": "Edit|Write", "paths": "src/**"}, {"pattern": "npm"},
                  "bash:npm", {"tool": 3, "pattern": "npm"}, {"tool": "Bash", "pattern": ""}):
            self.add("Weird", g)
        self.assertIsNone(self.bash("npm install"))
        self.assertIsNone(self.call("Edit", file_path=os.path.join(self.project, "src/a.py")))

    def test_missing_input_not_counted(self):
        rid = self.add("Use pnpm", NPM_GUARD)
        self.add("Frozen", LEGACY_GUARD)
        self.assertIsNone(self.call("Bash"))
        self.assertIsNone(self.call("Edit"))
        self.assertIsNone(self.call("Bash", command=""))
        self.assertEqual(self.rule(rid)["violations"], 0)

    def test_unreadable_store_does_nothing(self):
        path = store.store_path(self.project)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("{not json")
        self.assertIsNone(self.bash("npm install"))
        with open(path) as f:
            self.assertEqual(f.read(), "{not json")

    def test_no_store_does_nothing(self):
        self.assertIsNone(self.bash("npm install"))
        self.assertFalse(os.path.exists(store.store_path(self.project)))

    def test_retired_rules_not_enforced(self):
        rid = self.add("Use pnpm", NPM_GUARD, block_after=1)
        data = store.load(self.project)
        store.retire_rule(data, rid, "moved to npm")
        store.save(self.project, data)
        self.assertIsNone(self.bash("npm install"))
        self.assertEqual(self.rule(rid)["violations"], 0)

    def test_other_tools_ignored(self):
        self.add("Use pnpm", NPM_GUARD)
        self.assertIsNone(self.call("Read", file_path="npm install"))

    def test_run_sh_end_to_end(self):
        self.add("Use pnpm", NPM_GUARD, block_after=1)
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "npm install"}, "cwd": self.project})
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=SOLUTION, CLAUDE_PROJECT_DIR=self.project)
        res = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "guard_pretool"], input=payload,
                             capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        res = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "guard_pretool"], input="garbage",
                             capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")


if __name__ == "__main__":
    unittest.main()


class EchoBypassTest(unittest.TestCase):
    def test_compound_echo_is_not_exempt(self):
        import guard_pretool as gp
        guard = {"tool": "Bash", "pattern": r"\bnpm (i|install)\b"}
        self.assertFalse(gp._bash_guard_matches(guard, "echo npm install is banned"))
        self.assertTrue(gp._bash_guard_matches(guard, "echo hi; npm install"))
        self.assertTrue(gp._bash_guard_matches(guard, "echo $(npm install)"))
        self.assertTrue(gp._bash_guard_matches(guard, "# comment\nnpm install"))
