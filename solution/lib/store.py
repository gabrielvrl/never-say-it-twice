"""The project memory store. One JSON file per project, human-readable.

Location: <project>/.claude/never-say-it-twice/memory.json

Shape:
    {
      "version": 1,
      "rules": [ <rule>, ... ],
      "failures": [ <failure>, ... ]
    }

A <rule> (also used for lessons and decisions):
    {
      "id": "r-20261208-3f9a1c",
      "kind": "rule" | "lesson" | "decision",
      "text": "Use pnpm, never npm, in this repo.",
      "why": "The lockfile is pnpm's; npm install rewrites it and breaks CI.",
      "who": "Gabriel",                       # who said or showed it
      "when": "2026-12-08T19:00:00Z",         # ISO 8601 UTC
      "source": "user" | "observed" | "failure",  # how the plugin learned it
      "applies_to": {"paths": ["src/api/**"], "tasks": ["deploy"]},  # both empty = everywhere
      "until": null | {"type": "date", "value": "2026-12-31"}
                    | {"type": "path_exists", "value": "src/new-page.tsx"}
                    | {"type": "path_missing", "value": "src/legacy/"}
                    | {"type": "text_in_file", "value": "needle", "path": "package.json"}
                    | {"type": "text_not_in_file", "value": "needle", "path": "package.json"}
                    | {"type": "manual", "value": "when the redesign PR is merged"},
      "guard": null | {"tool": "Bash", "pattern": "\\bnpm (install|i)\\b"}
                    | {"tool": "Edit|Write", "paths": ["src/legacy/**"]},
      "status": "active" | "retired" | "stale",
      "status_reason": "",                    # why it was retired / marked stale
      "status_when": "",
      "violations": 0,
      "history": [ {"when": "...", "event": "created|replaced|retired|stale|violated|reactivated", "note": "..."} ]
    }

A <failure> (pending, used to learn lessons):
    {"id": "f-...", "when": "...", "session_id": "...", "command": "...", "error": "...", "resolved": false}

Public API (stable; hooks and skills call these, agents do not change them):
    now_iso()                          -> "2026-12-08T19:00:00Z"
    project_dir(payload=None)          -> absolute project path (CLAUDE_PROJECT_DIR, payload["cwd"], or cwd)
    store_path(project)                -> path of memory.json
    load(project)                      -> dict (empty store if missing or unreadable)
    save(project, data)                -> None. Redacts every string, writes atomically, then mirrors
                                          active rules into CLAUDE.md managed blocks (see claudemd.py).
    default_who(project)               -> git user.name, else "user"
    new_rule(text, why, who, when=None, kind="rule", source="user", paths=None, tasks=None,
             until=None, guard=None)   -> rule dict (not yet added)
    add_rule(data, rule)               -> rule
    get_rule(data, rule_id)            -> rule | None
    active_rules(data)                 -> [rule]  (status == "active")
    find_similar(data, text, threshold=0.5) -> rule | None  (active rule with overlapping words)
    replace_rule(data, old_id, new_rule) -> new_rule  (old retired with reason "replaced by <id>")
    retire_rule(data, rule_id, reason, when=None) -> rule | None
    mark_stale(data, rule_id, reason)  -> rule | None
    reactivate(data, rule_id, note="") -> rule | None
    record_violation(data, rule_id, note="") -> int (new count)
    rel_path(project, path)            -> path relative to project ("" if outside)
    glob_match(pattern, rel)           -> bool, with ** support
    path_applies(rule, rel)            -> bool (True when rule has no path scope)
    task_applies(rule, text)           -> bool (True when rule has no task scope)
    is_global(rule)                    -> bool (no paths and no tasks)
    format_rule(rule)                  -> one line: text (why; who, date; applies; until)
    status_text(data)                  -> grouped summary: lessons, active, stale, retired, pending failures
    truncate(text, limit=9000)         -> text cut with a note, for the 10k injection cap
    add_failure(data, command, error, session_id) -> failure
    pending_failures(data)             -> [failure] (resolved == False)
    resolve_failure(data, failure_id, note="") -> failure | None

CLI (for skills):  python3 lib/store.py <command> ...   see `python3 lib/store.py --help`
"""
import argparse
import datetime as _dt
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import redact  # noqa: E402

STORE_DIR = os.path.join(".claude", "never-say-it-twice")
STORE_FILE = "memory.json"
VERSION = 1
MAX_FAILURES = 50
MAX_ERROR_CHARS = 400


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def project_dir(payload=None):
    p = os.environ.get("CLAUDE_PROJECT_DIR")
    if not p and isinstance(payload, dict):
        p = payload.get("cwd")
    return os.path.abspath(p or os.getcwd())


def store_path(project):
    return os.path.join(project, STORE_DIR, STORE_FILE)


def _empty():
    return {"version": VERSION, "rules": [], "failures": []}


def load(project):
    path = store_path(project)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _empty()
        data.setdefault("version", VERSION)
        data.setdefault("rules", [])
        data.setdefault("failures", [])
        return data
    except (OSError, ValueError):
        return _empty()


def save(project, data):
    data = redact.redact_obj(data)
    path = store_path(project)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    if os.path.islink(folder) or os.path.islink(path):
        return  # never follow a symlink out of the project
    fd, tmp = tempfile.mkstemp(prefix=".memory-", suffix=".tmp", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    try:
        import claudemd
        claudemd.sync(project, data)
    except Exception:
        pass  # CLAUDE.md mirroring must never stop the store from saving


def default_who(project):
    try:
        out = subprocess.run(["git", "-C", project, "config", "user.name"],
                             capture_output=True, text=True, timeout=3)
        name = out.stdout.strip()
        return name or "user"
    except Exception:
        return "user"


def _new_id(prefix):
    return "%s-%s-%s" % (prefix, _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d"), uuid.uuid4().hex[:6])


def new_rule(text, why, who, when=None, kind="rule", source="user", paths=None, tasks=None,
             until=None, guard=None):
    when = when or now_iso()
    return {
        "id": _new_id("r"),
        "kind": kind,
        "text": (text or "").strip(),
        "why": (why or "").strip(),
        "who": (who or "user").strip(),
        "when": when,
        "source": source,
        "applies_to": {"paths": list(paths or []), "tasks": list(tasks or [])},
        "until": until,
        "guard": guard,
        "status": "active",
        "status_reason": "",
        "status_when": "",
        "violations": 0,
        "history": [{"when": when, "event": "created", "note": ""}],
    }


def add_rule(data, rule):
    data.setdefault("rules", []).append(rule)
    return rule


def get_rule(data, rule_id):
    for r in data.get("rules", []):
        if r.get("id") == rule_id:
            return r
    return None


def active_rules(data):
    return [r for r in data.get("rules", []) if r.get("status") == "active"]


_STOP = set("a an the to in on of for and or not no never always use with is are be do don't dont this that it its "
            "we you our from by at as into than then when if".split())


def _words(text):
    return {w for w in re.findall(r"[a-z0-9_./-]+", (text or "").lower()) if w not in _STOP and len(w) > 1}


def similarity(a, b):
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / float(len(wa | wb))


def find_similar(data, text, threshold=0.5):
    best, score = None, 0.0
    for r in active_rules(data):
        s = similarity(r.get("text", ""), text)
        if s > score:
            best, score = r, s
    return best if score >= threshold else None


def _event(rule, event, note=""):
    rule.setdefault("history", []).append({"when": now_iso(), "event": event, "note": note})


def retire_rule(data, rule_id, reason, when=None):
    r = get_rule(data, rule_id)
    if not r:
        return None
    r["status"] = "retired"
    r["status_reason"] = reason
    r["status_when"] = when or now_iso()
    _event(r, "retired", reason)
    return r


def mark_stale(data, rule_id, reason):
    r = get_rule(data, rule_id)
    if not r:
        return None
    r["status"] = "stale"
    r["status_reason"] = reason
    r["status_when"] = now_iso()
    _event(r, "stale", reason)
    return r


def reactivate(data, rule_id, note=""):
    r = get_rule(data, rule_id)
    if not r:
        return None
    r["status"] = "active"
    r["status_reason"] = ""
    r["status_when"] = ""
    _event(r, "reactivated", note)
    return r


def replace_rule(data, old_id, new_rule_dict):
    old = get_rule(data, old_id)
    add_rule(data, new_rule_dict)
    if old:
        retire_rule(data, old_id, "replaced by %s" % new_rule_dict["id"])
        _event(new_rule_dict, "replaced", "replaces %s: %s" % (old_id, old.get("text", "")[:120]))
    return new_rule_dict


def record_violation(data, rule_id, note=""):
    r = get_rule(data, rule_id)
    if not r:
        return 0
    r["violations"] = int(r.get("violations", 0)) + 1
    _event(r, "violated", note)
    return r["violations"]


# --- scope matching -----------------------------------------------------------

def rel_path(project, path):
    if not path:
        return ""
    ap = os.path.abspath(os.path.join(project, path)) if not os.path.isabs(path) else os.path.abspath(path)
    project = os.path.abspath(project)
    if ap == project:
        return "."
    if not ap.startswith(project + os.sep):
        return ""
    return ap[len(project) + 1:].replace(os.sep, "/")


def glob_match(pattern, rel):
    """fnmatch with `**` meaning any number of folders. A bare folder pattern matches what is under it."""
    if not pattern or not rel:
        return False
    pattern = _strip_dot_slash(pattern.strip())
    rel = _strip_dot_slash(rel)
    if pattern.endswith("/"):
        pattern = pattern + "**"
    if rel == pattern:
        return True
    if "*" not in pattern and "?" not in pattern and rel.startswith(pattern.rstrip("/") + "/"):
        return True  # a bare folder (or file) pattern covers what is under it
    regex = _glob_to_regex(pattern)
    return re.fullmatch(regex, rel) is not None


def _strip_dot_slash(p):
    while p.startswith("./"):
        p = p[2:]
    return p


def _glob_to_regex(pattern):
    i, n, out = 0, len(pattern), ""
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 3] == "**/":
                out += "(?:.*/)?"
                i += 3
                continue
            if pattern[i:i + 2] == "**":
                out += ".*"
                i += 2
                continue
            out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        else:
            out += re.escape(c)
        i += 1
    return out


def path_applies(rule, rel):
    paths = (rule.get("applies_to") or {}).get("paths") or []
    if not paths:
        return True
    return any(glob_match(p, rel) for p in paths)


def task_applies(rule, text):
    tasks = (rule.get("applies_to") or {}).get("tasks") or []
    if not tasks:
        return True
    low = (text or "").lower()
    return any(t.lower() in low for t in tasks if t)


def is_global(rule):
    a = rule.get("applies_to") or {}
    return not a.get("paths") and not a.get("tasks")


def _short_date(when):
    return (when or "")[:10]


def format_rule(rule):
    bits = [rule.get("text", "").strip()]
    meta = []
    if rule.get("why"):
        meta.append("why: %s" % rule["why"].strip())
    meta.append("from: %s, %s" % (rule.get("who", "?"), _short_date(rule.get("when"))))
    a = rule.get("applies_to") or {}
    scope = []
    if a.get("paths"):
        scope.append("paths " + ", ".join(a["paths"]))
    if a.get("tasks"):
        scope.append("tasks " + ", ".join(a["tasks"]))
    meta.append("applies: " + ("; ".join(scope) if scope else "everywhere"))
    u = rule.get("until")
    if u:
        meta.append("until: %s %s%s" % (u.get("type", ""), u.get("value", ""),
                                        (" in " + u["path"]) if u.get("path") else ""))
    return "%s (%s)" % (bits[0], "; ".join(meta))


def truncate(text, limit=9000):
    if len(text) <= limit:
        return text
    note = "\n[... cut: more rules in .claude/never-say-it-twice/memory.json]"
    return text[:limit - len(note)].rstrip() + note


def status_text(data):
    """Human-readable summary of everything kept, grouped by state."""
    rules = data.get("rules", [])
    groups = [
        ("Lessons from failures (active)", [r for r in rules if r.get("status") == "active" and r.get("kind") == "lesson"]),
        ("Active rules and decisions", [r for r in rules if r.get("status") == "active" and r.get("kind") != "lesson"]),
        ("Possibly stale (confirm with the user)", [r for r in rules if r.get("status") == "stale"]),
        ("Retired", [r for r in rules if r.get("status") == "retired"]),
    ]
    out = ["Project memory status: %d kept, %d active" % (len(rules), len(active_rules(data)))]
    for title, rs in groups:
        if not rs:
            continue
        out.append("")
        out.append("%s (%d):" % (title, len(rs)))
        for r in rs:
            line = "- [%s] %s" % (r.get("id", ""), format_rule(r))
            if r.get("violations"):
                line += "; breaches: %d" % r["violations"]
            if r.get("status") in ("retired", "stale") and r.get("status_reason"):
                line += " -- %s: %s (%s)" % (r["status"], r["status_reason"], _short_date(r.get("status_when")))
            out.append(line)
    pend = pending_failures(data)
    if pend:
        out.append("")
        out.append("Failed commands not yet explained (%d):" % len(pend))
        for f in pend:
            out.append("- %s `%s`" % (_short_date(f.get("when")), f.get("command", "")[:100]))
    if len(rules) == 0 and not pend:
        out.append("(nothing recorded yet)")
    return "\n".join(out)


# --- failures -----------------------------------------------------------------

def add_failure(data, command, error, session_id):
    f = {
        "id": _new_id("f"),
        "when": now_iso(),
        "session_id": session_id or "",
        "command": redact.redact_text(command or "")[:300],
        "error": redact.redact_text(error or "")[:MAX_ERROR_CHARS],
        "resolved": False,
    }
    fl = data.setdefault("failures", [])
    fl.append(f)
    if len(fl) > MAX_FAILURES:
        del fl[:len(fl) - MAX_FAILURES]
    return f


def pending_failures(data):
    return [f for f in data.get("failures", []) if not f.get("resolved")]


def resolve_failure(data, failure_id, note=""):
    for f in data.get("failures", []):
        if f.get("id") == failure_id:
            f["resolved"] = True
            if note:
                f["resolution"] = note
            return f
    return None


# --- CLI ----------------------------------------------------------------------

def _parse_until(s):
    """'date:2026-12-31' | 'path_exists:src/x' | 'path_missing:src/y' | 'text_in_file:needle@path' | 'manual:words'"""
    if not s:
        return None
    if ":" not in s:
        return {"type": "manual", "value": s}
    t, v = s.split(":", 1)
    t = t.strip()
    if t in ("text_in_file", "text_not_in_file") and "@" in v:
        needle, path = v.rsplit("@", 1)
        return {"type": t, "value": needle, "path": path}
    if t not in ("date", "path_exists", "path_missing", "text_in_file", "text_not_in_file", "manual"):
        return {"type": "manual", "value": s}
    return {"type": t, "value": v}


def _parse_guard(s):
    """'bash:<regex>' | 'edit:<glob>[,<glob>]'"""
    if not s:
        return None
    if ":" not in s:
        return None
    t, v = s.split(":", 1)
    t = t.strip().lower()
    if t == "bash":
        return {"tool": "Bash", "pattern": v}
    if t in ("edit", "write", "paths"):
        return {"tool": "Edit|Write", "paths": [p.strip() for p in v.split(",") if p.strip()]}
    return None


def _print(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="store.py", description="never-say-it-twice memory store")
    ap.add_argument("--project", help="project folder (default: CLAUDE_PROJECT_DIR or cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="add a rule, lesson or decision (replaces a similar active one unless --no-replace)")
    a.add_argument("--text", required=True)
    a.add_argument("--why", required=True)
    a.add_argument("--who", help="who said/showed it (default: git user.name)")
    a.add_argument("--when", help="ISO time (default: now)")
    a.add_argument("--kind", default="rule", choices=["rule", "lesson", "decision"])
    a.add_argument("--source", default="user", choices=["user", "observed", "failure"])
    a.add_argument("--paths", help="comma-separated globs, e.g. 'src/api/**,prisma/**'")
    a.add_argument("--tasks", help="comma-separated task words, e.g. 'deploy,migration'")
    a.add_argument("--until", help="date:YYYY-MM-DD | path_exists:P | path_missing:P | text_in_file:needle@P | text_not_in_file:needle@P | manual:words")
    a.add_argument("--guard", help="bash:<regex> | edit:<glob>[,<glob>]  (lets the plugin block repeat violations)")
    a.add_argument("--replaces", help="id of the rule this one replaces")
    a.add_argument("--no-replace", action="store_true", help="never auto-replace a similar rule")

    r = sub.add_parser("retire", help="end a rule")
    r.add_argument("id")
    r.add_argument("--reason", required=True)

    sub.add_parser("list", help="list active rules").add_argument("--all", action="store_true")
    s = sub.add_parser("show", help="show one rule as JSON")
    s.add_argument("id")
    sub.add_parser("path", help="print the store path")
    sub.add_parser("sync", help="rewrite the CLAUDE.md managed blocks from the store")
    sub.add_parser("status", help="everything kept: lessons, active, stale and retired rules, pending failures")

    args = ap.parse_args(argv)
    project = os.path.abspath(args.project) if args.project else project_dir()
    data = load(project)

    if args.cmd == "path":
        print(store_path(project))
        return 0
    if args.cmd == "sync":
        import claudemd
        for p in claudemd.sync(project, data):
            print("wrote %s" % os.path.relpath(p, project))
        return 0
    if args.cmd == "status":
        print(status_text(data))
        return 0
    if args.cmd == "list":
        rules = data["rules"] if args.all else active_rules(data)
        for rule in rules:
            print("%s [%s/%s] %s" % (rule["id"], rule.get("kind"), rule.get("status"), format_rule(rule)))
        if not rules:
            print("(no rules)")
        return 0
    if args.cmd == "show":
        rule = get_rule(data, args.id)
        _print(rule or {"error": "no rule %s" % args.id})
        return 0 if rule else 1
    if args.cmd == "retire":
        rule = retire_rule(data, args.id, args.reason)
        if not rule:
            print("no rule %s" % args.id)
            return 1
        save(project, data)
        print("retired %s: %s" % (rule["id"], rule["text"]))
        return 0
    if args.cmd == "add":
        if redact.looks_like_env_dump(args.text) or redact.looks_like_env_dump(args.why):
            print("refused: this looks like the contents of a .env file; never store secrets")
            return 2
        who = args.who or default_who(project)
        paths = [p.strip() for p in (args.paths or "").split(",") if p.strip()]
        tasks = [t.strip() for t in (args.tasks or "").split(",") if t.strip()]
        rule = new_rule(args.text, args.why, who, when=args.when, kind=args.kind, source=args.source,
                        paths=paths, tasks=tasks, until=_parse_until(args.until), guard=_parse_guard(args.guard))
        old_id = args.replaces
        if not old_id and not args.no_replace:
            sim = find_similar(data, args.text)
            if sim:
                old_id = sim["id"]
        if old_id:
            replace_rule(data, old_id, rule)
            save(project, data)
            print("replaced %s with %s: %s" % (old_id, rule["id"], format_rule(rule)))
        else:
            add_rule(data, rule)
            save(project, data)
            print("added %s: %s" % (rule["id"], format_rule(rule)))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
