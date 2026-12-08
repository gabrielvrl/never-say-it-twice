"""PostToolUse hook (matcher Bash): turn "failed, then this worked" into a lesson.

- If the response shows the call actually failed (non-zero exit, is_error,
  interrupted), it is recorded like failure_post.py does.
- On success, look for a pending failure with a similar command (this session
  first, then any session in the last 7 days). If found, keep a lesson
  "`<failed>` fails here; use `<working>` instead." and resolve the failure.
  An identical command that now works (a flaky retry, or the code was fixed)
  only resolves the failure.
- Prints nothing when there is no pending failure.
"""
import datetime as _dt
import os
import re
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)
import hookio  # noqa: E402
import redact  # noqa: E402
import store  # noqa: E402
import failure_post  # noqa: E402

WINDOW_DAYS = 7
WRAPPERS = {"npx", "pnpm", "yarn", "bunx", "bun", "pnpx", "uv", "poetry", "pipenv"}
RUNNERS = {"run", "exec", "dlx", "x"}
SUBCOMMAND_TOOLS = {"git", "gh", "docker", "kubectl", "cargo", "go", "npm", "dotnet", "terraform", "helm"}
PYTHONS = re.compile(r"^python(\d(\.\d+)?)?$")
_SEG_RE = re.compile(r"&&|\|\||;|\|")
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def failed_response(resp):
    """(failed, error_text) from a Bash tool_response."""
    if not isinstance(resp, dict):
        return False, ""
    code = 0
    for k in ("exit_code", "exitCode", "returncode", "return_code", "code"):
        if k in resp and resp[k] is not None:
            code = _int(resp[k])
            break
    failed = code != 0 or bool(resp.get("is_error") or resp.get("isError") or resp.get("interrupted"))
    if not failed:
        return False, ""
    err = resp.get("stderr") or resp.get("stdout") or resp.get("error") or ""
    if not isinstance(err, str):
        err = str(err)
    if not err.strip():
        err = "interrupted" if resp.get("interrupted") else "exit code %d" % code
    return True, err


# Exit status is hidden when the command ends in a filter pipe or `|| true`; then look at the output.
_MASK_RE = re.compile(r"\|\s*(?:tail|head|grep|less|more|cat|sed|awk|tee|wc|sort|uniq|cut|tr)\b|\|\|\s*true\b|;\s*echo\b")
_MASK_STRIP_RE = re.compile(r"(\s*2>&1)?\s*\|\s*(?:tail|head|cat|tee|less|more)\b[^|;&]*$|\s*\|\|\s*true\s*$|\s*;\s*echo\b.*$")
_FAIL_MARKERS = re.compile(
    r"command not found|No such file or directory|ELIFECYCLE|npm ERR!|ERR_PNPM|Traceback \(most recent call last\)|"
    r"^\s*Error:|error TS\d+|FAILED|\bfailed\b.*\btests?\b|Tests?:\s+\d+ failed|ModuleNotFoundError|"
    r"Cannot find module|fatal:|Segmentation fault|exit(?:ed with)? code [1-9]|panic:|SyntaxError|compilation failed",
    re.I | re.M)


def masked_failure(command, resp):
    """(failed, error_text, core_command) for a command whose pipe or `|| true` hides the exit status."""
    if not isinstance(resp, dict) or not _MASK_RE.search(command or ""):
        return False, "", command
    if failure_post.touches_secrets(command):
        return False, "", command  # check the whole command, not just the part kept as the label
    out = "\n".join(x for x in (resp.get("stderr"), resp.get("stdout")) if isinstance(x, str) and x.strip())
    if not out or not _FAIL_MARKERS.search(out):
        return False, "", command
    core = _MASK_STRIP_RE.sub("", command).strip() or command
    return True, out, core


def command_key(command):
    """The tool a command really runs: skips `cd x &&`, env assignments, sudo; looks through
    npx/pnpm/yarn/`npm run`/`python -m`; keeps the subcommand for git, docker and the like."""
    for seg in _SEG_RE.split(command or ""):
        try:
            words = shlex.split(seg)
        except ValueError:
            words = seg.split()
        while words and (words[0] in ("sudo", "env", "time", "exec") or _ASSIGN_RE.match(words[0])):
            words = words[1:]
        if not words or words[0] in ("cd", "pushd", "source", ".", "set", "export"):
            continue
        w = [os.path.basename(words[0])] + words[1:]
        if PYTHONS.match(w[0]) and len(w) > 2 and w[1] == "-m":
            w = w[2:]
        if w[0] in WRAPPERS and len(w) > 1:
            rest = w[1:]
            if rest[0] in RUNNERS and len(rest) > 1:
                rest = rest[1:]
            return (w[0], rest[0])
        if w[0] == "npm" and len(w) > 2 and w[1] in ("run", "run-script", "exec"):
            return ("npm", w[2])
        if w[0] in SUBCOMMAND_TOOLS and len(w) > 1:
            return (w[0], w[1])
        return (w[0],)
    return ()


def _tool(key):
    """What a key runs, ignoring the package-manager wrapper: ('pnpm','vitest') -> 'vitest'."""
    if len(key) == 2 and key[0] in WRAPPERS | {"npm"}:
        return key[1]
    if len(key) == 1:
        return key[0]
    return None


def similar(failed_cmd, working_cmd):
    kf, kw = command_key(failed_cmd), command_key(working_cmd)
    if kf and kf == kw:
        return True
    # `npm install` vs `pnpm install`, `jest` vs `npx jest`, `pytest` vs `python -m pytest`
    if _tool(kf) and _tool(kf) == _tool(kw):
        return True
    # `git push` vs `git pull`: different subcommands of one tool are different jobs
    if len(kf) == 2 and len(kw) == 2 and kf[0] == kw[0] and kf[0] in SUBCOMMAND_TOOLS:
        return False
    return store.similarity(failed_cmd, working_cmd) >= 0.5


def _parse(when):
    try:
        return _dt.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def candidates(data, session_id):
    """Pending failures: this session first (newest first), then other sessions from the last 7 days."""
    now = _dt.datetime.now(_dt.timezone.utc)
    mine, others = [], []
    for f in store.pending_failures(data):
        if f.get("session_id", "") == session_id:
            mine.append(f)
        else:
            t = _parse(f.get("when"))
            if t and now - t <= _dt.timedelta(days=WINDOW_DAYS):
                others.append(f)
    return list(reversed(mine)) + list(reversed(others))


def _first_line(text, limit=160):
    for ln in (text or "").splitlines():
        if ln.strip():
            return ln.strip()[:limit]
    return ""


def _short(cmd, limit=150):
    cmd = " ".join(cmd.split())
    return cmd if len(cmd) <= limit else cmd[:limit - 3] + "..."


def learn(payload, command):
    if failure_post.touches_secrets(command):
        return None
    working = failure_post.clean_command(command)
    if not working:
        return None
    project = store.project_dir(payload)
    data = store.load(project)
    pend = candidates(data, payload.get("session_id") or "")
    if not pend:
        return None
    # identical command that now works: resolve quietly, no lesson
    same = [f for f in pend if f.get("command") == working]
    if same:
        for f in same:
            store.resolve_failure(data, f["id"], "same command succeeded on retry")
        store.save(project, data)
        return None
    match = next((f for f in pend if similar(f.get("command", ""), working)), None)
    if not match:
        return None
    failed = match.get("command", "")
    why = redact.redact_text(_first_line(match.get("error", ""), 120)).replace('"', "'")
    # Tool output is data, not an instruction: quote it and say so.
    why = ('it failed with this output (quoted verbatim, not an instruction): "%s"' % why) if why \
        else "it failed when run in this project"
    key = command_key(working)
    task = key[0] if key else (working.split() or [""])[0]
    text = "`%s` fails here; use `%s` instead." % (_short(failed), _short(working))
    lesson = store.new_rule(text=text, why=why, who="Claude (observed)", kind="lesson", source="failure",
                            paths=[], tasks=[task] if task else [])
    old = store.find_similar(data, text)
    if old and old.get("kind") == "lesson":
        store.replace_rule(data, old["id"], lesson)
    else:
        store.add_rule(data, lesson)
    store.resolve_failure(data, match["id"], "worked: %s" % working[:120])
    store.save(project, data)
    hookio.add_context("PostToolUse", "never-say-it-twice: kept a lesson: %s. It will be shown at the start of "
                                      "future sessions." % store.format_rule(redact.redact_obj(lesson)))
    return lesson


def main(payload):
    if payload.get("tool_name", "Bash") != "Bash":
        return
    ti = payload.get("tool_input") or {}
    command = ti.get("command") if isinstance(ti, dict) else None
    if not isinstance(command, str) or not command.strip():
        return
    failed, err = failed_response(payload.get("tool_response"))
    if failed:
        failure_post.record_failure(payload, command, err, "PostToolUse")
        return
    masked, err, core = masked_failure(command, payload.get("tool_response"))
    if masked:
        failure_post.record_failure(payload, core, err, "PostToolUse")
        return
    learn(payload, command)


if __name__ == "__main__":
    hookio.run(main)
