"""Which project files does a Bash command WRITE to?

Used by the guard so a path guard ("do not edit src/legacy/**") also catches
edits made through the shell instead of the Edit tool: redirections, cp/mv/
rsync/install/ln/dd, tee, sed -i / perl -i, rm/unlink/rmdir/truncate/touch/
mkdir, git checkout/restore/rm/mv of paths, and python/node one-liners that
open a path for writing. Read-only commands (cat, grep, ls, git diff, sed
without -i, ...) yield nothing.

Relative paths resolve against the project dir; `cd` inside the command is
followed. Paths outside the project are dropped. Everything here is best
effort and plain stdlib: an unparseable command yields nothing rather than
an error.
"""
import glob
import os
import re
import shlex

import store

SEPARATORS = {";", "&&", "||", "|", "|&", "&", "(", ")"}
WRITE_REDIRECTS = {">", ">>", ">|", "&>", "&>>", "<>", ">&"}
READ_REDIRECTS = {"<", "<<", "<<<"}

# command -> options that take a separate value
_VALUE_OPTS = {
    "cp": {"-t", "--target-directory", "-S", "--suffix"},
    "mv": {"-t", "--target-directory", "-S", "--suffix"},
    "install": {"-t", "--target-directory", "-m", "-o", "-g", "-S", "--suffix"},
    "ln": {"-t", "--target-directory", "-S", "--suffix"},
    "rsync": {"-e", "--rsh", "--exclude", "--include", "--exclude-from", "--include-from", "--files-from",
              "--log-file", "--password-file", "--filter", "-f", "--bwlimit", "--timeout", "--port",
              "--chmod", "--chown", "--max-size", "--min-size", "--suffix", "-B", "--block-size",
              "--compare-dest", "--copy-dest", "--link-dest", "--temp-dir", "-T", "--partial-dir"},
    "truncate": {"-s", "--size", "-r", "--reference"},
    "mkdir": {"-m", "--mode"},
    "shred": {"-n", "--iterations", "-s", "--size"},
    "sed": {"-e", "--expression", "-f", "--file", "-l", "--line-length"},
    "touch": {"-d", "--date", "-r", "--reference", "-t"},
}
# destination is the last positional (or -t DIR); sources are the rest
_COPY_LIKE = {"cp", "mv", "rsync", "install", "ln"}
# every positional is written
_ALL_ARGS = {"tee", "rm", "unlink", "rmdir", "truncate", "shred", "touch", "mkdir"}
_GIT_WRITE_SUBCOMMANDS = {"checkout", "restore", "rm", "mv", "switch"}
# subcommands that rewrite the work tree as a whole when no pathspec is given
_GIT_TREE_SUBCOMMANDS = {"reset", "clean", "stash", "apply", "merge", "pull", "rebase", "cherry-pick", "revert", "am"}
_GIT_VALUE_OPTS = {"-b", "-B", "--orphan", "--source", "-s", "--pathspec-from-file", "-C", "--git-dir",
                   "--work-tree", "-c", "--exec", "-x", "--onto", "-m", "--strategy", "-X", "--strategy-option"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
MAX_DEPTH = 3

_FS = r"""(?:fs|fsp|fsPromises|promises|require\(\s*['"](?:node:)?fs(?:/promises)?['"]\s*\))"""
_INTERPRETER_RE = re.compile(r"(?<![\w.-])(?:python[0-9.]*|py|node|nodejs|bun|deno|tsx|ts-node)(?![\w.-])")
_Q = r"""(['"`])"""
_NQ = r"""([^'"`\n]+)"""
_ONE_LINER_RES = [
    # open('path', 'w'|'a'|'x'|'r+'), io.open(...)
    re.compile(r"\bopen\(\s*" + _Q + _NQ + r"\1\s*,\s*(?:mode\s*=\s*)?" + _Q + r"[rb]*[wax+][rbwax+t]*\3"),
    # Path('p').write_text / write_bytes / unlink / touch / rmdir / mkdir / rename / replace
    re.compile(r"\bPath\(\s*" + _Q + _NQ + r"\1\s*\)\s*\.\s*(?:write_text|write_bytes|unlink|touch|rmdir|mkdir|rename|replace|open\(\s*['\"][rb]*[wax+])"),
    # os.remove/unlink/rmdir/mkdir/makedirs/truncate('p'); shutil.rmtree('p')
    re.compile(r"\b(?:os\.(?:remove|unlink|rmdir|mkdir|makedirs|truncate|removedirs)|shutil\.rmtree)\(\s*" + _Q + _NQ + r"\1"),
    # shutil.copy*/move(src, 'dst'); os.rename/replace(src, 'dst')
    re.compile(r"\b(?:shutil\.(?:copy|copy2|copyfile|copytree|move)|os\.(?:rename|replace|renames))\(\s*" + _Q + r"[^'\"`\n]*\1\s*,\s*" + _Q + _NQ + r"\2"),
    # fs.writeFile(Sync)('p'), appendFile, unlink, rm, rmdir, truncate, mkdir, createWriteStream, writeFileSync
    re.compile(r"\b" + _FS + r"\s*\.\s*(?:writeFile|appendFile|unlink|rm|rmdir|truncate|mkdir|createWriteStream|open)(?:Sync)?\s*\(\s*" + _Q + _NQ + r"\1"),
    # fs.copyFile/rename/cp(Sync)(src, 'dst')
    re.compile(r"\b" + _FS + r"\s*\.\s*(?:copyFile|rename|cp|link|symlink)(?:Sync)?\s*\(\s*" + _Q + r"[^'\"`\n]*\1\s*,\s*" + _Q + _NQ + r"\2"),
    # Deno.writeTextFile / writeFile / remove('p'); Bun.write('p', ...)
    re.compile(r"\b(?:Deno\.(?:writeTextFile|writeFile|remove|mkdir|truncate)|Bun\.write)\(\s*" + _Q + _NQ + r"\1"),
]


def _tokens(command):
    text = command.replace("\r\n", "\n").replace("\n", " ; ")
    text = text.replace("$(", " ( ").replace("`", " ; ")
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return [t for t in re.split(r"(\s+|&&|\|\||\|&|&>>|&>|>>|>\||<<<|<<|<>|>&|[;|&()<>])", text) if t and not t.isspace()]


def _simple_commands(tokens):
    """Split a token list on shell separators into simple commands (lists of tokens)."""
    out, cur = [], []
    for tok in tokens:
        if tok in SEPARATORS:
            if cur:
                out.append(cur)
            cur = []
            if tok in ("(", ")"):
                out.append([tok])  # subshell scope marker
        else:
            cur.append(tok)
    if cur:
        out.append(cur)
    return out


def _split_redirects(toks):
    """Return (words, write_targets) with redirection operators and their operands removed."""
    words, targets = [], []
    i = 0
    while i < len(toks):
        tok = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if tok.isdigit() and nxt in WRITE_REDIRECTS | READ_REDIRECTS:
            i += 1  # fd number before an operator: `2>`
            continue
        if tok in WRITE_REDIRECTS:
            if nxt is not None and not nxt.isdigit() and nxt != "-" and not nxt.startswith("&"):
                if not (tok == ">&" and nxt.isdigit()):
                    targets.append(nxt)
            i += 2
            continue
        if tok in READ_REDIRECTS:
            i += 2
            continue
        words.append(tok)
        i += 1
    return words, targets


def _strip_env_assignments(words):
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]
    return words


def _strip_wrappers(words):
    """Drop `sudo`, `env`, `command`, `nice`, `time`, `xargs` prefixes."""
    wrappers = {"sudo", "env", "command", "nice", "time", "nohup", "xargs", "exec", "builtin"}
    while words and words[0] in wrappers:
        words = words[1:]
        while words and words[0].startswith("-"):
            words = words[1:]
        words = _strip_env_assignments(words)
    return words


def _positionals(words, value_opts):
    """Non-option arguments; options in value_opts consume the next token."""
    out, i, only_args = [], 0, False
    while i < len(words):
        w = words[i]
        if only_args or w == "-" or not w.startswith("-"):
            out.append(w)
        elif w == "--":
            only_args = True
        elif w in value_opts:
            i += 1
        i += 1
    return out


def _sed_in_place(words):
    for w in words[1:]:
        if w == "--":
            break
        if w.startswith("--in-place"):
            return True
        if w.startswith("-") and not w.startswith("--") and "i" in w[1:]:
            return True
    return False


def _sed_files(words):
    """Files sed -i edits: positionals minus the script argument (unless given with -e/-f)."""
    has_script_opt = False
    for w in words[1:]:
        if w == "--":
            break
        if w in ("-e", "--expression", "-f", "--file") or w.startswith(("--expression=", "--file=")):
            has_script_opt = True
        elif w.startswith("-") and not w.startswith("--") and re.search(r"[ef]$", w):
            has_script_opt = True  # cluster ending in e/f: `-ie`, `-nie`
    pos = _positionals(words[1:], _VALUE_OPTS["sed"])
    return pos if has_script_opt else pos[1:]


def _perl_in_place(words):
    for w in words[1:]:
        if w == "--":
            break
        if w.startswith("-") and not w.startswith("--") and "i" in w[1:]:
            return True
    return False


def _perl_files(words):
    out, i = [], 1
    while i < len(words):
        w = words[i]
        if w == "--":
            out.extend(words[i + 1:])
            break
        if w.startswith("-"):
            if re.match(r"^-[A-Za-z]*[eE]$", w):
                i += 1  # script follows
        else:
            out.append(w)
        i += 1
    return out


def _looks_like_dir(path):
    return "." not in os.path.basename(path.rstrip("/"))


def _dd_targets(words):
    return [w[3:] for w in words[1:] if w.startswith("of=") and len(w) > 3]


def _git_targets(words):
    """Paths a git command writes, relative to its own -C / --work-tree dir (prefixed on the way out)."""
    if len(words) < 2:
        return []
    i, prefix = 1, ""
    while i < len(words) and words[i].startswith("-"):  # git -C dir, --no-pager, ...
        if words[i] in ("-C", "--work-tree") and i + 1 < len(words):
            prefix = os.path.join(prefix, words[i + 1]) if prefix else words[i + 1]
            i += 1
        elif words[i].startswith("--work-tree="):
            prefix = words[i].split("=", 1)[1]
        elif words[i] in _GIT_VALUE_OPTS:
            i += 1
        i += 1
    if i >= len(words):
        return []
    sub, args = words[i], words[i + 1:]
    if sub in _GIT_TREE_SUBCOMMANDS:
        pos = args[args.index("--") + 1:] if "--" in args else _positionals(args, _GIT_VALUE_OPTS)
        if sub == "reset":
            pos = [p for p in pos if "/" in p or "." in p]  # `git reset HEAD~1` names a commit
            if not any(a in ("--hard", "--merge", "--keep") for a in args) and not pos:
                return []
        if sub == "stash" and pos:
            if pos[0] in ("list", "show"):
                return []
            if pos[0] in ("push", "pop", "apply", "drop", "save", "clear", "branch", "create", "store"):
                pos = pos[1:]
            pos = [p for p in pos if not re.match(r"^stash@\{\d+\}$", p)]
        if sub in ("apply", "am"):
            pos = []  # the arguments are patch files; the patch can touch anything
        targets = pos or ["."]
    elif sub in _GIT_WRITE_SUBCOMMANDS:
        if "--" in args:
            targets = args[args.index("--") + 1:]
        else:
            targets = _positionals(args, _GIT_VALUE_OPTS)
            if sub in ("checkout", "switch"):
                # `git checkout main` is a branch, not a file; only count paths that look like files
                targets = [p for p in targets if "/" in p or "." in p]
    else:
        return []
    return [os.path.join(prefix, t) if prefix and not os.path.isabs(t) else t for t in targets]


def _find_targets(words):
    """`find <paths> ... -delete | -exec ...`: the start paths are rewritten."""
    if not any(w in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf") for w in words[1:]):
        return []
    pos = []
    for w in words[1:]:
        if w.startswith("-") or w in ("!", "(", ")", ","):
            break
        pos.append(w)
    return pos or ["."]


def _nested_script(words):
    """The inline script of `sh -c '...'`, `eval ...`, or None."""
    if not words:
        return None
    name = os.path.basename(words[0])
    if name == "eval":
        return " ".join(words[1:]) if len(words) > 1 else None
    if name in _SHELLS:
        for i, w in enumerate(words[1:], 1):
            if w == "-c" and i + 1 < len(words):
                return words[i + 1]
            if w.startswith("-") and not w.startswith("--") and w.endswith("c") and i + 1 < len(words):
                return words[i + 1]  # `bash -ec '...'`
    return None


def _one_liner_targets(command):
    if not _INTERPRETER_RE.search(command):
        return []
    return [_last_path_group(m) for rx in _ONE_LINER_RES for m in rx.finditer(command)]


def _last_path_group(m):
    # the path is the last capturing group that is not a quote character
    for g in reversed(m.groups()):
        if g and len(g) > 1:
            return g
    return ""


def _command_targets(words):
    """Raw write targets of one simple command (redirections handled by the caller)."""
    words = _strip_wrappers(_strip_env_assignments(words))
    if not words:
        return []
    name = os.path.basename(words[0])
    if name in _COPY_LIKE:
        pos = _positionals(words[1:], _VALUE_OPTS.get(name, set()))
        tdir = None
        for i, w in enumerate(words[1:], 1):
            if w in ("-t", "--target-directory") and i + 1 < len(words):
                tdir = words[i + 1]
            elif w.startswith("--target-directory="):
                tdir = w.split("=", 1)[1]
        if name == "rsync":
            pos = [p for p in pos if "://" not in p and not re.match(r"^[^/]+:", p)]
        if tdir:
            dest, sources = tdir, pos
        elif len(pos) >= 2:
            dest, sources = pos[-1], pos[:-1]
        elif pos and name in ("cp", "mv", "ln"):
            return []  # `cp a` alone is an error anyway
        else:
            return []
        targets = [dest]
        if dest.endswith("/") or tdir or len(sources) > 1 or _looks_like_dir(dest):
            # copying INTO a folder writes folder/basename(source)
            targets += [os.path.join(dest, os.path.basename(s.rstrip("/"))) for s in sources if s not in ("-", "")]
        if name == "mv":
            targets.extend(sources)
        return targets
    if name in _ALL_ARGS:
        return [p for p in _positionals(words[1:], _VALUE_OPTS.get(name, set())) if p != "-"]
    if name == "dd":
        return _dd_targets(words)
    if name == "sed" and _sed_in_place(words):
        return _sed_files(words)
    if name == "perl" and _perl_in_place(words):
        return _perl_files(words)
    if name == "git":
        return _git_targets(words)
    return []


def _resolve(project, base, raw):
    raw = raw.strip()
    if not raw or "://" in raw or raw.startswith("$") or "$" in raw or raw == "-":
        return []
    raw = os.path.expanduser(raw) if raw.startswith("~") else raw
    ap = raw if os.path.isabs(raw) else os.path.normpath(os.path.join(base, raw))
    if any(c in ap for c in "*?["):
        expanded = glob.glob(ap)
        paths = expanded if expanded else [ap]
    else:
        paths = [ap]
    out = []
    for p in paths:
        real = os.path.realpath(p) if os.path.lexists(p) else p
        for cand in {p, real}:
            rel = store.rel_path(project, cand)
            if rel:
                out.append((rel, os.path.isdir(p)))
    return out


def write_targets(command, project, _base=None, _depth=0):
    """[(rel_path, is_dir)] project paths the command writes to, in order, without duplicates."""
    if not isinstance(command, str) or not command.strip() or _depth > MAX_DEPTH:
        return []
    project = os.path.realpath(os.path.abspath(project))
    base = _base or project
    previous = base
    stack = []  # bases saved on entering a subshell
    found, seen = [], set()

    def add(raw, is_dir=None):
        for rel, d in _resolve(project, base, raw):
            if rel not in seen:
                seen.add(rel)
                found.append((rel, d if is_dir is None else is_dir))

    def add_nested(script):
        for rel, d in write_targets(script, project, base, _depth + 1):
            if rel not in seen:
                seen.add(rel)
                found.append((rel, d))

    for simple in _simple_commands(_tokens(command)):
        if simple == ["("]:
            stack.append(base)
            continue
        if simple == [")"]:
            base = stack.pop() if stack else project
            continue
        words, redirects = _split_redirects(simple)
        for r in redirects:
            add(r)
        plain = _strip_wrappers(_strip_env_assignments(words))
        if plain and plain[0] in ("cd", "pushd", "popd"):
            if plain[0] == "popd":
                base, previous = (stack.pop() if stack else project), base
                continue
            args = [w for w in plain[1:] if not w.startswith("-") or w == "-"]
            new = None
            if not args:
                new = os.path.expanduser("~")
            elif args[0] == "-":
                new = previous
            elif "$" not in args[0]:
                target = os.path.expanduser(args[0]) if args[0].startswith("~") else args[0]
                new = target if os.path.isabs(target) else os.path.normpath(os.path.join(base, target))
            if new is not None:
                if plain[0] == "pushd":
                    stack.append(base)
                previous, base = base, new
            continue
        script = _nested_script(plain)
        if script is not None:
            add_nested(script)
            continue
        if plain and os.path.basename(plain[0]) == "find":
            for t in _find_targets(plain):
                add(t, is_dir=True)
            continue
        for t in _command_targets(words):
            add(t)
    for t in _one_liner_targets(command):
        add(t)
    return found


def _glob_prefix(pattern):
    pattern = pattern.strip()
    while pattern.startswith("./"):
        pattern = pattern[2:]
    m = re.search(r"[*?\[]", pattern)
    return pattern[:m.start()] if m else pattern


def covers(pattern, rel, is_dir=False):
    """Does a guard glob cover a written path? A written folder covers everything the glob names under it."""
    if not isinstance(pattern, str) or not pattern or not rel:
        return False
    if store.glob_match(pattern, rel):
        return True
    if not is_dir:
        return False
    if rel == ".":
        return True
    prefix = _glob_prefix(pattern)
    return prefix.startswith(rel.rstrip("/") + "/")
