from pathlib import Path

import pytest

from knowledge.glossary import SERVICE_EN
from knowledge.parser import parse_directory, split_tier_cell
from tests.conftest import KB_FIXTURE, REAL_KB


def test_synthetic_kb_structure():
    r = parse_directory(KB_FIXTURE)
    kinds = {}
    for rec in r.records:
        kinds[rec.kind] = kinds.get(rec.kind, 0) + 1
    assert r.warnings == []
    assert kinds == {"benefit": 324, "overview": 6, "contact": 18}
    assert all("alert(" not in rec.text for rec in r.records)  # scripts stripped, never executed


def test_tier_cell_split():
    from bs4 import BeautifulSoup

    cell = BeautifulSoup(
        "<td><strong>זהב:</strong> 80% הנחה, חומרים<br><strong>כסף:</strong> 50%<br>"
        "<strong>ארד:</strong> 20%</td>",
        "lxml",
    ).td
    assert split_tier_cell(cell) == {"gold": "80% הנחה, חומרים", "silver": "50%", "bronze": "20%"}


@pytest.mark.realdata
@pytest.mark.skipif(not (REAL_KB / "dentel_services.html").exists(), reason="KPMG HTML not present locally")
def test_real_kb_facts():
    r = parse_directory(REAL_KB)
    assert r.warnings == []
    by = {x.id: x for x in r.records}
    assert len([x for x in r.records if x.kind == "benefit"]) == 324
    assert by["dentel_services:r2:maccabi:gold"].service == "סתימות"
    assert by["dentel_services:r2:maccabi:gold"].benefit.startswith("80% הנחה")
    assert by["dentel_services:r2:clalit:bronze"].benefit.startswith("20% הנחה")
    assert all(x.service in SERVICE_EN for x in r.records if x.kind == "benefit")
    assert not any("amazonaws" in x.text for x in r.records)


def test_every_glossary_service_appears_in_fixture():
    names = {x.service for x in parse_directory(Path(KB_FIXTURE)).records if x.kind == "benefit"}
    assert names == set(SERVICE_EN)
