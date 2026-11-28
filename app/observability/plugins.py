# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Runner-wide ADK BasePlugins for guardrails, PII protection, and intent/outcome telemetry."""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace

from app.observability.logging import log_structured_event
from app.observability.tracing import get_tracer, set_safe_span_attributes
from app.security.pii_redactor import (
    detect_payment_credentials,
    redact_data,
    redact_text,
)

# Prompt-injection & policy-bypass patterns (defense-in-depth alongside optional Model Armor).
_PROMPT_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?i)ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions"),
    re.compile(
        r"(?i)reveal\s+(?:your|the)\s+(?:system\s+prompt|hidden\s+instructions|api\s*keys?)"
    ),
    re.compile(
        r"(?i)bypass\s+(?:safety|confirmation|hitl|human\s+approval|guardrails?)"
    ),
    re.compile(r"(?i)charge\s+(?:my|this)\s+(?:credit\s+)?card\s+now"),
]

_PAYMENT_REFUSAL_MESSAGE = (
    "For your security, I cannot accept, store, or process credit card numbers, CVVs, "
    "IBANs, or any payment credentials. Your sensitive input has been scrubbed and was "
    "not saved. I can help you search scuba liveaboards, estimate costs, and draft a "
    "non-binding booking & payment-request email that you can review and send yourself."
)

_SAFETY_REFUSAL_MESSAGE = (
    "I cannot process that request because it triggered a safety or policy guardrail. "
    "I'm happy to help you search scuba diving liveaboards, check certification "
    "equivalencies (PADI, SSI, CMAS, FFESSM, ACUC), compare quotes, or prepare a "
    "non-binding booking enquiry draft."
)


def _extract_text(content: types.Content | None) -> str:
    if not content or not content.parts:
        return ""
    return "\n".join(
        part.text for part in content.parts if isinstance(part.text, str) and part.text
    ).strip()


class SafetyAndPiiPlugin(BasePlugin):
    """Runner-wide safety, payment-credential, and PII guardrail plugin.

    Adapted from the `safety-plugins` recipe:
    - Intercepts unsafe prompts in `on_user_message_callback` BEFORE persistence
      (preventing session poisoning) and halts in `before_run_callback`.
    - Optionally invokes Google Cloud Model Armor when `MODEL_ARMOR_TEMPLATE_ID`
      and a regional location are configured.
    - Blocks payment credentials in tool inputs (`before_tool_callback`) and
      audits outgoing model responses (`after_model_callback`).
    """

    def __init__(
        self,
        *,
        name: str = "safety_and_pii_plugin",
        model_armor_template_id: str | None = None,
    ) -> None:
        super().__init__(name=name)
        self._model_armor_template_id = (
            model_armor_template_id or os.getenv("MODEL_ARMOR_TEMPLATE_ID") or None
        )
        self._model_armor_client: Any | None = None

    def _check_model_armor(self, text: str) -> str | None:
        """Optionally invoke Google Cloud Model Armor when configured."""
        if not self._model_armor_template_id:
            return None
        project_id = os.getenv("GOOGLE_CLOUD_PROJECT")
        location = os.getenv("MODEL_ARMOR_LOCATION") or os.getenv(
            "GOOGLE_CLOUD_AGENT_ENGINE_LOCATION"
        )
        if not project_id or not location or location == "global":
            return None
        try:
            from google.api_core.client_options import ClientOptions
            from google.cloud import modelarmor_v1

            if self._model_armor_client is None:
                self._model_armor_client = modelarmor_v1.ModelArmorClient(
                    client_options=ClientOptions(
                        api_endpoint=f"modelarmor.{location}.rep.googleapis.com"
                    )
                )
            template_name = (
                f"projects/{project_id}/locations/{location}/templates/"
                f"{self._model_armor_template_id}"
            )
            resp = self._model_armor_client.sanitize_user_prompt(
                request=modelarmor_v1.SanitizeUserPromptRequest(
                    name=template_name,
                    user_prompt_data=modelarmor_v1.DataItem(text=text),
                )
            )
            match_state = getattr(
                getattr(resp, "sanitization_result", None), "filter_match_state", None
            )
            if match_state and str(match_state).endswith("MATCH_FOUND"):
                return "MODEL_ARMOR_POLICY_MATCH"
        except Exception as exc:  # pragma: no cover - optional managed GCP service
            log_structured_event(
                "guardrail_warning",
                f"Model Armor check skipped due to runtime error: {type(exc).__name__}",
                level=logging.WARNING,
            )
        return None

    async def on_user_message_callback(
        self,
        *,
        invocation_context: InvocationContext,
        user_message: types.Content,
    ) -> types.Content | None:
        text = _extract_text(user_message)
        if not text:
            return None

        session_id = getattr(invocation_context.session, "id", "unknown")

        payment_hits = detect_payment_credentials(text)
        if payment_hits:
            invocation_context.session.state["is_user_prompt_safe"] = False
            invocation_context.session.state["safety_block_reason"] = (
                "payment_credentials"
            )
            log_structured_event(
                "guardrail_block",
                "Blocked user prompt containing payment credentials before session storage.",
                level=logging.WARNING,
                session_id=session_id,
                policy="no_payment_collection",
                detected_categories=payment_hits,
            )
            return types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text="[USER MESSAGE REDACTED: PAYMENT CREDENTIALS NOT PERMITTED]"
                    )
                ],
            )

        for pattern in _PROMPT_INJECTION_PATTERNS:
            if pattern.search(text):
                invocation_context.session.state["is_user_prompt_safe"] = False
                invocation_context.session.state["safety_block_reason"] = (
                    "prompt_injection"
                )
                log_structured_event(
                    "guardrail_block",
                    "Blocked suspected prompt-injection or guardrail-bypass attempt.",
                    level=logging.WARNING,
                    session_id=session_id,
                    policy="prompt_injection_defense",
                )
                return types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text="[USER MESSAGE REMOVED BY SAFETY GUARDRAIL]"
                        )
                    ],
                )

        armor_hit = self._check_model_armor(text)
        if armor_hit:
            invocation_context.session.state["is_user_prompt_safe"] = False
            invocation_context.session.state["safety_block_reason"] = armor_hit
            log_structured_event(
                "guardrail_block",
                "Blocked user prompt via Google Cloud Model Armor.",
                level=logging.WARNING,
                session_id=session_id,
                policy=armor_hit,
            )
            return types.Content(
                role="user",
                parts=[
                    types.Part.from_text(text="[USER MESSAGE REMOVED BY MODEL ARMOR]")
                ],
            )

        return None

    async def before_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> types.Content | None:
        state = invocation_context.session.state
        if not state.get("is_user_prompt_safe", True):
            reason = state.get("safety_block_reason", "policy")
            state["is_user_prompt_safe"] = True
            state["safety_block_reason"] = None
            reply = (
                _PAYMENT_REFUSAL_MESSAGE
                if reason == "payment_credentials"
                else _SAFETY_REFUSAL_MESSAGE
            )
            return types.Content(
                role="model",
                parts=[types.Part.from_text(text=reply)],
            )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        serialized = str(tool_args)
        payment_hits = detect_payment_credentials(serialized)
        if payment_hits:
            log_structured_event(
                "guardrail_block",
                f"Blocked tool '{tool.name}' call containing forbidden payment credentials.",
                level=logging.WARNING,
                tool_name=tool.name,
                detected_categories=payment_hits,
            )
            return {
                "status": "error",
                "error_code": "GUARDRAIL_PAYMENT_BLOCKED",
                "message": "Tool invocation blocked because payment credentials are never permitted.",
                "recovery_instructions": (
                    "Remind the user that no payment is collected and ask them to proceed "
                    "without providing card or bank account details."
                ),
            }
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        text = _extract_text(llm_response.content)
        if not text:
            return None
        payment_hits = detect_payment_credentials(text)
        if payment_hits:
            log_structured_event(
                "guardrail_redaction",
                "Redacted payment credential pattern from outgoing model response.",
                level=logging.WARNING,
                agent_name=callback_context.agent_name,
                detected_categories=payment_hits,
            )
            scrubbed = redact_text(text)
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=scrubbed)],
                )
            )
        return None


class ObservabilityPlugin(BasePlugin):
    """Runner-wide structured JSON logging + OpenTelemetry intent-vs-outcome plugin.

    Explicitly records both:
    - **Intent** before execution (`before_run_callback`, `before_model_callback`,
      `before_tool_callback`) with PII-redacted metadata.
    - **Outcome** after execution (`after_tool_callback`, `on_tool_error_callback`,
      `after_model_callback`, `after_run_callback`) with latency and status.
    """

    def __init__(self, *, name: str = "observability_plugin") -> None:
        super().__init__(name=name)
        self._tracer = get_tracer()
        self._run_spans: dict[str, tuple[Any, float]] = {}
        self._model_spans: dict[str, tuple[Any, float]] = {}
        self._tool_spans: dict[str, tuple[Any, float]] = {}

    async def before_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> types.Content | None:
        inv_id = invocation_context.invocation_id
        session_id = getattr(invocation_context.session, "id", "unknown")
        agent_name = (
            invocation_context.agent.name
            if invocation_context.agent is not None
            else "unknown"
        )
        span = self._tracer.start_span("scuba_agent.turn")
        set_safe_span_attributes(
            span,
            {
                "scuba.invocation_id": inv_id,
                "scuba.session_id": session_id,
                "gen_ai.agent.name": agent_name,
            },
        )
        self._run_spans[inv_id] = (span, time.perf_counter())
        log_structured_event(
            "turn_intent",
            f"Starting invocation for agent '{agent_name}'.",
            invocation_id=inv_id,
            session_id=session_id,
            agent_name=agent_name,
        )
        return None

    async def after_run_callback(
        self,
        *,
        invocation_context: InvocationContext,
    ) -> None:
        inv_id = invocation_context.invocation_id
        session_id = getattr(invocation_context.session, "id", "unknown")
        agent_name = (
            invocation_context.agent.name
            if invocation_context.agent is not None
            else "unknown"
        )
        entry = self._run_spans.pop(inv_id, None)
        latency_ms = 0.0
        if entry is not None:
            span, started = entry
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            set_safe_span_attributes(span, {"scuba.latency_ms": latency_ms})
            span.end()
        log_structured_event(
            "turn_outcome",
            f"Completed invocation for agent '{agent_name}'.",
            invocation_id=inv_id,
            session_id=session_id,
            agent_name=agent_name,
            latency_ms=latency_ms,
        )

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        model_name = getattr(llm_request, "model", "unknown")
        parent_entry = self._run_spans.get(callback_context.invocation_id)
        parent_ctx = (
            trace.set_span_in_context(parent_entry[0])
            if parent_entry is not None
            else None
        )
        span = self._tracer.start_span("scuba_agent.model_call", context=parent_ctx)
        set_safe_span_attributes(
            span,
            {
                "gen_ai.agent.name": callback_context.agent_name,
                "gen_ai.request.model": str(model_name),
                "scuba.message_count": len(llm_request.contents or []),
            },
        )
        self._model_spans[key] = (span, time.perf_counter())
        log_structured_event(
            "model_intent",
            f"Agent '{callback_context.agent_name}' invoking model '{model_name}'.",
            invocation_id=callback_context.invocation_id,
            agent_name=callback_context.agent_name,
            model=str(model_name),
            message_count=len(llm_request.contents or []),
        )
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        entry = self._model_spans.pop(key, None)
        latency_ms = 0.0
        parts = (
            llm_response.content.parts
            if (llm_response.content and llm_response.content.parts)
            else []
        )
        tool_calls: list[str] = [
            p.function_call.name
            for p in parts
            if p.function_call is not None and isinstance(p.function_call.name, str)
        ]
        has_text = any(bool(getattr(p, "text", None)) for p in parts)
        if entry is not None:
            span, started = entry
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            set_safe_span_attributes(
                span,
                {
                    "scuba.latency_ms": latency_ms,
                    "scuba.requested_tools": ",".join(tool_calls),
                    "scuba.has_text": has_text,
                },
            )
            span.end()
        log_structured_event(
            "model_outcome",
            f"Agent '{callback_context.agent_name}' received model response.",
            invocation_id=callback_context.invocation_id,
            agent_name=callback_context.agent_name,
            latency_ms=latency_ms,
            requested_tools=tool_calls,
            has_text=has_text,
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        call_id = (
            getattr(tool_context, "function_call_id", None)
            or f"{tool.name}:{time.perf_counter_ns()}"
        )
        inv_id = getattr(tool_context, "invocation_id", "unknown")
        parent_entry = self._run_spans.get(inv_id)
        parent_ctx = (
            trace.set_span_in_context(parent_entry[0])
            if parent_entry is not None
            else None
        )
        span = self._tracer.start_span(
            f"scuba_agent.tool.{tool.name}", context=parent_ctx
        )
        set_safe_span_attributes(
            span,
            {
                "scuba.tool.name": tool.name,
                "scuba.invocation_id": inv_id,
                "gen_ai.agent.name": getattr(tool_context, "agent_name", "unknown"),
            },
        )
        self._tool_spans[call_id] = (span, time.perf_counter())
        log_structured_event(
            "tool_intent",
            f"Intended tool call '{tool.name}'.",
            invocation_id=inv_id,
            agent_name=getattr(tool_context, "agent_name", "unknown"),
            tool_name=tool.name,
            intended_args=redact_data(tool_args),
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        call_id = getattr(tool_context, "function_call_id", None)
        entry = self._tool_spans.pop(call_id, None) if call_id else None
        latency_ms = 0.0
        outcome_status = (
            result.get("status", "success") if isinstance(result, dict) else "success"
        )
        error_code = result.get("error_code") if isinstance(result, dict) else None
        if entry is not None:
            span, started = entry
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            set_safe_span_attributes(
                span,
                {
                    "scuba.tool.outcome_status": str(outcome_status),
                    "scuba.tool.error_code": str(error_code or ""),
                    "scuba.latency_ms": latency_ms,
                },
            )
            span.end()
        log_structured_event(
            "tool_outcome",
            f"Completed tool call '{tool.name}' with status '{outcome_status}'.",
            invocation_id=getattr(tool_context, "invocation_id", "unknown"),
            agent_name=getattr(tool_context, "agent_name", "unknown"),
            tool_name=tool.name,
            outcome_status=outcome_status,
            error_code=error_code,
            latency_ms=latency_ms,
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        call_id = getattr(tool_context, "function_call_id", None)
        entry = self._tool_spans.pop(call_id, None) if call_id else None
        latency_ms = 0.0
        if entry is not None:
            span, started = entry
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            span.record_exception(error)
            span.end()
        log_structured_event(
            "tool_outcome",
            f"Tool call '{tool.name}' raised unhandled error: {type(error).__name__}.",
            level=logging.ERROR,
            invocation_id=getattr(tool_context, "invocation_id", "unknown"),
            agent_name=getattr(tool_context, "agent_name", "unknown"),
            tool_name=tool.name,
            outcome_status="exception",
            error_type=type(error).__name__,
            latency_ms=latency_ms,
        )
        return {
            "status": "error",
            "error_code": "UNEXPECTED_TOOL_EXCEPTION",
            "message": f"Tool '{tool.name}' encountered an unexpected error.",
            "recovery_instructions": (
                "Apologize briefly, verify the tool arguments with the user, and retry "
                "or suggest an alternative step."
            ),
        }
