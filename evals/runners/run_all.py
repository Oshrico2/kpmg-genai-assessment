"""Run all offline (mock) evaluations. Live evals are separate, gated commands (see docs/EVALUATION.md)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CMDS = [["-m", "evals.runners.extraction_eval"], ["-m", "evals.runners.chat_eval"]]
if (ROOT / "phase2_data" / "dentel_services.html").exists() and (
    ROOT / "knowledge/index/manifest.json"
).exists():
    CMDS.append(["-m", "evals.runners.chat_eval", "--real-kb"])
if (ROOT / "evals" / "private" / "ground_truth").exists():
    CMDS.append(["-m", "evals.runners.extraction_eval", "--private"])
rc = 0
for c in CMDS:
    rc |= subprocess.call([sys.executable, *c], cwd=ROOT)
sys.exit(rc)
