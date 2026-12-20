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
from shared.privacy.vocabulary import stem_he

HE = "֐-׿"
# words that do not identify a service on their own (removed from English match keys)
_EN_GENERIC = {"treatment", "treatments", "therapy", "services", "service", "care", "course", "and"}
MAX_EXPANSIONS = 3


def _he_word_pattern(word: str) -> str:
    """A Hebrew word by its light stem: optional 1-2 prefix letters, then the stem, then any suffix ("טיפולי" ~ "טיפול")."""
    stem = stem_he(word) if len(word) >= 4 else word
    return rf"(?<![{HE}])[והבלמשכ]{{0,2}}{re.escape(stem)}[{HE}]*"


def _en_key_pattern(words: list[str]) -> str:
    return r"\b" + r"\s+".join(re.escape(w) + r"(?:s|es)?" for w in words) + r"\b"


def build_service_lexicon(records: list[dict]) -> list[tuple[re.Pattern[str], str]]:
    """(pattern, canonical bilingual label) per KB service, from the KB's own names and English labels.

    Live evidence (ADA-002, 1 batched diagnostic request): the short Hebrew name "טיפולי שורש" lands near alternative-
    medicine "treatments" (root-canal record rank 13-21 for every Hebrew phrasing); "טיפולי שורש (Root canal treatment)"
    ranks it 1st (0.912). Labels are public KB text - no user data is added to a query."""
    seen: dict[str, str] = {}
    for r in records:
        if r.get("kind") != "benefit" or r["service"] in seen:
            continue
        seen[r["service"]] = f"{r['service']} ({r.get('service_en', '')}) | {r['category']}"
    en_of = {
        svc: next((r.get("service_en", "") for r in records if r.get("service") == svc), "") for svc in seen
    }
    en_words = {svc: set(re.findall(r"[a-z']+", en.lower())) for svc, en in en_of.items()}
    lexicon: list[tuple[re.Pattern[str], str]] = []
    for service, label in seen.items():
        en = en_of[service]
        he_keys = {service.split("(")[0].strip()} | set(re.findall(r"\(([^)]+)\)", service))
        alts = [p for p in re.split(r"[(),]", en) if p.strip()]
        en_keys: set[tuple[str, ...]] = set()
        for part in [alts[0], *alts[1:]] if alts else []:
            full = [w for w in re.findall(r"[a-z']+", part.lower()) if w == "and" or w not in _EN_GENERIC]
            if len(full) > 1:
                en_keys.add(tuple(full))  # the whole phrase ("pregnancy and childbirth")
            for sub in re.split(r"\s+and\s+", part.strip().lower()):
                words = [w for w in re.findall(r"[a-z']+", sub) if w not in _EN_GENERIC]
                # a single word shared with another service's name ("pregnancy", "vision") identifies nothing
                if len(words) == 1 and any(
                    words[0] in ws for other, ws in en_words.items() if other != service
                ):
                    continue
                if words:
                    en_keys.add(tuple(words))
        parts = [r"\s+".join(_he_word_pattern(w) for w in k.split()) for k in he_keys if k]
        parts += [_en_key_pattern(list(k)) for k in en_keys]
        lexicon.append((re.compile("|".join(parts), re.IGNORECASE), label))
    return lexicon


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
        self.service_lexicon = build_service_lexicon(self.records)

    def expand_query(self, query: str) -> str:
        """Append the canonical bilingual label of every KB service the query names (at most 3)."""
        labels = [label for pattern, label in self.service_lexicon if pattern.search(query)]
        return query if not labels else f"{query} | " + " | ".join(labels[:MAX_EXPANSIONS])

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

    def category_siblings(self, query_vec: list[float], *, hmo: str, tier: str, category: str) -> list[Hit]:
        """Every benefit record of one category for the user's HMO and tier, ranked by the same cosine score.

        Each category holds only a handful of services per plan, so once retrieval has found the category the whole
        of it fits into the context. A broad question ("which dental benefits do I have?") then gets a complete
        answer instead of the top-K slice, and a follow-up about a neighbouring service is already covered. The
        deterministic HMO/tier filter is unchanged - records of other plans can never be added here."""
        q = np.asarray(query_vec, dtype=np.float32)
        q = q / (np.linalg.norm(q) or 1.0)
        idx = [
            i
            for i, r in enumerate(self.records)
            if r["kind"] == "benefit" and r["category"] == category and r["hmo"] == hmo and r["tier"] == tier
        ]
        scored = [(float(self.vectors[i] @ q), self.records[i]) for i in idx]
        return [Hit(r, round(sc, 4)) for sc, r in sorted(scored, key=lambda t: (-t[0], t[1]["id"]))]


def load_index(directory: str | Path) -> KnowledgeIndex | None:
    try:
        return KnowledgeIndex(Path(directory))
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        return None
