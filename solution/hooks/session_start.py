"""SessionStart hook: bring back the project memory at the start of every session.

1. Retire active rules whose `until` condition is now met (date, path_exists, path_missing,
   text_in_file, text_not_in_file; manual/unknown never auto-retire).
2. Mark active rules stale when the paths they talk about are gone (applies_to.paths globs
   that match nothing, or backticked project paths in text/why that no longer exist).
3. Save only if something changed.
4. Inject one compact context block: lessons, global rules, a summary of scoped rules,
   rules retired just now, possibly stale rules, and how to record a new one.

Test by hand:
  echo '{"source":"startup","cwd":"/tmp/p"}' | CLAUDE_PLUGIN_ROOT=$PWD/solution \
      CLAUDE_PROJECT_DIR=/tmp/p solution/hooks/run.sh session_start
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import datetime as _dt  # noqa: E402
import re  # noqa: E402

import hookio  # noqa: E402
import store  # noqa: E402
import redact  # noqa: E402,F401

TITLE = "Project memory (never-say-it-twice)"
SKIP_DIRS = {".git", "node_modules", "dist", "build", ".next", "venv", ".venv", "__pycache__"}
MAX_FILES = 20000
MAX_READ = 2 * 1024 * 1024
LIMIT = 9000
FILE_EXTS = set("py js mjs cjs ts tsx jsx json md mdx yml yaml toml lock sh bash zsh css scss sass less html "
                "sql prisma txt cfg ini conf rb go rs java kt swift vue svelte php c h cpp hpp cs xml env "
                "gradle tf graphql gql proto csv lockb".split())
_BACKTICK_RE = re.compile(r"`([^`\s]+)`")
_JS_LIBS = set("node next nuxt vue react express three d3 chart ember backbone angular alpine solid".split())
_PATHISH_RE = re.compile(r"^[A-Za-z0-9_./@+-]+$")


def plugin_root():
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root:
        return os.path.abspath(root)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _today():
    return _dt.datetime.now(_dt.timezone.utc)


# --- step 1: until ------------------------------------------------------------

def _abs(project, rel):
    rel = (rel or "").strip()
    if not rel:
        return ""
    return os.path.join(project, rel.lstrip("/")) if not os.path.isabs(rel) else rel


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(MAX_READ)
    except OSError:
        return None


def _date_due(value, now):
    value = str(value or "").strip()
    if not value:
        return False
    try:
        if len(value) <= 10:
            return now.date() >= _dt.date.fromisoformat(value)
        dt = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return now >= dt
    except ValueError:
        return False


def until_met(project, until, now=None):
    """Return a short description of the met condition, or None."""
    if not isinstance(until, dict):
        return None
    now = now or _today()
    t = until.get("type")
    v = until.get("value")
    if t == "date":
        return ("date %s reached" % v) if _date_due(v, now) else None
    if t in ("path_exists", "path_missing"):
        p = _abs(project, v)
        if not p:
            return None
        exists = os.path.exists(p)
        if t == "path_exists" and exists:
            return "%s now exists" % v
        if t == "path_missing" and not exists:
            return "%s no longer exists" % v
        return None
    if t in ("text_in_file", "text_not_in_file"):
        p = _abs(project, until.get("path"))
        if not p or not v or not os.path.isfile(p):
            return None
        content = _read(p)
        if content is None:
            return None
        if t == "text_in_file" and v in content:
            return "%s now contains %r" % (until.get("path"), v)
        if t == "text_not_in_file" and v not in content:
            return "%s no longer contains %r" % (until.get("path"), v)
        return None
    return None  # manual or unknown


# --- step 2: stale ------------------------------------------------------------

class Tree(object):
    """Lazy listing of project files and folders (relative, '/'-separated)."""

    def __init__(self, project):
        self.project = project
        self._files = None
        self.complete = True
        self._basenames = None

    def files(self):
        if self._files is None:
            out = []
            for root, dirs, files in os.walk(self.project):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                rel_root = os.path.relpath(root, self.project).replace(os.sep, "/")
                for name in files:
                    out.append(name if rel_root == "." else rel_root + "/" + name)
                    if len(out) >= MAX_FILES:
                        self.complete = False
                        break
                if not self.complete:
                    break
            self._files = out
        return self._files

    def basenames(self):
        if self._basenames is None:
            self._basenames = {f.rsplit("/", 1)[-1] for f in self.files()}
        return self._basenames

    def any_match(self, pattern):
        return any(store.glob_match(pattern, f) for f in self.files())


def _looks_like_path(token, project):
    if not _PATHISH_RE.match(token) or "://" in token or token.startswith(("-", "~", "../", "@")):
        return False
    if os.path.isabs(token) or "*" in token or "?" in token:
        return False
    stripped = token.rstrip("/")
    last = stripped.rsplit("/", 1)[-1]
    ext = last.rsplit(".", 1)[-1].lower() if "." in last.lstrip(".") else ""
    if "/" in stripped:
        if token.endswith("/") or ext in FILE_EXTS or stripped.count("/") >= 2:
            return True
        first = stripped.split("/", 1)[0]
        return bool(first) and os.path.exists(os.path.join(project, first))
    if ext == "js" and (last[0].isupper() or last[:-3].lower() in _JS_LIBS):
        return False  # Next.js, Node.js, Vue.js...: product names, not files
    return ext in FILE_EXTS


def stale_reason(project, rule, tree):
    a = rule.get("applies_to") or {}
    missing = []
    globs = [g for g in (a.get("paths") or []) if isinstance(g, str) and g.strip() and not g.startswith("!")]
    if globs:
        tree.files()
        if tree.complete and not any(tree.any_match(g) for g in globs):
            missing.append("no file matches %s" % ", ".join(globs))
    until = rule.get("until") or {}
    expected_missing = {str(until.get("value") or "").strip("/"), str(until.get("path") or "").strip("/")}
    seen = set()
    for field in ("text", "why"):
        for tok in _BACKTICK_RE.findall(rule.get(field) or ""):
            key = tok
            while key.startswith("./"):
                key = key[2:]
            key = key.rstrip("/")
            if not key or key in seen or key in expected_missing:
                continue
            seen.add(key)
            if not _looks_like_path(tok, project):
                continue
            if os.path.exists(os.path.join(project, key)):
                continue
            if "/" not in key and key in tree.basenames():
                continue  # a bare file name that lives somewhere in the tree
            missing.append("%s no longer exists" % tok)
    return "; ".join(missing) if missing else None


# --- output -------------------------------------------------------------------

def record_line(root):
    return ('To record a decision, rule or lesson (with who, when, why, where it applies), use the '
            '/never-say-it-twice:remember skill or: python3 "%s" add --text ... --why ... --who ... '
            '[--paths ...] [--tasks ...] [--until ...] [--guard ...]' % os.path.join(root, "lib", "store.py"))


def _item(rule):
    return "- %s [%s]" % (store.format_rule(rule), rule.get("id", ""))


def _scoped_summary(scoped):
    scopes = []
    for r in scoped:
        a = r.get("applies_to") or {}
        for p in a.get("paths") or []:
            if p not in scopes:
                scopes.append(p)
        for t in a.get("tasks") or []:
            t = "task: " + t
            if t not in scopes:
                scopes.append(t)
    shown = scopes[:15]
    more = " (+%d more)" % (len(scopes) - len(shown)) if len(scopes) > len(shown) else ""
    return ("%d %s only to specific paths/tasks; they are shown when you touch those paths or tasks: %s%s"
            % (len(scoped), "rule applies" if len(scoped) == 1 else "rules apply", ", ".join(shown), more))


def build_text(data, retired_now, source, root):
    footer = record_line(root)
    active = store.active_rules(data)
    stale = [r for r in data.get("rules", []) if r.get("status") == "stale"]
    if not active and not stale and not retired_now:
        return "%s: memory is empty for this project.\n%s" % (TITLE, footer)

    lessons = [r for r in active if r.get("kind") == "lesson"]
    global_rules = [r for r in active if r.get("kind") != "lesson" and store.is_global(r)]
    scoped = [r for r in active if r.get("kind") != "lesson" and not store.is_global(r)]

    parts = [TITLE]
    if lessons:
        parts.append("\nLessons from past failures:\n" + "\n".join(_item(r) for r in lessons))
    if global_rules:
        parts.append("\nRules that apply everywhere:\n" + "\n".join(_item(r) for r in global_rules))
    if source != "compact":
        if scoped:
            parts.append("\nScoped rules: " + _scoped_summary(scoped))
        if retired_now:
            parts.append("\nRetired just now:\n" + "\n".join(
                "- %s [%s] -- %s" % (r.get("text", ""), r.get("id", ""), r.get("status_reason", ""))
                for r in retired_now))
        if stale:
            parts.append(
                "\nPossibly stale, confirm with the user:\n"
                + "\n".join("- %s [%s] -- %s" % (r.get("text", ""), r.get("id", ""), r.get("status_reason", ""))
                            for r in stale)
                + '\n  If the user agrees it no longer applies, retire it with: python3 "%s" retire <id> --reason "..."'
                  " or update it via the remember skill." % os.path.join(root, "lib", "store.py"))
    if len(parts) == 1:
        parts.append("(no lessons or project-wide rules yet)")
    body = "\n".join(parts)
    body = store.truncate(body, LIMIT - len(footer) - 2)
    return body + "\n\n" + footer


def run_session_start(project, source="startup", root=None, now=None):
    """Evaluate the store, save if changed, return the context text."""
    root = root or plugin_root()
    now = now or _today()
    data = store.load(project)
    changed = False
    retired_now = []
    today = now.strftime("%Y-%m-%d")

    for rule in list(store.active_rules(data)):
        met = until_met(project, rule.get("until"), now)
        if met:
            store.retire_rule(data, rule["id"], "condition met on %s: %s" % (today, met))
            retired_now.append(rule)
            changed = True

    tree = Tree(project)
    for rule in list(store.active_rules(data)):
        reason = stale_reason(project, rule, tree)
        if reason:
            store.mark_stale(data, rule["id"], reason)
            changed = True

    if changed:
        store.save(project, data)
    return build_text(data, retired_now, source, root)


def main(payload):
    payload = payload if isinstance(payload, dict) else {}
    project = store.project_dir(payload)
    text = run_session_start(project, payload.get("source") or "startup")
    hookio.add_context("SessionStart", text)


if __name__ == "__main__":
    hookio.run(main)
