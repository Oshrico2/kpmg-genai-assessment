"""Azure Document Intelligence (prebuilt-layout) via the native async SDK. Only the Extraction service holds these
credentials. The original document bytes are sent here — this is the assignment's required cloud OCR step."""

from __future__ import annotations

import asyncio

from azure.ai.documentintelligence.aio import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeDocumentRequest, DocumentAnalysisFeature
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ResourceNotFoundError

from services.extraction.app.ocr.layout import Box, Layout, Line, Page, SelectionMark, Word
from shared.contracts.errors import ErrorCode, ServiceError


def _box(polygon: list[float] | None, width: float, height: float) -> Box:
    if not polygon:
        return Box(0, 0, 0, 0)
    xs, ys = polygon[0::2], polygon[1::2]
    return Box(
        min(xs) / width * 1000, min(ys) / height * 1000, max(xs) / width * 1000, max(ys) / height * 1000
    )


def _inside(inner: Box, outer: Box, tol: float = 2.0) -> bool:
    return (
        inner.cx >= outer.x0 - tol
        and inner.cx <= outer.x1 + tol
        and inner.cy >= outer.y0 - tol
        and inner.cy <= outer.y1 + tol
    )


def normalize(result, model_id: str) -> Layout:
    pages: list[Page] = []
    for p in result.pages or []:
        w, h = float(p.width or 1), float(p.height or 1)
        words = [
            Word(text=wd.content, box=_box(wd.polygon, w, h), confidence=wd.confidence)
            for wd in p.words or []
        ]
        lines: list[Line] = []
        used: set[int] = set()
        for ln in p.lines or []:
            lbox = _box(ln.polygon, w, h)
            members = [i for i, wd in enumerate(words) if i not in used and _inside(wd.box, lbox)]
            used.update(members)
            if members:
                lines.append(Line(words=[words[i] for i in members]))
        marks = [
            SelectionMark(
                selected=(m.state == "selected"), box=_box(m.polygon, w, h), confidence=m.confidence
            )
            for m in p.selection_marks or []
        ]
        pages.append(Page(number=p.page_number, lines=lines, marks=marks))
    return Layout(pages=pages, source=f"azure-di:{model_id}")


class AzureLayoutOCR:
    def __init__(
        self,
        endpoint: str,
        key: str,
        model_id: str,
        api_version: str = "",
        timeout_s: float = 90.0,
        high_resolution: bool = False,
    ):
        kwargs = {"api_version": api_version} if api_version else {}
        self.client = DocumentIntelligenceClient(
            endpoint=endpoint, credential=AzureKeyCredential(key), **kwargs
        )
        self.model_id = model_id
        self.timeout_s = timeout_s
        # Optional add-on capability (billed at a higher rate): better recognition of small print and dense boxes
        self.features = [DocumentAnalysisFeature.OCR_HIGH_RESOLUTION] if high_resolution else None

    async def analyze(
        self, data: bytes, *, _features: list | bool | None = True, _retried: bool = False
    ) -> Layout:
        features = self.features if _features is True else _features
        try:
            async with asyncio.timeout(self.timeout_s):
                poller = await self.client.begin_analyze_document(
                    self.model_id, AnalyzeDocumentRequest(bytes_source=data), features=features
                )
                result = await poller.result()
        except TimeoutError:
            raise ServiceError(ErrorCode.TIMEOUT, "document intelligence deadline") from None
        except ClientAuthenticationError:
            raise ServiceError(ErrorCode.PROVIDER_AUTH, "check AZURE_DOCUMENT_INTELLIGENCE_API_KEY") from None
        except ResourceNotFoundError:
            raise ServiceError(
                ErrorCode.PROVIDER_NOT_FOUND, "check DI endpoint / model id / api version"
            ) from None
        except HttpResponseError as exc:
            if exc.status_code == 400 and features and not _retried:
                # the add-on is not available for this resource / API version / file: read it with the standard
                # layout model instead of failing the upload (reported in the validation report)
                layout = await self.analyze(data, _features=None, _retried=True)
                layout.warnings.append("high_resolution_ocr_unavailable_used_standard")
                return layout
            code = ErrorCode.RATE_LIMITED if exc.status_code == 429 else ErrorCode.PROVIDER_UNAVAILABLE
            raise ServiceError(code, f"document intelligence http {exc.status_code}") from None
        return normalize(result, self.model_id + ("+ocrHighResolution" if features else ""))

    async def aclose(self) -> None:
        await self.client.close()
