import json

import httpx
import pytest

from services.ai_gateway.app.providers import mock as mock_mod
from services.extraction.app.config import ExtractionSettings
from services.extraction.app.main import create_app
from shared.contracts.extraction import empty_form, leaf_paths
from tests.conftest import ROOT

FORMS = ROOT / "evals" / "fixtures" / "forms"
GT = ROOT / "evals" / "fixtures" / "ground_truth"


@pytest.fixture
async def ex(tmp_path, gateway_client):
    app = create_app(
        ExtractionSettings(_env_file=None, METRICS_DIR=str(tmp_path / "m")), gateway=gateway_client
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ex") as c:
        yield c


async def post(c, name):
    data = (FORMS / name).read_bytes()
    return await c.post("/v1/extract", files={"file": ("upload.bin", data, "application/octet-stream")})


@pytest.mark.parametrize("name", ["syn_he_full.pdf", "syn_he_full.jpg", "syn_en_full.pdf", "syn_en_full.jpg"])
async def test_pdf_and_jpg_return_exact_schema_and_no_pii_reaches_provider(ex, capture, name):
    r = await post(ex, name)
    assert r.status_code == 200, r.text
    body = r.json()
    assert list(body["data"]) == list(empty_form())  # exact keys, exact order
    assert len(leaf_paths(body["data"])) == 35 and all(isinstance(v, str) for v in _leaves(body["data"]))
    assert body["mode"] == "mock" and "validation" in body and "validation" not in body["data"]
    expected = json.loads((GT / f"{name.split('.')[0]}.json").read_text())["expected"]
    blob = capture.blob()
    for value in (expected["lastName"], expected["firstName"], expected["idNumber"], expected["mobilePhone"]):
        if value:
            assert value.lower() not in blob
    assert body["data"]["idNumber"] == expected["idNumber"]  # restored locally, leading zero preserved


def _leaves(d):
    for v in d.values():
        yield from (_leaves(v) if isinstance(v, dict) else [v])


async def test_partial_form_leaves_missing_fields_empty(ex):
    body = (await post(ex, "syn_he_partial.pdf")).json()
    assert body["data"]["mobilePhone"] == "" and body["data"]["address"]["city"] == ""
    assert body["validation"]["empty_fields"] >= 25


async def test_invalid_values_are_kept_with_warnings(ex):
    body = (await post(ex, "syn_he_invalid.pdf")).json()
    rep = {f["path"]: f for f in body["validation"]["fields"]}
    assert body["data"]["idNumber"] == "123456789" and "id_checksum_failed" in rep["idNumber"]["warnings"]
    assert "invalid_date" in rep["dateOfBirth.day"]["warnings"]


async def test_hallucinated_value_is_rejected_and_triggers_one_escalation(ex, capture, monkeypatch):
    # production routes every form to GPT-4o; exercise the mini->4o escalation path explicitly
    import services.extraction.app.extractor as extractor_mod

    monkeypatch.setattr(extractor_mod, "DENSE_FORM_VALUE_SEGMENTS", 15)
    calls = {"n": 0}
    real = mock_mod.MockProvider.chat

    async def fake_chat(self, model_alias, request):
        calls["n"] += 1
        res = await real(self, model_alias, request)
        if request.purpose.value == "extract" and model_alias == "mini":
            data = json.loads(res.content)
            data["firstName"] = "Invented Name"  # not traceable to OCR evidence
            res.content = json.dumps(data, ensure_ascii=False)
        return res

    monkeypatch.setattr(mock_mod.MockProvider, "chat", fake_chat)
    body = (await post(ex, "syn_he_partial.pdf")).json()  # sparse form -> starts on mini
    route = body["validation"]["model_route"]
    assert route["escalation_reason"] == "evidence_unmapped"
    assert [a["model_alias"] for a in route["attempts"]] == ["mini", "full"]
    assert body["data"]["firstName"] == "אביגיל"  # escalated attempt selected
    assert "invented" not in json.dumps(body["data"]).lower()


async def test_schema_invalid_output_escalates_then_fails_safely(ex, monkeypatch):
    async def broken(self, model_alias, request):
        return mock_mod.ChatResult(content='{"lastName": "x", "extra": 1}', input_tokens=1, output_tokens=1)

    monkeypatch.setattr(mock_mod.MockProvider, "chat", broken)
    r = await post(ex, "syn_he_full.pdf")
    assert r.status_code == 502 and r.json()["error"]["code"] == "PROVIDER_BAD_RESPONSE"


async def test_rejects_unsupported_upload(ex):
    r = await ex.post("/v1/extract", files={"file": ("a.pdf", b"GIF89a....", "application/pdf")})
    assert r.status_code == 415 and r.json()["error"]["message_he"]


async def test_dense_form_starts_on_full_model_without_redundant_escalation(ex):
    body = (await post(ex, "syn_he_full.pdf")).json()
    attempts = body["validation"]["model_route"]["attempts"]
    assert [a["model_alias"] for a in attempts] == ["full"] and attempts[0][
        "route_reason"
    ] == "extract:complex"
