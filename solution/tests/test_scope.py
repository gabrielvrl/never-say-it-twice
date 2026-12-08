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
sys.path.insert(0, os.path.join(SOLUTION, "hooks"))
import store  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SOLUTION, "hooks", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sp = _load("scope_pretool")
spr = _load("scope_prompt")


class ScopeBase(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        self.scratch = tempfile.mkdtemp()
        self._env = os.environ.get("CLAUDE_PROJECT_DIR")
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        for rel in ("src/api/users.ts", "src/api/v1/orders.ts", "src/web/page.tsx", "src/legacy/old.js",
                    "README.md"):
            self.touch(rel)
        data = store.load(self.project)
        self.api = store.add_rule(data, store.new_rule(
            "Validate every request body with zod.", "Unvalidated input crashed prod twice.", "Ana",
            when="2026-11-02T10:00:00Z", paths=["src/api/**"]))
        self.legacy = store.add_rule(data, store.new_rule(
            "Do not edit legacy code; add to src/web instead.", "Legacy is being deleted.", "Bo",
            when="2026-11-03T10:00:00Z", paths=["src/legacy/**"],
            guard={"tool": "Edit|Write", "paths": ["src/legacy/**"]}))
        self.deploy = store.add_rule(data, store.new_rule(
            "Run the smoke tests before deploying.", "A broken deploy took the site down.", "Cy",
            when="2026-11-04T10:00:00Z", tasks=["deploy"]))
        self.glob = store.add_rule(data, store.new_rule(
            "Use pnpm, never npm.", "Lockfile is pnpm's.", "Di", when="2026-11-05T10:00:00Z"))
        store.save(self.project, data)
        self.sid = "test-%d" % id(self)

    def tearDown(self):
        shutil.rmtree(self.project, ignore_errors=True)
        shutil.rmtree(self.scratch, ignore_errors=True)
        if self._env is None:
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
        else:
            os.environ["CLAUDE_PROJECT_DIR"] = self._env

    def touch(self, rel):
        p = os.path.join(self.project, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()

    def payload(self, **kw):
        p = {"session_id": self.sid, "cwd": self.project, "scratchpad_dir": self.scratch}
        p.update(kw)
        return p

    def run_hook(self, mod, payload):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mod.main(payload)
        out = buf.getvalue().strip()
        if not out:
            return ""
        obj = json.loads(out)
        hso = obj["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        return hso["additionalContext"]

    def tool(self, name, **ti):
        return self.run_hook(sp, self.payload(tool_name=name, tool_input=ti, hook_event_name="PreToolUse"))

    def prompt(self, text):
        return self.run_hook(spr, self.payload(prompt=text, hook_event_name="UserPromptSubmit"))


class PreToolTest(ScopeBase):
    def test_edit_in_scope(self):
        out = self.tool("Edit", file_path=os.path.join(self.project, "src/api/users.ts"))
        self.assertIn("Rules for src/api/users.ts (never-say-it-twice):", out)
        self.assertIn("Validate every request body", out)
        self.assertIn("why: Unvalidated input", out)
        self.assertIn("Ana, 2026-11-02", out)
        self.assertIn("applies: paths src/api/**", out)
        self.assertNotIn("pnpm", out)
        self.assertNotIn("legacy", out.lower())

    def test_edit_out_of_scope_is_silent(self):
        self.assertEqual(self.tool("Edit", file_path=os.path.join(self.project, "src/web/page.tsx")), "")
        self.assertEqual(self.tool("Read", file_path=os.path.join(self.project, "README.md")), "")

    def test_read_relative_path(self):
        out = self.tool("Read", file_path="src/api/v1/orders.ts")
        self.assertIn("Validate every request body", out)

    def test_guard_note(self):
        out = self.tool("Write", file_path=os.path.join(self.project, "src/legacy/new.js"))
        self.assertIn("Do not edit legacy code", out)
        self.assertIn("[enforced: repeated breaches are blocked]", out)

    def test_grep_folder(self):
        self.assertIn("Validate", self.tool("Grep", pattern="x", path=os.path.join(self.project, "src/api")))
        self.assertEqual(self.tool("Grep", pattern="x", path=os.path.join(self.project, "src")), "")

    def test_bash_two_files_one_in_scope(self):
        out = self.tool("Bash", command="cat ./src/web/page.tsx 'src/api/users.ts' | wc -l")
        self.assertIn("Rules for src/api/users.ts", out)
        self.assertIn("Validate", out)
        self.assertNotIn("legacy", out.lower())

    def test_bash_cd_target(self):
        out = self.tool("Bash", command="cd src/legacy && ls")
        self.assertIn("Do not edit legacy code", out)

    def test_bash_cd_then_relative(self):
        out = self.tool("Bash", command="cd src && sed -n 1p api/users.ts")
        self.assertIn("Validate", out)

    def test_bash_outside_project_ignored(self):
        outside = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(outside, "src/api"))
            open(os.path.join(outside, "src/api/users.ts"), "w").close()
            out = self.tool("Bash", command="cat %s/src/api/users.ts /etc/hosts ../x/y.ts" % outside)
            self.assertEqual(out, "")
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_bash_no_paths(self):
        self.assertEqual(self.tool("Bash", command="npm install"), "")

    def test_global_rules_never_injected(self):
        for rel in ("src/api/users.ts", "README.md", "src/legacy/old.js"):
            out = self.tool("Edit", file_path=os.path.join(self.project, rel))
            self.assertNotIn("pnpm", out)
            self.assertNotIn("smoke tests", out)

    def test_dedupe_same_dir_then_new_dir(self):
        self.assertIn("Validate", self.tool("Edit", file_path="src/api/users.ts"))
        self.assertEqual(self.tool("Edit", file_path="src/api/users.ts"), "")
        self.assertEqual(self.tool("Read", file_path="src/api/users.ts"), "")
        self.assertIn("Validate", self.tool("Edit", file_path="src/api/v1/orders.ts"))

    def test_dedupe_expires_after_25_calls(self):
        self.assertIn("Validate", self.tool("Edit", file_path="src/api/users.ts"))
        for _ in range(sp.TOOL_REPEAT_AFTER - 1):
            self.tool("Read", file_path="README.md")
        self.assertIn("Validate", self.tool("Edit", file_path="src/api/users.ts"))

    def test_state_file_holds_no_content(self):
        self.tool("Bash", command="cat src/api/users.ts")
        path = sp.state_path(self.payload())
        self.assertTrue(path.startswith(self.scratch))
        with open(path) as f:
            st = json.load(f)
        self.assertEqual(set(st), {"tool_calls", "prompts", "tool_shown", "prompt_shown"})
        self.assertEqual(st["tool_shown"][self.api["id"]]["dir"], "src/api")

    def test_retired_rule_not_shown(self):
        data = store.load(self.project)
        store.retire_rule(data, self.api["id"], "done")
        store.save(self.project, data)
        self.assertEqual(self.tool("Edit", file_path="src/api/users.ts"), "")

    def test_no_store_is_silent(self):
        os.remove(store.store_path(self.project))
        self.assertEqual(self.tool("Edit", file_path="src/api/users.ts"), "")


class PromptTest(ScopeBase):
    def test_task_match(self):
        out = self.prompt("Please DEPLOY the staging build")
        self.assertIn("Rules for this task (never-say-it-twice):", out)
        self.assertIn("smoke tests", out)
        self.assertIn("why: A broken deploy", out)
        self.assertIn("Cy, 2026-11-04", out)
        self.assertNotIn("pnpm", out)
        self.assertNotIn("Please", out)

    def test_task_inflection(self):
        self.assertIn("smoke tests", self.prompt("we are deploying tonight"))

    def test_task_negative(self):
        self.assertEqual(self.prompt("redeployment is not a word boundary; fix the css"), "")
        self.assertEqual(self.prompt("fix the login button colour"), "")

    def test_prompt_mentions_scoped_path(self):
        out = self.prompt("fix src/api/users.ts, it returns 500")
        self.assertIn("Validate every request body", out)
        self.assertNotIn("smoke", out)

    def test_prompt_mentions_scope_folder(self):
        self.assertIn("Validate", self.prompt("refactor `src/api`"))
        self.assertIn("Do not edit legacy", self.prompt("move the legacy helpers"))
        self.assertEqual(self.prompt("look at src/web/page.tsx"), "")

    def test_prompt_dedupe(self):
        self.assertIn("smoke", self.prompt("deploy now"))
        for _ in range(spr.sp.PROMPT_REPEAT_AFTER - 1):
            self.assertEqual(self.prompt("deploy again"), "")
        self.assertIn("smoke", self.prompt("deploy once more"))

    def test_empty_prompt(self):
        self.assertEqual(self.prompt(""), "")


class ByHandTest(ScopeBase):
    def test_run_sh(self):
        payload = self.payload(tool_name="Edit", tool_input={"file_path": "src/api/users.ts"})
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=SOLUTION, CLAUDE_PROJECT_DIR=self.project)
        out = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "scope_pretool"],
                             input=json.dumps(payload), capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0)
        self.assertIn("Validate", json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"])
        out = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "scope_prompt"],
                             input="not json", capture_output=True, text=True, env=env)
        self.assertEqual((out.returncode, out.stdout), (0, ""))
        out = subprocess.run([os.path.join(SOLUTION, "hooks", "run.sh"), "scope_prompt"],
                             input=json.dumps(self.payload(prompt="deploy it")), capture_output=True,
                             text=True, env=env)
        self.assertIn("smoke", json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main()
