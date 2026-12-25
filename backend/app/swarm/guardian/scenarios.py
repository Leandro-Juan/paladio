"""Guardian nodes: disruption detection, parallel Send() what-if scenarios, HITL pause & commit."""

from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Send, interrupt
from pydantic import BaseModel, Field

from app.services.llm_service import LLMService
from app.services.notification_relay_service import NotificationRelayService
from app.services.workflow_run_service import WorkflowRunService
from app.swarm.guardian.state import (
    GuardianContext,
    GuardianState,
    resolve_guardian_context,
)

logger = logging.getLogger(__name__)


class SynthesizedOption(BaseModel):
    option_id: str
    title: str
    summary: str
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)


class GuardianOptionsBrief(BaseModel):
    headline: str
    options: list[SynthesizedOption] = Field(default_factory=list)


_SYNTH_INSTRUCTIONS = (
    "You are Paladio's proactive Trip Guardian. Summarize the provided deterministic recovery scenarios "
    "clearly and concisely in the user's language. CRITICAL: Copy exact walking_delta_mins, budget_delta, "
    "and stop_delta numbers verbatim — never invent or alter numeric values."
)


async def detect_disruption_node(
    state: GuardianState,
    runtime: Runtime[GuardianContext] | None = None,
) -> dict[str, Any]:
    """Validates whether the trigger represents an actionable trip disruption."""
    ctx = resolve_guardian_context(runtime)
    if ctx.disruption_detector is not None:
        info = await ctx.disruption_detector(state)
        return {
            "has_disruption": bool(info.get("has_disruption")),
            "disruption_summary": str(info.get("summary") or ""),
            "affected_days": list(info.get("affected_days") or []),
            "base_revision": info.get("base_revision"),
        }

    payload = state.get("trigger_payload") or {}
    trigger_type = state.get("trigger_type") or "MANUAL_SCAN"
    affected = [int(d) for d in (payload.get("affected_days") or []) if d is not None]

    if trigger_type == "WEATHER_STORM" and not affected:
        return {
            "has_disruption": False,
            "disruption_summary": "No severe weather days detected.",
            "status": "no_action",
        }
    if trigger_type == "DEAL_DROP" and float(payload.get("drop_pct") or 0.0) < 10.0:
        return {
            "has_disruption": False,
            "disruption_summary": "Deal drop below actionable threshold (<10%).",
            "status": "no_action",
        }

    return {
        "has_disruption": True,
        "disruption_summary": str(
            payload.get("summary")
            or f"Actionable {trigger_type.replace('_', ' ').lower()} detected."
        ),
        "affected_days": affected or [1],
        "base_revision": state.get("base_revision"),
    }


def dispatch_guardian_scenarios(
    state: GuardianState,
) -> list[Send] | Literal["__end__"]:
    """Fan out 2-3 parallel deterministic recovery strategies via Send()."""
    if not state.get("has_disruption"):
        return END

    trigger_type = state.get("trigger_type") or "MANUAL_SCAN"
    strategies = ["indoor_swap", "day_swap"]
    if trigger_type in ("DEAL_DROP", "MANUAL_SCAN"):
        strategies.append("deal_or_budget_rebalance")

    return [
        Send(
            "run_scenario",
            {
                "strategy": strategy,
                "trip_id": state.get("trip_id"),
                "trigger_type": trigger_type,
                "trigger_payload": state.get("trigger_payload") or {},
                "affected_days": state.get("affected_days") or [1],
                "base_revision": state.get("base_revision"),
            },
        )
        for strategy in strategies
    ]


async def run_scenario_node(
    payload: dict[str, Any],
    runtime: Runtime[GuardianContext] | None = None,
) -> dict[str, Any]:
    """Map worker: computes one deterministic counterfactual option (what-if)."""
    ctx = resolve_guardian_context(runtime)
    strategy = str(payload.get("strategy") or "indoor_swap")
    affected_days = list(payload.get("affected_days") or [1])

    if ctx.scenario_runner is not None:
        res = await ctx.scenario_runner(strategy, payload)
        return {"scenario_results": [res]}

    # Deterministic structured scenario metadata grounded in trigger payload.
    trigger_payload = payload.get("trigger_payload") or {}
    if strategy == "indoor_swap":
        option = {
            "option_id": "opt_indoor_swap",
            "strategy": strategy,
            "title": "Swap outdoor stops for indoor venues",
            "affected_days": affected_days,
            "walking_delta_mins": int(trigger_payload.get("indoor_walk_delta", -12)),
            "budget_delta": float(trigger_payload.get("indoor_budget_delta", 0.0)),
            "stop_changes": list(trigger_payload.get("indoor_stop_changes") or []),
            "feasible": True,
        }
    elif strategy == "day_swap":
        target_day = int(trigger_payload.get("swap_with_day") or (affected_days[0] + 1))
        option = {
            "option_id": "opt_day_swap",
            "strategy": strategy,
            "title": f"Swap Day {affected_days[0]} with Day {target_day}",
            "affected_days": sorted(set(affected_days + [target_day])),
            "walking_delta_mins": 0,
            "budget_delta": 0.0,
            "swap_pair": [affected_days[0], target_day],
            "feasible": True,
        }
    else:
        saving = round(float(trigger_payload.get("estimated_saving") or 0.0), 2)
        option = {
            "option_id": "opt_deal_rebalance",
            "strategy": strategy,
            "title": "Apply deal / budget rebalance",
            "affected_days": affected_days,
            "walking_delta_mins": 0,
            "budget_delta": -abs(saving) if saving else 0.0,
            "feasible": saving > 0
            or trigger_payload.get("trigger_type") == "DEAL_DROP",
        }

    return {"scenario_results": [option]}


async def synthesize_options_node(
    state: GuardianState,
    runtime: Runtime[GuardianContext] | None = None,
) -> dict[str, Any]:
    """Enriches deterministic scenario options with localized LLM summaries."""
    ctx = resolve_guardian_context(runtime)
    scenarios = [
        s for s in (state.get("scenario_results") or []) if s.get("feasible", True)
    ]
    if not scenarios:
        return {
            "synthesized_options": [],
            "headline": state.get("disruption_summary") or "",
        }

    if ctx.options_synthesizer is not None:
        brief = await ctx.options_synthesizer(state, scenarios)
        return {
            "headline": str(
                brief.get("headline") or state.get("disruption_summary") or ""
            ),
            "synthesized_options": list(brief.get("options") or scenarios),
        }

    lang = state.get("user_language") or "en"
    llm_prompt = (
        f"Language: {lang}\n"
        f"Disruption: {state.get('disruption_summary')}\n"
        f"Deterministic scenarios (preserve exact deltas verbatim):\n{scenarios}"
    )
    brief_model = await LLMService.run_structured_extraction(
        output_type=GuardianOptionsBrief,
        prompt=llm_prompt,
        instructions=_SYNTH_INSTRUCTIONS,
        retries=2,
    )

    by_id = {s["option_id"]: dict(s) for s in scenarios if s.get("option_id")}
    if brief_model is not None:
        for opt in brief_model.options:
            if opt.option_id in by_id:
                # Preserve exact deterministic deltas; attach prose only.
                by_id[opt.option_id]["title"] = opt.title
                by_id[opt.option_id]["summary"] = opt.summary
                by_id[opt.option_id]["pros"] = opt.pros
                by_id[opt.option_id]["cons"] = opt.cons
        return {
            "headline": brief_model.headline,
            "synthesized_options": list(by_id.values()),
        }

    for item in by_id.values():
        item.setdefault(
            "summary",
            f"Walk delta: {item.get('walking_delta_mins', 0)}m, budget delta: {item.get('budget_delta', 0.0)}",
        )
    return {
        "headline": state.get("disruption_summary") or "Recovery options ready",
        "synthesized_options": list(by_id.values()),
    }


async def await_user_decision_node(
    state: GuardianState,
    runtime: Runtime[GuardianContext] | None = None,
) -> dict[str, Any]:
    """Persists awaiting_approval status, sends notification, and pauses via interrupt()."""
    ctx = resolve_guardian_context(runtime)
    run_id = state.get("run_id") or ""
    options = state.get("synthesized_options") or []
    payload = {
        "type": "GUARDIAN_RECOVERY_OPTIONS",
        "run_id": run_id,
        "trip_id": state.get("trip_id"),
        "trigger_type": state.get("trigger_type"),
        "headline": state.get("headline") or state.get("disruption_summary"),
        "affected_days": state.get("affected_days") or [],
        "options": options,
    }

    if ctx.session_factory is not None and run_id:
        try:
            async with ctx.session_factory() as db_sess:
                await WorkflowRunService.mark_awaiting_approval(
                    db_sess,
                    run_id,
                    interrupt_payload=payload,
                    summary=str(payload["headline"] or ""),
                )
        except Exception as exc:
            logger.debug("Guardian awaiting_approval persistence skipped: %s", exc)

    if ctx.notification_sender is not None:
        await ctx.notification_sender(payload)
    else:
        try:
            await NotificationRelayService.dispatch_background(
                title=f"Trip Guardian: {state.get('trip_destination') or 'Trip'}",
                message=str(
                    payload["headline"] or "Recovery options ready for review."
                ),
                level="warning",
                action_url=f"/trips/{state.get('trip_id')}",
            )
        except Exception as exc:
            logger.debug("Guardian notification dispatch skipped: %s", exc)

    decision: Any = interrupt(payload)
    return {
        "decision": decision if isinstance(decision, dict) else {"action": "dismiss"}
    }


async def apply_resolution_node(
    state: GuardianState,
    runtime: Runtime[GuardianContext] | None = None,
) -> dict[str, Any]:
    """Executes the chosen recovery option atomically (with undo token) or dismisses."""
    ctx = resolve_guardian_context(runtime)
    decision = state.get("decision") or {}
    action = str(decision.get("action") or "dismiss").lower()
    run_id = state.get("run_id") or ""
    option_id = decision.get("option_id")

    if action != "apply" or not option_id:
        if ctx.session_factory is not None and run_id:
            try:
                async with ctx.session_factory() as db_sess:
                    await WorkflowRunService.mark_dismissed(
                        db_sess, run_id, summary="Dismissed by user."
                    )
            except Exception as exc:
                logger.debug("Guardian dismiss update skipped: %s", exc)
        return {"status": "dismissed", "applied_result": {"action": "dismiss"}}

    selected = next(
        (
            opt
            for opt in (state.get("synthesized_options") or [])
            if opt.get("option_id") == option_id
        ),
        None,
    )
    if selected is None:
        return {
            "status": "failed",
            "applied_result": {"error": f"Unknown option_id '{option_id}'."},
        }

    result_payload: dict[str, Any]
    if ctx.resolution_applier is not None:
        result_payload = await ctx.resolution_applier(state, selected)
    else:
        result_payload = {
            "action": "apply",
            "option_id": option_id,
            "strategy": selected.get("strategy"),
            "base_revision": state.get("base_revision"),
        }
        if (
            ctx.session_factory is not None
            and ctx.user is not None
            and state.get("trip_id")
        ):
            try:
                from app.application.trip_editing.trip_service import TripService

                async with ctx.session_factory() as db_sess:
                    trip = await TripService.get_trip(
                        state["trip_id"], ctx.user, db_sess
                    )
                    if selected.get("strategy") == "day_swap" and selected.get(
                        "swap_pair"
                    ):
                        d1, d2 = selected["swap_pair"]
                        doc = TripService.get_document(trip)
                        if 1 <= d1 <= len(doc.days) and 1 <= d2 <= len(doc.days):
                            doc.days[d1 - 1], doc.days[d2 - 1] = (
                                doc.days[d2 - 1],
                                doc.days[d1 - 1],
                            )
                            rev = await TripService.save_document(
                                trip,
                                doc,
                                ctx.user,
                                db_sess,
                                summary=f"Trip Guardian swapped Day {d1} and Day {d2}",
                            )
                            result_payload["revision"] = rev
            except Exception as exc:
                logger.warning("Guardian auto-apply skipped: %s", exc)
                result_payload["warning"] = str(exc)

    if ctx.session_factory is not None and run_id:
        try:
            async with ctx.session_factory() as db_sess:
                await WorkflowRunService.mark_completed(
                    db_sess,
                    run_id,
                    result_payload=result_payload,
                    summary=f"Applied {selected.get('title', option_id)}.",
                )
        except Exception as exc:
            logger.debug("Guardian complete update skipped: %s", exc)

    return {"status": "completed", "applied_result": result_payload}
