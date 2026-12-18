"""Request-local opaque references.

A ``RefMap`` lives only for the duration of one HTTP request inside an origin service. Tokens look like
``[[D3_k7q2]]``: a kind letter, a counter and a random per-request nonce. Tokens carry no part of the value and are
not hashes, so they cannot be reversed or correlated across requests.
"""

from __future__ import annotations

import re
import secrets
import string
from dataclasses import dataclass, field
from enum import StrEnum

TOKEN_RE = re.compile(r"\[\[([WDET])(\d{1,4})_([a-z0-9]{4})\]\]")
ANY_TOKEN_SHAPE_RE = re.compile(r"\[\[[^\[\]]{0,40}\]\]")


class RefKind(StrEnum):
    WORD = "W"  # a word/name token
    DIGITS = "D"  # a run of digits (IDs, cards, phone, dates, ages ...)
    EMAIL = "E"
    TEXT = "T"  # an opaque multi-word span


class UnknownRefError(ValueError):
    """A token that does not belong to this request's map (hallucinated, forged or cross-request)."""


@dataclass(frozen=True)
class RefEntry:
    token: str
    kind: RefKind
    original: str
    script: str  # "hebrew" | "latin" | "digits" | "mixed"
    provenance: str
    confidence: float | None = None


def _script(value: str) -> str:
    has_he = any("֐" <= c <= "׿" for c in value)
    has_lat = any(c.isascii() and c.isalpha() for c in value)
    has_dig = any(c.isdigit() for c in value)
    if has_dig and not (has_he or has_lat):
        return "digits"
    if has_he and not has_lat:
        return "hebrew"
    if has_lat and not has_he:
        return "latin"
    return "mixed"


@dataclass
class RefMap:
    nonce: str = field(
        default_factory=lambda: "".join(
            secrets.choice(string.ascii_lowercase + string.digits) for _ in range(4)
        )
    )
    _entries: dict[str, RefEntry] = field(default_factory=dict)
    _by_value: dict[tuple[str, str, str], str] = field(default_factory=dict)
    _counter: int = 0

    def add(
        self,
        original: str,
        kind: RefKind,
        provenance: str = "",
        confidence: float | None = None,
        *,
        dedupe: bool = True,
    ) -> str:
        """Mint (or reuse, if ``dedupe``) a token. OCR uses dedupe=False so each occurrence keeps its provenance."""
        key = (kind.value, original, provenance.split(":")[0])
        if dedupe and key in self._by_value:
            return self._by_value[key]
        self._counter += 1
        token = f"[[{kind.value}{self._counter}_{self.nonce}]]"
        self._entries[token] = RefEntry(token, kind, original, _script(original), provenance, confidence)
        self._by_value[key] = token
        return token

    def get(self, token: str) -> RefEntry:
        entry = self._entries.get(token)
        if entry is None:
            raise UnknownRefError("unknown reference")
        return entry

    def __contains__(self, token: str) -> bool:
        return token in self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def entries(self) -> list[RefEntry]:
        return list(self._entries.values())

    def originals(self) -> list[str]:
        return [e.original for e in self._entries.values()]

    def tokens_in(self, text: str) -> list[str]:
        """All ref-shaped tokens in ``text``; raises if any does not belong to this map."""
        found = [m.group(0) for m in TOKEN_RE.finditer(text)]
        for tok in found:
            if tok not in self._entries:
                raise UnknownRefError("unknown reference")
        # Anything that *looks* like a token but is malformed is also rejected.
        for m in ANY_TOKEN_SHAPE_RE.finditer(text):
            if not TOKEN_RE.fullmatch(m.group(0)):
                raise UnknownRefError("malformed reference")
        return found

    def restore(self, text: str) -> str:
        """Replace every token with its original value. Unknown or malformed tokens raise ``UnknownRefError``."""
        self.tokens_in(text)
        return TOKEN_RE.sub(lambda m: self._entries[m.group(0)].original, text)

    def legend(self, tokens: list[str] | None = None) -> list[dict[str, object]]:
        """Value-free hints for the model: kind, script and (for digits) the digit count."""
        out = []
        for entry in self._entries.values():
            if tokens is not None and entry.token not in tokens:
                continue
            hint: dict[str, object] = {
                "ref": entry.token,
                "kind": entry.kind.name.lower(),
                "script": entry.script,
            }
            if entry.kind is RefKind.DIGITS:
                hint["digits"] = sum(c.isdigit() for c in entry.original)
            out.append(hint)
        return out


def neutralize_token_shapes(text: str) -> str:
    """Break any ``[[...]]`` typed by a user so that only server-minted tokens can exist in a payload."""
    return text.replace("[[", "[ [").replace("]]", "] ]")
