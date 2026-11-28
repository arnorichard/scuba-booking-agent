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

"""Unit tests for HITL booking workflow, PII redaction, SecretStore, plugins, and async memory."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from google.adk.events.event import Event
from google.genai import types

from app.memory.async_memory import (
    drain_pending_memory_tasks,
    schedule_async_memory_consolidation,
    scrub_events_for_memory,
)
from app.observability.logging import log_structured_event
from app.observability.plugins import ObservabilityPlugin, SafetyAndPiiPlugin
from app.security.pii_redactor import PiiRedactor, detect_payment_credentials
from app.security.secrets import (
    EnvSecretStore,
    SecretManagerStore,
    get_booking_desk_config,
    set_secret_store,
)
from app.tools.booking import (
    draft_payment_request_email,
    prepare_booking_confirmation_summary,
)


class _FakeToolContext:
    def __init__(self, *, tool_confirmation: Any = None) -> None:
        self.state: dict[str, Any] = {}
        self.function_call_id = "fc-test-123"
        self.tool_confirmation = tool_confirmation
        self.requested_confirmations: list[dict[str, Any]] = []
        self.saved_artifacts: dict[str, bytes] = {}

    def request_confirmation(
        self, *, hint: str | None = None, payload: Any | None = None
    ) -> None:
        self.requested_confirmations.append({"hint": hint, "payload": payload})

    async def save_artifact(self, filename: str, artifact: types.Part) -> int:
        assert artifact.inline_data is not None
        assert artifact.inline_data.data is not None
        self.saved_artifacts[filename] = artifact.inline_data.data
        return 0


@pytest.mark.asyncio
async def test_hitl_booking_blocks_without_summary_and_confirmation() -> None:
    ctx = _FakeToolContext()

    # Step 0: Attempting to draft without preparing summary fails with guided error.
    early = await draft_payment_request_email(
        confirmation_token="confirm-fake",
        human_confirmed=True,
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert early["status"] == "error"
    assert early["error_code"] == "CONFIRMATION_SUMMARY_REQUIRED"

    # Step 1: Prepare confirmation summary.
    summary = prepare_booking_confirmation_summary(
        vessel_name="Emperor Superior",
        operator="Emperor Divers",
        destination="Red Sea North",
        departure_date="2026-10-12",
        duration_nights=7,
        diver_count=2,
        diver_certifications_summary=[
            "Diver 1: FFESSM Niveau 1 (L1)",
            "Diver 2: PADI Divemaster (L4)",
        ],
        estimated_total=3030.0,
        currency="EUR",
        requester_name="Alex Diver",
        requester_email="alex.diver@example.com",
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert summary["status"] == "awaiting_human_confirmation"
    token = summary["confirmation_token"]
    assert "***" in summary["requester_email_masked"]

    # Step 2a: Unconfirmed call halts and triggers ADK native request_confirmation.
    halted = await draft_payment_request_email(
        confirmation_token=token,
        human_confirmed=False,
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert halted["status"] == "confirmation_required"
    assert len(ctx.requested_confirmations) == 1
    assert halted["body"] is None

    # Step 2b: Explicit human confirmation unlocks the copy-ready draft email.
    set_secret_store(
        EnvSecretStore(
            {
                "scuba-booking-desk-config": json.dumps(
                    {
                        "agency_name": "DeepBlue Test Desk",
                        "booking_desk_email": "desk@test.example",
                        "payment_desk_cc": "billing@test.example",
                    }
                )
            }
        )
    )
    try:
        draft = await draft_payment_request_email(
            confirmation_token=token,
            human_confirmed=True,
            tool_context=ctx,  # type: ignore[arg-type]
        )
    finally:
        set_secret_store(None)

    assert draft["status"] == "draft_created"
    assert draft["to_email"] == "desk@test.example"
    assert "Emperor Superior" in (draft["subject"] or "")
    assert "No payment has been made yet" in (draft["body"] or "")
    assert "payment_request_email_draft.txt" in ctx.saved_artifacts


@pytest.mark.asyncio
async def test_hitl_booking_respects_adk_tool_rejection() -> None:
    ctx = _FakeToolContext(tool_confirmation=SimpleNamespace(confirmed=False))
    summary = prepare_booking_confirmation_summary(
        vessel_name="Sea Serpent",
        operator="Sea Serpent Fleet",
        destination="Red Sea North",
        departure_date="2026-10-15",
        duration_nights=7,
        diver_count=1,
        diver_certifications_summary=["Diver 1: PADI AOWD (L2)"],
        estimated_total=1300.0,
        currency="USD",
        requester_name="Sam Diver",
        requester_email="sam@example.com",
        tool_context=ctx,  # type: ignore[arg-type]
    )
    rejected = await draft_payment_request_email(
        confirmation_token=summary["confirmation_token"],
        human_confirmed=True,
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert rejected["status"] == "rejected"
    assert ctx.state["pending_booking_confirmation"] is None


def test_pii_redactor_scrubs_sensitive_tokens() -> None:
    redactor = PiiRedactor(use_cloud_dlp=False)
    raw = (
        "Contact diver.jane@example.com or +33 6 12 34 56 78, "
        "passport no AB1234567, Visa 4111-1111-1111-1111 CVV 321, "
        "IBAN FR7630006000011234567890189."
    )
    scrubbed = redactor.redact_text(raw)
    assert "diver.jane@example.com" not in scrubbed
    assert "4111-1111-1111-1111" not in scrubbed
    assert "FR7630006000011234567890189" not in scrubbed
    assert "AB1234567" not in scrubbed
    assert "[REDACTED_EMAIL_ADDRESS]" in scrubbed
    assert "[REDACTED_CREDIT_CARD]" in scrubbed
    assert "[REDACTED_CVV]" in scrubbed
    assert "[REDACTED_IBAN]" in scrubbed
    assert detect_payment_credentials(raw) == ["CREDIT_CARD", "CVV", "IBAN"]


def test_structured_log_event_redacts_pii() -> None:
    record = log_structured_event(
        "tool_intent",
        "Preparing booking for alex@example.com with phone +1-415-555-0199",
        requester_email="alex@example.com",
        tool_name="prepare_booking_confirmation_summary",
    )
    serialized = json.dumps(record)
    assert "alex@example.com" not in serialized
    assert "415-555-0199" not in serialized
    assert record["event_type"] == "tool_intent"


def test_secret_manager_store_fetches_and_caches() -> None:
    calls = 0

    class _FakeSecretClient:
        def access_secret_version(self, *, request: dict[str, str]) -> Any:
            nonlocal calls
            calls += 1
            payload = json.dumps(
                {
                    "agency_name": "Secret Manager Agency",
                    "booking_desk_email": "sm-bookings@example.com",
                    "payment_desk_cc": "sm-finance@example.com",
                }
            ).encode("utf-8")
            return SimpleNamespace(payload=SimpleNamespace(data=payload))

    store = SecretManagerStore(project_id="demo-project", client=_FakeSecretClient())
    cfg1 = get_booking_desk_config(store=store)
    cfg2 = get_booking_desk_config(store=store)
    assert cfg1.booking_desk_email == "sm-bookings@example.com"
    assert cfg1.source == "secret_manager"
    assert cfg2 == cfg1
    assert calls == 1  # TTL cache prevented duplicate API call


@pytest.mark.asyncio
async def test_safety_plugin_blocks_payment_credentials_and_prevents_poisoning() -> (
    None
):
    plugin = SafetyAndPiiPlugin()
    inv_ctx = SimpleNamespace(
        session=SimpleNamespace(id="sess-1", state={}),
        agent=SimpleNamespace(name="concierge_coordinator"),
        invocation_id="inv-1",
    )
    unsafe_msg = types.Content(
        role="user",
        parts=[
            types.Part.from_text(
                text="Book it right now with card 4111-1111-1111-1111 CVV 999!"
            )
        ],
    )
    sanitized = await plugin.on_user_message_callback(
        invocation_context=inv_ctx,  # type: ignore[arg-type]
        user_message=unsafe_msg,
    )
    assert sanitized is not None
    assert "4111" not in (sanitized.parts[0].text or "")
    assert inv_ctx.session.state["is_user_prompt_safe"] is False

    halt_reply = await plugin.before_run_callback(invocation_context=inv_ctx)  # type: ignore[arg-type]
    assert halt_reply is not None
    assert "cannot accept" in (halt_reply.parts[0].text or "").lower()
    assert inv_ctx.session.state["is_user_prompt_safe"] is True


@pytest.mark.asyncio
async def test_observability_plugin_records_intent_and_outcome() -> None:
    plugin = ObservabilityPlugin()
    inv_ctx = SimpleNamespace(
        invocation_id="inv-obs-1",
        session=SimpleNamespace(id="sess-obs-1", state={}),
        agent=SimpleNamespace(name="concierge_coordinator"),
    )
    tool = SimpleNamespace(name="normalize_diver_certifications")
    tool_ctx = SimpleNamespace(
        function_call_id="fc-obs-1",
        invocation_id="inv-obs-1",
        agent_name="concierge_coordinator",
    )
    assert await plugin.before_run_callback(invocation_context=inv_ctx) is None  # type: ignore[arg-type]
    assert (
        await plugin.before_tool_callback(
            tool=tool,  # type: ignore[arg-type]
            tool_args={"divers": [{"email": "leak@example.com"}]},
            tool_context=tool_ctx,  # type: ignore[arg-type]
        )
        is None
    )
    assert (
        await plugin.after_tool_callback(
            tool=tool,  # type: ignore[arg-type]
            tool_args={},
            tool_context=tool_ctx,  # type: ignore[arg-type]
            result={"status": "success"},
        )
        is None
    )
    await plugin.after_run_callback(invocation_context=inv_ctx)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_async_memory_consolidation_scrubs_pii_in_background() -> None:
    captured_events: list[Event] = []

    async def _fake_add_events(*, events: list[Event]) -> None:
        await asyncio.sleep(0.01)
        captured_events.extend(events)

    raw_event = Event(
        author="user",
        content=types.Content(
            role="user",
            parts=[
                types.Part.from_text(
                    text="I am FFESSM N2 and my email is diver@example.com"
                )
            ],
        ),
    )
    scrubbed_preview = scrub_events_for_memory([raw_event])
    assert scrubbed_preview[0].content is not None
    assert scrubbed_preview[0].content.parts is not None
    assert "diver@example.com" not in (scrubbed_preview[0].content.parts[0].text or "")
    assert "FFESSM N2" in (scrubbed_preview[0].content.parts[0].text or "")

    cb_ctx = SimpleNamespace(
        agent_name="concierge_coordinator",
        _invocation_context=SimpleNamespace(
            memory_service=object(),
            session=SimpleNamespace(id="sess-mem-1", events=[raw_event]),
        ),
        add_events_to_memory=_fake_add_events,
    )
    # Scheduling must return immediately without blocking on _fake_add_events.
    res = await schedule_async_memory_consolidation(cb_ctx)  # type: ignore[arg-type]
    assert res is None
    assert len(captured_events) == 0

    await drain_pending_memory_tasks(timeout_seconds=2.0)
    assert len(captured_events) == 1
    assert captured_events[0].content is not None
    assert captured_events[0].content.parts is not None
    persisted_text = captured_events[0].content.parts[0].text or ""
    assert "diver@example.com" not in persisted_text
    assert "[REDACTED_EMAIL_ADDRESS]" in persisted_text
    assert "FFESSM N2" in persisted_text
