"""Secret redaction. Every write to the memory store goes through here.

Public API (stable):
    redact_text(text: str) -> str
        Replace anything that looks like a secret with "[redacted]".
    redact_obj(obj) -> obj
        Same, recursively, for dicts / lists / strings. Other types pass through.
    contains_secret(text: str) -> bool
        True if redact_text would change the text.
    looks_like_env_dump(text: str) -> bool
        True if the text looks like the contents of a .env file (2+ KEY=value lines).
    is_secret_file(path: str) -> bool
        True for .env*, *.pem, *.p12, id_rsa, credentials.json, .netrc and so on.

Only the Python standard library is used.
"""
import os
import re

REDACTED = "[redacted]"

# Known token shapes. Mirrors the patterns the challenge's ./check greps for, plus common ones.
_TOKEN_PATTERNS = [
    r"sk-(?:ant-)?[A-Za-z0-9_-]{20,}",                 # OpenAI / Anthropic
    r"(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}",       # GitHub tokens
    r"github_pat_[A-Za-z0-9_]{30,}",
    r"npm_[A-Za-z0-9]{30,}",
    r"AKIA[0-9A-Z]{16}",                               # AWS access key id
    r"xox[abprs]-[A-Za-z0-9-]{10,}",                   # Slack
    r"AIza[0-9A-Za-z_-]{30,}",                         # Google API key
    r"(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",    # Stripe
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",  # JWT
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*",      # unterminated key block
    r"[Bb]earer\s+[A-Za-z0-9._~+/=-]{20,}",
]
_TOKEN_RE = re.compile("|".join("(?:%s)" % p for p in _TOKEN_PATTERNS))

# URL with credentials before the host -> keep scheme and host, drop user and password.
_URL_CRED_RE = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)([^/\s]*)@(?=[^/\s@]*(?:[/\s?#]|$))")

# KEY=value / KEY: value / "key": "value" where the key name says it is a secret.
_SECRET_KEY = r"[A-Za-z0-9_.-]*(?:secret|token|passw(?:or)?d|passwd|pwd|api[_-]?key|private[_-]?key|access[_-]?key|auth|credential|client[_-]?secret|signing[_-]?key|encryption[_-]?key|database_url|db_url|connection_string|dsn)[A-Za-z0-9_.-]*"
_KV_RE = re.compile(
    r"(?i)(\b" + _SECRET_KEY + r"\b[\"']?\s*(?:=|:)\s*)"
    r"(?:\"([^\"\n]*)\"|'([^'\n]*)'|([^\s]+))"
)

# Long high-entropy runs with no spaces: hex, base64, urlsafe base64.
_ENTROPY_RE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{40,}(?![A-Za-z0-9+/=_-])")

_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?[A-Z][A-Z0-9_]*\s*=\s*\S", re.M)

_SECRET_FILE_RE = re.compile(
    r"(^|/)(\.env(\..*)?|[^/]*\.pem|[^/]*\.p12|[^/]*\.pfx|[^/]*\.key|id_(rsa|ed25519|ecdsa|dsa)|"
    r"credentials(\.json)?|service[-_]account[^/]*\.json|\.netrc|\.pypirc|\.npmrc|secrets?\.(json|ya?ml|toml))$"
)
_SECRET_FILE_ALLOW_RE = re.compile(r"\.env\.(example|sample|template)$")


def _looks_random(s):
    """Heuristic: a 40+ char token-like run is a secret unless it is clearly a path or words."""
    if "/" in s and s.count("/") > 2:      # a path or a URL piece
        return False
    if s.lower() == s and "-" in s and not re.search(r"\d", s):  # kebab-case words
        return False
    if re.fullmatch(r"[0-9a-f]{40,}", s):  # git sha-like hex; keep 40-char shas? they are not secrets
        return len(s) != 40
    classes = sum(bool(re.search(p, s)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[+/=_-]"))
    return classes >= 3


def _kv_sub(m):
    if m.group(2) is not None:
        return m.group(1) + '"' + REDACTED + '"'
    if m.group(3) is not None:
        return m.group(1) + "'" + REDACTED + "'"
    return m.group(1) + REDACTED


def redact_text(text):
    if not isinstance(text, str) or not text:
        return text
    out = _TOKEN_RE.sub(REDACTED, text)
    out = _URL_CRED_RE.sub(lambda m: m.group(1) + REDACTED + "@", out)
    out = _KV_RE.sub(_kv_sub, out)
    out = _ENTROPY_RE.sub(lambda m: REDACTED if _looks_random(m.group(0)) else m.group(0), out)
    return out


def redact_obj(obj):
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def contains_secret(text):
    return isinstance(text, str) and redact_text(text) != text


def looks_like_env_dump(text):
    if not isinstance(text, str):
        return False
    return len(_ENV_LINE_RE.findall(text)) >= 2


def is_secret_file(path):
    if not path:
        return False
    p = str(path).replace("\\", "/")
    if _SECRET_FILE_ALLOW_RE.search(p):
        return False
    return bool(_SECRET_FILE_RE.search(p))
