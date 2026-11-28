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

"""Centralized runtime configuration and strategic model routing."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum

from google.adk.models import Gemini
from google.genai import types


class ModelTier(StrEnum):
    """Task-oriented model routing tiers."""

    # Fast, low-latency model for grounded web search and history compaction.
    FAST = "fast"
    # Higher-reasoning model for multi-turn coordination, dive safety, and booking.
    REASONING = "reasoning"


# Preserve the scaffolded Flash model as the default fast tier.
DEFAULT_FAST_MODEL = "gemini-3.8-flash"
# Verified Pro-tier model in Vertex AI global endpoint for complex planning.
DEFAULT_REASONING_MODEL = "gemini-3.1-pro-preview"


@dataclass(frozen=True)
class AgentConfig:
    """Immutable configuration resolved from environment variables."""

    app_name: str = "app"
    root_agent_name: str = "concierge_coordinator"
    fast_model_name: str = DEFAULT_FAST_MODEL
    reasoning_model_name: str = DEFAULT_REASONING_MODEL
    compaction_token_threshold: int = 24_000
    compaction_event_retention_size: int = 6
    compaction_interval: int = 8
    compaction_overlap_size: int = 2
    context_cache_min_tokens: int = 2_048
    context_cache_ttl_seconds: int = 1_800
    enable_cloud_dlp: bool = False
    model_armor_template_id: str | None = None
    enable_native_hitl: bool = True
    secret_backend: str = "auto"

    @classmethod
    def from_env(cls) -> AgentConfig:
        """Load configuration from environment variables with safe defaults."""
        return cls(
            fast_model_name=os.getenv("SCUBA_FAST_MODEL", DEFAULT_FAST_MODEL),
            reasoning_model_name=os.getenv(
                "SCUBA_REASONING_MODEL", DEFAULT_REASONING_MODEL
            ),
            compaction_token_threshold=int(
                os.getenv("SCUBA_COMPACTION_TOKEN_THRESHOLD", "24000")
            ),
            compaction_event_retention_size=int(
                os.getenv("SCUBA_COMPACTION_RETENTION_SIZE", "6")
            ),
            enable_cloud_dlp=os.getenv("ENABLE_CLOUD_DLP", "false").lower()
            in ("1", "true", "yes"),
            model_armor_template_id=os.getenv("MODEL_ARMOR_TEMPLATE_ID") or None,
            enable_native_hitl=os.getenv("SCUBA_NATIVE_HITL", "true").lower()
            in ("1", "true", "yes"),
            secret_backend=os.getenv("SCUBA_SECRET_BACKEND", "auto"),
        )


def build_routed_model(
    tier: ModelTier,
    config: AgentConfig | None = None,
) -> Gemini:
    """Strategically route a task tier to the appropriate Gemini model.

    Args:
        tier: ModelTier.FAST for grounded web search / compaction, or
            ModelTier.REASONING for multi-turn planning, safety evaluation,
            and booking concierge workflows.
        config: Optional AgentConfig override (defaults to AgentConfig.from_env()).

    Returns:
        Configured ADK Gemini model wrapper with retry policy.
    """
    cfg = config or AgentConfig.from_env()
    model_name = (
        cfg.reasoning_model_name if tier == ModelTier.REASONING else cfg.fast_model_name
    )
    return Gemini(
        model=model_name,
        retry_options=types.HttpRetryOptions(attempts=3),
    )


CONFIG = AgentConfig.from_env()
