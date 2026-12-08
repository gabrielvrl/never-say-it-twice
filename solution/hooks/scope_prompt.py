"""UserPromptSubmit hook: bring up task-scoped rules (and path-scoped rules for paths the
prompt names) when the prompt is about them.

- Task scope: any word in applies_to.tasks appears in the prompt as a whole word
  (case-insensitive; simple endings like -s, -ed, -ing, -ment also count: deploy ~ deploying).
- Path scope: the prompt names a path inside the scope (`fix src/api/users.ts` for
  `src/api/**`), the scope folder itself (`src/api`), or the scope folder's last name
  (`legacy` for `src/legacy/**`) unless that name is generic (src, lib, app, ...).

Global rules are never printed here. The prompt is never echoed. A rule is not repeated
in the same session until 5+ prompts have passed (state shared with scope_pretool.py).

Test by hand:
  echo '{"session_id":"s1","cwd":"/tmp/p","prompt":"deploy the app"}' \
    | CLAUDE_PLUGIN_ROOT=$PWD/solution CLAUDE_PROJECT_DIR=/tmp/p solution/hooks/run.sh scope_prompt
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import re  # noqa: E402

import hookio  # noqa: E402
import store  # noqa: E402
import redact  # noqa: E402,F401
import scope_pretool as sp  # noqa: E402

_SUFFIX = r"(?:s|es|d|ed|ing|er|ers|ment|ments)?"
_GENERIC = set("src source lib libs app apps packages pkg pkgs test tests spec specs docs doc bin scripts "
               "utils util config configs public static build dist assets common core shared main".split())
_PATH_TOKEN_RE = re.compile(r"[A-Za-z0-9_.@~+/-]+")


def task_words(rule):
    return [t.strip() for t in ((rule.get("applies_to") or {}).get("tasks") or []) if t and t.strip()]


def word_in(word, text_low):
    w = word.lower()
    return re.search(r"(?<![a-z0-9_])" + re.escape(w) + _SUFFIX + r"(?![a-z0-9_])", text_low) is not None


def task_match(rule, text_low):
    return any(word_in(t, text_low) for t in task_words(rule))


def prompt_paths(prompt, project):
    """Path-like tokens in the prompt, made project-relative (no existence check)."""
    out = []
    for tok in _PATH_TOKEN_RE.findall(prompt or ""):
        tok = tok.strip(".,:;!?)(-")
        while tok.startswith("./"):
            tok = tok[2:]
        if "/" not in tok and not sp._EXT_RE.search(tok):
            continue
        rel = sp._rel(project, tok) if os.path.isabs(tok) else tok.rstrip("/")
        if rel and rel != "." and not rel.startswith("../") and rel not in out:
            out.append(rel)
    return out


def path_mention_match(rule, rels, text_low):
    for rel in rels:
        if sp.rule_covers(rule, rel, is_dir=True):
            return True
    for pat in sp.scope_paths(rule):
        pre = sp.literal_prefix(pat)
        name = pre.rsplit("/", 1)[-1] if pre else ""
        if len(name) >= 3 and name.lower() not in _GENERIC and "." not in name and word_in(name, text_low):
            return True
    return False


def main(payload):
    if not isinstance(payload, dict):
        return
    prompt = payload.get("prompt") or ""
    project = store.project_dir(payload)
    rules = [r for r in store.active_rules(store.load(project)) if not store.is_global(r)]
    st = sp.load_state(payload)
    st["prompts"] = int(st.get("prompts", 0)) + 1
    now = st["prompts"]
    low = prompt.lower()
    rels = prompt_paths(prompt, project) if prompt else []

    show = []
    for rule in rules if prompt.strip() else []:
        if not (task_match(rule, low) or path_mention_match(rule, rels, low)):
            continue
        rid = rule.get("id", "")
        prev = st["prompt_shown"].get(rid)
        if prev is not None and now - int(prev) < sp.PROMPT_REPEAT_AFTER:
            continue
        st["prompt_shown"][rid] = now
        show.append(rule)
    sp.save_state(payload, st)
    if not show:
        return
    text = "Rules for this task (never-say-it-twice):\n" + "\n".join(sp.rule_line(r) for r in show)
    hookio.add_context("UserPromptSubmit", store.truncate(text, sp.LIMIT))


if __name__ == "__main__":
    hookio.run(main)
