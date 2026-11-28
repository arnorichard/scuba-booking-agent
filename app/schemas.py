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

"""Strict Pydantic v2 input/output JSON schemas for all scuba booking tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SupportedAgency = Literal["PADI", "SSI", "CMAS", "FFESSM", "ACUC"]
CanonicalTier = Literal["L1", "L2", "L3", "L4"]
EligibilityVerdict = Literal["eligible", "conditional", "ineligible"]
SupportedCurrency = Literal["USD", "EUR", "GBP", "AUD", "CHF"]


class GuidedToolError(BaseModel):
    """Structured error response giving the LLM clear recovery steps."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: str = Field(
        description="Machine-readable error identifier for telemetry and recovery."
    )
    message: str = Field(description="Clear summary of why the tool call failed.")
    recovery_instructions: str = Field(
        description="Concrete step-by-step instructions the LLM should follow to recover."
    )
    supported_values: dict[str, Any] = Field(
        default_factory=dict,
        description="Allowed enum values or formats to help self-correction.",
    )


class DiverProfileInput(BaseModel):
    """Input schema describing a single diver's certification details."""

    model_config = ConfigDict(extra="forbid")

    diver_label: str = Field(
        description="Short identifier for the diver (e.g., 'Diver 1', 'Alex')."
    )
    organization: str = Field(
        description="Diving certification agency: PADI, SSI, CMAS, FFESSM, or ACUC."
    )
    certification_level: str = Field(
        description=(
            "Certification level within the agency, e.g. 'Open Water', "
            "'Advanced Open Water', 'Rescue Diver', 'Divemaster', "
            "'1-Star', '2-Star', '3-Star', 'Niveau 1', 'Niveau 2', 'Niveau 3', 'Niveau 4'."
        )
    )
    logged_dives: int | None = Field(
        default=None,
        ge=0,
        le=50_000,
        description="Optional number of logged dives for eligibility checks.",
    )
    nitrox_certified: bool = Field(
        default=False,
        description="Whether the diver holds an Enriched Air (Nitrox) certification.",
    )


class NormalizedDiverProfile(BaseModel):
    """Normalized certification output for one diver."""

    model_config = ConfigDict(extra="forbid")

    diver_label: str
    organization: SupportedAgency
    original_level: str
    canonical_level_name: str
    canonical_tier: CanonicalTier
    tier_rank: int = Field(ge=1, le=4)
    padi_equivalent: str
    iso_standard: str
    max_depth_meters: int = Field(ge=12, le=60)
    autonomous_max_depth_meters: int = Field(ge=0, le=60)
    logged_dives: int | None = None
    nitrox_certified: bool = False
    safety_notes: list[str] = Field(default_factory=list)


class NormalizedGroupResponse(BaseModel):
    """Output schema for `normalize_diver_certifications`."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    diver_count: int = Field(ge=1)
    divers: list[NormalizedDiverProfile]
    limiting_tier: CanonicalTier
    limiting_tier_rank: int = Field(ge=1, le=4)
    limiting_padi_equivalent: str
    group_max_depth_meters: int
    group_min_logged_dives: int | None = None
    recommended_itinerary_profile: str
    advisories: list[str] = Field(default_factory=list)


class CandidateLiveaboardInput(BaseModel):
    """Input schema for a single candidate liveaboard offer to evaluate."""

    model_config = ConfigDict(extra="forbid")

    vessel_name: str = Field(description="Name of the liveaboard boat/vessel.")
    operator: str = Field(description="Operator or booking platform name.")
    destination: str = Field(
        description="Specific dive region, country, sea, or ocean itinerary."
    )
    duration_nights: int = Field(ge=1, le=30, description="Trip length in nights.")
    min_required_tier: CanonicalTier = Field(
        description=(
            "Minimum certification tier required by the itinerary: "
            "L1 (Open Water), L2 (Advanced Open Water), L3 (Rescue), L4 (Divemaster)."
        )
    )
    min_logged_dives: int = Field(
        default=0,
        ge=0,
        le=500,
        description="Minimum logged dives required by the operator (0 if none).",
    )
    nitrox_recommended: bool = Field(
        default=False,
        description="Whether Nitrox is strongly recommended for this itinerary.",
    )
    estimated_price_per_diver: float = Field(
        ge=0, description="Estimated base cabin rate per diver."
    )
    currency: SupportedCurrency = Field(default="USD")
    source_url: str = Field(description="Verified source URL from grounded web search.")


class EvaluatedLiveaboardOffer(BaseModel):
    """Per-offer eligibility verdict and dive-safety guidance."""

    model_config = ConfigDict(extra="forbid")

    vessel_name: str
    operator: str
    destination: str
    duration_nights: int
    verdict: EligibilityVerdict
    meets_certification_requirement: bool
    meets_logged_dives_requirement: bool | None
    estimated_price_per_diver: float
    currency: SupportedCurrency
    source_url: str
    reasons: list[str]
    recommendations: list[str]


class EligibilityEvaluationResponse(BaseModel):
    """Output schema for `evaluate_liveaboard_eligibility`."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    group_limiting_tier: CanonicalTier
    eligible_count: int
    conditional_count: int
    ineligible_count: int
    evaluated_offers: list[EvaluatedLiveaboardOffer]


class QuoteLineItem(BaseModel):
    """Single itemized line in a liveaboard trip cost estimate."""

    model_config = ConfigDict(extra="forbid")

    description: str
    quantity: int = Field(ge=1)
    unit_price: float = Field(ge=0)
    subtotal: float = Field(ge=0)


class LiveaboardQuoteResponse(BaseModel):
    """Output schema for `calculate_liveaboard_quote`."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success"] = "success"
    vessel_name: str
    destination: str
    departure_date: str
    duration_nights: int
    diver_count: int
    currency: SupportedCurrency
    line_items: list[QuoteLineItem]
    estimated_total: float
    estimated_per_diver: float
    estimated_deposit: float
    deposit_percent: float
    balance_due_amount: float
    non_binding_disclaimer: str


class BookingConfirmationSummaryResponse(BaseModel):
    """Output schema for `prepare_booking_confirmation_summary` (HITL Step 1)."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["awaiting_human_confirmation"] = "awaiting_human_confirmation"
    confirmation_token: str = Field(
        description="Server-generated token required to unlock email draft creation."
    )
    vessel_name: str
    operator: str
    destination: str
    departure_date: str
    duration_nights: int
    diver_count: int
    diver_certifications_summary: list[str]
    estimated_total: float
    currency: SupportedCurrency
    requester_name: str
    requester_email_masked: str
    no_payment_notice: str
    confirmation_prompt: str


class PaymentRequestEmailDraftResponse(BaseModel):
    """Output schema for `draft_payment_request_email` (HITL Step 2)."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["draft_created", "confirmation_required", "rejected"]
    confirmation_token: str | None = None
    to_email: str | None = None
    cc_email: str | None = None
    subject: str | None = None
    body: str | None = None
    artifact_name: str | None = None
    no_payment_notice: str
    next_steps: str
