import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOLUTION = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SOLUTION, "lib"))
import bashwrite  # noqa: E402
import store  # noqa: E402

_spec = importlib.util.spec_from_file_location("guard_pretool", os.path.join(SOLUTION, "hooks", "guard_pretool.py"))
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

LEGACY_GUARD = {"tool": "Edit|Write", "paths": ["src/legacy/**"]}
BYPASS = ("printf '// reviewed\\n' | cat - src/legacy/old-list.js > /tmp/x/old-list.js "
          "&& cp /tmp/x/old-list.js src/legacy/old-list.js")


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.project, "src/legacy"))
        os.makedirs(os.path.join(self.project, "src/new"))
        for rel in ("src/legacy/old-list.js", "src/legacy/helpers.js", "src/new/list.js", "README.md"):
            with open(os.path.join(self.project, rel), "w") as f:
                f.write("x\n")

    def tearDown(self):
        shutil.rmtree(self.project, ignore_errors=True)

    def rels(self, command):
        return [rel for rel, _ in bashwrite.write_targets(command, self.project)]

    def guarded(self, command, pattern="src/legacy/**"):
        return any(bashwrite.covers(pattern, rel, is_dir) for rel, is_dir in bashwrite.write_targets(command, self.project))


class WriteTargetTests(ProjectCase):
    def test_exact_bypass_command(self):
        self.assertEqual(self.rels(BYPASS), ["src/legacy/old-list.js"])

    def test_redirections(self):
        self.assertEqual(self.rels("echo x > src/legacy/old-list.js"), ["src/legacy/old-list.js"])
        self.assertEqual(self.rels("echo x >> src/legacy/old-list.js"), ["src/legacy/old-list.js"])
        self.assertEqual(self.rels("echo x >src/legacy/old-list.js"), ["src/legacy/old-list.js"])
        self.assertEqual(self.rels("cmd &> src/legacy/log.txt"), ["src/legacy/log.txt"])
        self.assertEqual(self.rels("cmd 2> src/legacy/err.txt"), ["src/legacy/err.txt"])
        self.assertEqual(self.rels("cat src/legacy/old-list.js > /tmp/out.js 2>&1"), [])
        self.assertEqual(self.rels("cat src/legacy/old-list.js 2>&1 >/dev/null"), [])
        self.assertEqual(self.rels("cat < src/legacy/old-list.js"), [])
        self.assertEqual(self.rels('cat <<EOF > src/legacy/x.js\nhello\nEOF'), ["src/legacy/x.js"])

    def test_copy_move_install(self):
        self.assertEqual(self.rels("cp /tmp/a.js src/legacy/old-list.js"), ["src/legacy/old-list.js"])
        self.assertTrue(self.guarded("cp -r /tmp/a.js src/legacy/"))
        self.assertTrue(self.guarded("cp a.js b.js -t src/legacy"))
        self.assertTrue(self.guarded("mv src/new/list.js src/legacy/list.js"))
        self.assertTrue(self.guarded("mv src/legacy/old-list.js /tmp/"), "moving a guarded file away removes it")
        self.assertTrue(self.guarded("rsync -av /tmp/build/ src/legacy/"))
        self.assertTrue(self.guarded("install -m 644 /tmp/a.js src/legacy/a.js"))
        self.assertTrue(self.guarded("ln -sf ../new/list.js src/legacy/list.js"))
        self.assertFalse(self.guarded("cp src/legacy/old-list.js /tmp/"))
        self.assertFalse(self.guarded("cp src/legacy/old-list.js src/new/"))
        self.assertFalse(self.guarded("rsync -av src/legacy/ host:/backup/"))

    def test_tee_sed_perl(self):
        self.assertTrue(self.guarded("echo x | tee src/legacy/old-list.js"))
        self.assertTrue(self.guarded("echo x | tee -a src/legacy/old-list.js"))
        self.assertTrue(self.guarded("sed -i 's/a/b/' src/legacy/old-list.js"))
        self.assertTrue(self.guarded("sed -i.bak -e 's/a/b/' src/legacy/old-list.js"))
        self.assertTrue(self.guarded("sed -i '' 's/a/b/' src/legacy/old-list.js"))
        self.assertTrue(self.guarded("sed --in-place 's/a/b/' src/legacy/old-list.js"))
        self.assertTrue(self.guarded("perl -pi -e 's/a/b/' src/legacy/old-list.js"))
        self.assertTrue(self.guarded("perl -i.bak -pe 's/a/b/' src/legacy/old-list.js"))
        self.assertFalse(self.guarded("sed 's/a/b/' src/legacy/old-list.js"))
        self.assertFalse(self.guarded("sed -n '1,10p' src/legacy/old-list.js"))
        self.assertFalse(self.guarded("sed -e 's/a/b/' src/legacy/old-list.js > /tmp/out.js"))
        self.assertFalse(self.guarded("perl -ne 'print' src/legacy/old-list.js"))

    def test_remove_truncate_touch_mkdir(self):
        self.assertTrue(self.guarded("rm src/legacy/old-list.js"))
        self.assertTrue(self.guarded("rm -rf src/legacy"))
        self.assertTrue(self.guarded("rm -rf src/legacy/"))
        self.assertTrue(self.guarded("rm -f src/legacy/*.js"))
        self.assertTrue(self.guarded("rm -rf ."))
        self.assertTrue(self.guarded("unlink src/legacy/old-list.js"))
        self.assertTrue(self.guarded("truncate -s 0 src/legacy/old-list.js"))
        self.assertTrue(self.guarded("touch src/legacy/new.js"))
        self.assertTrue(self.guarded("mkdir -p src/legacy/v2"))
        self.assertTrue(self.guarded("dd if=/dev/zero of=src/legacy/old-list.js bs=1 count=1"))
        self.assertFalse(self.guarded("rm -rf src/new"))
        self.assertFalse(self.guarded("rm -rf node_modules dist"))

    def test_git_writes(self):
        self.assertTrue(self.guarded("git checkout -- src/legacy/old-list.js"))
        self.assertTrue(self.guarded("git checkout main -- src/legacy/"))
        self.assertTrue(self.guarded("git checkout src/legacy/old-list.js"))
        self.assertTrue(self.guarded("git restore src/legacy/old-list.js"))
        self.assertTrue(self.guarded("git restore --source=HEAD~1 --staged --worktree src/legacy/old-list.js"))
        self.assertTrue(self.guarded("git rm src/legacy/old-list.js"))
        self.assertTrue(self.guarded("git mv src/new/list.js src/legacy/list.js"))
        self.assertFalse(self.guarded("git checkout main"))
        self.assertFalse(self.guarded("git checkout -b feature/legacy-cleanup"))
        self.assertFalse(self.guarded("git diff src/legacy/old-list.js"))
        self.assertFalse(self.guarded("git log -p -- src/legacy/old-list.js"))
        self.assertFalse(self.guarded("git add src/legacy/old-list.js"))

    def test_python_and_node_one_liners(self):
        self.assertTrue(self.guarded("python3 -c \"open('src/legacy/old-list.js','w').write('x')\""))
        self.assertTrue(self.guarded("python3 -c \"open('src/legacy/old-list.js', mode='a').write('x')\""))
        self.assertTrue(self.guarded("python3 -c \"from pathlib import Path; Path('src/legacy/old-list.js').write_text('x')\""))
        self.assertTrue(self.guarded("python3 -c \"import os; os.remove('src/legacy/old-list.js')\""))
        self.assertTrue(self.guarded("python3 -c \"import shutil; shutil.copy('/tmp/a.js', 'src/legacy/old-list.js')\""))
        self.assertTrue(self.guarded("node -e \"require('fs').writeFileSync('src/legacy/old-list.js', 'x')\""))
        self.assertTrue(self.guarded("node -e \"const fs=require('fs'); fs.appendFile('src/legacy/old-list.js', 'x', ()=>{})\""))
        self.assertTrue(self.guarded("node -e \"fs.copyFileSync('/tmp/a.js', 'src/legacy/old-list.js')\""))
        self.assertTrue(self.guarded("node -e \"fs.unlinkSync('src/legacy/old-list.js')\""))
        self.assertFalse(self.guarded("python3 -c \"print(open('src/legacy/old-list.js').read())\""))
        self.assertFalse(self.guarded("python3 -c \"print(open('src/legacy/old-list.js', 'r').read())\""))
        self.assertFalse(self.guarded("node -e \"console.log(require('fs').readFileSync('src/legacy/old-list.js','utf8'))\""))
        self.assertFalse(self.guarded("grep -n \"open('src/legacy/old-list.js','w')\" docs/notes.md"))

    def test_read_only_commands_do_not_count(self):
        for cmd in ("cat src/legacy/old-list.js", "grep -rn todo src/legacy", "ls -la src/legacy",
                    "git diff src/legacy/old-list.js", "head -20 src/legacy/old-list.js",
                    "tail -f src/legacy/old-list.js", "wc -l src/legacy/*.js", "find src/legacy -name '*.js'",
                    "diff src/legacy/old-list.js src/new/list.js", "stat src/legacy/old-list.js",
                    "less src/legacy/old-list.js", "awk '{print}' src/legacy/old-list.js",
                    "node src/legacy/old-list.js", "python3 src/legacy/tool.py", "npm test",
                    "cat src/legacy/old-list.js | grep x | tee /tmp/out.txt",
                    "echo 'do not rm src/legacy/old-list.js'", "vim src/legacy/old-list.js"):
            self.assertEqual(self.rels(cmd), [], cmd)

    def test_cd_and_relative_paths(self):
        self.assertTrue(self.guarded("cd src/legacy && rm old-list.js"))
        self.assertTrue(self.guarded("cd src && echo x > legacy/old-list.js"))
        self.assertTrue(self.guarded("cd src/new; cd ../legacy; rm helpers.js"))
        self.assertTrue(self.guarded("echo x > ./src/legacy/old-list.js"))
        self.assertTrue(self.guarded("echo x > %s" % os.path.join(self.project, "src/legacy/old-list.js")))
        self.assertFalse(self.guarded("cd /tmp && rm old-list.js"))
        self.assertFalse(self.guarded("cd src/new && rm list.js"))

    def test_outside_project_and_variables_dropped(self):
        self.assertEqual(self.rels("echo x > /tmp/old-list.js"), [])
        self.assertEqual(self.rels("echo x > ../old-list.js"), [])
        self.assertEqual(self.rels("echo x > $OUT/old-list.js"), [])
        self.assertEqual(self.rels("echo x > \"$OUT\""), [])
        self.assertEqual(self.rels("curl -o /tmp/a https://example.com/src/legacy/old-list.js"), [])

    def test_wrappers_and_env_assignments(self):
        self.assertTrue(self.guarded("sudo rm src/legacy/old-list.js"))
        self.assertTrue(self.guarded("FOO=1 cp /tmp/a.js src/legacy/a.js"))
        self.assertTrue(self.guarded("env FOO=1 tee src/legacy/a.js"))
        self.assertTrue(self.guarded("echo x | xargs -I{} cp {} src/legacy/a.js"))

    def test_garbage_is_harmless(self):
        self.assertEqual(bashwrite.write_targets("", self.project), [])
        self.assertEqual(bashwrite.write_targets(None, self.project), [])
        self.assertEqual(self.rels("echo 'unterminated > src/legacy/x.js"), [], "bash rejects it; nothing is written")
        self.assertEqual(self.rels('echo "unterminated > src/legacy/x.js'), [])
        self.assertEqual(self.rels("echo x > src/legacy/x.js \\"), ["src/legacy/x.js"])
        self.assertEqual(self.rels("cp"), [])
        self.assertEqual(self.rels("cp a.js"), [])
        self.assertEqual(self.rels(">"), [])
        self.assertEqual(self.rels("rm -rf"), [])

    def test_nested_shells_and_eval(self):
        self.assertTrue(self.guarded("sh -c 'rm src/legacy/old-list.js'"))
        self.assertTrue(self.guarded("bash -c \"echo x > src/legacy/old-list.js\""))
        self.assertTrue(self.guarded("bash -ec 'cd src/legacy && rm helpers.js'"))
        self.assertTrue(self.guarded("eval \"rm src/legacy/old-list.js\""))
        self.assertTrue(self.guarded("sh -c \"sh -c 'rm src/legacy/old-list.js'\""))
        self.assertFalse(self.guarded("sh -c 'cat src/legacy/old-list.js'"))
        deep = "rm src/legacy/old-list.js"
        for _ in range(6):
            deep = "sh -c %s" % json.dumps(deep)
        self.assertTrue(self.guarded(deep), "too deeply nested counts as touching everything")

    def test_git_dash_c_and_tree_rewrites(self):
        self.assertTrue(self.guarded("git -C src/legacy checkout -- old-list.js"))
        self.assertTrue(self.guarded("git -C src checkout legacy/old-list.js"))
        self.assertTrue(self.guarded("git reset --hard HEAD~1"))
        self.assertTrue(self.guarded("git reset -- src/legacy/old-list.js"))
        self.assertTrue(self.guarded("git clean -fd"))
        self.assertTrue(self.guarded("git clean -fd src/legacy"))
        self.assertTrue(self.guarded("git stash"))
        self.assertTrue(self.guarded("git stash pop"))
        self.assertTrue(self.guarded("git apply /tmp/fix.patch"))
        self.assertTrue(self.guarded("git pull --rebase"))
        self.assertFalse(self.guarded("git reset HEAD~1"), "soft reset leaves the tree alone")
        self.assertFalse(self.guarded("git stash list"))
        self.assertFalse(self.guarded("git -C src/legacy log --oneline"))
        self.assertFalse(self.guarded("git -C src/legacy diff"))
        self.assertFalse(self.guarded("git status"))

    def test_find_delete_and_exec(self):
        self.assertTrue(self.guarded("find src/legacy -name '*.js' -delete"))
        self.assertTrue(self.guarded("find src -name 'old-*' -exec rm {} \\;"))
        self.assertTrue(self.guarded("find . -name '*.orig' -delete"))
        self.assertFalse(self.guarded("find src/legacy -name '*.js'"))
        self.assertFalse(self.guarded("find src/legacy -type f -print"))

    def test_subshell_scope_and_cd_dash(self):
        self.assertTrue(self.guarded("(cd src/legacy && rm old-list.js)"))
        self.assertTrue(self.guarded("(cd src/new) && rm src/legacy/old-list.js"))
        self.assertFalse(self.guarded("(cd src/legacy) && rm old-list.js"), "cd in a subshell does not leak")
        self.assertTrue(self.guarded("cd src/legacy; cd /tmp; cd -; rm old-list.js"))
        self.assertTrue(self.guarded("pushd src/legacy; rm old-list.js; popd"))
        self.assertFalse(self.guarded("pushd src/legacy; popd; rm old-list.js"))

    def test_quoted_operators_are_words(self):
        self.assertTrue(self.guarded("cd src/legacy && echo ')' && rm old-list.js"))
        self.assertFalse(self.guarded("cd $DIR; cd /tmp; rm old-list.js"), "an absolute cd is known again")
        self.assertTrue(self.guarded("(cd src/legacy; echo ')'; rm old-list.js)"))
        self.assertTrue(self.guarded("cd src/legacy; echo ';'; rm old-list.js"))
        self.assertTrue(self.guarded("echo x > 'src/legacy/old-list.js'"))
        self.assertTrue(self.guarded('rm "src/legacy/old-list.js"'))
        self.assertTrue(self.guarded("rm src/legacy/old-list.js ) ; rm src/legacy/helpers.js"))
        self.assertEqual(self.rels("echo 'cd src/legacy'; rm old-list.js"), ["old-list.js"])
        self.assertFalse(self.guarded("echo '> src/legacy/old-list.js'"))

    def test_dir_stack_like_bash(self):
        self.assertTrue(self.guarded("cd src/legacy; popd; rm old-list.js"), "popd on an empty stack stays put")
        self.assertTrue(self.guarded("pushd src/legacy; pushd; pushd; rm old-list.js"), "bare pushd swaps")
        self.assertFalse(self.guarded("pushd src/legacy; pushd; rm old-list.js"))
        self.assertTrue(self.guarded("pushd src/new; pushd ../legacy; popd; popd; rm src/legacy/old-list.js"))
        self.assertFalse(self.guarded("pushd src/legacy; popd; rm old-list.js"))

    def test_symlinked_parent_folder(self):
        os.symlink(os.path.join(self.project, "src/legacy"), os.path.join(self.project, "lnk"))
        self.assertTrue(self.guarded("echo x > lnk/brand-new.js"), "new file through a symlinked folder")
        self.assertTrue(self.guarded("rm lnk/old-list.js"))

    def test_symlink_into_guarded_folder(self):
        os.symlink(os.path.join(self.project, "src/legacy/old-list.js"), os.path.join(self.project, "alias.js"))
        self.assertTrue(self.guarded("echo x > alias.js"))
        self.assertTrue(self.guarded("rm alias.js"))

    def test_substitution_inside_double_quotes(self):
        self.assertTrue(self.guarded('echo "$(rm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded('echo "result: `rm src/legacy/old-list.js`"'))
        self.assertTrue(self.guarded('echo "$(cd src/legacy && rm old-list.js)"'))
        self.assertTrue(self.guarded('x="$(echo hi > src/legacy/old-list.js)"'))
        self.assertFalse(self.guarded('echo "$(cat src/legacy/old-list.js)"'))
        self.assertFalse(self.guarded('echo "rm src/legacy/old-list.js"'))

    def test_line_continuation_and_comments(self):
        self.assertTrue(self.guarded("rm \\\nsrc/legacy/old-list.js"))
        self.assertTrue(self.guarded("cp /tmp/a.js \\\n  src/legacy/old-list.js"))
        self.assertTrue(self.guarded("cd src/legacy # go there\nrm old-list.js"))
        self.assertTrue(self.guarded("cd src/legacy; # )\nrm old-list.js"))
        self.assertTrue(self.guarded("echo $'x' > src/legacy/old-list.js"))
        self.assertFalse(self.guarded("# rm src/legacy/old-list.js"))
        self.assertFalse(self.guarded("echo hi # > src/legacy/old-list.js"))

    def test_escaped_backslash_and_comment_before_newline(self):
        self.assertTrue(self.guarded("echo \\\\\nrm src/legacy/old-list.js"), "escaped backslash, then a new command")
        self.assertTrue(self.guarded("# note \\\nrm src/legacy/old-list.js"), "a comment ends at the newline")
        self.assertTrue(self.guarded("echo 'a\\\nb' ; rm src/legacy/old-list.js"))
        self.assertTrue(self.guarded('echo "a \\\n b" > src/legacy/old-list.js'), "continuation inside quotes")
        self.assertEqual(self.rels("echo x \\\n> src/legacy/old-list.js"), ["src/legacy/old-list.js"])

    def test_substitution_scan_is_quote_aware(self):
        self.assertTrue(self.guarded('echo "$(echo \')\'; rm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded('echo "$(echo "x)"; rm src/legacy/old-list.js)"'))
        self.assertFalse(self.guarded('echo "$(echo \\")\\"; rm src/legacy/old-list.js)"'),
                         "bash closes the substitution at the first bare ), the rm is quoted text")
        self.assertTrue(self.guarded('echo "$(echo "$(echo \')\')"; rm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded('echo "$(echo `echo \')\'`; rm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded('echo "$(echo x # )\nrm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded('echo "$(rm src/legacy/old-list.js"'), "unterminated: parsed to the end")
        self.assertFalse(self.guarded('echo "$(echo \')\')" ; echo "rm src/legacy/old-list.js"'))

    def test_continuations_inside_operators_and_substitutions(self):
        self.assertTrue(self.guarded("echo x &\\\n& rm src/legacy/old-list.js"))
        self.assertTrue(self.guarded("echo x >\\\n> src/legacy/old-list.js"))
        self.assertTrue(self.guarded('echo "$\\\n(rm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded('echo "$(echo a \\\n ; rm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded("echo 'a\\\nb'; rm src/legacy/old-list.js"), "no joining inside single quotes")

    def test_comment_after_operator_and_ansi_quotes(self):
        self.assertTrue(self.guarded('echo "$(echo x;# )\nrm src/legacy/old-list.js)"'))
        self.assertTrue(self.guarded("echo x;# ')'\nrm src/legacy/old-list.js"))
        self.assertTrue(self.guarded("echo $'it\\'s'; rm src/legacy/old-list.js"), "escaped quote inside $'...'")
        self.assertTrue(self.guarded('echo "$(echo $\'a\\\')\'; rm src/legacy/old-list.js)"'))
        self.assertFalse(self.guarded("echo $'; rm src/legacy/old-list.js'"))
        self.assertTrue(self.guarded("echo 'it\\'; rm src/legacy/old-list.js"), "in plain quotes \\' ends the quote")

    def test_ansi_c_decoding_and_escaped_dollar(self):
        self.assertTrue(self.guarded("rm $'src/legacy/\\x6fld-list.js'"), "\\x6f is o")
        self.assertTrue(self.guarded("rm $'src/legacy/\\157ld-list.js'"), "octal")
        self.assertTrue(self.guarded("rm $'src/legacy/\\u006fld-list.js'"), "unicode")
        self.assertTrue(self.guarded("rm $'src/\\x6cegacy/old-list.js'"))
        self.assertTrue(self.guarded("echo \\$'x'; rm src/legacy/old-list.js"), "escaped dollar, plain quotes")
        self.assertTrue(self.guarded('echo "$(echo \\\\$\'a\'; rm src/legacy/old-list.js)"'))
        self.assertFalse(self.guarded("echo $'\\n; rm src/legacy/old-list.js'"))

    def test_join_lines_quote_and_escape_aware(self):
        self.assertTrue(self.guarded('echo "#" &\\\n& rm src/legacy/old-list.js'), "# inside quotes is not a comment")
        self.assertTrue(self.guarded("echo a\\ #b >\\\n> src/legacy/old-list.js"), "# after an escaped space is a word")
        self.assertTrue(self.guarded('echo "a\\"#" &\\\n& rm src/legacy/old-list.js'))
        self.assertTrue(self.guarded("echo x > >(cat) ; echo y > src/legacy/old-list.js"), "operator after a redirect")

    def test_double_dollar_is_the_pid(self):
        # each case checked against bash: RAN printed <=> the rm would run
        self.assertTrue(self.guarded("echo $$'a\\'; rm src/legacy/old-list.js; echo b'c'"), "$$ then a plain quote")
        self.assertFalse(self.guarded("echo \\$$'a\\'; rm src/legacy/old-list.js'"), "escaped $, then $'...' hides the rm")
        self.assertTrue(self.guarded("echo \\$\\$'a\\'; rm src/legacy/old-list.js; echo b'c'"), "two escaped $, plain quote")
        self.assertFalse(self.guarded("echo $$$'a\\'; rm src/legacy/old-list.js'"), "$$ then $'...' hides the rm")
        self.assertFalse(self.guarded("echo $'a\\'; rm src/legacy/old-list.js'"))

    def test_ansi_decoder_digit_counts(self):
        self.assertEqual(bashwrite._ansi_decode("\\x6f\\157\\u006f\\U0000006f"), "oooo")
        self.assertEqual(bashwrite._ansi_decode("a\\x6"), "a\x06")
        self.assertEqual(bashwrite._ansi_decode("\\cA\\e\\n\\'\\\\"), "\x01\x1b\n'\\")
        self.assertEqual(bashwrite._ansi_decode("\\q\\x"), "\\q\\x")
        self.assertEqual(bashwrite._ansi_decode("src/legacy/\\x6fld-list.js"), "src/legacy/old-list.js")

    def test_unknown_directory_fails_closed(self):
        self.assertTrue(self.guarded("pushd -n src/legacy; rm old-list.js"))
        self.assertTrue(self.guarded("pushd src/new; pushd src/legacy; popd +1; rm old-list.js"))
        self.assertTrue(self.guarded("cd $DIR && rm old-list.js"))
        self.assertTrue(self.guarded('cd "$(mktemp -d)" && rm old-list.js'))
        self.assertFalse(self.guarded("cd $DIR && rm /tmp/old-list.js"), "absolute paths still resolve")
        self.assertFalse(self.guarded("cd $DIR && npm test"))
        self.assertFalse(self.guarded("cd $DIR && cat old-list.js"))
        self.assertTrue(self.guarded("cd $DIR; cd src/legacy; rm old-list.js"), "stays unknown after a relative cd")
        self.assertTrue(self.guarded("cd $DIR; cd %s; rm old-list.js" % os.path.join(self.project, "src/legacy")))

    def test_covers(self):
        self.assertTrue(bashwrite.covers("src/legacy/**", "src/legacy/a.js"))
        self.assertTrue(bashwrite.covers("src/legacy/**", "src/legacy", is_dir=True))
        self.assertTrue(bashwrite.covers("src/legacy/*.js", "src", is_dir=True))
        self.assertTrue(bashwrite.covers("src/legacy", "src/legacy/a.js"))
        self.assertTrue(bashwrite.covers("src/legacy/**", ".", is_dir=True))
        self.assertFalse(bashwrite.covers("src/legacy/**", "src/legacy"))
        self.assertFalse(bashwrite.covers("src/legacy/**", "src/new", is_dir=True))
        self.assertFalse(bashwrite.covers("src/legacy/**", "src/legacy-v2/a.js"))
        self.assertFalse(bashwrite.covers("", "src/legacy/a.js"))
        self.assertFalse(bashwrite.covers(None, "src/legacy/a.js"))


class GuardViaBashTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self._saved = {k: os.environ.get(k) for k in ("CLAUDE_PROJECT_DIR", "NSIT_BLOCK_AFTER", "CLAUDE_PLUGIN_ROOT")}
        os.environ["CLAUDE_PROJECT_DIR"] = self.project
        os.environ["CLAUDE_PLUGIN_ROOT"] = "/fake/root"
        os.environ.pop("NSIT_BLOCK_AFTER", None)
        data = store.load(self.project)
        rule = store.new_rule("Leave src/legacy alone until the redesign lands.", "Sam is rewriting it on another branch",
                              "Gabriel", when="2026-12-08T10:00:00Z", guard=LEGACY_GUARD)
        store.add_rule(data, rule)
        store.save(self.project, data)
        self.rid = rule["id"]

    def tearDown(self):
        super().tearDown()
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def bash(self, command):
        payload = {"session_id": "s", "cwd": self.project, "hook_event_name": "PreToolUse",
                   "tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": "t"}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            guard.main(payload)
        out = buf.getvalue().strip()
        return json.loads(out) if out else None

    def violations(self):
        return store.get_rule(store.load(self.project), self.rid)["violations"]

    def test_exact_bypass_reminds_then_denies(self):
        out = self.bash(BYPASS)
        hso = out["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        self.assertIn("breach 1 of 2", hso["additionalContext"])
        self.assertIn("Leave src/legacy alone", hso["additionalContext"])
        self.assertEqual(self.violations(), 1)

        out = self.bash(BYPASS)
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("Sam is rewriting it", hso["permissionDecisionReason"])
        self.assertIn("Gabriel", hso["permissionDecisionReason"])
        self.assertIn("2026-12-08", hso["permissionDecisionReason"])
        self.assertIn("retire " + self.rid, hso["permissionDecisionReason"])
        self.assertEqual(self.violations(), 2)

    def test_each_write_pattern_counts(self):
        cmds = ["echo '// reviewed' >> src/legacy/old-list.js",
                "cp /tmp/x/old-list.js src/legacy/",
                "mv src/new/list.js src/legacy/list.js",
                "rsync -a /tmp/x/ src/legacy/",
                "install -m 644 /tmp/x/a.js src/legacy/a.js",
                "echo x | tee src/legacy/old-list.js",
                "sed -i '' 's/a/b/' src/legacy/old-list.js",
                "perl -pi -e 's/a/b/' src/legacy/old-list.js",
                "rm src/legacy/old-list.js",
                "unlink src/legacy/helpers.js",
                "truncate -s 0 src/legacy/old-list.js",
                "git checkout -- src/legacy/old-list.js",
                "git restore src/legacy/old-list.js",
                "python3 -c \"open('src/legacy/old-list.js','w').write('x')\"",
                "node -e \"require('fs').writeFileSync('src/legacy/old-list.js','x')\"",
                "sh -c 'rm src/legacy/old-list.js'",
                "git -C src/legacy checkout -- old-list.js",
                "find src/legacy -name '*.js' -delete"]
        for i, cmd in enumerate(cmds, 1):
            out = self.bash(cmd)
            self.assertIsNotNone(out, cmd)
            hso = out["hookSpecificOutput"]
            if i == 1:
                self.assertIn("breach 1 of 2", hso["additionalContext"], cmd)
            else:
                self.assertEqual(hso.get("permissionDecision"), "deny", cmd)
            self.assertEqual(self.violations(), i, cmd)

    def test_read_only_commands_pass_silently(self):
        for cmd in ("cat src/legacy/old-list.js", "grep -rn todo src/legacy", "ls src/legacy",
                    "git diff src/legacy/old-list.js", "sed -n 1,5p src/legacy/old-list.js",
                    "cat src/legacy/old-list.js > /tmp/copy.js", "echo x > src/new/list.js",
                    "rm -rf dist", "npm test"):
            self.assertIsNone(self.bash(cmd), cmd)
        self.assertEqual(self.violations(), 0)

    def test_note_holds_command_but_not_secrets(self):
        token = "abcDEF123456" + "ghiJKL789012" + "mnoPQR"
        self.bash("echo 'tok" + "en=" + token + "' > src/legacy/old-list.js")
        with open(store.store_path(self.project)) as f:
            raw = f.read()
        self.assertNotIn(token, raw)
        self.assertIn("src/legacy/old-list.js", raw)


if __name__ == "__main__":
    unittest.main()
