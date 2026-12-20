"""Verify that dashboard data and committed files contain no personal values.

    python scripts/check_sanitized.py

Check 1 - dashboard sources: metrics files (var/**/*.jsonl) and evaluation reports (evals/reports/**, except the
git-ignored private/) must contain NO ground-truth value of any form (synthetic, supplied, unseen) and no chat test
identity. Check 2 - git-tracked text files (code, docs, reports) must contain no value from the SUPPLIED example
forms: the forms themselves are committed as the assignment's PDFs, but their contents are never copied into code,
docs or reports. Synthetic test identities may appear in tests/docs by design.
Prints only counts and file names, never the values.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHAT_IDENTITIES = [
    "Dana",
    "Rosenfeld",
    "000000018",
    "012345678",
    "Omer",
    "Katz",
    "000000001",
    "עידו",
    "פרלמוטר",
    # round-7 context scenarios (corrections)
    "Yarden",
    "Shalev",
    "ענבל",
    "ברזילי",
    "000000026",
    "111222333",
]
# Generic list of common first names used by the masking denylist; overlaps with names on the supplied forms are
# coincidental (common names), not copied document content.
CHECK2_EXCLUDE = {"shared/privacy/names.py"}
GENERIC = {"זכר", "נקבה", "במפעל", "אחר", "כללית", "מכבי", "מאוחדת", "לאומית"}


def leaves(obj):
    for v in obj.values():
        yield from (leaves(v) if isinstance(v, dict) else [v])


def values_from(patterns: list[str]) -> set[str]:
    out: set[str] = set()
    for pattern in patterns:
        for gt in ROOT.glob(pattern):
            for v in leaves(json.loads(gt.read_text(encoding="utf-8"))["expected"]):
                if not isinstance(v, str) or v in GENERIC:
                    continue
                if (v.isdigit() and len(v) >= 7) or (not v.isdigit() and len(v) >= 4):
                    out.add(v)
    return out


def scan(files: list[Path], values: set[str]) -> list[tuple[str, int]]:
    hits = []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="ignore")
        n = sum(1 for v in values if v in text)
        if n:
            hits.append((str(f.relative_to(ROOT)), n))
    return hits


def main() -> int:
    local = values_from(["evals/private/ground_truth/*.json"])  # supplied KPMG examples only
    every = (
        local
        | values_from(["evals/fixtures/ground_truth/*.json", "evals/private/unseen/ground_truth/*.json"])
        | set(CHAT_IDENTITIES)
    )
    dash = [
        p
        for p in [
            *ROOT.glob("var/**/*.jsonl"),
            *ROOT.glob("evals/reports/**/*.json"),
            *ROOT.glob("evals/reports/**/*.md"),
        ]
        if "private" not in p.parts
    ]
    tracked = [
        ROOT / p
        for p in subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
        if p.endswith((".py", ".md", ".json", ".js", ".html", ".toml", ".yml", ".txt"))
        and (ROOT / p).exists()
        and p not in CHECK2_EXCLUDE
    ]
    h1, h2 = scan(dash, every), scan(tracked, local)
    print(f"check 1: {len(dash)} dashboard files vs {len(every)} values -> {'OK' if not h1 else 'FOUND'}")
    print(
        f"check 2: {len(tracked)} tracked files vs {len(local)} supplied-example values -> {'OK' if not h2 else 'FOUND'}"
    )
    for path, n in h1 + h2:
        print(f"  FOUND {n} value(s) in {path}")
    return 1 if (h1 or h2) else 0


if __name__ == "__main__":
    sys.exit(main())
