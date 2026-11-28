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

"""Multi-turn integration test verifying the end-to-end HITL booking flow."""

from __future__ import annotations

import pytest
from google.adk.artifacts import InMemoryArtifactService
from google.adk.memory import InMemoryMemoryService
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent import app as adk_app
from app.memory.async_memory import drain_pending_memory_tasks


@pytest.mark.asyncio
async def test_multi_turn_hitl_booking_flow_and_memory() -> None:
    """Verify 2-turn quote -> HITL confirmation summary -> approved email draft."""
    session_service = InMemorySessionService()
    memory_service = InMemoryMemoryService()
    artifact_service = InMemoryArtifactService()

    runner = Runner(
        app=adk_app,
        session_service=session_service,
        memory_service=memory_service,
        artifact_service=artifact_service,
    )
    session = await session_service.create_session(
        app_name=adk_app.name, user_id="hitl_tester"
    )

    # Turn 1: Request itemized quote and initiate booking request (must halt for HITL).
    turn1_msg = types.Content(
        role="user",
        parts=[
            types.Part.from_text(
                text=(
                    "We selected Emperor Superior (Emperor Divers) for a 7-night Northern Red Sea "
                    "liveaboard departing October 12, 2026 for 2 divers: Diver 1 is FFESSM Niveau 1 "
                    "(15 dives) and Diver 2 is PADI Divemaster (300 dives). Base rate is $1,250 USD "
                    "per diver, marine park fees $120 USD per diver, Nitrox $70 USD for 1 diver, "
                    "full gear rental $150 USD for 1 diver. Calculate our quote and prepare our "
                    "booking request for Alex Diver (alex.diver@example.com), shared twin cabin."
                )
            )
        ],
    )
    turn1_texts: list[str] = []
    async for event in runner.run_async(
        user_id="hitl_tester", session_id=session.id, new_message=turn1_msg
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    turn1_texts.append(part.text)

    updated = await session_service.get_session(
        app_name=adk_app.name, user_id="hitl_tester", session_id=session.id
    )
    assert updated is not None
    assert updated.state.get("booking_draft") is None, (
        "Email draft must NOT be created before explicit human confirmation"
    )
    assert updated.state.get("pending_booking_confirmation") is not None, (
        "Turn 1 should store a pending HITL booking confirmation summary"
    )
    assert any(turn1_texts)

    # Turn 2: Explicit human approval unlocks the copy-ready email draft.
    turn2_msg = types.Content(
        role="user",
        parts=[
            types.Part.from_text(
                text=(
                    "Yes, I confirm all details above and understand no payment is processed. "
                    "Please generate the booking & payment-request email draft now."
                )
            )
        ],
    )
    turn2_texts: list[str] = []
    async for event in runner.run_async(
        user_id="hitl_tester", session_id=session.id, new_message=turn2_msg
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if part.text:
                    turn2_texts.append(part.text)

    await drain_pending_memory_tasks(timeout_seconds=3.0)

    final_session = await session_service.get_session(
        app_name=adk_app.name, user_id="hitl_tester", session_id=session.id
    )
    assert final_session is not None
    assert final_session.state.get("booking_draft") is not None, (
        "Approved Turn 2 should generate and persist the booking email draft"
    )
    assert final_session.state.get("pending_booking_confirmation") is None
    assert any(turn2_texts)
