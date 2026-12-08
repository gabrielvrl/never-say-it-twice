"""PreToolUse hook: bring up path-scoped rules when a tool call touches their folder.

Reads the tool call (file_path / notebook_path / path, or path-like tokens and `cd` targets
in a Bash command), finds active rules whose applies_to.paths cover a touched project path,
and adds them to Claude's context. Global rules are never printed here (SessionStart does
that). A rule is not repeated in the same session unless the touched folder changes or
25+ tool calls have passed. Never allows or denies anything: context only.

The session state file (rule ids, folders, counters only) lives at
  <scratchpad_dir or tempdir>/never-say-it-twice-<session_id>.json
and is shared with scope_prompt.py.

Test by hand:
  echo '{"session_id":"s1","cwd":"/tmp/p","tool_name":"Edit","tool_input":{"file_path":"/tmp/p/src/api/a.ts"}}' \
    | CLAUDE_PLUGIN_ROOT=$PWD/solution CLAUDE_PROJECT_DIR=/tmp/p solution/hooks/run.sh scope_pretool
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import json  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402
import tempfile  # noqa: E402

import hookio  # noqa: E402
import store  # noqa: E402
import redact  # noqa: E402,F401

TOOL_REPEAT_AFTER = 25
PROMPT_REPEAT_AFTER = 5
GUARD_NOTE = " [enforced: repeated breaches are blocked]"
LIMIT = 9000
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,6}$")
_SHELL_OPS = {";", "&&", "||", "|", "&", ">", ">>", "<", "<<", "(", ")", "2>", "2>>", "&>"}


# --- session state --------------------------------------------------------------

def state_path(payload):
    base = payload.get("scratchpad_dir") or tempfile.gettempdir()
    sid = re.sub(r"[^A-Za-z0-9_-]", "_", str(payload.get("session_id") or "nosession"))[:80]
    return os.path.join(base, "never-say-it-twice-%s.json" % sid)


def load_state(payload):
    try:
        with open(state_path(payload), "r", encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            raise ValueError
    except (OSError, ValueError):
        st = {}
    st.setdefault("tool_calls", 0)
    st.setdefault("prompts", 0)
    st.setdefault("tool_shown", {})    # rule id -> {"dir": folder, "at": tool_calls}
    st.setdefault("prompt_shown", {})  # rule id -> prompts count when shown
    return st


def save_state(payload, st):
    path = state_path(payload)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
        os.replace(tmp, path)
    except OSError:
        pass


# --- path matching --------------------------------------------------------------

def scope_paths(rule):
    return [p for p in ((rule.get("applies_to") or {}).get("paths") or []) if p]


def literal_prefix(pattern):
    """Folder part of a glob before its first wildcard: 'src/api/**' -> 'src/api'."""
    p = pattern.strip()
    while p.startswith("./"):
        p = p[2:]
    parts = []
    for seg in p.split("/"):
        if any(c in seg for c in "*?["):
            break
        parts.append(seg)
    else:
        return p.rstrip("/")  # no wildcard: the pattern itself (folder or file)
    return "/".join(x for x in parts if x)


def rule_covers(rule, rel, is_dir=False):
    """True when rel (a file, or a folder if is_dir) is inside the rule's path scope."""
    if not rel or rel == ".":
        return False
    for pat in scope_paths(rule):
        if store.glob_match(pat, rel):
            return True
        if is_dir:
            pre = literal_prefix(pat)
            if pre and (rel == pre or rel.startswith(pre + "/")):
                return True
    return False


def _bases(project, payload):
    """Folders to resolve relative paths against: session cwd (if inside project), then project."""
    out = []
    cwd = payload.get("cwd")
    if cwd and os.path.isabs(cwd) and _rel(project, cwd):
        out.append(cwd)
    out.append(project)
    return out


def _rel(project, path):
    rel = store.rel_path(project, path)
    if not rel:
        real = os.path.realpath(project)
        if real != project:
            rel = store.rel_path(real, os.path.realpath(path) if os.path.isabs(path) else path)
    return rel


def _clean_token(tok):
    tok = tok.strip().strip("'\"`")
    if "=" in tok and tok.startswith("-"):
        tok = tok.split("=", 1)[1]
    while tok.startswith("./"):
        tok = tok[2:]
    return tok


def _tokens(command):
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return command.split()


def bash_paths(command, project, payload):
    """[(abs_path, is_dir)] for path-like tokens and cd targets that exist (or whose folder exists)."""
    toks = _tokens(command or "")
    bases = _bases(project, payload)
    found = []
    prev = ""
    for raw in toks:
        if raw in _SHELL_OPS or not raw:
            prev = raw
            continue
        tok = _clean_token(raw)
        is_cd = prev == "cd"
        prev = raw
        if not tok or tok.startswith("-") or "://" in tok:
            continue
        if not (is_cd or "/" in tok or _EXT_RE.search(tok)):
            continue
        tok = os.path.expanduser(tok) if tok.startswith("~") else tok
        for base in bases:
            ap = tok if os.path.isabs(tok) else os.path.normpath(os.path.join(base, tok))
            if os.path.exists(ap):
                found.append((ap, os.path.isdir(ap)))
                if is_cd and os.path.isdir(ap):
                    bases = [ap] + bases  # later relative paths are relative to the cd target
                break
            if "/" in tok and not is_cd and os.path.isdir(os.path.dirname(ap)):
                found.append((ap, False))  # a new file in an existing folder
                break
    return found


def touched_paths(payload, project):
    """[(rel, is_dir)] project paths this tool call touches, in order, without duplicates."""
    tool = payload.get("tool_name") or ""
    ti = payload.get("tool_input") or {}
    if not isinstance(ti, dict):
        return []
    cands = []
    if tool == "Bash":
        cands = bash_paths(str(ti.get("command") or ""), project, payload)
    else:
        for key in ("file_path", "notebook_path", "path"):
            v = ti.get(key)
            if isinstance(v, str) and v.strip():
                v = v.strip()
                base = _bases(project, payload)[0]
                ap = v if os.path.isabs(v) else os.path.normpath(os.path.join(base, v))
                is_dir = os.path.isdir(ap) or (tool in ("Grep", "Glob") and key == "path" and not _EXT_RE.search(v))
                cands.append((ap, is_dir))
    out, seen = [], set()
    for ap, is_dir in cands:
        rel = _rel(project, ap)
        if rel and rel != "." and rel not in seen:
            seen.add(rel)
            out.append((rel, is_dir))
    return out


def rule_line(rule):
    line = "- " + store.format_rule(rule)
    if rule.get("guard"):
        line += GUARD_NOTE
    return line


# --- hook -----------------------------------------------------------------------

def main(payload):
    if not isinstance(payload, dict):
        return
    project = store.project_dir(payload)
    rules = [r for r in store.active_rules(store.load(project)) if scope_paths(r)]
    st = load_state(payload)
    st["tool_calls"] = int(st.get("tool_calls", 0)) + 1
    now = st["tool_calls"]
    touched = touched_paths(payload, project) if rules else []

    picked = []  # (rule, rel)
    for rule in rules:
        for rel, is_dir in touched:
            if rule_covers(rule, rel, is_dir):
                picked.append((rule, rel, rel if is_dir else (os.path.dirname(rel) or ".")))
                break

    show = []
    for rule, rel, folder in picked:
        prev = st["tool_shown"].get(rule.get("id", ""))
        if prev and prev.get("dir") == folder and now - int(prev.get("at", 0)) < TOOL_REPEAT_AFTER:
            continue
        st["tool_shown"][rule.get("id", "")] = {"dir": folder, "at": now}
        show.append((rule, rel))
    save_state(payload, st)
    if not show:
        return

    heads = []
    for _, rel in show:
        if rel not in heads:
            heads.append(rel)
    text = "Rules for %s (never-say-it-twice):\n" % ", ".join(heads[:3])
    text += "\n".join(rule_line(r) for r, _ in show)
    hookio.add_context("PreToolUse", store.truncate(text, LIMIT))


if __name__ == "__main__":
    hookio.run(main)
