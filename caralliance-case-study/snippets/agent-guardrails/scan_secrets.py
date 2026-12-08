#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash): scan before every `git commit`.

Blocks the commit if added lines of tracked files, or untracked files, contain
tokens, keys, passwords or an email address that is not on the allowlist
(the repository must never hold customer or partner contacts).
"""
import json
import re
import subprocess
import sys

ALLOWED_EMAILS = {"team@example.com"}  # the project's own public addresses
ALLOWED_DOMAINS = {"example.com"}
SECRETS = [
    (re.compile(r"eyJ[A-Za-z0-9_-]{20,}"), "JWT"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "API key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"(?i)(api[_-]?key|secret|password|passwd|token)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-./+]{12,}"),
     "password or key"),
]
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def mask(s: str) -> str:
    return s[:3] + "***" if len(s) > 3 else "***"


def run(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, errors="ignore").stdout


try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if "git commit" not in (data.get("tool_input") or {}).get("command", ""):
    sys.exit(0)

lines = []  # (file, text): added lines of tracked files + content of untracked files
current = "?"
for ln in run("git", "diff", "HEAD", "-U0").splitlines():
    if ln.startswith("+++ b/"):
        current = ln[6:]
    elif ln.startswith("+") and not ln.startswith("+++"):
        lines.append((current, ln[1:]))
for path in run("git", "ls-files", "--others", "--exclude-standard").splitlines():
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            if f.seek(0, 2) > 2_000_000:
                continue
            f.seek(0)
            lines.extend((path, ln.rstrip("\n")) for ln in f)
    except OSError:
        pass

found = []
for path, text in lines:
    for rx, label in SECRETS:
        if m := rx.search(text):
            found.append(f"{path}: {label} ({mask(m.group(0))})")
    for em in EMAIL.findall(text):
        low = em.lower()
        if low not in ALLOWED_EMAILS and low.split("@")[-1] not in ALLOWED_DOMAINS:
            found.append(f"{path}: email not on the allowlist ({mask(em)})")

if found:
    print("BLOCKED (scan-secrets): commit not allowed:\n  " + "\n  ".join(list(dict.fromkeys(found))[:15]),
          file=sys.stderr)
    sys.exit(2)
sys.exit(0)
