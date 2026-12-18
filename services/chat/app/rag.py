"""Metadata-filtered semantic retrieval over the read-only local KB index (NumPy cosine, no vector DB).

1. Deterministic filter: only records for the user's *validated* HMO and tier (plus tier-agnostic HMO contact and
   category overview records). The model can never widen this filter.
2. Cosine ranking of the sanitized query embedding (same embedding deployment as the index), stable tie-break.
3. Top-K above a calibrated threshold; otherwise "no evidence".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from shared.contracts.errors import ErrorCode, ServiceError


@dataclass(frozen=True)
class Hit:
    record: dict
    score: float


class KnowledgeIndex:
    def __init__(self, directory: Path):
        self.dir = directory
        manifest = directory / "manifest.json"
        if not manifest.exists():
            raise FileNotFoundError(str(manifest))
        self.manifest = json.loads(manifest.read_text(encoding="utf-8"))
        self.records: list[dict] = json.loads((directory / "records.json").read_text(encoding="utf-8"))
        vectors = np.load(directory / "vectors.npy")
        vectors.setflags(write=False)  # read-only shared resource
        self.vectors = vectors
        if self.vectors.shape[0] != len(self.records):
            raise ValueError("index records/vectors mismatch")
        self.by_id = {r["id"]: r for r in self.records}
        self.vocabulary = frozenset(
            w.lower() for r in self.records for w in re.findall(r"[A-Za-z֐-׿]{2,}", r["text"])
        )

    @property
    def mode(self) -> str:
        return self.manifest.get("embedding_mode", "unknown")

    def eligible_mask(self, hmo: str, tier: str) -> np.ndarray:
        return np.array(
            [(r["hmo"] in (hmo, None)) and (r["tier"] in (tier, None)) for r in self.records], dtype=bool
        )

    def search(
        self,
        query_vec: list[float],
        *,
        hmo: str,
        tier: str,
        top_k: int,
        threshold: float,
        kinds: tuple[str, ...] = ("benefit", "contact", "overview"),
    ) -> list[Hit]:
        q = np.asarray(query_vec, dtype=np.float32)
        if q.shape[0] != self.vectors.shape[1] or not np.isfinite(q).all():
            raise ServiceError(ErrorCode.PROVIDER_BAD_RESPONSE, "query embedding dimension mismatch")
        q = q / (np.linalg.norm(q) or 1.0)
        mask = self.eligible_mask(hmo, tier) & np.array([r["kind"] in kinds for r in self.records])
        idx = np.nonzero(mask)[0]
        if idx.size == 0:
            return []
        scores = self.vectors[idx] @ q
        order = sorted(range(idx.size), key=lambda i: (-float(scores[i]), self.records[idx[i]]["id"]))
        hits = []
        for i in order[:top_k]:
            s = float(scores[i])
            if s < threshold:
                break
            hits.append(Hit(self.records[idx[i]], round(s, 4)))
        return hits


def load_index(directory: str | Path) -> KnowledgeIndex | None:
    try:
        return KnowledgeIndex(Path(directory))
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        return None
