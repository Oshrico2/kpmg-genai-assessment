from azure.ai.documentintelligence.models import AnalyzeResult

from services.extraction.app.document import build_safe_document
from services.extraction.app.ocr.azure_di import normalize
from shared.privacy.refs import RefMap


def poly(x0, y0, x1, y1):
    return [x0, y0, x1, y0, x1, y1, x0, y1]


def test_normalize_sdk_result_into_layout_and_safe_document():
    # Shape of a DI v4 prebuilt-layout result (units: inches for PDFs), built through the real SDK model.
    words = [
        {
            "content": "שם",
            "polygon": poly(7.4, 1.0, 7.6, 1.15),
            "confidence": 0.99,
            "span": {"offset": 0, "length": 2},
        },
        {
            "content": "משפחה",
            "polygon": poly(6.9, 1.0, 7.35, 1.15),
            "confidence": 0.98,
            "span": {"offset": 3, "length": 5},
        },
        {
            "content": "כהנוביץ",
            "polygon": poly(6.8, 1.3, 7.5, 1.45),
            "confidence": 0.91,
            "span": {"offset": 9, "length": 7},
        },
    ]
    result = AnalyzeResult(
        {
            "apiVersion": "2024-11-30",
            "modelId": "prebuilt-layout",
            "content": "שם משפחה\nכהנוביץ",
            "pages": [
                {
                    "pageNumber": 1,
                    "width": 8.5,
                    "height": 11,
                    "unit": "inch",
                    "spans": [{"offset": 0, "length": 16}],
                    "words": words,
                    "lines": [
                        {"content": "שם משפחה", "polygon": poly(6.9, 1.0, 7.6, 1.15), "spans": []},
                        {"content": "כהנוביץ", "polygon": poly(6.8, 1.3, 7.5, 1.45), "spans": []},
                    ],
                    "selectionMarks": [
                        {
                            "state": "selected",
                            "polygon": poly(7.9, 2.0, 8.0, 2.1),
                            "confidence": 0.95,
                            "span": {"offset": 0, "length": 1},
                        }
                    ],
                }
            ],
        }
    )
    layout = normalize(result, "prebuilt-layout")
    assert layout.source == "azure-di:prebuilt-layout" and layout.word_count == 3
    w = layout.pages[0].lines[1].words[0]
    assert w.text == "כהנוביץ" and w.confidence == 0.91 and 0 <= w.box.x0 < w.box.x1 <= 1000
    assert layout.pages[0].marks[0].selected is True
    m = RefMap()
    doc = build_safe_document(layout, m)
    msg = doc.to_message()
    assert "שם משפחה" in msg and "כהנוביץ" not in msg
    tok = next(t for s in doc.segments for t in s.refs)
    assert m.get(tok).original == "כהנוביץ" and doc.ref_confidence[tok] == 0.91


class _Poller:
    def __init__(self, result):
        self._result = result

    async def result(self):
        return self._result


class _FakeClient:
    """Stands in for the SDK client: rejects the high-resolution add-on with HTTP 400, accepts plain layout."""

    def __init__(self, reject_features: bool):
        self.reject_features = reject_features
        self.calls: list[list | None] = []

    async def begin_analyze_document(self, model_id, body, features=None):
        from azure.core.exceptions import HttpResponseError

        self.calls.append(features)
        if features and self.reject_features:
            err = HttpResponseError(message="unsupported feature")
            err.status_code = 400
            raise err
        return _Poller(AnalyzeResult({"modelId": model_id, "content": "", "pages": []}))

    async def close(self):
        pass


async def test_high_resolution_is_requested_and_falls_back_to_plain_layout_when_unavailable():
    from services.extraction.app.ocr.azure_di import AzureLayoutOCR

    ocr = AzureLayoutOCR(
        "https://unit.cognitiveservices.azure.com", "k", "prebuilt-layout", high_resolution=True
    )
    await ocr.client.close()
    ocr.client = _FakeClient(reject_features=False)
    layout = await ocr.analyze(b"%PDF")
    assert ocr.client.calls == [["ocrHighResolution"]] and layout.source.endswith("+ocrHighResolution")
    assert layout.warnings == []

    ocr.client = _FakeClient(reject_features=True)
    layout = await ocr.analyze(b"%PDF")
    assert ocr.client.calls == [["ocrHighResolution"], None]  # exactly one retry, without the add-on
    assert layout.source == "azure-di:prebuilt-layout"
    assert layout.warnings == ["high_resolution_ocr_unavailable_used_standard"]


async def test_plain_layout_when_high_resolution_is_disabled():
    from services.extraction.app.ocr.azure_di import AzureLayoutOCR

    ocr = AzureLayoutOCR("https://unit.cognitiveservices.azure.com", "k", "prebuilt-layout")
    await ocr.client.close()
    ocr.client = _FakeClient(reject_features=True)
    layout = await ocr.analyze(b"%PDF")
    assert ocr.client.calls == [None] and layout.source == "azure-di:prebuilt-layout"
