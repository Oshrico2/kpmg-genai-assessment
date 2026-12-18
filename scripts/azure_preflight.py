"""Azure preflight.

    python -m scripts.azure_preflight            # CONFIG-ONLY (default): no network, no cost, redacted output
    python -m scripts.azure_preflight --live --max-requests 6 --i-have-owner-approval
        # LIVE: at most N tiny billed calls with synthetic, non-personal inputs:
        #   1) GPT-4o mini chat (+ native tool call)  2) GPT-4o chat (+ structured output)
        #   3) ADA 002 embedding (dimension/finite check)  4) Document Intelligence prebuilt-layout on a synthetic form
        # Results (status/latency/token counts only, no content, no secrets) -> evals/reports/live/preflight.json

Never prints keys, full endpoints, headers or raw provider errors.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def redact_url(url: str) -> str:
    if not url:
        return "(empty)"
    p = urlparse(url)
    host = p.hostname or ""
    parts = host.split(".")
    return f"{p.scheme}://<redacted>.{'.'.join(parts[1:])}" if len(parts) > 2 else f"{p.scheme}://<redacted>"


def check_url(name: str, url: str, suffixes: tuple[str, ...]) -> list[str]:
    if not url:
        return [f"{name}: missing"]
    p = urlparse(url)
    problems = []
    if p.scheme != "https":
        problems.append(f"{name}: must be https")
    if not (p.hostname or "").endswith(suffixes):
        problems.append(f"{name}: host does not end with {' or '.join(suffixes)} ({redact_url(url)})")
    if p.path not in ("", "/"):
        problems.append(f"{name}: should be the resource root (no path)")
    return problems


def config_only() -> int:
    from services.ai_gateway.app.config import GatewaySettings
    from services.extraction.app.config import ExtractionSettings

    g, e = GatewaySettings(), ExtractionSettings()
    errors: list[str] = []
    warnings: list[str] = []
    errors += check_url(
        "AZURE_OPENAI_ENDPOINT", g.endpoint, (".openai.azure.com", ".cognitiveservices.azure.com")
    )
    if g.embeddings_endpoint:
        errors += check_url(
            "AZURE_OPENAI_EMBEDDINGS_ENDPOINT",
            g.embeddings_endpoint,
            (".openai.azure.com", ".cognitiveservices.azure.com"),
        )
    errors += check_url(
        "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT",
        e.di_endpoint,
        (".cognitiveservices.azure.com", ".api.cognitive.microsoft.com"),
    )
    if not g.api_key.get_secret_value():
        errors.append("AZURE_OPENAI_API_KEY: missing")
    if not e.di_key.get_secret_value():
        errors.append("AZURE_DOCUMENT_INTELLIGENCE_API_KEY: missing")
    if not g.api_version:
        errors.append(
            "AZURE_OPENAI_API_VERSION: missing (use the version from the assignment email / Azure portal)"
        )
    elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}(-preview)?", g.api_version):
        errors.append("AZURE_OPENAI_API_VERSION: unexpected format (expected YYYY-MM-DD[-preview])")
    for name, val in [
        ("AZURE_OPENAI_CHAT_MINI_DEPLOYMENT", g.mini_deployment),
        ("AZURE_OPENAI_CHAT_FULL_DEPLOYMENT", g.full_deployment),
        ("AZURE_OPENAI_EMBEDDINGS_DEPLOYMENT", g.embeddings_deployment),
    ]:
        if not val:
            errors.append(f"{name}: missing (deployment NAME from the Azure resource, not the model name)")
    if g.mini_deployment and g.mini_deployment == g.full_deployment:
        warnings.append("mini and full deployments are identical — routing comparisons would be meaningless")
    if not e.di_api_version:
        warnings.append("AZURE_DOCUMENT_INTELLIGENCE_API_VERSION empty -> SDK default version will be used")
    if g.ai_mode == "live" and not g.enable_live_azure:
        warnings.append("AI_MODE=live but ENABLE_LIVE_AZURE=false -> live calls will be refused")
    if g.live_max_requests <= 0:
        warnings.append(
            "LIVE_MAX_REQUESTS=0 -> every live LLM call is refused by the budget guard (safe default)"
        )
    if None in (g.price_mini_in, g.price_mini_out, g.price_full_in, g.price_full_out, g.price_embeddings):
        warnings.append("unit prices not configured -> costs will be reported as 'unknown'")

    print("Azure configuration preflight (config-only, no network calls)")
    print(
        f"  mode: AI_MODE={g.ai_mode} ENABLE_LIVE_AZURE={g.enable_live_azure} LIVE_MAX_REQUESTS={g.live_max_requests}"
    )
    print(f"  openai endpoint: {redact_url(g.endpoint)}  api_version: {g.api_version or '(empty)'}")
    print(
        f"  deployments configured: mini={bool(g.mini_deployment)} full={bool(g.full_deployment)} "
        f"embeddings={bool(g.embeddings_deployment)}"
    )
    print(
        f"  document intelligence: {redact_url(e.di_endpoint)} model={e.di_model_id} "
        f"api_version={e.di_api_version or '(SDK default)'}"
    )
    for w in warnings:
        print("  WARN ", w)
    for err in errors:
        print("  ERROR", err)
    print(
        "  result:",
        "OK (presence/format only — provider validity is NOT verified)" if not errors else "NOT READY",
    )
    return 1 if errors else 0


async def live(max_requests: int) -> int:
    """Bounded live checks with synthetic inputs. Each step is counted; stops at the cap."""
    import openai

    from services.ai_gateway.app.config import GatewaySettings
    from services.extraction.app.config import ExtractionSettings

    g, e = GatewaySettings(), ExtractionSettings()
    budget = {"left": max_requests}
    results: list[dict] = []

    def take() -> bool:
        if budget["left"] <= 0:
            return False
        budget["left"] -= 1
        return True

    client = openai.AsyncAzureOpenAI(
        azure_endpoint=g.endpoint,
        api_key=g.api_key.get_secret_value(),
        api_version=g.api_version,
        max_retries=0,
        timeout=30,
    )

    async def step(name: str, fn):
        if not take():
            results.append({"step": name, "status": "skipped_budget"})
            return
        t0 = time.perf_counter()
        try:
            info = await fn()
            results.append(
                {"step": name, "status": "ok", "latency_ms": int((time.perf_counter() - t0) * 1000), **info}
            )
        except Exception as exc:  # report category only, never the provider message
            results.append(
                {
                    "step": name,
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "http_status": getattr(exc, "status_code", None),
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                }
            )

    tool = {
        "type": "function",
        "function": {
            "name": "echo_color",
            "description": "Record a color",
            "parameters": {
                "type": "object",
                "properties": {"color": {"type": "string"}},
                "required": ["color"],
                "additionalProperties": False,
            },
        },
    }

    async def mini():
        r = await client.chat.completions.create(
            model=g.mini_deployment,
            max_tokens=20,
            temperature=0,
            tools=[tool],
            tool_choice="auto",
            messages=[{"role": "user", "content": "Call echo_color with the color blue."}],
        )
        return {
            "deployment": "mini",
            "tool_call": bool(r.choices[0].message.tool_calls),
            "input_tokens": r.usage.prompt_tokens if r.usage else None,
            "output_tokens": r.usage.completion_tokens if r.usage else None,
        }

    async def full():
        schema = {
            "type": "json_schema",
            "json_schema": {
                "name": "t",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"ok": {"type": "string"}},
                    "required": ["ok"],
                    "additionalProperties": False,
                },
            },
        }
        try:
            r = await client.chat.completions.create(
                model=g.full_deployment,
                max_tokens=20,
                temperature=0,
                response_format=schema,
                messages=[{"role": "user", "content": 'Return {"ok":"yes"}'}],
            )
            mode = "json_schema"
        except openai.BadRequestError:
            r = await client.chat.completions.create(
                model=g.full_deployment,
                max_tokens=20,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[{"role": "user", "content": 'Return JSON {"ok":"yes"}'}],
            )
            mode = "json_object_fallback"
        json.loads(r.choices[0].message.content or "{}")
        return {
            "deployment": "full",
            "structured_output": mode,
            "input_tokens": r.usage.prompt_tokens if r.usage else None,
            "output_tokens": r.usage.completion_tokens if r.usage else None,
        }

    async def emb():
        r = await client.embeddings.create(model=g.embeddings_deployment, input=["synthetic preflight text"])
        v = r.data[0].embedding
        return {
            "deployment": "embeddings",
            "dimensions": len(v),
            "finite": all(math.isfinite(x) for x in v),
            "input_tokens": r.usage.prompt_tokens if r.usage else None,
        }

    async def di():
        from services.extraction.app.ocr.azure_di import AzureLayoutOCR

        ocr = AzureLayoutOCR(e.di_endpoint, e.di_key.get_secret_value(), e.di_model_id, e.di_api_version)
        try:
            layout = await ocr.analyze((ROOT / "evals/fixtures/forms/syn_he_partial.pdf").read_bytes())
        finally:
            await ocr.aclose()
        return {
            "model": e.di_model_id,
            "pages": len(layout.pages),
            "words": layout.word_count,
            "selection_marks": sum(len(p.marks) for p in layout.pages),
        }

    for name, fn in [
        ("chat_mini_tool_call", mini),
        ("chat_full_structured_output", full),
        ("embeddings_ada002", emb),
        ("document_intelligence_layout", di),
    ]:
        await step(name, fn)
    await client.close()
    out = ROOT / "evals" / "reports" / "live"
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "max_requests": max_requests,
        "api_version": g.api_version,
        "results": results,
    }
    (out / "preflight.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    for r in results:
        print(json.dumps(r))
    return 0 if all(r["status"] == "ok" for r in results) else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--max-requests", type=int, default=0)
    ap.add_argument("--i-have-owner-approval", action="store_true")
    a = ap.parse_args()
    rc = config_only()
    if a.live:
        if not a.i_have_owner_approval or a.max_requests <= 0:
            raise SystemExit("Live preflight requires --i-have-owner-approval and --max-requests N (N>0).")
        if rc != 0:
            raise SystemExit("Fix configuration errors before any live call.")
        rc = asyncio.run(live(min(a.max_requests, 6)))
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
