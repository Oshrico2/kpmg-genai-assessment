"""Build the local KB index: records.json + vectors.npy + manifest.json under knowledge/index/.

    python -m knowledge.build_index                      # offline mock vectors (no network, no cost)
    python -m knowledge.build_index --live --confirm-live # ADA 002 via the AI Gateway (BILLED; needs approval)

A valid existing index is reused (same source hashes, parser version and embedding config) unless --force.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from knowledge.parser import PARSER_VERSION, parse_directory, records_as_dicts

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = ROOT / "phase2_data"
DEFAULT_OUT = ROOT / "knowledge" / "index"
BATCH = 16


def _fingerprint(files: dict[str, str], mode: str, deployment_alias: str) -> str:
    blob = json.dumps(
        {"files": files, "parser": PARSER_VERSION, "mode": mode, "emb": deployment_alias}, sort_keys=True
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


async def _embed_live(texts: list[str]) -> tuple[list[list[float]], int | None]:
    from shared.contracts.gateway import EmbeddingPurpose, EmbeddingRequest
    from shared.gateway_client import GatewayClient

    client = GatewayClient(
        os.getenv("GATEWAY_URL", "http://127.0.0.1:8003"), token=os.getenv("GATEWAY_INTERNAL_TOKEN", "")
    )
    vectors: list[list[float]] = []
    tokens: int | None = 0
    try:
        for i in range(0, len(texts), BATCH):
            resp = await client.embed(
                EmbeddingRequest(purpose=EmbeddingPurpose.KB_INDEX, inputs=texts[i : i + BATCH])
            )
            if resp.mode != "live":
                raise SystemExit("Gateway is not in live mode; refusing to label mock vectors as live.")
            vectors.extend(resp.vectors)
            tokens = (
                None
                if (tokens is None or resp.usage.input_tokens is None)
                else tokens + resp.usage.input_tokens
            )
    finally:
        await client.aclose()
    return vectors, tokens


def build(src: Path, out: Path, *, live: bool, force: bool) -> dict:
    parsed = parse_directory(src)
    if parsed.warnings:
        print("Parser warnings:", *parsed.warnings, sep="\n  ", file=sys.stderr)
    if not parsed.records:
        raise SystemExit(f"No knowledge records parsed from {src}. Place the six HTML files there first.")
    mode = "live" if live else "mock"
    emb_alias = os.getenv("AZURE_OPENAI_EMBEDDINGS_DEPLOYMENT", "") if live else "mock-trigram-1536"
    fp = _fingerprint(parsed.files, mode, emb_alias)
    manifest_path = out / "manifest.json"
    if manifest_path.exists() and not force:
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if old.get("fingerprint") == fp:
            print(f"Index up to date ({fp}); reusing. Use --force to rebuild.")
            return old

    texts = [r.text for r in parsed.records]
    if live:
        vectors, tokens = asyncio.run(_embed_live(texts))
    else:
        from services.ai_gateway.app.providers.mock import mock_embedding

        vectors, tokens = [mock_embedding(t) for t in texts], None
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.ndim != 2 or not np.isfinite(arr).all():
        raise SystemExit("Invalid embedding matrix")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    arr = arr / np.where(norms == 0, 1, norms)

    out.mkdir(parents=True, exist_ok=True)
    np.save(out / "vectors.npy", arr)
    (out / "records.json").write_text(
        json.dumps(records_as_dicts(parsed.records), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    manifest = {
        "fingerprint": fp,
        "embedding_mode": mode,
        "embedding_deployment_alias": emb_alias,
        "dimensions": int(arr.shape[1]),
        "records": len(parsed.records),
        "parser_version": PARSER_VERSION,
        "source_files": parsed.files,
        "warnings": parsed.warnings,
        "embedding_input_tokens": tokens,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"Built {mode} index: {len(parsed.records)} records, dim={arr.shape[1]} -> {out}")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=DEFAULT_SRC)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--live", action="store_true", help="embed with ADA 002 through the Gateway (billed)")
    ap.add_argument("--confirm-live", action="store_true", help="required together with --live")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.live and not a.confirm_live:
        raise SystemExit(
            "--live builds are billed. Re-run with --confirm-live after the owner approved the budget."
        )
    build(a.src, a.out, live=a.live, force=a.force)


if __name__ == "__main__":
    main()
