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

"""Deterministic scuba diving certification equivalency tool (PADI, SSI, CMAS, FFESSM, ACUC)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from google.adk.tools import ToolContext
from pydantic import ValidationError

from app.schemas import (
    CanonicalTier,
    DiverProfileInput,
    GuidedToolError,
    NormalizedDiverProfile,
    NormalizedGroupResponse,
    SupportedAgency,
)


@dataclass(frozen=True)
class CertificationSpec:
    """Canonical diving certification metadata."""

    organization: SupportedAgency
    canonical_name: str
    tier: CanonicalTier
    tier_rank: int
    padi_equivalent: str
    iso_standard: str
    max_depth_meters: int
    autonomous_max_depth_meters: int
    safety_note: str


# Comprehensive equivalency table across PADI, SSI, CMAS, FFESSM, and ACUC.
_CERTIFICATION_SPECS: dict[tuple[SupportedAgency, str], CertificationSpec] = {
    # --- PADI ---
    ("PADI", "open_water"): CertificationSpec(
        organization="PADI",
        canonical_name="PADI Open Water Diver",
        tier="L1",
        tier_rank=1,
        padi_equivalent="PADI Open Water Diver",
        iso_standard="ISO 24801-2 (Autonomous Diver)",
        max_depth_meters=18,
        autonomous_max_depth_meters=18,
        safety_note="Max depth 18 m; not eligible for advanced-only (>18 m / strong current) liveaboard itineraries.",
    ),
    ("PADI", "advanced_open_water"): CertificationSpec(
        organization="PADI",
        canonical_name="PADI Advanced Open Water Diver",
        tier="L2",
        tier_rank=2,
        padi_equivalent="PADI Advanced Open Water Diver",
        iso_standard="ISO 24801-2+ (Advanced Recreational)",
        max_depth_meters=30,
        autonomous_max_depth_meters=30,
        safety_note="Max depth 30 m (40 m with Deep specialty); eligible for most worldwide liveaboards subject to logged-dive minimums.",
    ),
    ("PADI", "rescue_diver"): CertificationSpec(
        organization="PADI",
        canonical_name="PADI Rescue Diver",
        tier="L3",
        tier_rank=3,
        padi_equivalent="PADI Rescue Diver",
        iso_standard="ISO 24801-2+ (Rescue / Stress Management)",
        max_depth_meters=30,
        autonomous_max_depth_meters=30,
        safety_note="Trained in self-rescue and diver rescue; eligible for advanced & remote liveaboard itineraries.",
    ),
    ("PADI", "divemaster"): CertificationSpec(
        organization="PADI",
        canonical_name="PADI Divemaster",
        tier="L4",
        tier_rank=4,
        padi_equivalent="PADI Divemaster",
        iso_standard="ISO 24801-3 (Dive Leader)",
        max_depth_meters=40,
        autonomous_max_depth_meters=40,
        safety_note="Professional Dive Leader rating; meets certification criteria for all recreational liveaboards.",
    ),
    # --- SSI ---
    ("SSI", "open_water"): CertificationSpec(
        organization="SSI",
        canonical_name="SSI Open Water Diver",
        tier="L1",
        tier_rank=1,
        padi_equivalent="PADI Open Water Diver",
        iso_standard="ISO 24801-2 (Autonomous Diver)",
        max_depth_meters=18,
        autonomous_max_depth_meters=18,
        safety_note="Max depth 18 m; suitable for beginner-friendly liveaboard itineraries.",
    ),
    ("SSI", "advanced_open_water"): CertificationSpec(
        organization="SSI",
        canonical_name="SSI Advanced Adventurer / Advanced Open Water",
        tier="L2",
        tier_rank=2,
        padi_equivalent="PADI Advanced Open Water Diver",
        iso_standard="ISO 24801-2+ (Advanced Recreational)",
        max_depth_meters=30,
        autonomous_max_depth_meters=30,
        safety_note="Max depth 30 m; widely recognized as equivalent to PADI AOWD by liveaboard operators.",
    ),
    ("SSI", "rescue_diver"): CertificationSpec(
        organization="SSI",
        canonical_name="SSI Diver Stress & Rescue",
        tier="L3",
        tier_rank=3,
        padi_equivalent="PADI Rescue Diver",
        iso_standard="ISO 24801-2+ (Rescue / Stress Management)",
        max_depth_meters=30,
        autonomous_max_depth_meters=30,
        safety_note="Equivalent to PADI Rescue Diver; eligible for advanced and remote itineraries.",
    ),
    ("SSI", "divemaster"): CertificationSpec(
        organization="SSI",
        canonical_name="SSI Dive Guide / Divemaster",
        tier="L4",
        tier_rank=4,
        padi_equivalent="PADI Divemaster",
        iso_standard="ISO 24801-3 (Dive Leader)",
        max_depth_meters=40,
        autonomous_max_depth_meters=40,
        safety_note="ISO 24801-3 Dive Leader; eligible for all recreational liveaboard routes.",
    ),
    # --- CMAS ---
    ("CMAS", "one_star"): CertificationSpec(
        organization="CMAS",
        canonical_name="CMAS 1-Star Diver (★)",
        tier="L1",
        tier_rank=1,
        padi_equivalent="PADI Open Water Diver",
        iso_standard="ISO 24801-2 (Supervised / Entry Autonomous)",
        max_depth_meters=20,
        autonomous_max_depth_meters=18,
        safety_note="Max depth 20 m (typically guided/accompanied); treat as Open Water (L1) for liveaboard eligibility.",
    ),
    ("CMAS", "two_star"): CertificationSpec(
        organization="CMAS",
        canonical_name="CMAS 2-Star Diver (★★)",
        tier="L2",
        tier_rank=2,
        padi_equivalent="PADI Advanced Open Water Diver",
        iso_standard="ISO 24801-2+ (Autonomous & Deep)",
        max_depth_meters=40,
        autonomous_max_depth_meters=20,
        safety_note="20 m autonomous / 40 m supervised; internationally accepted by liveaboards as PADI AOWD equivalent.",
    ),
    ("CMAS", "three_star"): CertificationSpec(
        organization="CMAS",
        canonical_name="CMAS 3-Star Diver (★★★)",
        tier="L4",
        tier_rank=4,
        padi_equivalent="PADI Divemaster (exceeds Rescue Diver)",
        iso_standard="ISO 24801-3 (Dive Leader)",
        max_depth_meters=40,
        autonomous_max_depth_meters=40,
        safety_note="Experienced autonomous Dive Leader (ISO 24801-3); satisfies both Rescue and Divemaster liveaboard thresholds.",
    ),
    # --- FFESSM ---
    ("FFESSM", "niveau_1"): CertificationSpec(
        organization="FFESSM",
        canonical_name="FFESSM Niveau 1 (PE20)",
        tier="L1",
        tier_rank=1,
        padi_equivalent="PADI Open Water Diver",
        iso_standard="ISO 24801-1/2 (Supervised to 20 m)",
        max_depth_meters=20,
        autonomous_max_depth_meters=0,
        safety_note="PE20 supervised up to 20 m (requires Dive Guide/Instructor supervision; bring CMAS 1-Star dual card abroad).",
    ),
    ("FFESSM", "niveau_2"): CertificationSpec(
        organization="FFESSM",
        canonical_name="FFESSM Niveau 2 (PA20 / PE40)",
        tier="L2",
        tier_rank=2,
        padi_equivalent="PADI Advanced Open Water Diver",
        iso_standard="ISO 24801-2+ (PA20 Autonomous / PE40 Guided)",
        max_depth_meters=40,
        autonomous_max_depth_meters=20,
        safety_note="Autonomous to 20 m, guided to 40 m; dual-certified CMAS 2-Star card is accepted worldwide as AOWD equivalent.",
    ),
    ("FFESSM", "niveau_3"): CertificationSpec(
        organization="FFESSM",
        canonical_name="FFESSM Niveau 3 (PA60)",
        tier="L3",
        tier_rank=3,
        padi_equivalent="PADI Rescue Diver (plus Deep Autonomous)",
        iso_standard="ISO 24801-2+ (Autonomous Deep + Rescue)",
        max_depth_meters=60,
        autonomous_max_depth_meters=60,
        safety_note="Autonomous up to 60 m with rescue training; exceeds AOWD and meets Rescue (L3) requirements (recreational liveaboards cap dives at 30-40 m).",
    ),
    ("FFESSM", "niveau_4"): CertificationSpec(
        organization="FFESSM",
        canonical_name="FFESSM Niveau 4 (Guide de Palanquée)",
        tier="L4",
        tier_rank=4,
        padi_equivalent="PADI Divemaster",
        iso_standard="ISO 24801-3 (Dive Leader)",
        max_depth_meters=40,
        autonomous_max_depth_meters=40,
        safety_note="FFESSM Guide de Palanquée / CMAS 3-Star Dive Leader; eligible for all recreational liveaboard itineraries.",
    ),
    # --- ACUC ---
    ("ACUC", "open_water"): CertificationSpec(
        organization="ACUC",
        canonical_name="ACUC Open Water Diver",
        tier="L1",
        tier_rank=1,
        padi_equivalent="PADI Open Water Diver",
        iso_standard="ISO 24801-2 (Autonomous Diver)",
        max_depth_meters=20,
        autonomous_max_depth_meters=18,
        safety_note="Entry autonomous diver (~18-20 m); suitable for Open Water liveaboard itineraries.",
    ),
    ("ACUC", "advanced_open_water"): CertificationSpec(
        organization="ACUC",
        canonical_name="ACUC Advanced Diver",
        tier="L2",
        tier_rank=2,
        padi_equivalent="PADI Advanced Open Water Diver",
        iso_standard="ISO 24801-2+ (Advanced Recreational)",
        max_depth_meters=30,
        autonomous_max_depth_meters=30,
        safety_note="Equivalent to PADI Advanced Open Water Diver (30 m); eligible for advanced liveaboards subject to logged-dive counts.",
    ),
    ("ACUC", "rescue_diver"): CertificationSpec(
        organization="ACUC",
        canonical_name="ACUC Rescue Diver",
        tier="L3",
        tier_rank=3,
        padi_equivalent="PADI Rescue Diver",
        iso_standard="ISO 24801-2+ (Rescue Diver)",
        max_depth_meters=30,
        autonomous_max_depth_meters=30,
        safety_note="Equivalent to PADI Rescue Diver; eligible for challenging and remote itineraries.",
    ),
    ("ACUC", "divemaster"): CertificationSpec(
        organization="ACUC",
        canonical_name="ACUC Divemaster",
        tier="L4",
        tier_rank=4,
        padi_equivalent="PADI Divemaster",
        iso_standard="ISO 24801-3 (Dive Leader)",
        max_depth_meters=40,
        autonomous_max_depth_meters=40,
        safety_note="ISO 24801-3 Dive Leader; eligible for all recreational liveaboard itineraries.",
    ),
}

_AGENCY_ALIASES: dict[str, SupportedAgency] = {
    "padi": "PADI",
    "ssi": "SSI",
    "scuba schools international": "SSI",
    "cmas": "CMAS",
    "ffessm": "FFESSM",
    "fédération française": "FFESSM",
    "federation francaise": "FFESSM",
    "acuc": "ACUC",
}

_LEVEL_PATTERNS: dict[SupportedAgency, list[tuple[str, str]]] = {
    "PADI": [
        (r"\b(divemaster|dive\s*master|dm|instructor|owsi|msdt|idc)\b", "divemaster"),
        (r"\b(rescue|master\s*scuba)\b", "rescue_diver"),
        (r"\b(advanced|aowd|aow)\b", "advanced_open_water"),
        (r"\b(open\s*water|owd|ow)\b", "open_water"),
    ],
    "SSI": [
        (r"\b(dive\s*guide|divemaster|dive\s*master|dm|instructor)\b", "divemaster"),
        (r"\b(stress|rescue|master\s*diver)\b", "rescue_diver"),
        (r"\b(advanced|aowd|aow|adventurer)\b", "advanced_open_water"),
        (r"\b(open\s*water|owd|ow)\b", "open_water"),
    ],
    "CMAS": [
        (
            r"(3\s*\*|3\s*-?\s*star|three\s*star|★★★|p3|\bcmas\s*3\b|4\s*\*|4\s*-?\s*star|moniteur|instructor|dive\s*leader)",
            "three_star",
        ),
        (r"(2\s*\*|2\s*-?\s*star|two\s*star|★★|p2|\bcmas\s*2\b)", "two_star"),
        (r"(1\s*\*|1\s*-?\s*star|one\s*star|★|p1|\bcmas\s*1\b)", "one_star"),
    ],
    "FFESSM": [
        (
            r"\b(n4|niveau\s*4|level\s*4|guide\s*de\s*palanqu|gp|mf1|mf2|bees|dejeps|initiateur|moniteur)\b",
            "niveau_4",
        ),
        (r"\b(n3|niveau\s*3|level\s*3|pa60|pa40)\b", "niveau_3"),
        (r"\b(n2|niveau\s*2|level\s*2|pa20|pe40)\b", "niveau_2"),
        (r"\b(n1|niveau\s*1|level\s*1|pe20|pa12)\b", "niveau_1"),
    ],
    "ACUC": [
        (r"\b(divemaster|dive\s*master|dm|instructor)\b", "divemaster"),
        (r"\b(rescue)\b", "rescue_diver"),
        (r"\b(advanced|aowd|aow)\b", "advanced_open_water"),
        (r"\b(open\s*water|owd|ow)\b", "open_water"),
    ],
}

_TIER_ITINERARY_GUIDANCE: dict[CanonicalTier, str] = {
    "L1": (
        "Open Water friendly liveaboards (calm reefs, max 18-20 m, optional AOWD upgrade "
        "course onboard  -  e.g., Red Sea North/Classic, Maldives Central Atolls, Thailand Similan "
        "Islands, Bahamas, Belize). Avoid advanced-only deep/current routes."
    ),
    "L2": (
        "Standard & advanced liveaboard itineraries up to 30 m (e.g., Egypt Brothers/Daedalus "
        "if logged-dive minimum is met, Komodo, Raja Ampat, Tubbataha, Maldives Deep South, "
        "Palau, Socorro/Galápagos subject to logged-dive thresholds)."
    ),
    "L3": (
        "Advanced & remote liveaboard itineraries including drift, deep, and pelagic routes "
        "(e.g., Red Sea BDE, Raja Ampat, Komodo, Palau, Socorro, Cocos, Galápagos subject to "
        "operator logged-dive minimums)."
    ),
    "L4": (
        "All recreational liveaboard itineraries worldwide (professional Dive Leader tier), "
        "subject only to destination-specific marine park regulations."
    ),
}

_SUPPORTED_VALUES_GUIDE: dict[str, Any] = {
    "organizations": ["PADI", "SSI", "CMAS", "FFESSM", "ACUC"],
    "levels_by_organization": {
        "PADI": ["Open Water", "Advanced Open Water", "Rescue Diver", "Divemaster"],
        "SSI": [
            "Open Water",
            "Advanced Adventurer / AOWD",
            "Stress & Rescue",
            "Divemaster",
        ],
        "CMAS": ["1-Star (1*)", "2-Star (2*)", "3-Star (3*)"],
        "FFESSM": [
            "Niveau 1 (PE20)",
            "Niveau 2 (PA20/PE40)",
            "Niveau 3 (PA60)",
            "Niveau 4 (Guide de Palanquée)",
        ],
        "ACUC": ["Open Water", "Advanced Diver", "Rescue Diver", "Divemaster"],
    },
}


def _resolve_agency(raw_org: str) -> SupportedAgency | None:
    cleaned = re.sub(r"\s+", " ", raw_org.strip().lower())
    if cleaned in _AGENCY_ALIASES:
        return _AGENCY_ALIASES[cleaned]
    for alias, agency in _AGENCY_ALIASES.items():
        if alias in cleaned:
            return agency
    return None


def _resolve_spec(
    agency: SupportedAgency, raw_level: str
) -> tuple[CertificationSpec | None, bool]:
    """Match a free-text certification level to a canonical spec and Nitrox hint."""
    cleaned = raw_level.strip().lower()
    has_nitrox_hint = bool(
        re.search(r"\b(nitrox|eanx|ean32|enriched\s*air)\b", cleaned)
    )
    for pattern, key in _LEVEL_PATTERNS[agency]:
        if re.search(pattern, cleaned):
            return _CERTIFICATION_SPECS[(agency, key)], has_nitrox_hint
    return None, has_nitrox_hint


def normalize_diver_certifications(
    divers: list[dict[str, Any]],
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Normalize scuba certifications across PADI, SSI, CMAS, FFESSM, and ACUC.

    Converts each diver's certification into a canonical tier (L1-L4), PADI/ISO
    equivalency, max depth rating, and computes the group's **limiting certification**
    for liveaboard safety filtering. Persists the normalized group to session state
    under `normalized_certifications`.

    Args:
        divers: Non-empty list of diver dictionaries. Each item must match
            DiverProfileInput:
            - `diver_label` (str): Short name or label, e.g. 'Diver 1'.
            - `organization` (str): One of PADI, SSI, CMAS, FFESSM, ACUC.
            - `certification_level` (str): Level within that agency (e.g.,
              'Open Water', 'Advanced Open Water', 'Rescue Diver', 'Divemaster',
              '1-Star', '2-Star', '3-Star', 'Niveau 1', 'Niveau 2', 'Niveau 3',
              'Niveau 4').
            - `logged_dives` (int, optional): Number of logged dives.
            - `nitrox_certified` (bool, optional): True if Enriched Air certified.

    Returns:
        Strict JSON dict matching `NormalizedGroupResponse` on success, or
        `GuidedToolError` with actionable recovery instructions if an agency or
        certification level is unrecognized or empty.
    """
    if not divers:
        return GuidedToolError(
            error_code="EMPTY_DIVER_LIST",
            message="At least one diver profile is required to normalize certifications.",
            recovery_instructions=(
                "Ask the user how many divers are traveling and each diver's "
                "certification organization and level, then call "
                "`normalize_diver_certifications` again."
            ),
            supported_values=_SUPPORTED_VALUES_GUIDE,
        ).model_dump(mode="json")

    normalized_profiles: list[NormalizedDiverProfile] = []
    for index, raw_diver in enumerate(divers, start=1):
        try:
            parsed = DiverProfileInput.model_validate(raw_diver)
        except ValidationError as exc:
            return GuidedToolError(
                error_code="INVALID_DIVER_SCHEMA",
                message=f"Diver entry #{index} failed schema validation: {exc.errors()[0]['msg']}.",
                recovery_instructions=(
                    "Re-format each diver object with keys: `diver_label`, `organization`, "
                    "`certification_level`, and optional `logged_dives` (int >= 0) and "
                    "`nitrox_certified` (bool), then retry."
                ),
                supported_values=_SUPPORTED_VALUES_GUIDE,
            ).model_dump(mode="json")

        agency = _resolve_agency(parsed.organization)
        if agency is None:
            return GuidedToolError(
                error_code="UNSUPPORTED_ORGANIZATION",
                message=(
                    f"Certification organization '{parsed.organization}' for "
                    f"{parsed.diver_label} is not in the supported list."
                ),
                recovery_instructions=(
                    "Politely inform the user which five diving agencies are supported "
                    "(PADI, SSI, CMAS, FFESSM, ACUC) and ask them to confirm the "
                    "closest equivalent agency/level (or whether they hold a CMAS/ISO "
                    "dual certification card)."
                ),
                supported_values=_SUPPORTED_VALUES_GUIDE,
            ).model_dump(mode="json")

        spec, nitrox_hint = _resolve_spec(agency, parsed.certification_level)
        if spec is None:
            return GuidedToolError(
                error_code="UNRECOGNIZED_CERTIFICATION_LEVEL",
                message=(
                    f"Could not map certification level '{parsed.certification_level}' "
                    f"under {agency} for {parsed.diver_label}."
                ),
                recovery_instructions=(
                    f"Ask the user to clarify {parsed.diver_label}'s exact {agency} "
                    "certification level using the supported levels listed in "
                    "`supported_values.levels_by_organization`."
                ),
                supported_values=_SUPPORTED_VALUES_GUIDE,
            ).model_dump(mode="json")

        notes = [spec.safety_note]
        if parsed.logged_dives is not None and parsed.logged_dives < 30:
            notes.append(
                f"With {parsed.logged_dives} logged dives, verify operator logged-dive "
                "minimums (many remote/drift liveaboards require 30-50+ logged dives)."
            )

        normalized_profiles.append(
            NormalizedDiverProfile(
                diver_label=parsed.diver_label,
                organization=agency,
                original_level=parsed.certification_level,
                canonical_level_name=spec.canonical_name,
                canonical_tier=spec.tier,
                tier_rank=spec.tier_rank,
                padi_equivalent=spec.padi_equivalent,
                iso_standard=spec.iso_standard,
                max_depth_meters=spec.max_depth_meters,
                autonomous_max_depth_meters=spec.autonomous_max_depth_meters,
                logged_dives=parsed.logged_dives,
                nitrox_certified=parsed.nitrox_certified or nitrox_hint,
                safety_notes=notes,
            )
        )

    limiting = min(normalized_profiles, key=lambda d: d.tier_rank)
    known_logged = [
        d.logged_dives for d in normalized_profiles if d.logged_dives is not None
    ]
    min_logged = min(known_logged) if known_logged else None

    advisories: list[str] = []
    tiers_present = {d.canonical_tier for d in normalized_profiles}
    if len(tiers_present) > 1:
        advisories.append(
            f"Mixed-level group detected ({', '.join(sorted(tiers_present))}): "
            f"liveaboard itinerary eligibility is governed by the limiting diver "
            f"({limiting.diver_label}: {limiting.canonical_level_name}, tier {limiting.canonical_tier})."
        )
    if any(d.organization == "FFESSM" for d in normalized_profiles):
        advisories.append(
            "FFESSM divers traveling internationally should carry their dual-sided "
            "FFESSM/CMAS certification card for seamless international operator recognition."
        )
    if limiting.canonical_tier == "L1":
        advisories.append(
            "Many liveaboards allow L1 (Open Water) divers to complete an Advanced Open Water "
            "upgrade course onboard to unlock deeper sites up to 30 m."
        )
    if not all(d.nitrox_certified for d in normalized_profiles):
        advisories.append(
            "Enriched Air (Nitrox) is highly recommended for repetitive multi-dive liveaboard "
            "schedules (3-4 dives/day) and can often be certified onboard."
        )

    response = NormalizedGroupResponse(
        diver_count=len(normalized_profiles),
        divers=normalized_profiles,
        limiting_tier=limiting.canonical_tier,
        limiting_tier_rank=limiting.tier_rank,
        limiting_padi_equivalent=limiting.padi_equivalent,
        group_max_depth_meters=min(d.max_depth_meters for d in normalized_profiles),
        group_min_logged_dives=min_logged,
        recommended_itinerary_profile=_TIER_ITINERARY_GUIDANCE[limiting.canonical_tier],
        advisories=advisories,
    )
    payload = response.model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["normalized_certifications"] = payload

    return payload
