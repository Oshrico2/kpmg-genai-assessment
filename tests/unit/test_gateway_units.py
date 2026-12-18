import asyncio
import logging

import pytest

from services.ai_gateway.app.budget import UsageLedger
from services.ai_gateway.app.router import decide
from shared.contracts.errors import ServiceError
from shared.contracts.gateway import Purpose, RouteHint
from shared.observability.logging import JsonFormatter


@pytest.mark.parametrize(
    "purpose,hint,model,reason",
    [
        (Purpose.COLLECT_USER, RouteHint(), "mini", "collect_user:routine"),
        (Purpose.QA, RouteHint(complexity="complex"), "full", "qa:complex"),
        (
            Purpose.EXTRACT,
            RouteHint(escalate=True, escalation_reason="evidence_unmapped"),
            "full",
            "escalation:evidence_unmapped",
        ),
        (
            Purpose.QA,
            RouteHint(escalate=True, escalation_reason="schema_invalid"),
            "mini",
            "escalation_denied",
        ),
        (Purpose.EXTRACT, RouteHint(strategy="full_only"), "full", "strategy:full_only"),
        (Purpose.QA, RouteHint(complexity="complex", strategy="mini_only"), "mini", "strategy:mini_only"),
    ],
)
def test_router(purpose, hint, model, reason):
    d = decide(purpose, hint)
    assert (d.model_alias, d.reason) == (model, reason)


async def test_ledger_caps_and_persists(tmp_path):
    path = tmp_path / "l.json"
    ledger = UsageLedger(str(path), max_requests=2, max_cost_usd=None)
    await ledger.reserve()
    await ledger.reserve()
    with pytest.raises(ServiceError):
        await ledger.reserve()
    again = UsageLedger(str(path), max_requests=2, max_cost_usd=None)  # survives restart
    with pytest.raises(ServiceError):
        await again.reserve()


async def test_ledger_zero_cap_blocks_everything(tmp_path):
    with pytest.raises(ServiceError):
        await UsageLedger(str(tmp_path / "l.json"), max_requests=0, max_cost_usd=None).reserve()


async def test_ledger_concurrent_reservations_never_exceed_cap(tmp_path):
    ledger = UsageLedger(str(tmp_path / "l.json"), max_requests=5, max_cost_usd=None)
    results = await asyncio.gather(*[ledger.reserve() for _ in range(20)], return_exceptions=True)
    assert sum(r is None for r in results) == 5


def test_log_formatter_drops_non_allowlisted_fields_and_messages():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "user said %s", ("Dana 000000018",), None)
    rec.safe_fields = {"event": "e", "status": 200, "message_text": "Dana", "prompt": "secret"}
    out = JsonFormatter("svc").format(rec)
    assert "Dana" not in out and "secret" not in out and "000000018" not in out
    assert '"status": 200' in out


def test_log_formatter_hides_third_party_messages_and_exception_text():
    try:
        raise ValueError("raw provider echo: Dana 000000018")
    except ValueError:
        import sys

        rec = logging.LogRecord("openai", logging.ERROR, __file__, 1, "body=%s", ("Dana",), sys.exc_info())
    out = JsonFormatter("svc").format(rec)
    assert "Dana" not in out and "000000018" not in out and "ValueError" in out
