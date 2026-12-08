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


_OPERATORS = ("&&", "||", "|&", ";;", "&>>", "&>", ">>", ">|", ">&", "<<<", "<<", "<>", "<&",
              ";", "|", "&", "(", ")", "<", ">")
_OP_CHARS = set(";&|()<>")
_SUBSHELL_OPEN, _SUBSHELL_CLOSE = ("(",), (")",)
_UNKNOWN = "?"  # base directory after a cd the parser could not follow


class _Tok(str):
    """A shell word (quotes removed) or a bare operator (`op` True)."""
    op = False


def _tok(text, op=False):
    t = _Tok(text)
    t.op = op
    return t


_ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r",
                "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}


def _ansi_decode(body):
    """Decode the body of a $'...' string the way bash does: \\n \\t \\xH{1,2} \\NNN \\uH{1,4} \\UH{1,8} \\cX ..."""
    out, i, n = [], 0, len(body)
    while i < n:
        c = body[i]
        if c != "\\" or i + 1 >= n:
            out.append(c)
            i += 1
            continue
        e = body[i + 1]
        if e in _ANSI_SIMPLE:
            out.append(_ANSI_SIMPLE[e])
            i += 2
        elif e in "xuU":
            width = {"x": 2, "u": 4, "U": 8}[e]
            m = re.match(r"[0-9a-fA-F]{1,%d}" % width, body[i + 2:])
            if m:
                try:
                    out.append(chr(int(m.group(0), 16)))
                except (ValueError, OverflowError):
                    out.append("?")
                i += 2 + len(m.group(0))
            else:
                out.append("\\" + e)  # not an escape bash knows: kept literally
                i += 2
        elif e in "01234567":
            m = re.match(r"[0-7]{1,3}", body[i + 1:])
            out.append(chr(int(m.group(0), 8) & 0xFF))
            i += 1 + len(m.group(0))
        elif e == "c" and i + 2 < n:
            out.append(chr(ord(body[i + 2].upper()) & 31))
            i += 3
        else:
            out.append("\\" + e)
            i += 2
    return "".join(out)


def _ansi_start(text, i):
    """Does the quote at i open a $'...' string? Only an odd run of unescaped `$` does: `$$'x'` is the PID."""
    j = i - 1
    while j >= 0 and text[j] == "$":
        j -= 1
    dollars = i - 1 - j
    backslashes = 0
    while j >= 0 and text[j] == "\\":
        backslashes += 1
        j -= 1
    if backslashes % 2:
        dollars -= 1  # the first `$` of the run is escaped
    return dollars % 2 == 1


def _peek(text, i, k):
    """Up to k characters from i with backslash-newline pairs skipped, and the index just past them."""
    out = []
    while i < len(text) and len(out) < k:
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] == "\n":
            i += 2
            continue
        out.append(text[i])
        i += 1
    return "".join(out), i


def _single_quote_end(text, i, ansi):
    """Index just past the `'` closing a single-quoted span starting at i; $'...' honours escapes."""
    n = len(text)
    while i < n:
        if ansi and text[i] == "\\":
            i += 2
            continue
        if text[i] == "'":
            return i + 1
        i += 1
    return n


def _substitution_end(text, i):
    """Index of the `)` closing a `$(` whose body starts at i, honouring quotes, escapes and nesting.

    Returns len(text) when it is unterminated (bash would reject the command)."""
    n, depth = len(text), 1
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2  # an escaped char, or a continuation
            continue
        if c == "'":
            i = _single_quote_end(text, i + 1, ansi=_ansi_start(text, i))
            continue
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 1
                elif text.startswith("$(", i):
                    i = _substitution_end(text, i + 2)
                i += 1
            i += 1
            continue
        if c == "`":
            j = text.find("`", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == "#" and (i == 0 or text[i - 1].isspace() or text[i - 1] in _OP_CHARS):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "$" and _peek(text, i + 1, 1)[0] == "(":
            depth += 1
            i = _peek(text, i + 1, 1)[1]
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def _tokens(command):
    """Tokenize with quote tracking: `')'` is a word, a bare `)` is an operator.

    Returns (tokens, nested): nested holds the bodies of `$(...)` and backtick
    substitutions found inside double quotes, to be parsed as commands of their own.
    Newlines separate commands, `#` starts a comment, a backslash-newline joins lines
    (also inside operators and `$(`), `$(` / backticks outside quotes open a nested
    command in the token stream, `$'...'` is decoded like bash."""
    text = command.replace("\r\n", "\n")
    out, nested, word, quoted, i, n = [], [], [], False, 0, len(text)
    dollars = 0  # consecutive unescaped `$` just appended to the word

    def flush():
        nonlocal word, quoted, dollars
        if word or quoted:
            out.append(_tok("".join(word)))
        word, quoted, dollars = [], False, 0

    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] == "\n":
            i += 2  # line continuation
            continue
        ansi = False
        if c == "$":
            nxt, j = _peek(text, i + 1, 1)
            if nxt in ("'", '"') and dollars % 2 == 0:
                ansi = nxt == "'"
                i, c = j - 1, nxt  # $'...' and $"..." are quoted strings
            elif nxt == "(":
                flush()
                out.append(_tok("(", op=True))  # $(...) outside quotes: a subshell in the stream
                i = j
                continue
        if c == "'":
            j = _single_quote_end(text, i + 1, ansi)
            body = text[i + 1:j - 1] if text[j - 1:j] == "'" else text[i + 1:j]
            word.append(_ansi_decode(body) if ansi else body)
            quoted, dollars = True, 0
            i = j
        elif c == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] == "\n":
                    i += 2  # line continuation inside double quotes
                elif text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`':
                    i += 1
                    word.append(text[i])
                    i += 1
                elif text[i] == "$" and _peek(text, i + 1, 1)[0] == "(":
                    start = _peek(text, i + 1, 1)[1]
                    j = _substitution_end(text, start)
                    nested.append(text[start:j])
                    word.append("$")
                    i = j + 1
                elif text[i] == "`":
                    j = text.find("`", i + 1)
                    j = n if j < 0 else j
                    nested.append(text[i + 1:j])
                    word.append("$")
                    i = j + 1
                else:
                    word.append(text[i])
                    i += 1
            quoted, dollars = True, 0
            i += 1
        elif c == "\\":
            if i + 1 < n:
                word.append(text[i + 1])
            dollars = 0
            i += 2
        elif c == "`":
            flush()
            out.append(_tok(";", op=True))  # backtick outside quotes: what follows runs too
            i += 1
        elif c == "#" and not word and not quoted:
            j = text.find("\n", i)
            i = n if j < 0 else j  # comment runs to the raw newline
        elif c == "\n":
            flush()
            out.append(_tok(";", op=True))
            i += 1
        elif c.isspace():
            flush()
            i += 1
        elif c in _OP_CHARS:
            fd = "".join(word) if word and not quoted and "".join(word).isdigit() else ""
            if fd:
                word = []
            flush()
            ahead, _ = _peek(text, i, 3)
            for op in _OPERATORS:
                if ahead.startswith(op):
                    break
            else:
                op = c
            out.append(_tok(fd + op if fd and op[0] in "<>" else op, op=True))
            i = _peek(text, i, len(op))[1]
        else:
            word.append(c)
            dollars = dollars + 1 if c == "$" else 0
            i += 1
    flush()
    return out, nested


def _simple_commands(tokens):
    """Split a token list on shell separators into simple commands (lists of words/redirects)."""
    out, cur = [], []
    for tok in tokens:
        if tok.op and tok in SEPARATORS or tok.op and tok == ";;":
            if cur:
                out.append(cur)
            cur = []
            if tok == "(":
                out.append(_SUBSHELL_OPEN)
            elif tok == ")":
                out.append(_SUBSHELL_CLOSE)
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
        if tok.op:
            op = tok.lstrip("0123456789")
            if op in WRITE_REDIRECTS:
                if nxt is not None and not nxt.op and not nxt.isdigit() and nxt != "-":
                    targets.append(str(nxt))
                i += 1 if nxt is not None and nxt.op else 2
                continue
            if op in READ_REDIRECTS or op == "<&":
                i += 1 if nxt is not None and nxt.op else 2
                continue
            i += 1  # any other operator inside a simple command: skip it
            continue
        words.append(str(tok))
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
        for cand in {p, _realpath_lenient(p)}:
            for root in {project, os.path.realpath(project)}:
                rel = store.rel_path(root, cand)
                if rel:
                    out.append((rel, os.path.isdir(p)))
                    break
    return out


def _realpath_lenient(path):
    """realpath of the longest existing ancestor, with the missing tail appended."""
    head, tail = path, []
    while head and not os.path.lexists(head):
        head, last = os.path.split(head)
        if not last:
            break
        tail.insert(0, last)
    if not head:
        return path
    return os.path.join(os.path.realpath(head), *tail) if tail else os.path.realpath(head)


def write_targets(command, project, _base=None, _depth=0):
    """[(rel_path, is_dir)] project paths the command writes to, in order, without duplicates."""
    if not isinstance(command, str) or not command.strip():
        return []
    if _depth > MAX_DEPTH:
        return [(".", True)]  # nobody nests four shells by accident: treat as touching everything
    project = os.path.realpath(os.path.abspath(project))
    base = project if _base is None else _base  # _UNKNOWN once a cd could not be followed
    previous = base
    scopes = []  # bases saved on entering a subshell
    dirs = []    # the pushd/popd stack, as bash keeps it (top is the current dir's predecessor)
    found, seen = [], set()

    def add(raw, is_dir=None):
        if base is _UNKNOWN and raw and not os.path.isabs(os.path.expanduser(raw)) and "$" not in raw:
            # relative write from a directory we could not follow: assume the worst
            if "." not in seen:
                seen.add(".")
                found.append((".", True))
            return
        for rel, d in _resolve(project, base, raw):
            if rel not in seen:
                seen.add(rel)
                found.append((rel, d if is_dir is None else is_dir))

    def add_nested(script):
        for rel, d in write_targets(script, project, base, _depth + 1):
            if rel not in seen:
                seen.add(rel)
                found.append((rel, d))

    tokens, nested = _tokens(command)
    for script in nested:
        add_nested(script)
    for simple in _simple_commands(tokens):
        if simple is _SUBSHELL_OPEN:
            scopes.append((base, list(dirs)))
            continue
        if simple is _SUBSHELL_CLOSE:
            if scopes:
                base, dirs = scopes.pop()
            continue  # a stray ')' leaves the tracked dir alone
        words, redirects = _split_redirects(simple)
        for r in redirects:
            add(r)
        plain = _strip_wrappers(_strip_env_assignments(words))
        if plain and plain[0] in ("cd", "pushd", "popd"):
            args = [w for w in plain[1:] if not w.startswith("-") or w == "-"]
            opts = [w for w in plain[1:] if w.startswith("-") and w != "-" or re.match(r"^[+-]\d+$", w)]
            if plain[0] != "cd" and (any(o not in ("-L", "-P") for o in opts) or any("$" in a for a in args)):
                previous, base = base, _UNKNOWN  # pushd -n / popd +2 / pushd "$dir": not modelled
                continue
            if plain[0] == "popd":
                if dirs:  # with an empty stack bash prints an error and stays put
                    previous, base = base, dirs.pop()
                continue
            new = None
            if args and args[0] != "-" and ("$" in args[0] or (base is _UNKNOWN and not os.path.isabs(os.path.expanduser(args[0])))):
                new = _UNKNOWN  # cd "$DIR": from here on we do not know where relative paths land
            elif not args:
                if plain[0] == "pushd":
                    if dirs:  # bare pushd swaps the two top dirs
                        new, dirs[-1] = dirs[-1], base
                else:
                    new = os.path.expanduser("~")
            elif args[0] == "-":
                new = previous
            elif "$" not in args[0]:
                target = os.path.expanduser(args[0]) if args[0].startswith("~") else args[0]
                new = target if os.path.isabs(target) else os.path.normpath(os.path.join(base, target))
                if plain[0] == "pushd":
                    dirs.append(base)
            if new is not None:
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
