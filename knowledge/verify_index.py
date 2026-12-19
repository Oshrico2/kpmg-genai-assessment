"""Offline check of a built KB index and of the Chat service's index configuration (no network, no Azure calls).

    python -m knowledge.verify_index                       # the directory Chat would load from .env / environment
    python -m knowledge.verify_index --dir knowledge/index_live --expect-mode live

Checks: manifest/records/vectors consistency, finite unit-norm vectors, parser version and source-file hashes against
the current HTML sources (stale index), fingerprint, and the embedding mode against the expected AI mode (a mock index
with a live Gateway is refused at query time with INDEX_MODE_MISMATCH). Output is value-free.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from knowledge.build_index import DEFAULT_SRC, _fingerprint
from knowledge.parser import PARSER_VERSION, parse_directory


def verify(directory: Path, src: Path | None = DEFAULT_SRC, expect_mode: str | None = None) -> list[str]:
    """Return a list of problems (empty == OK)."""
    manifest_path = directory / "manifest.json"
    if not manifest_path.exists():
        return [f"no index at {directory} (manifest.json missing)"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        records = json.loads((directory / "records.json").read_text(encoding="utf-8"))
        vectors = np.load(directory / "vectors.npy")
    except (OSError, ValueError) as exc:
        return [f"unreadable index files ({type(exc).__name__})"]
    problems: list[str] = []
    mode = manifest.get("embedding_mode")
    if mode not in ("mock", "live"):
        problems.append(f"unknown embedding_mode {mode!r}")
    if expect_mode and mode != expect_mode:
        problems.append(f"index embedding_mode is {mode!r} but the AI mode is {expect_mode!r}")
    if vectors.ndim != 2 or vectors.shape[0] != len(records) or manifest.get("records") != len(records):
        problems.append("records / vectors / manifest counts disagree")
    elif vectors.shape[1] != manifest.get("dimensions"):
        problems.append("vector dimensions disagree with the manifest")
    elif not np.isfinite(vectors).all() or not np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-3):
        problems.append("vectors are not finite unit vectors")
    if manifest.get("parser_version") != PARSER_VERSION:
        problems.append("built with a different parser version (rebuild)")
    if src is not None and src.exists() and any(src.glob("*.html")):  # sources are local-only (git-ignored)
        files = parse_directory(src).files
        if files != manifest.get("source_files"):
            problems.append("source HTML files changed since the index was built (rebuild)")
    expected_fp = _fingerprint(
        manifest.get("source_files", {}), str(mode), str(manifest.get("embedding_deployment_alias", ""))
    )
    if manifest.get("fingerprint") != expected_fp:
        problems.append("fingerprint does not match the manifest contents")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, default=None, help="index directory (default: what Chat would load)")
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC)
    ap.add_argument("--expect-mode", choices=["mock", "live"], default=None)
    a = ap.parse_args()
    expect = a.expect_mode
    directory = a.dir
    if directory is None:
        from services.chat.app.config import ChatSettings

        s = ChatSettings()
        directory = Path(s.index_dir)
        expect = expect or ("live" if s.ai_mode.strip().lower() == "live" else "mock")
        print(f"Chat config: AI_MODE={expect}, index dir={directory}")
    problems = verify(directory, a.src, expect)
    if problems:
        print("Index check FAILED:", *problems, sep="\n  - ")
        sys.exit(1)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    print(
        f"Index OK: {manifest['records']} records, mode={manifest['embedding_mode']}, "
        f"deployment={manifest['embedding_deployment_alias']}, dim={manifest['dimensions']}, "
        f"fingerprint={manifest['fingerprint']}"
    )


if __name__ == "__main__":
    main()
