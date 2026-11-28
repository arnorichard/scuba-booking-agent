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

"""Structured scuba-trip context compaction summarizer for ADK EventsCompactionConfig.

Adapted from `long-horizon-harness`'s `HorizonSummarizer`:
- Summarizes older conversation turns into a fixed trip-state template preserving
  diver certifications, limiting tier, shortlisted liveaboards, and active quote.
- Redacts PII before sending history to the compaction summarizer LLM.
- Prepends a `[CONTEXT COMPACTION  -  REFERENCE ONLY]` banner so the model treats
  compressed history strictly as background context.
"""

from __future__ import annotations

from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions, EventCompaction
from google.adk.models.llm_request import LlmRequest
from google.genai.types import Content, Part

from app.security.pii_redactor import redact_text

SUMMARY_BANNER_PREFIX = (
    "### Compressed scuba trip history (context summary):\n"
    "[CONTEXT COMPACTION  -  REFERENCE ONLY] Earlier turns were compacted into "
    "the structured trip summary below. Treat it as background reference only "
    "and resume from the latest user message."
)

_SCUBA_COMPACTION_TEMPLATE = """\
## Diver Group & Certifications
- [diver count, agencies/levels, limiting tier L1-L4, logged dives, Nitrox, or "(none)"]

## Trip Preferences
- [destination, target travel dates, duration in nights, cabin/budget preferences, or "(none)"]

## Shortlisted Liveaboard Offers
- [vessel name, operator, verdict, estimated price, source URL, or "(none)"]

## Selected Offer & Quote
- [selected vessel, itemized estimate, currency, or "(none)"]

## Booking Confirmation Status
- [pending HITL summary / confirmation granted / draft email created, or "(none)"]"""


def _format_redacted_history(events: list[Event], max_item_chars: int = 1_500) -> str:
    lines: list[str] = []
    for event in events:
        content = getattr(event, "content", None)
        if not content or not content.parts:
            continue
        for part in content.parts:
            if getattr(part, "text", None):
                text = redact_text(part.text)
                if len(text) > max_item_chars:
                    text = f"{text[:max_item_chars]}... [truncated]"
                lines.append(f"{event.author}: {text}")
            elif getattr(part, "function_call", None) is not None:
                fc = part.function_call
                lines.append(
                    f"{event.author}: [tool_call {fc.name}] {redact_text(str(fc.args))[:max_item_chars]}"
                )
            elif getattr(part, "function_response", None) is not None:
                fr = part.function_response
                lines.append(
                    f"{event.author}: [tool_result {fr.name}] {redact_text(str(fr.response))[:max_item_chars]}"
                )
    return "\n".join(lines)


class ScubaTripSummarizer(LlmEventSummarizer):
    """Domain-aware ADK event summarizer for scuba liveaboard sessions."""

    async def maybe_summarize_events(self, *, events: list[Event]) -> Event | None:
        if not events:
            return None

        history_text = _format_redacted_history(events)
        if not history_text:
            return None

        prompt = (
            "Summarize the scuba liveaboard booking conversation below into the exact "
            "Markdown template provided. Preserve vessel names, certification tiers "
            "(PADI/SSI/CMAS/FFESSM/ACUC), limiting tier, estimated prices, and source URLs. "
            "Do not include any personal emails, phone numbers, or payment data.\n\n"
            f"{_SCUBA_COMPACTION_TEMPLATE}\n\n"
            f"Conversation history:\n{history_text}"
        )
        llm_request = LlmRequest(
            model=self._llm.model,
            contents=[Content(role="user", parts=[Part(text=prompt)])],
        )

        summary_content: Content | None = None
        usage_metadata = None
        async for response in self._llm.generate_content_async(
            llm_request, stream=False
        ):
            if response.content:
                summary_content = response.content
                usage_metadata = response.usage_metadata
                break

        if summary_content is None:
            return None

        existing_text = ""
        if summary_content.parts and summary_content.parts[0].text:
            existing_text = redact_text(summary_content.parts[0].text)
        banner_text = f"{SUMMARY_BANNER_PREFIX}\n\n{existing_text}".rstrip()
        summary_content.role = "model"
        summary_content.parts = [Part(text=banner_text)]

        return Event(
            author="user",
            actions=EventActions(
                compaction=EventCompaction(
                    start_timestamp=events[0].timestamp,
                    end_timestamp=events[-1].timestamp,
                    compacted_content=summary_content,
                )
            ),
            invocation_id=Event.new_id(),
            usage_metadata=usage_metadata,
        )
