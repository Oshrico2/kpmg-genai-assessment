"""Deterministic model routing policy (no router LLM). Reason codes are observable in metrics."""

from __future__ import annotations

from dataclasses import dataclass

from shared.contracts.gateway import Purpose, RouteHint

# Which escalation reasons each purpose may use (origin requests, Gateway enforces).
ALLOWED_ESCALATIONS: dict[Purpose, set[str]] = {
    Purpose.EXTRACT: {"schema_invalid", "evidence_unmapped"},
    Purpose.COLLECT_USER: {"tool_protocol_error", "unapplied_user_values"},
    Purpose.QA: {"ungrounded_answer"},
    Purpose.PREFLIGHT: set(),
}


@dataclass(frozen=True)
class RouteDecision:
    model_alias: str  # "mini" | "full"
    reason: str
    escalated: bool = False


def decide(purpose: Purpose, hint: RouteHint) -> RouteDecision:
    if hint.strategy == "mini_only":
        return RouteDecision("mini", "strategy:mini_only")
    if hint.strategy == "full_only":
        return RouteDecision("full", "strategy:full_only")
    if hint.escalate:
        if hint.escalation_reason and hint.escalation_reason in ALLOWED_ESCALATIONS.get(purpose, set()):
            return RouteDecision("full", f"escalation:{hint.escalation_reason}", escalated=True)
        return RouteDecision("mini", "escalation_denied")
    if hint.complexity == "complex" and purpose in (Purpose.EXTRACT, Purpose.QA):
        return RouteDecision("full", f"{purpose.value}:complex")
    return RouteDecision("mini", f"{purpose.value}:routine")
