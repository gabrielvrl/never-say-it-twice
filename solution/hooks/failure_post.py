"""PostToolUseFailure hook (matcher Bash): remember that a command failed.

The failure is kept as a pending record in memory.json. When a similar command
later succeeds, success_post.py turns the pair into a lesson. Nothing is kept
when the command touches a secret file or dumps the environment, or when the
error looks like an env dump. Command and error are redacted before they are
cut and stored.

Shared helpers here are also used by success_post.py (it can see a non-zero exit
through PostToolUse).
"""
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import hookio  # noqa: E402
import redact  # noqa: E402
import store  # noqa: E402

MAX_COMMAND = 300
MAX_ERROR = 400
MAX_ERROR_LINES = 6

# Commands that print the environment or set variables: their output or text may hold secrets.
ENV_COMMANDS = {"printenv", "env", "set", "export", "declare", "compgen"}

_SPLIT_RE = re.compile(r"&&|\|\||;|\||\n")


def _tokens(command):
    try:
        toks = shlex.split(command, posix=True)
    except ValueError:
        toks = command.split()
    out = []
    for t in toks:
        # split redirections and assignments so `<.env`, `--env-file=.env` are seen as paths
        for piece in re.split(r"[<>=]+", t):
            piece = piece.strip("'\"()`$")
            if piece:
                out.append(piece)
    return out


def touches_secrets(command):
    """True when the command reads a secret file or prints/sets environment variables."""
    if not command:
        return False
    if any(redact.is_secret_file(t) for t in _tokens(command)):
        return True
    for seg in _SPLIT_RE.split(command):
        words = seg.strip().split()
        # skip leading sudo / env assignments
        while words and (words[0] == "sudo" or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0])):
            words = words[1:]
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        if name == "set" and args and args[0][:1] in "-+":
            continue  # `set -e`, `set -o pipefail`: shell options, not a dump
        if name == "env" and any(not a.startswith("-") and "=" not in a for a in args):
            continue  # `env FOO=1 cmd`: runs a command, does not print the environment
        if name in ENV_COMMANDS:
            return True
    return False


def clean_command(command):
    return redact.redact_text(command or "").strip()[:MAX_COMMAND]


def error_head(error):
    text = redact.redact_text(error or "")
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[:MAX_ERROR_LINES])[:MAX_ERROR]


def message(cmd):
    return ("never-say-it-twice: recorded that `%s` failed. When you find what actually works, the next "
            "successful similar command is turned into a lesson automatically; if the fix is something else "
            "(a config, an order of steps, a missing service), record it with the /never-say-it-twice:remember "
            "skill as --kind lesson --source failure, with why it failed and where it applies." % cmd[:60])


def record_failure(payload, command, error, event):
    """Record one failed command. Prints the context line. Returns the failure or None."""
    if not command or not command.strip():
        return None
    if touches_secrets(command) or redact.looks_like_env_dump(error or ""):
        return None
    cmd = clean_command(command)
    err = error_head(error)
    if redact.looks_like_env_dump(err):
        return None
    sid = payload.get("session_id") or ""
    project = store.project_dir(payload)
    data = store.load(project)
    for f in store.pending_failures(data):
        if f.get("session_id", "") == sid and f.get("command") == cmd:
            return None  # already recorded in this session
    f = store.add_failure(data, cmd, err, sid)
    store.save(project, data)
    hookio.add_context(event, message(cmd))
    return f


def _error_text(payload):
    err = payload.get("error")
    if isinstance(err, str):
        return err
    if err is not None:
        return str(err)
    resp = payload.get("tool_response")
    if isinstance(resp, dict):
        return resp.get("stderr") or resp.get("stdout") or ""
    if isinstance(resp, str):
        return resp
    return ""


def main(payload):
    if payload.get("tool_name", "Bash") != "Bash":
        return
    ti = payload.get("tool_input") or {}
    command = ti.get("command") if isinstance(ti, dict) else None
    if not isinstance(command, str):
        return
    record_failure(payload, command, _error_text(payload), "PostToolUseFailure")


if __name__ == "__main__":
    hookio.run(main)
