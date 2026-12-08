import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import store  # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.project)

    def test_load_missing_is_empty(self):
        d = store.load(self.project)
        self.assertEqual(d["rules"], [])
        self.assertEqual(d["failures"], [])

    def test_load_corrupt_is_empty(self):
        path = store.store_path(self.project)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("{not json")
        self.assertEqual(store.load(self.project)["rules"], [])

    def test_add_save_load_roundtrip(self):
        d = store.load(self.project)
        r = store.new_rule("Use pnpm, never npm", "lockfile is pnpm's", "Gabriel", paths=["src/**"], tasks=["install"])
        store.add_rule(d, r)
        store.save(self.project, d)
        d2 = store.load(self.project)
        self.assertEqual(len(d2["rules"]), 1)
        got = d2["rules"][0]
        for k in ("id", "text", "why", "who", "when", "applies_to", "status", "history", "kind", "source"):
            self.assertIn(k, got)
        self.assertEqual(got["who"], "Gabriel")
        self.assertEqual(got["applies_to"]["paths"], ["src/**"])
        self.assertEqual(got["status"], "active")

    def test_save_redacts(self):
        d = store.load(self.project)
        store.add_rule(d, store.new_rule("token is ghp_" + "A" * 36, "API_KEY=abcd1234efgh", "me"))
        store.save(self.project, d)
        with open(store.store_path(self.project)) as f:
            raw = f.read()
        self.assertNotIn("ghp_", raw)
        self.assertNotIn("abcd1234efgh", raw)
        self.assertIn("[redacted]", raw)

    def test_find_similar_and_replace(self):
        d = store.load(self.project)
        old = store.add_rule(d, store.new_rule("Use pnpm instead of npm for installs", "lockfile", "A"))
        sim = store.find_similar(d, "Use pnpm, not npm, for installs")
        self.assertIs(sim, old)
        self.assertIsNone(store.find_similar(d, "Deploy only on Tuesdays"))
        new = store.new_rule("Use pnpm, not yarn or npm, for installs", "lockfile; yarn also breaks it", "B")
        store.replace_rule(d, old["id"], new)
        self.assertEqual(old["status"], "retired")
        self.assertIn(new["id"], old["status_reason"])
        self.assertEqual([r["id"] for r in store.active_rules(d)], [new["id"]])
        self.assertEqual(new["history"][-1]["event"], "replaced")

    def test_retire_stale_reactivate_violation(self):
        d = store.load(self.project)
        r = store.add_rule(d, store.new_rule("x", "y", "z"))
        store.retire_rule(d, r["id"], "condition met")
        self.assertEqual(r["status"], "retired")
        self.assertEqual(r["status_reason"], "condition met")
        store.reactivate(d, r["id"])
        self.assertEqual(r["status"], "active")
        store.mark_stale(d, r["id"], "file gone")
        self.assertEqual(r["status"], "stale")
        self.assertEqual(store.record_violation(d, r["id"], "ran npm"), 1)
        self.assertEqual(store.record_violation(d, r["id"]), 2)
        self.assertEqual(store.record_violation(d, "nope"), 0)

    def test_glob_and_scope(self):
        gm = store.glob_match
        self.assertTrue(gm("src/api/**", "src/api/users/x.ts"))
        self.assertTrue(gm("src/api/**", "src/api/x.ts"))
        self.assertFalse(gm("src/api/**", "src/apix/x.ts"))
        self.assertTrue(gm("**/*.test.ts", "a/b/c.test.ts"))
        self.assertTrue(gm("**/*.test.ts", "c.test.ts"))
        self.assertTrue(gm("prisma/", "prisma/schema.prisma"))
        self.assertTrue(gm("prisma", "prisma/schema.prisma"))
        self.assertTrue(gm("./prisma/**", "./prisma/schema.prisma"))
        self.assertTrue(gm(".claude/**", ".claude/settings.json"))
        self.assertFalse(gm("prisma", "src/prisma.ts"))
        self.assertTrue(gm("*.md", "README.md"))
        self.assertFalse(gm("*.md", "docs/README.md"))
        r = store.new_rule("t", "w", "who", paths=["src/api/**"], tasks=["deploy", "release"])
        self.assertTrue(store.path_applies(r, "src/api/a.ts"))
        self.assertFalse(store.path_applies(r, "src/web/a.ts"))
        self.assertTrue(store.task_applies(r, "please Deploy to staging"))
        self.assertFalse(store.task_applies(r, "fix the tests"))
        self.assertFalse(store.is_global(r))
        g = store.new_rule("t", "w", "who")
        self.assertTrue(store.is_global(g))
        self.assertTrue(store.path_applies(g, "anything"))
        self.assertTrue(store.task_applies(g, "anything"))

    def test_rel_path(self):
        self.assertEqual(store.rel_path(self.project, os.path.join(self.project, "a", "b.ts")), "a/b.ts")
        self.assertEqual(store.rel_path(self.project, "a/b.ts"), "a/b.ts")
        self.assertEqual(store.rel_path(self.project, "/etc/passwd"), "")
        self.assertEqual(store.rel_path(self.project, ""), "")

    def test_format_rule(self):
        r = store.new_rule("Use pnpm", "lockfile", "Gabriel", when="2026-12-08T10:00:00Z", paths=["src/**"],
                           until={"type": "path_exists", "value": "pnpm-lock.yaml"})
        line = store.format_rule(r)
        self.assertIn("Use pnpm", line)
        self.assertIn("why: lockfile", line)
        self.assertIn("from: Gabriel, 2026-12-08", line)
        self.assertIn("applies: paths src/**", line)
        self.assertIn("until: path_exists pnpm-lock.yaml", line)
        self.assertIn("applies: everywhere", store.format_rule(store.new_rule("a", "b", "c")))

    def test_truncate(self):
        self.assertEqual(store.truncate("abc"), "abc")
        t = store.truncate("x" * 20000)
        self.assertLessEqual(len(t), 9000)
        self.assertIn("memory.json", t)

    def test_failures(self):
        d = store.load(self.project)
        f = store.add_failure(d, "npm test", "ERR " + "e" * 1000, "s1")
        self.assertLessEqual(len(f["error"]), store.MAX_ERROR_CHARS)
        self.assertEqual(len(store.pending_failures(d)), 1)
        store.resolve_failure(d, f["id"], "used pnpm test")
        self.assertEqual(store.pending_failures(d), [])
        for i in range(store.MAX_FAILURES + 10):
            store.add_failure(d, "c%d" % i, "e", "s")
        self.assertEqual(len(d["failures"]), store.MAX_FAILURES)

    def test_cli_add_list_retire(self):
        rc = store.main(["--project", self.project, "add", "--text", "Use pnpm, never npm", "--why", "lockfile",
                         "--who", "Gabriel", "--paths", "src/**,prisma/**", "--tasks", "install",
                         "--until", "path_exists:yarn.lock", "--guard", r"bash:\bnpm (i|install)\b"])
        self.assertEqual(rc, 0)
        d = store.load(self.project)
        r = d["rules"][0]
        self.assertEqual(r["applies_to"]["paths"], ["src/**", "prisma/**"])
        self.assertEqual(r["until"], {"type": "path_exists", "value": "yarn.lock"})
        self.assertEqual(r["guard"]["tool"], "Bash")
        # a similar rule replaces the old one
        store.main(["--project", self.project, "add", "--text", "Use pnpm (never npm) in this repo", "--why", "lockfile"])
        d = store.load(self.project)
        self.assertEqual(len(store.active_rules(d)), 1)
        self.assertEqual(d["rules"][0]["status"], "retired")
        # text_in_file until, and env dumps refused
        self.assertEqual(store.main(["--project", self.project, "add", "--text", "A=1\nB=2", "--why", "w"]), 2)
        store.main(["--project", self.project, "add", "--no-replace", "--text", "Deploy on Tuesdays only", "--why", "ops",
                    "--until", "text_in_file:\"version\": \"2@package.json"])
        d = store.load(self.project)
        u = [r for r in d["rules"] if r["text"].startswith("Deploy")][0]["until"]
        self.assertEqual(u, {"type": "text_in_file", "value": '"version": "2', "path": "package.json"})
        self.assertEqual(store.main(["--project", self.project, "retire", d["rules"][-1]["id"], "--reason", "done"]), 0)
        self.assertEqual(store.main(["--project", self.project, "list"]), 0)
        self.assertEqual(store.main(["--project", self.project, "show", "nope"]), 1)


if __name__ == "__main__":
    unittest.main()


class StatusTests(unittest.TestCase):
    def test_status_groups_everything(self):
        project = tempfile.mkdtemp()
        try:
            d = store.load(project)
            self.assertIn("(nothing recorded yet)", store.status_text(d))
            a = store.add_rule(d, store.new_rule("Use pnpm, never npm.", "lockfile", "Dana", when="2026-12-08T10:00:00Z"))
            store.record_violation(d, a["id"], "npm i")
            store.add_rule(d, store.new_rule("`npm test` fails; use `pnpm test`.", "vitest missing", "Claude (observed)", kind="lesson"))
            s = store.add_rule(d, store.new_rule("Leave src/legacy alone.", "Sam rewrites it", "Sam", paths=["src/legacy/**"]))
            store.mark_stale(d, s["id"], "src/legacy no longer exists")
            r = store.add_rule(d, store.new_rule("Deploy Tuesdays.", "ops", "Ops"))
            store.retire_rule(d, r["id"], "team changed its mind")
            store.add_failure(d, "yarn test", "yarn: command not found", "s1")
            out = store.status_text(d)
            for needle in ["Lessons from failures (active) (1)", "Active rules and decisions (1)", "Possibly stale", "Retired (1)",
                           "why: lockfile", "from: Dana, 2026-12-08", "applies: paths src/legacy/**", "breaches: 1",
                           "stale: src/legacy no longer exists", "retired: team changed its mind",
                           "Failed commands not yet explained (1)", "`yarn test`"]:
                self.assertIn(needle, out)
            self.assertEqual(store.main(["--project", project, "status"]), 0)
        finally:
            shutil.rmtree(project)
