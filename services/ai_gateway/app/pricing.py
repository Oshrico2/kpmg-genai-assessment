"""Cost estimation from configured, verified unit prices. Missing price or usage -> None ("unknown"), never 0."""

from __future__ import annotations

from services.ai_gateway.app.config import GatewaySettings


def estimate_chat_cost(
    s: GatewaySettings, model_alias: str, inp: int | None, out: int | None
) -> float | None:
    if inp is None or out is None:
        return None
    pin, pout = (
        (s.price_mini_in, s.price_mini_out) if model_alias == "mini" else (s.price_full_in, s.price_full_out)
    )
    if pin is None or pout is None:
        return None
    return round(inp / 1e6 * pin + out / 1e6 * pout, 8)


def estimate_embedding_cost(s: GatewaySettings, tokens: int | None) -> float | None:
    if tokens is None or s.price_embeddings is None:
        return None
    return round(tokens / 1e6 * s.price_embeddings, 8)
