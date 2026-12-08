"""UserPromptSubmit hook: spot decision / rule / correction cues in the user's prompt.

When a cue is found, add one short line to Claude's context asking it to record the
decision with the /never-say-it-twice:remember skill (or retire/replace an old rule).
Prints nothing when no cue matches. Never echoes the prompt (it might hold a secret):
only the fixed cue label is shown.
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import hookio  # noqa: E402

# (label shown to Claude, regex). Labels are fixed strings, never prompt text.
# Cues that end or change a rule come first so they win when several match.
RETIRE_CUES = [
    ("no longer", r"\bno\s+longer\b"),
    ("not anymore", r"\bnot\b.{0,40}?\banymore\b"),
    ("forget", r"\bforget\b"),
    ("stop doing", r"\bstop\s+doing\b"),
]
CUES = [
    ("from now on", r"\bfrom\s+now\s+on\b"),
    ("going forward", r"\bgoing\s+forward\b"),
    ("don't ever", r"\bdon['’]?t\s+ever\b"),
    ("always", r"\balways\b"),
    ("never", r"\bnever\b"),
    ("do not", r"\bdo\s+not\b"),
    ("we agreed", r"\bwe\s+agreed\b"),
    ("we decided", r"\bwe\s+decided\b"),
    ("decision:", r"\bdecision\s*:"),
    ("rule:", r"\brule\s*:"),
    ("remember", r"\bremember\b"),
    ("leave ... alone", r"\bleave\b.{0,60}?\balone\b"),
    ("make sure", r"\bmake\s+sure\b"),
    ("going to use", r"\bgoing\s+to\s+use\b"),
    ("we use", r"\bwe\s+use\b"),
    ("prefer", r"\bprefer(?:s|red)?\b"),
    ("instead of", r"\binstead\s+of\b"),
    ("because", r"\bbecause\b"),
    ("until", r"\buntil\b"),
]

_RETIRE = [(label, re.compile(rx, re.IGNORECASE | re.DOTALL)) for label, rx in RETIRE_CUES]
_CUES = [(label, re.compile(rx, re.IGNORECASE | re.DOTALL)) for label, rx in CUES]

MIN_WORDS = 4
SKILL = "/never-say-it-twice:remember"


def find_cue(prompt):
    """Return (label, is_retire) for the first matching cue, or (None, False)."""
    if not isinstance(prompt, str):
        return None, False
    text = prompt.strip()
    if not text or text.startswith("/"):
        return None, False
    if len(text.split()) < MIN_WORDS:
        return None, False
    for label, rx in _RETIRE:
        if rx.search(text):
            return label, True
    for label, rx in _CUES:
        if rx.search(text):
            return label, False
    return None, False


def build_message(label, is_retire):
    if is_retire:
        return ("never-say-it-twice: this message looks like it ends or changes a rule (cue: '%s'). "
                "Before you finish this turn, retire or replace the existing rule with the %s skill "
                "instead of adding a new one; if it is a new decision, record it (who, when, why, "
                "where it applies, until when)." % (label, SKILL))
    return ("never-say-it-twice: this message looks like a decision, rule or correction (cue: '%s'). "
            "Before you finish this turn, record it with the %s skill (who, when, why, where it "
            "applies, until when); if it ends or changes an existing rule, retire or replace that "
            "rule instead of adding a new one." % (label, SKILL))


def main(payload):
    label, is_retire = find_cue(payload.get("prompt") if isinstance(payload, dict) else None)
    if label:
        hookio.add_context("UserPromptSubmit", build_message(label, is_retire))


if __name__ == "__main__":
    hookio.run(main)
