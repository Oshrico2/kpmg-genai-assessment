"""Structure-aware parser for the supplied phase2_data HTML knowledge base.

Each file has: an <h2> category title, description paragraphs, a <ul> of services with short descriptions, ONE table
(service x HMO columns) whose cells contain "<strong>זהב:</strong> ... <br> <strong>כסף:</strong> ..." tier entries,
and per-HMO contact lists. We emit one record per (service, HMO, tier) plus HMO contact and category overview records.
HTML is parsed, never executed; nothing is inferred beyond what a cell says.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

from knowledge.glossary import CATEGORY_EN, SERVICE_EN

PARSER_VERSION = "kb-parser-1.2"
EXPECTED_FILES = [
    "alternative_services.html",
    "communication_clinic_services.html",
    "dentel_services.html",
    "optometry_services.html",
    "pragrency_services.html",
    "workshops_services.html",
]
HMO_HEADERS = {"מכבי": "maccabi", "מאוחדת": "meuhedet", "כללית": "clalit"}
HMO_HE = {v: k for k, v in HMO_HEADERS.items()}
TIER_LABELS = {"זהב": "gold", "כסף": "silver", "ארד": "bronze"}
TIER_HE = {v: k for k, v in TIER_LABELS.items()}
TIER_EN = {"gold": "Gold", "silver": "Silver", "bronze": "Bronze"}
HMO_EN = {"maccabi": "Maccabi", "meuhedet": "Meuhedet", "clalit": "Clalit"}
JUNK_LINK = re.compile(r"amazonaws\.com|ppl-ai-file-upload", re.I)


@dataclass
class KbRecord:
    id: str
    file: str
    kind: str  # "benefit" | "contact" | "overview"
    category: str
    service: str
    service_en: str
    hmo: str | None
    tier: str | None
    benefit: str
    text: str  # text that is embedded and shown to the Q&A model
    service_description: str = ""
    row: int | None = None


@dataclass
class ParseResult:
    records: list[KbRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)  # file -> sha256


def _text(el: Tag | NavigableString) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True) if isinstance(el, Tag) else str(el)).strip()


def split_tier_cell(cell: Tag) -> dict[str, str]:
    """Split a cell into {tier: text} using the <strong>Tier:</strong> markers (robust to whitespace/<br>)."""
    out: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for node in cell.children:
        if isinstance(node, Tag) and node.name == "strong":
            label = _text(node).rstrip(":").strip()
            if label in TIER_LABELS:
                if current:
                    out[current] = re.sub(r"\s+", " ", " ".join(buf)).strip(" ,")
                current, buf = TIER_LABELS[label], []
                continue
        if isinstance(node, Tag) and node.name == "br":
            continue
        buf.append(_text(node) if isinstance(node, Tag) else str(node))
    if current:
        out[current] = re.sub(r"\s+", " ", " ".join(buf)).strip(" ,")
    return out


def parse_file(path: Path, result: ParseResult) -> None:
    raw = path.read_bytes()
    result.files[path.name] = hashlib.sha256(raw).hexdigest()
    soup = BeautifulSoup(raw.decode("utf-8"), "lxml")
    for bad in soup(["script", "style", "iframe", "object"]):
        bad.decompose()
    stem = path.stem
    h2 = soup.find("h2")
    category = _text(h2) if h2 else stem

    # Service descriptions from list items "Name: description" (outside the table)
    descriptions: dict[str, str] = {}
    for li in soup.find_all("li"):
        if li.find_parent("table"):
            continue
        t = _text(li)
        if ":" in t:
            name, desc = t.split(":", 1)
            descriptions[name.strip()] = desc.strip()

    overview = " ".join(_text(p) for p in soup.find_all("p") if not p.find_parent("table"))[:1200]
    category_en = CATEGORY_EN.get(category, "")
    if not category_en:
        result.warnings.append(f"{path.name}: no English label for category")
    result.records.append(
        KbRecord(
            id=f"{stem}:overview",
            file=path.name,
            kind="overview",
            category=category,
            service=category,
            service_en=category_en,
            hmo=None,
            tier=None,
            benefit="",
            text=f"{category} ({category_en}). {overview}",
        )
    )

    tables = soup.find_all("table")
    if len(tables) != 1:
        result.warnings.append(f"{path.name}: expected 1 table, found {len(tables)}")
    for table in tables:
        rows = table.find_all("tr")
        header = [_text(c) for c in rows[0].find_all(["th", "td"])] if rows else []
        hmo_cols = {i: HMO_HEADERS[h] for i, h in enumerate(header) if h in HMO_HEADERS}
        if sorted(hmo_cols.values()) != sorted(HMO_HEADERS.values()):
            result.warnings.append(f"{path.name}: unexpected header {header}")
            continue
        for r_idx, row in enumerate(rows[1:], start=1):
            cells = row.find_all(["td", "th"])
            if len(cells) != len(header):
                result.warnings.append(
                    f"{path.name}: row {r_idx} has {len(cells)} cells (expected {len(header)})"
                )
                continue
            service = _text(cells[0])
            service_en = SERVICE_EN.get(service, "")
            if not service_en:
                result.warnings.append(f"{path.name}: row {r_idx} has no English label")
            desc = descriptions.get(service, "")
            for c_idx, hmo in hmo_cols.items():
                tiers = split_tier_cell(cells[c_idx])
                if set(tiers) != set(TIER_LABELS.values()):
                    result.warnings.append(f"{path.name}: row {r_idx} {hmo} tiers={sorted(tiers)}")
                for tier, benefit in tiers.items():
                    text = (
                        f"{category} ({category_en}) | {service} ({service_en}) | {HMO_HE[hmo]} ({HMO_EN[hmo]}) | "
                        f"מסלול {TIER_HE[tier]} "
                        f"({TIER_EN[tier]}): {benefit}" + (f" | {desc}" if desc else "")
                    )
                    result.records.append(
                        KbRecord(
                            id=f"{stem}:r{r_idx}:{hmo}:{tier}",
                            file=path.name,
                            kind="benefit",
                            category=category,
                            service=service,
                            service_en=service_en,
                            hmo=hmo,
                            tier=tier,
                            benefit=benefit,
                            text=text,
                            service_description=desc,
                            row=r_idx,
                        )
                    )

    # Contact information per HMO (phones + links), tier-independent
    contacts: dict[str, list[str]] = {h: [] for h in HMO_HEADERS.values()}
    for li in soup.find_all("li"):
        if li.find_parent("table"):
            continue
        t = _text(li)
        for he, hmo in HMO_HEADERS.items():
            if t.startswith(he + ":") and not JUNK_LINK.search(t):
                contacts[hmo].append(t.split(":", 1)[1].strip())
    for hmo, items in contacts.items():
        if items:
            result.records.append(
                KbRecord(
                    id=f"{stem}:contact:{hmo}",
                    file=path.name,
                    kind="contact",
                    category=category,
                    service=f"{category} — {HMO_HE[hmo]}",
                    service_en=f"{category_en} — {HMO_EN[hmo]} contact",
                    hmo=hmo,
                    tier=None,
                    benefit=" | ".join(items),
                    text=f"{category} ({category_en}) | {HMO_HE[hmo]} ({HMO_EN[hmo]}) | פרטי קשר / contact: "
                    + " | ".join(items),
                )
            )


def parse_directory(directory: Path) -> ParseResult:
    result = ParseResult()
    for name in EXPECTED_FILES:
        path = directory / name
        if not path.exists():
            result.warnings.append(f"missing file: {name}")
            continue
        parse_file(path, result)
    ids = [r.id for r in result.records]
    if len(ids) != len(set(ids)):
        result.warnings.append("duplicate record ids")
    return result


def records_as_dicts(records: list[KbRecord]) -> list[dict]:
    return [asdict(r) for r in records]
