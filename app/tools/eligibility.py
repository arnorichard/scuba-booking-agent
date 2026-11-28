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

"""Deterministic liveaboard eligibility evaluation and itemized cost quote tools."""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from app.schemas import (
    CandidateLiveaboardInput,
    CanonicalTier,
    EligibilityEvaluationResponse,
    EligibilityVerdict,
    EvaluatedLiveaboardOffer,
    GuidedToolError,
    LiveaboardQuoteResponse,
    QuoteLineItem,
    SupportedCurrency,
)

_TIER_RANK: dict[CanonicalTier, int] = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}
_SUPPORTED_CURRENCIES: tuple[SupportedCurrency, ...] = (
    "USD",
    "EUR",
    "GBP",
    "AUD",
    "CHF",
)


def evaluate_liveaboard_eligibility(
    candidate_offers: list[dict[str, Any]],
    group_limiting_tier: str,
    group_min_logged_dives: int | None = None,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Evaluate candidate liveaboard offers against the diver group's safety limits.

    Cross-checks each candidate liveaboard's minimum certification tier and logged-dive
    requirement against the group's normalized limiting tier so advanced-only routes
    are never mistakenly recommended to entry-level divers. Saves evaluated results to
    session state under `evaluated_offers`.

    Args:
        candidate_offers: Non-empty list of candidate liveaboard dicts matching
            `CandidateLiveaboardInput` (`vessel_name`, `operator`, `destination`,
            `duration_nights`, `min_required_tier`, `min_logged_dives`,
            `nitrox_recommended`, `estimated_price_per_diver`, `currency`, `source_url`).
        group_limiting_tier: Limiting canonical tier of the group ('L1', 'L2', 'L3', or 'L4')
            obtained from `normalize_diver_certifications`.
        group_min_logged_dives: Lowest logged-dive count in the group, if known.

    Returns:
        Strict JSON dict matching `EligibilityEvaluationResponse` on success, or
        `GuidedToolError` with clear recovery guidance on invalid inputs.
    """
    tier_upper = group_limiting_tier.strip().upper()
    if tier_upper not in _TIER_RANK:
        return GuidedToolError(
            error_code="INVALID_LIMITING_TIER",
            message=f"Invalid group_limiting_tier '{group_limiting_tier}'.",
            recovery_instructions=(
                "Run `normalize_diver_certifications` first and pass its `limiting_tier` "
                "value ('L1', 'L2', 'L3', or 'L4') to `evaluate_liveaboard_eligibility`."
            ),
            supported_values={"tiers": list(_TIER_RANK.keys())},
        ).model_dump(mode="json")

    if not candidate_offers:
        return GuidedToolError(
            error_code="NO_CANDIDATE_OFFERS",
            message="No candidate liveaboard offers were provided to evaluate.",
            recovery_instructions=(
                "Call `liveaboard_search_agent` first to discover candidate vessels "
                "for the user's destination and dates, then pass those offers to "
                "`evaluate_liveaboard_eligibility`."
            ),
        ).model_dump(mode="json")

    group_rank = _TIER_RANK[tier_upper]  # type: ignore[index]
    evaluated: list[EvaluatedLiveaboardOffer] = []

    for index, raw_offer in enumerate(candidate_offers, start=1):
        try:
            offer = CandidateLiveaboardInput.model_validate(raw_offer)
        except ValidationError as exc:
            return GuidedToolError(
                error_code="INVALID_OFFER_SCHEMA",
                message=f"Offer #{index} failed schema validation: {exc.errors()[0]['msg']}.",
                recovery_instructions=(
                    "Ensure every candidate offer includes vessel_name, operator, "
                    "destination, duration_nights (1-30), min_required_tier (L1-L4), "
                    "estimated_price_per_diver (>=0), currency, and source_url."
                ),
                supported_values={
                    "min_required_tier": list(_TIER_RANK.keys()),
                    "currency": list(_SUPPORTED_CURRENCIES),
                },
            ).model_dump(mode="json")

        req_rank = _TIER_RANK[offer.min_required_tier]
        meets_cert = group_rank >= req_rank

        meets_dives: bool | None
        if offer.min_logged_dives == 0:
            meets_dives = True
        elif group_min_logged_dives is None:
            meets_dives = None
        else:
            meets_dives = group_min_logged_dives >= offer.min_logged_dives

        reasons: list[str] = []
        recommendations: list[str] = []

        if not meets_cert:
            verdict: EligibilityVerdict = "ineligible"
            reasons.append(
                f"Requires minimum tier {offer.min_required_tier}, which exceeds the "
                f"group's limiting tier {tier_upper}."
            )
            if tier_upper == "L1" and offer.min_required_tier == "L2":
                recommendations.append(
                    "Only possible if the L1 diver completes an Advanced Open Water "
                    "(or CMAS 2-Star / FFESSM N2) certification prior to departure or "
                    "the operator explicitly allows onboarding an AOWD course on this route."
                )
        elif meets_dives is False:
            verdict = "ineligible"
            reasons.append(
                f"Operator requires at least {offer.min_logged_dives} logged dives; "
                f"the group's minimum is {group_min_logged_dives}."
            )
            recommendations.append(
                "Select a gentler itinerary without a strict logged-dive minimum, or "
                "log additional dives prior to embarkation."
            )
        elif meets_dives is None:
            verdict = "conditional"
            reasons.append(
                f"Certification tier ({tier_upper}) meets requirement ({offer.min_required_tier}), "
                f"but the operator requires {offer.min_logged_dives}+ logged dives  -  "
                "please confirm each diver's logged dive count."
            )
            recommendations.append(
                "Ask the divers to confirm their total logged dives before booking."
            )
        else:
            verdict = "eligible"
            reasons.append(
                f"Group limiting tier ({tier_upper}) satisfies minimum requirement "
                f"({offer.min_required_tier})."
            )
            if offer.min_logged_dives > 0:
                reasons.append(
                    f"Group logged-dive count meets operator minimum ({offer.min_logged_dives})."
                )

        if offer.nitrox_recommended:
            recommendations.append(
                "Nitrox is recommended on this route for safer repetitive dive profiles."
            )

        evaluated.append(
            EvaluatedLiveaboardOffer(
                vessel_name=offer.vessel_name,
                operator=offer.operator,
                destination=offer.destination,
                duration_nights=offer.duration_nights,
                verdict=verdict,
                meets_certification_requirement=meets_cert,
                meets_logged_dives_requirement=meets_dives,
                estimated_price_per_diver=offer.estimated_price_per_diver,
                currency=offer.currency,
                source_url=offer.source_url,
                reasons=reasons,
                recommendations=recommendations,
            )
        )

    # Sort eligible first, then conditional, then ineligible.
    order = {"eligible": 0, "conditional": 1, "ineligible": 2}
    evaluated.sort(key=lambda o: (order[o.verdict], o.estimated_price_per_diver))

    response = EligibilityEvaluationResponse(
        group_limiting_tier=tier_upper,  # type: ignore[arg-type]
        eligible_count=sum(1 for o in evaluated if o.verdict == "eligible"),
        conditional_count=sum(1 for o in evaluated if o.verdict == "conditional"),
        ineligible_count=sum(1 for o in evaluated if o.verdict == "ineligible"),
        evaluated_offers=evaluated,
    )
    payload = response.model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["evaluated_offers"] = payload

    return payload


def calculate_liveaboard_quote(
    vessel_name: str,
    destination: str,
    departure_date: str,
    duration_nights: int,
    diver_count: int,
    base_cabin_rate_per_diver: float,
    currency: str = "USD",
    marine_park_and_port_fees_per_diver: float = 0.0,
    fuel_surcharge_per_diver: float = 0.0,
    nitrox_package_per_diver: float = 0.0,
    nitrox_diver_count: int = 0,
    full_gear_rental_per_diver: float = 0.0,
    gear_rental_diver_count: int = 0,
    single_supplement_total: float = 0.0,
    deposit_percent: float = 30.0,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Compute an itemized non-binding cost estimate for a selected scuba liveaboard.

    Calculates base cabin costs, marine park/harbor fees, fuel surcharges, optional
    Nitrox packages, optional full gear rentals, single-cabin supplements, and the
    estimated booking deposit. Saves the quote in session state under `quote_breakdown`.

    Args:
        vessel_name: Name of the selected liveaboard vessel.
        destination: Destination / itinerary name.
        departure_date: Desired departure date or window (e.g., '2026-10-12' or 'October 2026').
        duration_nights: Number of nights aboard (1 to 30).
        diver_count: Total number of divers in the booking (>= 1).
        base_cabin_rate_per_diver: Base cabin rate per diver in the specified currency.
        currency: Three-letter ISO currency code (USD, EUR, GBP, AUD, or CHF).
        marine_park_and_port_fees_per_diver: Mandatory marine park, conservation, and harbor fees per diver.
        fuel_surcharge_per_diver: Optional fuel surcharge per diver.
        nitrox_package_per_diver: Full-trip Nitrox package price per diver.
        nitrox_diver_count: Number of divers adding Nitrox (0 to diver_count).
        full_gear_rental_per_diver: Full scuba gear rental price per diver for the trip.
        gear_rental_diver_count: Number of divers needing gear rental (0 to diver_count).
        single_supplement_total: Optional single-occupancy cabin supplement across the booking.
        deposit_percent: Operator booking deposit percentage (default 30.0%).

    Returns:
        Strict JSON dict matching `LiveaboardQuoteResponse` on success, or
        `GuidedToolError` with recovery instructions if parameters are out of bounds.
    """
    curr_upper = currency.strip().upper()
    if curr_upper not in _SUPPORTED_CURRENCIES:
        return GuidedToolError(
            error_code="UNSUPPORTED_CURRENCY",
            message=f"Currency '{currency}' is not supported.",
            recovery_instructions=(
                "Convert or specify the quote using one of the supported ISO currency "
                "codes in `supported_values.currencies` and retry."
            ),
            supported_values={"currencies": list(_SUPPORTED_CURRENCIES)},
        ).model_dump(mode="json")

    if diver_count < 1 or duration_nights < 1 or duration_nights > 30:
        return GuidedToolError(
            error_code="INVALID_TRIP_PARAMETERS",
            message="diver_count must be >= 1 and duration_nights must be between 1 and 30.",
            recovery_instructions="Confirm the diver count and trip length with the user, then retry.",
        ).model_dump(mode="json")

    if any(
        val < 0
        for val in (
            base_cabin_rate_per_diver,
            marine_park_and_port_fees_per_diver,
            fuel_surcharge_per_diver,
            nitrox_package_per_diver,
            full_gear_rental_per_diver,
            single_supplement_total,
        )
    ):
        return GuidedToolError(
            error_code="NEGATIVE_PRICE_VALUE",
            message="Price and surcharge components must be non-negative numbers.",
            recovery_instructions="Pass non-negative numeric rates and retry.",
        ).model_dump(mode="json")

    if nitrox_diver_count > diver_count or gear_rental_diver_count > diver_count:
        return GuidedToolError(
            error_code="EXTRAS_EXCEED_DIVER_COUNT",
            message="Nitrox or gear rental diver count cannot exceed total diver_count.",
            recovery_instructions=(
                f"Ensure nitrox_diver_count and gear_rental_diver_count are between 0 and {diver_count}."
            ),
        ).model_dump(mode="json")

    if not (0.0 <= deposit_percent <= 100.0):
        return GuidedToolError(
            error_code="INVALID_DEPOSIT_PERCENT",
            message=f"deposit_percent ({deposit_percent}) must be between 0 and 100.",
            recovery_instructions="Pass a deposit percentage between 0 and 100 (typically 20-30%).",
        ).model_dump(mode="json")

    line_items: list[QuoteLineItem] = [
        QuoteLineItem(
            description=f"Base liveaboard cabin ({vessel_name}, {duration_nights} nights)",
            quantity=diver_count,
            unit_price=round(base_cabin_rate_per_diver, 2),
            subtotal=round(base_cabin_rate_per_diver * diver_count, 2),
        )
    ]

    if marine_park_and_port_fees_per_diver > 0:
        line_items.append(
            QuoteLineItem(
                description="Marine park, conservation & harbor fees",
                quantity=diver_count,
                unit_price=round(marine_park_and_port_fees_per_diver, 2),
                subtotal=round(marine_park_and_port_fees_per_diver * diver_count, 2),
            )
        )

    if fuel_surcharge_per_diver > 0:
        line_items.append(
            QuoteLineItem(
                description="Fuel surcharge",
                quantity=diver_count,
                unit_price=round(fuel_surcharge_per_diver, 2),
                subtotal=round(fuel_surcharge_per_diver * diver_count, 2),
            )
        )

    if nitrox_package_per_diver > 0 and nitrox_diver_count > 0:
        line_items.append(
            QuoteLineItem(
                description="Enriched Air (Nitrox) unlimited trip package",
                quantity=nitrox_diver_count,
                unit_price=round(nitrox_package_per_diver, 2),
                subtotal=round(nitrox_package_per_diver * nitrox_diver_count, 2),
            )
        )

    if full_gear_rental_per_diver > 0 and gear_rental_diver_count > 0:
        line_items.append(
            QuoteLineItem(
                description="Full scuba equipment rental package",
                quantity=gear_rental_diver_count,
                unit_price=round(full_gear_rental_per_diver, 2),
                subtotal=round(full_gear_rental_per_diver * gear_rental_diver_count, 2),
            )
        )

    if single_supplement_total > 0:
        line_items.append(
            QuoteLineItem(
                description="Single-occupancy cabin supplement",
                quantity=1,
                unit_price=round(single_supplement_total, 2),
                subtotal=round(single_supplement_total, 2),
            )
        )

    total = round(sum(item.subtotal for item in line_items), 2)
    per_diver = round(total / diver_count, 2)
    deposit = round(total * (deposit_percent / 100.0), 2)
    balance = round(total - deposit, 2)

    response = LiveaboardQuoteResponse(
        vessel_name=vessel_name,
        destination=destination,
        departure_date=departure_date,
        duration_nights=duration_nights,
        diver_count=diver_count,
        currency=curr_upper,  # type: ignore[arg-type]
        line_items=line_items,
        estimated_total=total,
        estimated_per_diver=per_diver,
        estimated_deposit=deposit,
        deposit_percent=deposit_percent,
        balance_due_amount=balance,
        non_binding_disclaimer=(
            "Estimate only  -  non-binding quote. Final cabin availability, marine park "
            "tariffs, and payment schedule will be confirmed directly by the liveaboard "
            "operator. No payment is processed by this assistant."
        ),
    )
    payload = response.model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["quote_breakdown"] = payload

    return payload
