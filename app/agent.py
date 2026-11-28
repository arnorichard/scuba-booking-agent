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

"""Multi-agent Scuba Diving Liveaboard Holiday Booking Agent (ADK Python).

Architecture:
- `concierge_coordinator` (Root LlmAgent, Pro reasoning tier): owns diver intake,
  multi-agency certification normalization, eligibility filtering, returning-diver
  memory recall (`PreloadMemoryTool`), and delegation.
- `liveaboard_search_agent` (LlmAgent, Flash fast tier, wrapped as `AgentTool`):
  isolated grounded web search specialist using built-in `google_search` and
  harvesting verified grounding URLs into session state.
- `booking_concierge_agent` (LlmAgent, Pro reasoning tier, sub-agent): computes
  itemized non-binding quotes and runs the two-step Human-in-the-Loop (HITL)
  confirmation flow before drafting the booking & payment-request email.
- `App` attaches runner-wide `SafetyAndPiiPlugin` and `ObservabilityPlugin`,
  ADK `EventsCompactionConfig` (`ScubaTripSummarizer`), `ContextCacheConfig`,
  and `ResumabilityConfig(is_resumable=True)`.
"""

from __future__ import annotations

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.tools import AgentTool, google_search
from google.adk.tools.preload_memory_tool import PreloadMemoryTool
from google.genai import types

from app.config import CONFIG, ModelTier, build_routed_model
from app.memory.async_memory import schedule_async_memory_consolidation
from app.memory.summarizer import ScubaTripSummarizer
from app.observability.plugins import ObservabilityPlugin, SafetyAndPiiPlugin
from app.prompts import (
    BOOKING_CONCIERGE_INSTRUCTION,
    COORDINATOR_CONSTITUTION,
    SEARCH_SPECIALIST_INSTRUCTION,
)
from app.tools import (
    calculate_liveaboard_quote,
    draft_payment_request_email,
    evaluate_liveaboard_eligibility,
    normalize_diver_certifications,
    prepare_booking_confirmation_summary,
)

# Preserve scaffold model constant (fast tier) alongside strategic reasoning tier.
MODEL = CONFIG.fast_model_name
REASONING_MODEL = CONFIG.reasoning_model_name


async def initialize_trip_state(callback_context: CallbackContext) -> None:
    """Initialize structured session state keys before the first turn."""
    state = callback_context.state
    state.setdefault("normalized_certifications", None)
    state.setdefault("evaluated_offers", None)
    state.setdefault("quote_breakdown", None)
    state.setdefault("pending_booking_confirmation", None)
    state.setdefault("booking_draft", None)
    state.setdefault("sources", {})


def collect_liveaboard_sources_callback(
    callback_context: CallbackContext,
) -> None:
    """Extract verified web URLs from Gemini grounding metadata into session state.

    Adapted from the `deep-search` recipe's `collect_research_sources_callback`.
    """
    inv_ctx = getattr(callback_context, "_invocation_context", None)
    session = getattr(inv_ctx, "session", None)
    if session is None:
        return

    sources = dict(callback_context.state.get("sources") or {})
    seen_urls = {
        entry["url"]
        for entry in sources.values()
        if isinstance(entry, dict) and "url" in entry
    }
    counter = len(sources) + 1

    for event in getattr(session, "events", []) or []:
        metadata = getattr(event, "grounding_metadata", None)
        chunks = getattr(metadata, "grounding_chunks", None) if metadata else None
        if not chunks:
            continue
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            if not web or not getattr(web, "uri", None):
                continue
            url = web.uri
            if url in seen_urls:
                continue
            seen_urls.add(url)
            short_id = f"src-{counter}"
            sources[short_id] = {
                "short_id": short_id,
                "title": getattr(web, "title", None) or getattr(web, "domain", url),
                "url": url,
                "domain": getattr(web, "domain", ""),
            }
            counter += 1

    callback_context.state["sources"] = sources


# --- Specialist 1: Grounded Liveaboard Web Research Agent (Flash Tier) ---
# Isolated inside its own LlmAgent + AgentTool because ADK/Gemini does not permit
# combining built-in `google_search` grounding with custom function tools on one agent.
liveaboard_search_agent = Agent(
    name="liveaboard_search_agent",
    model=build_routed_model(ModelTier.FAST),
    description=(
        "Fast web-research specialist using live Google Search grounding to find "
        "scuba diving liveaboard holiday offers by destination (dive site, country, "
        "sea, or ocean), travel dates, and duration, or retrieve deep-dive vessel "
        "pricing and itinerary details with verified source URLs."
    ),
    instruction=SEARCH_SPECIALIST_INSTRUCTION,
    generate_content_config=types.GenerateContentConfig(temperature=0.2),
    tools=[google_search],
    after_agent_callback=collect_liveaboard_sources_callback,
)

liveaboard_search_tool = AgentTool(agent=liveaboard_search_agent)


# --- Specialist 2: Quote & HITL Booking Concierge Agent (Pro Reasoning Tier) ---
booking_concierge_agent = Agent(
    name="booking_concierge_agent",
    model=build_routed_model(ModelTier.REASONING),
    description=(
        "Specialist for deep-diving into a user-selected liveaboard offer, computing "
        "itemized non-binding trip cost estimates, and executing the two-step "
        "Human-in-the-Loop (HITL) booking & payment-request email draft workflow."
    ),
    instruction=BOOKING_CONCIERGE_INSTRUCTION,
    generate_content_config=types.GenerateContentConfig(temperature=0.1),
    tools=[
        liveaboard_search_tool,
        calculate_liveaboard_quote,
        prepare_booking_confirmation_summary,
        draft_payment_request_email,
    ],
)


# --- Root Coordinator Agent (Pro Reasoning Tier) ---
root_agent = Agent(
    # Keep in sync with create_params.root_agent_name in agents-cli-manifest.yaml:
    # telemetry reports this name as gen_ai.agent.name, and agents-cli reports the
    # manifest's value.
    name="concierge_coordinator",
    model=build_routed_model(ModelTier.REASONING),
    description=(
        "Scuba diving liveaboard holiday concierge coordinator that normalizes "
        "multi-agency diver certifications (PADI, SSI, CMAS, FFESSM, ACUC), "
        "searches live offers, enforces dive-safety eligibility, and orchestrates "
        "quote enquiries and HITL-gated payment-request email drafts."
    ),
    instruction=COORDINATOR_CONSTITUTION,
    generate_content_config=types.GenerateContentConfig(temperature=0.2),
    tools=[
        normalize_diver_certifications,
        evaluate_liveaboard_eligibility,
        liveaboard_search_tool,
        calculate_liveaboard_quote,
        PreloadMemoryTool(),
    ],
    sub_agents=[booking_concierge_agent],
    before_agent_callback=initialize_trip_state,
    after_agent_callback=schedule_async_memory_consolidation,
)


# --- ADK App with Runner-Wide Plugins, Compaction, Caching & Resumability ---
app = App(
    root_agent=root_agent,
    name=CONFIG.app_name,
    plugins=[
        SafetyAndPiiPlugin(
            model_armor_template_id=CONFIG.model_armor_template_id,
        ),
        ObservabilityPlugin(),
    ],
    events_compaction_config=EventsCompactionConfig(
        summarizer=ScubaTripSummarizer(llm=build_routed_model(ModelTier.FAST)),
        token_threshold=CONFIG.compaction_token_threshold,
        event_retention_size=CONFIG.compaction_event_retention_size,
        compaction_interval=CONFIG.compaction_interval,
        overlap_size=CONFIG.compaction_overlap_size,
    ),
    context_cache_config=ContextCacheConfig(
        min_tokens=CONFIG.context_cache_min_tokens,
        ttl_seconds=CONFIG.context_cache_ttl_seconds,
    ),
    resumability_config=ResumabilityConfig(is_resumable=True),
)
