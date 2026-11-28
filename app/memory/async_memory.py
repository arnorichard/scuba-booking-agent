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

"""Asynchronous, PII-scrubbed background memory consolidation.

Adapted from `cross-session-memory` and `long-horizon-harness`:
- Runs memory persistence as a non-blocking background `asyncio.Task` inside
  `after_agent_callback` so UI turns never wait on Memory Bank indexing.
- Actively scrubs PII from session events BEFORE calling `add_events_to_memory`
  / `add_session_to_memory` so emails, phones, passports, and card numbers are
  never persisted to long-term memory.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.events.event import Event
from google.genai import types

from app.observability.logging import log_structured_event
from app.security.pii_redactor import redact_text

# Keep strong references to background tasks until completion (prevents GC warnings).
_BACKGROUND_MEMORY_TASKS: set[asyncio.Task[Any]] = set()


def scrub_events_for_memory(events: list[Event]) -> list[Event]:
    """Return shallow-cloned events with PII actively redacted from all text parts."""
    scrubbed_events: list[Event] = []
    for event in events:
        content = getattr(event, "content", None)
        if not content or not getattr(content, "parts", None):
            continue
        new_parts: list[types.Part] = []
        for part in content.parts:
            text = getattr(part, "text", None)
            if text:
                new_parts.append(types.Part.from_text(text=redact_text(text)))
        if not new_parts:
            continue
        cloned = copy.copy(event)
        cloned.content = types.Content(role=content.role, parts=new_parts)
        scrubbed_events.append(cloned)
    return scrubbed_events


async def _consolidate_memory_background(
    *,
    callback_context: CallbackContext,
    session_id: str,
    agent_name: str,
) -> None:
    """Persist PII-scrubbed turn events to the configured ADK MemoryService."""
    try:
        inv_ctx = getattr(callback_context, "_invocation_context", None)
        memory_service = getattr(inv_ctx, "memory_service", None)
        if memory_service is None:
            return

        session = getattr(inv_ctx, "session", None)
        raw_events = list(getattr(session, "events", []) or [])
        recent_events = raw_events[-6:]
        scrubbed = scrub_events_for_memory(recent_events)
        if not scrubbed:
            return

        if hasattr(callback_context, "add_events_to_memory"):
            await callback_context.add_events_to_memory(events=scrubbed)
        else:
            await callback_context.add_session_to_memory()

        log_structured_event(
            "memory_consolidation_outcome",
            f"Consolidated {len(scrubbed)} PII-scrubbed event(s) asynchronously.",
            session_id=session_id,
            agent_name=agent_name,
            events_consolidated=len(scrubbed),
        )
    except Exception as exc:
        log_structured_event(
            "memory_consolidation_error",
            f"Async memory consolidation skipped: {type(exc).__name__}.",
            level=logging.WARNING,
            session_id=session_id,
            agent_name=agent_name,
            error_type=type(exc).__name__,
        )


async def schedule_async_memory_consolidation(
    callback_context: CallbackContext,
) -> None:
    """ADK `after_agent_callback` that fires non-blocking background memory sync.

    Returns immediately (`None`) so the user's chat turn never blocks on Memory
    Bank API latency.
    """
    inv_ctx = getattr(callback_context, "_invocation_context", None)
    if inv_ctx is None or getattr(inv_ctx, "memory_service", None) is None:
        return None

    session = getattr(inv_ctx, "session", None)
    session_id = getattr(session, "id", "unknown")
    agent_name = getattr(callback_context, "agent_name", "concierge_coordinator")

    log_structured_event(
        "memory_consolidation_intent",
        "Scheduling background PII-scrubbed memory consolidation task.",
        session_id=session_id,
        agent_name=agent_name,
    )

    task = asyncio.create_task(
        _consolidate_memory_background(
            callback_context=callback_context,
            session_id=session_id,
            agent_name=agent_name,
        ),
        name=f"scuba-memory-sync-{session_id}",
    )
    _BACKGROUND_MEMORY_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_MEMORY_TASKS.discard)
    return None


async def drain_pending_memory_tasks(timeout_seconds: float = 5.0) -> int:
    """Await any in-flight background memory tasks (useful in tests / shutdown)."""
    pending = list(_BACKGROUND_MEMORY_TASKS)
    if not pending:
        return 0
    await asyncio.wait(pending, timeout=timeout_seconds)
    return len(pending)
