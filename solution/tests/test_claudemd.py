import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import claudemd  # noqa: E402
import store  # noqa: E402


def read(p):
    with open(p) as f:
        return f.read()


class ClaudeMdTests(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.project, "src", "legacy"))
        self.root = os.path.join(self.project, "CLAUDE.md")

    def tearDown(self):
        shutil.rmtree(self.project)

    def test_block_created_replaced_removed(self):
        with open(self.root, "w") as f:
            f.write("# My project\n\n- Run tests before pushing.\n")
        d = store.load(self.project)
        r = store.add_rule(d, store.new_rule("Use pnpm, never npm.", "lockfile is pnpm's", "Dana", when="2026-12-08T10:00:00Z"))
        store.save(self.project, d)
        c = read(self.root)
        self.assertIn("# My project", c)
        self.assertIn("- Run tests before pushing.", c)
        self.assertEqual(c.count(claudemd.START), 1)
        self.assertIn("- Use pnpm, never npm. Why: lockfile is pnpm's. (Dana, 2026-12-08)", c)
        # replace: old line gone, new line in, still one block
        new = store.new_rule("Use pnpm, never npm or yarn.", "lockfile", "Dana")
        store.replace_rule(d, r["id"], new)
        store.save(self.project, d)
        c = read(self.root)
        self.assertEqual(c.count(claudemd.START), 1)
        self.assertNotIn("never npm.", c)
        self.assertIn("never npm or yarn.", c)
        # retire: block removed, human text kept
        store.retire_rule(d, new["id"], "done")
        store.save(self.project, d)
        c = read(self.root)
        self.assertNotIn(claudemd.START, c)
        self.assertIn("- Run tests before pushing.", c)

    def test_scoped_rule_goes_to_folder_and_lessons_stay_out(self):
        d = store.load(self.project)
        store.add_rule(d, store.new_rule("Do not edit src/legacy during the migration.", "Sam rewrites it", "Sam",
                                         paths=["src/legacy/**"], until={"type": "path_missing", "value": "src/legacy"}))
        store.add_rule(d, store.new_rule("`npm test` fails; use `pnpm test`.", "jest missing", "Claude (observed)", kind="lesson"))
        store.save(self.project, d)
        sub = os.path.join(self.project, "src", "legacy", "CLAUDE.md")
        self.assertTrue(os.path.exists(sub))
        self.assertIn("Do not edit src/legacy", read(sub))
        self.assertIn("until path missing src/legacy", read(sub))
        self.assertFalse(os.path.exists(self.root))  # lesson not mirrored, so no root block
        # folder rule retired: its CLAUDE.md (only our block) is deleted
        store.retire_rule(d, d["rules"][0]["id"], "migration done")
        store.save(self.project, d)
        self.assertFalse(os.path.exists(sub))

    def test_duplicate_human_line_is_replaced(self):
        with open(self.root, "w") as f:
            f.write("# P\n- Always use pnpm instead of npm for installs\n- Keep functions small.\n")
        d = store.load(self.project)
        store.add_rule(d, store.new_rule("Use pnpm instead of npm for installs.", "lockfile", "Dana"))
        store.save(self.project, d)
        c = read(self.root)
        self.assertNotIn("Always use pnpm instead of npm for installs", c)
        self.assertIn("- Keep functions small.", c)
        self.assertEqual(c.count("pnpm"), 1)

    def test_idempotent_and_redacted(self):
        d = store.load(self.project)
        store.add_rule(d, store.new_rule("Rotate the key", "old one is ghp_" + "A" * 36, "me"))
        store.save(self.project, d)
        c = read(self.root)
        self.assertNotIn("ghp_", c)
        mtime = os.path.getmtime(self.root)
        self.assertEqual(claudemd.sync(self.project, store.load(self.project)), [])
        self.assertEqual(os.path.getmtime(self.root), mtime)


if __name__ == "__main__":
    unittest.main()


class ContainmentTests(unittest.TestCase):
    def test_traversal_and_symlink_targets_are_refused(self):
        project = tempfile.mkdtemp()
        outside = tempfile.mkdtemp()
        try:
            os.symlink(outside, os.path.join(project, "linked"))
            d = store.load(project)
            store.add_rule(d, store.new_rule("a", "b", "c", paths=["../**"]))
            store.add_rule(d, store.new_rule("d", "e", "f", paths=["linked/**"]))
            store.save(project, d)
            self.assertFalse(os.path.exists(os.path.join(outside, "CLAUDE.md")))
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(project), "CLAUDE.md")) and
                             claudemd.START in read(os.path.join(os.path.dirname(project), "CLAUDE.md")))
            self.assertIn("- a.", read(os.path.join(project, "CLAUDE.md")))  # both fall back to the root
        finally:
            shutil.rmtree(project)
            shutil.rmtree(outside)
