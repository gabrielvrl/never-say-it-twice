"""Stdin/stdout contract for hook scripts.

Hooks are started by hooks/run.sh as `python3 -I hooks/<name>.py`, so the script
folder is NOT on sys.path. Every hook starts with:

    import os, sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
    import hookio, store, redact

Public API (stable):
    read_payload()                 -> dict from stdin ({} on bad input)
    add_context(event, text)       -> print JSON hookSpecificOutput.additionalContext, for
                                      SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure
    deny(reason, context=None)     -> print PreToolUse deny JSON (permissionDecision: "deny")
    allow(context=None)            -> print PreToolUse allow JSON (optional additionalContext)
    block_prompt(reason)           -> print UserPromptSubmit {"decision": "block", "reason": ...}
    run(fn)                        -> calls fn(payload); any exception -> exit 0 with no output.

run.sh swallows stderr, so put reasons in the JSON on stdout, never in stderr/exit 2.
"""
import json
import sys


def read_payload():
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except (ValueError, OSError):
        return {}


def _emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def add_context(event, text):
    if not text:
        return
    _emit({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def deny(reason, context=None):
    out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    if context:
        out["additionalContext"] = context
    _emit({"hookSpecificOutput": out})


def allow(context=None):
    out = {"hookEventName": "PreToolUse", "permissionDecision": "allow"}
    if context:
        out["additionalContext"] = context
    _emit({"hookSpecificOutput": out})


def block_prompt(reason):
    _emit({"decision": "block", "reason": reason})


def run(fn):
    try:
        fn(read_payload())
    except Exception:
        pass
    sys.exit(0)
