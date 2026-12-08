"""PreToolUse guard: turn a rule that keeps getting broken into a block.

A rule may carry a `guard`:
    {"tool": "Bash", "pattern": "<python regex>"}          forbidden command shape
    {"tool": "Edit|Write", "paths": ["glob", ...]}         files that must not be edited

A path guard also applies to Bash commands that WRITE to a guarded path
(redirections, cp/mv/rsync/install, tee, sed -i, rm, git checkout/restore,
python/node one-liners that open a path for writing; see lib/bashwrite.py).
Read-only commands (cat, grep, ls, git diff) do not count.

On each matching tool call the rule's violation counter goes up. Below the
threshold the hook adds a reminder next to the call and lets it run; at or
above it the call is denied with the rule, its reason, who set it, and how to
retire it. Threshold: 2 by default, env NSIT_BLOCK_AFTER, or the rule's own
integer "block_after".

Matcher: Bash|Edit|Write|MultiEdit|NotebookEdit
"""
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import bashwrite  # noqa: E402
import hookio  # noqa: E402
import redact  # noqa: E402
import store  # noqa: E402

DEFAULT_BLOCK_AFTER = 2
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
NOTE_CHARS = 120
SHOW_CHARS = 80
REASON_CHARS = 600
_COMPOUND_RE = re.compile(r"[;&|`\n\r<>(){}$]")


def _plugin_root():
    return os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _positive_int(value):
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


def block_after(rule):
    n = _positive_int(rule.get("block_after"))
    if n:
        return n
    return _positive_int(os.environ.get("NSIT_BLOCK_AFTER")) or DEFAULT_BLOCK_AFTER


def _touches_secret_file(command):
    try:
        parts = shlex.split(command, posix=True)
    except ValueError:
        parts = command.split()
    for p in parts:
        for piece in re.split(r"[=<>|;&()]", p):
            if piece and redact.is_secret_file(piece.strip("'\"")):
                return True
    return False


def _bash_target(tool_input):
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return command if isinstance(command, str) and command.strip() else None


def _edit_target(tool_name, tool_input):
    if not isinstance(tool_input, dict):
        return None
    key = "notebook_path" if tool_name == "NotebookEdit" else "file_path"
    path = tool_input.get(key) or tool_input.get("file_path")
    return path if isinstance(path, str) and path.strip() else None


def _bash_guard_matches(guard, command):
    pattern = guard.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        return False
    stripped = command.lstrip()
    # Only a whole-command echo/comment is exempt: `echo x; npm i` still counts.
    if (stripped.startswith("echo ") or stripped.startswith("#")) and not _COMPOUND_RE.search(stripped):
        return False
    try:
        return re.search(pattern, command) is not None
    except (re.error, TypeError, OverflowError):
        return False


def _edit_guard_matches(guard, rel):
    paths = guard.get("paths")
    if not rel or not isinstance(paths, list):
        return False
    return any(isinstance(g, str) and g and store.glob_match(g, rel) for g in paths)


def _bash_writes_guarded(guard, targets):
    """Does the Bash command write to any path the guard protects? targets: [(rel, is_dir)]."""
    paths = guard.get("paths")
    if not targets or not isinstance(paths, list):
        return False
    return any(isinstance(g, str) and g and bashwrite.covers(g, rel, is_dir)
               for g in paths for rel, is_dir in targets)


def _guard_kind(guard):
    """'bash', 'edit' or None for a malformed guard."""
    if not isinstance(guard, dict):
        return None
    tool = guard.get("tool")
    if not isinstance(tool, str):
        return None
    tools = {t.strip() for t in tool.split("|")}
    if "Bash" in tools and isinstance(guard.get("pattern"), str):
        return "bash"
    if tools & set(EDIT_TOOLS) and isinstance(guard.get("paths"), list):
        return "edit"
    return None


def _short(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def evaluate(project, payload):
    """Return (data, matches) where matches is a list of (rule, note, shown)."""
    tool = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input")
    if tool == "Bash":
        command = _bash_target(tool_input)
        if command is None:
            return None, []
        secret = _touches_secret_file(command)
        note = "" if secret else redact.redact_text(_short(command, NOTE_CHARS))
        shown = "" if secret else redact.redact_text(_short(command, SHOW_CHARS))
    elif tool in EDIT_TOOLS:
        path = _edit_target(tool, tool_input)
        if path is None:
            return None, []
        rel = store.rel_path(project, path)
        secret = redact.is_secret_file(path)
        note = "" if secret else "%s %s" % (tool, _short(rel, NOTE_CHARS))
        shown = "" if secret else _short(rel, SHOW_CHARS)
    else:
        return None, []

    if not os.path.isfile(store.store_path(project)):
        return None, []
    data = store.load(project)
    matches = []
    targets = None  # paths a Bash command writes to; computed once, only if a path guard exists
    for rule in store.active_rules(data):
        kind = _guard_kind(rule.get("guard"))
        if kind == "bash" and tool == "Bash":
            hit = _bash_guard_matches(rule["guard"], command)
        elif kind == "edit" and tool in EDIT_TOOLS:
            hit = _edit_guard_matches(rule["guard"], rel)
        elif kind == "edit" and tool == "Bash":
            if targets is None:
                try:
                    targets = bashwrite.write_targets(command, project)
                except Exception:
                    targets = []
            hit = _bash_writes_guarded(rule["guard"], targets)
        else:
            hit = False
        if hit and rule.get("id"):
            matches.append((rule, note, shown))
    return data, matches


def _reminder(rule, n, m, root):
    return ("never-say-it-twice: this breaks a written rule (breach %d of %d before blocking): %s. "
            "Follow the rule, or if it no longer applies ask the user and retire it "
            "(python3 \"%s/lib/store.py\" retire %s --reason ...)."
            % (n, m, store.format_rule(rule), root, rule["id"]))


def _deny_reason(rule, n, root):
    text = _short(rule.get("text", ""), 160)
    why = _short(rule.get("why", "") or "not given", 160)
    who = rule.get("who") or "user"
    when = (rule.get("when") or "")[:10] or "unknown date"
    return ("Blocked by never-say-it-twice. Rule: \"%s\" Why: %s. Set by %s on %s. "
            "It has been broken %d times, so the plugin now blocks the action instead of reminding. "
            "Do it the way the rule says. If the rule is wrong or outdated, tell the user and retire or "
            "replace it (python3 \"%s/lib/store.py\" retire %s --reason ...); the block stays until then."
            % (text, why, who, when, n, root, rule["id"]))


def check(payload):
    """Run the guard. Prints hook JSON (or nothing) and returns 'deny', 'remind' or None."""
    if not isinstance(payload, dict):
        return None
    project = store.project_dir(payload)
    data, matches = evaluate(project, payload)
    if not matches:
        return None

    root = _plugin_root()
    blocks, reminders = [], []
    shown = matches[0][2]
    for rule, note, _ in matches:
        n = store.record_violation(data, rule["id"], note)
        m = block_after(rule)
        if n >= m:
            blocks.append(_deny_reason(rule, n, root))
        else:
            reminders.append(_reminder(rule, n, m, root))
    store.save(project, data)

    if blocks:
        reason = "\n".join(blocks)
        if shown:
            reason += "\n(matched: %s)" % shown
        hookio.deny(store.truncate(reason, 9000))
        return "deny"
    text = "\n".join(reminders)
    if shown:
        text += "\n(matched: %s)" % shown
    hookio.add_context("PreToolUse", store.truncate(text, 9000))
    return "remind"


def main(payload):
    check(payload)


if __name__ == "__main__":
    hookio.run(main)
