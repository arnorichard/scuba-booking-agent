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

"""Vertex AI Memory Bank topic configuration for cross-session diver memory.

Adapted from the `cross-session-memory` recipe. Declares which managed and custom
topics Vertex AI Memory Bank extracts and consolidates across sessions:
- USER_PERSONAL_INFO: non-sensitive travel profile facts
- USER_PREFERENCES: preferred dive destinations, liveaboard style, Nitrox/gear habits
- EXPLICIT_INSTRUCTIONS: explicit user preferences ("always quote in EUR")
- DIVER_CERTIFICATIONS (custom): diving agencies, levels (PADI/SSI/CMAS/FFESSM/ACUC),
  and logged-dive history so returning divers don't have to re-enter them.
"""

from __future__ import annotations

from typing import Any


def build_memory_bank_config() -> Any:
    """Build the Vertex AI ReasoningEngineContextSpecMemoryBankConfig lazily."""
    from vertexai._genai.types import (
        ManagedTopicEnum,
        MemoryBankCustomizationConfig,
        MemoryBankCustomizationConfigMemoryTopic,
        MemoryBankCustomizationConfigMemoryTopicCustomMemoryTopic,
        MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic,
        ReasoningEngineContextSpecMemoryBankConfig,
    )

    return ReasoningEngineContextSpecMemoryBankConfig(
        customization_configs=[
            MemoryBankCustomizationConfig(
                memory_topics=[
                    MemoryBankCustomizationConfigMemoryTopic(
                        managed_memory_topic=MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic(
                            managed_topic_enum=ManagedTopicEnum.USER_PERSONAL_INFO,
                        ),
                    ),
                    MemoryBankCustomizationConfigMemoryTopic(
                        managed_memory_topic=MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic(
                            managed_topic_enum=ManagedTopicEnum.USER_PREFERENCES,
                        ),
                    ),
                    MemoryBankCustomizationConfigMemoryTopic(
                        managed_memory_topic=MemoryBankCustomizationConfigMemoryTopicManagedMemoryTopic(
                            managed_topic_enum=ManagedTopicEnum.EXPLICIT_INSTRUCTIONS,
                        ),
                    ),
                    MemoryBankCustomizationConfigMemoryTopic(
                        custom_memory_topic=MemoryBankCustomizationConfigMemoryTopicCustomMemoryTopic(
                            label="DIVER_CERTIFICATIONS",
                            description=(
                                "Scuba diving certification agencies (PADI, SSI, CMAS, "
                                "FFESSM, ACUC), certification levels, Nitrox qualification, "
                                "logged dive count, and preferred dive regions/liveaboard styles. "
                                "Exclude email addresses, phone numbers, passports, and payment data."
                            ),
                        ),
                    ),
                ],
            ),
        ],
    )
