"""Provider-independent normalized layout. Coordinates are 0..1000 relative to each page."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Box:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass
class Word:
    text: str
    box: Box
    confidence: float | None = None


@dataclass
class Line:
    words: list[Word]

    @property
    def box(self) -> Box:
        return Box(
            min(w.box.x0 for w in self.words),
            min(w.box.y0 for w in self.words),
            max(w.box.x1 for w in self.words),
            max(w.box.y1 for w in self.words),
        )


@dataclass
class SelectionMark:
    selected: bool
    box: Box
    confidence: float | None = None


@dataclass
class Page:
    number: int
    lines: list[Line] = field(default_factory=list)
    marks: list[SelectionMark] = field(default_factory=list)


@dataclass
class Layout:
    pages: list[Page]
    source: str  # "azure-di:<model>" | "mock:pdf-text-layer" | "mock:replay"
    warnings: list[str] = field(default_factory=list)

    @property
    def word_count(self) -> int:
        return sum(len(line.words) for p in self.pages for line in p.lines)
