"""Scan staged (or given) files for secrets and sensitive values. Never prints the matched values.

    python scripts/secret_scan.py            # staged files (git diff --cached)
    python scripts/secret_scan.py --all      # all tracked files

Checks: exact values of non-empty secret-like keys in the local .env, generic key/token patterns, Azure endpoints with
real resource names, private key blocks, and local-only files (.env, the assignment ZIP, private planning notes).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRET_KEYS = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|ENDPOINT)", re.I)
PATTERNS = {
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "azure_key_like": re.compile(r"(?i)(api[_-]?key|subscription[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9]{32,}"),
    "azure_endpoint": re.compile(
        r"https://(?!unit\.|example\.|x\.|your-)[a-z0-9-]+\.(openai|cognitiveservices)\.azure\.com"
    ),
    "bearer": re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{20,}"),
}
FORBIDDEN_PATHS = re.compile(r"(^|/)(\.env$|.*\.zip$|KPMG_.*|\.assignment_source/.*)")


def env_secret_values() -> list[str]:
    env = ROOT / ".env"
    vals = []
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                v = v.strip().strip("'\"")
                if SECRET_KEYS.search(k) and len(v) >= 8:
                    vals.append(v)
    return vals


def files(all_files: bool) -> list[str]:
    cmd = (
        ["git", "ls-files"] if all_files else ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"]
    )
    return [f for f in subprocess.check_output(cmd, cwd=ROOT, text=True).splitlines() if f]


def main() -> int:
    secrets_ = env_secret_values()
    problems: list[str] = []
    for f in files("--all" in sys.argv):
        if FORBIDDEN_PATHS.search(f):
            problems.append(f"{f}: forbidden path")
            continue
        p = ROOT / f
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if any(s in text for s in secrets_):
            problems.append(f"{f}: contains a value from local .env")
        for name, rx in PATTERNS.items():
            if rx.search(text) and not f.startswith("scripts/secret_scan.py"):
                problems.append(f"{f}: {name}")
    if problems:
        print("SECRET SCAN FAILED:", *problems, sep="\n  ")
        return 1
    print(f"secret scan ok ({len(secrets_)} local secret values checked)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
