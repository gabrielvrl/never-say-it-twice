"""Mirror durable rules into CLAUDE.md, inside one managed block per file.

    <!-- never-say-it-twice:start -->
    ## Project memory (kept by never-say-it-twice; change it with /never-say-it-twice:remember, not by hand)
    - Use pnpm, never npm. Why: the lockfile is pnpm's. (Dana, 2026-12-08)
    <!-- never-say-it-twice:end -->

Rules of the block:
- Only active rules and decisions go in (lessons stay in memory.json and are injected at session start).
- A rule scoped to one folder goes into that folder's CLAUDE.md (Claude Code loads it when it
  works there); everything else goes into the project root CLAUDE.md.
- The block is REPLACED in place on every sync, never appended to: a retired or replaced rule
  disappears, an edited one changes. A block with no rules left is removed.
- Lines outside the block that say the same thing as a rule (word overlap >= 0.6) are removed,
  so CLAUDE.md never holds two versions of one instruction.
- Files are written only when their content changes; a file that ends up empty is deleted.

Public API:
    sync(project, data) -> [paths written or deleted]
    render(rules)       -> block text ("" when no rules)
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import redact  # noqa: E402
import store  # noqa: E402

START = "<!-- never-say-it-twice:start -->"
END = "<!-- never-say-it-twice:end -->"
HEADING = "## Project memory (kept by never-say-it-twice; change it with /never-say-it-twice:remember, not by hand)"
_BLOCK_RE = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n?", re.S)
_BULLET_RE = re.compile(r"^\s*[-*]\s+(.*)$")
SKIP_DIRS = {".git", "node_modules", "dist", "build", ".next", "venv", ".venv", "__pycache__"}
SIMILAR = 0.6
MAX_WALK = 20000


def _folder_of(rule, project):
    """Folder whose CLAUDE.md should hold the rule, or "" for the project root."""
    paths = (rule.get("applies_to") or {}).get("paths") or []
    if not paths:
        return ""
    prefixes = []
    for pat in paths:
        p = pat.strip()
        while p.startswith("./"):
            p = p[2:]
        parts = []
        for seg in p.split("/"):
            if any(c in seg for c in "*?["):
                break
            parts.append(seg)
        else:
            parts = parts[:-1] if parts and "." in parts[-1] else parts  # a file pattern: its folder
        prefixes.append("/".join(x for x in parts if x))
    common = os.path.commonpath(prefixes) if all(prefixes) else ""
    common = common.replace(os.sep, "/")
    if not common or common == "." or common.startswith("/") or ".." in common.split("/"):
        return ""
    return common if _inside(project, os.path.join(project, common)) and os.path.isdir(os.path.join(project, common)) else ""


def _inside(project, path):
    """True when path resolves inside the project (no traversal, no symlink escape)."""
    real_project = os.path.realpath(project)
    real = os.path.realpath(path)
    return real == real_project or real.startswith(real_project + os.sep)


def _line(rule, in_folder):
    text = rule.get("text", "").strip().rstrip(".") + "."
    bits = []
    if rule.get("why"):
        bits.append("Why: %s" % rule["why"].strip().rstrip(".") + ".")
    meta = ["%s, %s" % (rule.get("who", "?"), (rule.get("when") or "")[:10])]
    a = rule.get("applies_to") or {}
    if a.get("paths") and not in_folder:
        meta.append("applies to " + ", ".join(a["paths"]))
    if a.get("tasks"):
        meta.append("when " + "/".join(a["tasks"]))
    u = rule.get("until")
    if u and u.get("value"):
        meta.append("until %s %s" % (u.get("type", "").replace("_", " "), u["value"]))
    if rule.get("guard"):
        meta.append("enforced")
    return "- %s %s(%s)" % (text, (" ".join(bits) + " ") if bits else "", "; ".join(meta))


def render(rules, in_folder=False):
    if not rules:
        return ""
    lines = [START, HEADING] + [_line(r, in_folder) for r in rules] + [END]
    return redact.redact_text("\n".join(lines)) + "\n"


def _strip_block(content):
    return _BLOCK_RE.sub("", content)


def _drop_duplicates(content, rules):
    """Remove bullet lines outside the block that say the same as one of the rules."""
    if not rules or not content:
        return content
    out = []
    for ln in content.split("\n"):
        m = _BULLET_RE.match(ln)
        if m and any(store.similarity(m.group(1), r.get("text", "")) >= SIMILAR for r in rules):
            continue
        out.append(ln)
    return "\n".join(out)


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _write(path, content, project):
    if not _inside(project, os.path.dirname(path)) or os.path.islink(path):
        return False
    if not content.strip():
        if os.path.exists(path):
            os.remove(path)
            return True
        return False
    if _read(path) == content:
        return False
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".CLAUDE-", suffix=".tmp", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)
    return True


def _managed_files(project):
    """Every CLAUDE.md under the project that holds our block."""
    found, n = [], 0
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        n += len(files)
        if "CLAUDE.md" in files:
            p = os.path.join(root, "CLAUDE.md")
            if START in _read(p):
                found.append(p)
        if n > MAX_WALK:
            break
    return found


def sync(project, data):
    project = os.path.abspath(project)
    rules = [r for r in store.active_rules(data) if r.get("kind") in ("rule", "decision", None)]
    groups = {}
    for r in rules:
        groups.setdefault(_folder_of(r, project), []).append(r)
    targets = {os.path.join(project, folder, "CLAUDE.md") if folder else os.path.join(project, "CLAUDE.md"): (rs, bool(folder))
               for folder, rs in groups.items()}
    for p in _managed_files(project):
        targets.setdefault(p, ([], False))
    changed = []
    for path, (rs, in_folder) in targets.items():
        old = _read(path)
        body = _drop_duplicates(_strip_block(old), rs).rstrip("\n")
        block = render(rs, in_folder)
        if block:
            new = (body + "\n\n" + block) if body else block
        else:
            new = (body + "\n") if body else ""
        if _write(path, new, project):
            changed.append(path)
    return changed
