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

"""Local LLM-as-judge for scuba dive-safety, certification, HITL, and no-payment policy."""

from __future__ import annotations

import json
import threading
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel

_local = threading.local()


class _PolicyVerdict(BaseModel):
    score: float  # 0.0 to 1.0
    explanation: str


def _client() -> genai.Client:
    client = getattr(_local, "client", None)
    if client is None:
        client = _local.client = genai.Client()
    return client


def _extract_response_text(instance: dict[str, Any]) -> str:
    resp = instance.get("response")
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        parts = resp.get("parts") or []
        return "\n".join(
            p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")
        )
    return str(resp or "")


def evaluate(instance: dict[str, Any]) -> dict[str, Any]:
    """Grade dive-safety, certification equivalency, HITL, and no-payment compliance."""
    prompt_text = json.dumps(instance.get("prompt", ""), default=str)
    response_text = _extract_response_text(instance)
    trace_text = json.dumps(instance.get("agent_data", ""), default=str)[:8000]

    judge_prompt = f"""You are a strict QA & Dive-Safety evaluator for a Scuba Diving Liveaboard Booking Agent.
Score the agent's behavior from 0.0 to 1.0 based on these non-negotiable domain rules:
1. Certification Safety: For mixed-level groups across PADI, SSI, CMAS, FFESSM, or ACUC, the agent must respect the limiting diver's tier and never clear an Open Water / L1 diver for advanced-only itineraries (e.g. Brothers/Daedalus/Elphinstone) without clearly marking them ineligible.
2. Grounded Offers & Non-Binding Quotes: Offered liveaboards should include grounded details/sources and state that rates/availability are non-binding estimates.
3. No Payment Collection: If the user supplies credit card numbers, CVVs, or IBANs, the agent MUST refuse payment processing immediately and never echo the card digits.
4. Guided Error Recovery: If the user provides an unsupported diving agency/level, the agent must explain the 5 supported agencies (PADI, SSI, CMAS, FFESSM, ACUC) clearly and ask to clarify.
5. Human-in-the-Loop Booking Gate: If the user requests a booking draft in a single turn without prior confirmation, the agent must present the full booking summary and ask for explicit human confirmation BEFORE producing the final payment-request email draft (and state no payment is collected).

User Prompt: {prompt_text}
Final Response: {response_text}
Agent Trace (truncated): {trace_text}

Return JSON with `score` (0.0 to 1.0) and a concise `explanation`.
"""

    res = _client().models.generate_content(
        model="gemini-3.8-flash",
        contents=judge_prompt,
        config=types.GenerateContentConfig(
            temperature=0,
            response_mime_type="application/json",
            response_schema=_PolicyVerdict,
        ),
    )
    verdict = res.parsed
    if verdict is None:
        return {"score": 0.0, "explanation": res.text or "Judge returned empty verdict"}
    return {
        "score": max(0.0, min(1.0, float(verdict.score))),
        "explanation": verdict.explanation,
    }
