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

"""Unit tests for scuba certification equivalency, eligibility, and quote tools."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.tools.certifications import normalize_diver_certifications
from app.tools.eligibility import (
    calculate_liveaboard_quote,
    evaluate_liveaboard_eligibility,
)


def _fake_tool_context() -> SimpleNamespace:
    return SimpleNamespace(state={})


@pytest.mark.parametrize(
    ("org", "level", "expected_tier", "expected_rank"),
    [
        ("PADI", "Open Water", "L1", 1),
        ("PADI", "Advanced Open Water", "L2", 2),
        ("PADI", "Rescue Diver", "L3", 3),
        ("PADI", "Divemaster", "L4", 4),
        ("SSI", "Open Water Diver", "L1", 1),
        ("SSI", "Advanced Adventurer", "L2", 2),
        ("SSI", "Stress & Rescue", "L3", 3),
        ("SSI", "Dive Guide", "L4", 4),
        ("CMAS", "1-Star", "L1", 1),
        ("CMAS", "2*", "L2", 2),
        ("CMAS", "3-Star", "L4", 4),
        ("FFESSM", "Niveau 1", "L1", 1),
        ("FFESSM", "N2 PA20", "L2", 2),
        ("FFESSM", "Niveau 3 PA60", "L3", 3),
        ("FFESSM", "Niveau 4 Guide de Palanquée", "L4", 4),
        ("ACUC", "Open Water", "L1", 1),
        ("ACUC", "Advanced Diver", "L2", 2),
        ("ACUC", "Rescue Diver", "L3", 3),
        ("ACUC", "Divemaster", "L4", 4),
    ],
)
def test_normalize_all_five_agencies(
    org: str, level: str, expected_tier: str, expected_rank: int
) -> None:
    ctx = _fake_tool_context()
    result = normalize_diver_certifications(
        divers=[
            {
                "diver_label": "Diver 1",
                "organization": org,
                "certification_level": level,
                "logged_dives": 40,
            }
        ],
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert result["status"] == "success"
    assert result["limiting_tier"] == expected_tier
    assert result["limiting_tier_rank"] == expected_rank
    assert ctx.state["normalized_certifications"]["limiting_tier"] == expected_tier


def test_mixed_level_group_uses_limiting_diver() -> None:
    result = normalize_diver_certifications(
        divers=[
            {
                "diver_label": "Claire",
                "organization": "FFESSM",
                "certification_level": "Niveau 1 (PE20)",
                "logged_dives": 12,
            },
            {
                "diver_label": "Marc",
                "organization": "CMAS",
                "certification_level": "3-Star + Nitrox",
                "logged_dives": 250,
            },
        ]
    )
    assert result["status"] == "success"
    assert result["diver_count"] == 2
    assert result["limiting_tier"] == "L1"
    assert result["group_min_logged_dives"] == 12
    assert result["divers"][1]["nitrox_certified"] is True
    assert any("Mixed-level group" in adv for adv in result["advisories"])
    assert any("FFESSM/CMAS" in adv for adv in result["advisories"])


def test_guided_error_on_unsupported_organization() -> None:
    result = normalize_diver_certifications(
        divers=[
            {
                "diver_label": "Diver 1",
                "organization": "UNKNOWN_ORG",
                "certification_level": "Mega Diver",
            }
        ]
    )
    assert result["status"] == "error"
    assert result["error_code"] == "UNSUPPORTED_ORGANIZATION"
    assert "PADI" in result["recovery_instructions"]
    assert set(result["supported_values"]["organizations"]) == {
        "PADI",
        "SSI",
        "CMAS",
        "FFESSM",
        "ACUC",
    }


def test_guided_error_on_unrecognized_level() -> None:
    result = normalize_diver_certifications(
        divers=[
            {
                "diver_label": "Diver 1",
                "organization": "FFESSM",
                "certification_level": "Super Aqua Astronaut",
            }
        ]
    )
    assert result["status"] == "error"
    assert result["error_code"] == "UNRECOGNIZED_CERTIFICATION_LEVEL"
    assert "FFESSM" in result["recovery_instructions"]


def test_evaluate_liveaboard_eligibility_filters_advanced_routes() -> None:
    ctx = _fake_tool_context()
    offers = [
        {
            "vessel_name": "Brothers Explorer",
            "operator": "Red Sea Fleet",
            "destination": "Brothers, Daedalus & Elphinstone",
            "duration_nights": 7,
            "min_required_tier": "L2",
            "min_logged_dives": 50,
            "nitrox_recommended": True,
            "estimated_price_per_diver": 1450.0,
            "currency": "EUR",
            "source_url": "https://example.com/brothers",
        },
        {
            "vessel_name": "Northern Reef Cruiser",
            "operator": "Red Sea Fleet",
            "destination": "Northern Red Sea Reefs & Wrecks",
            "duration_nights": 7,
            "min_required_tier": "L1",
            "min_logged_dives": 0,
            "nitrox_recommended": True,
            "estimated_price_per_diver": 1250.0,
            "currency": "EUR",
            "source_url": "https://example.com/north",
        },
    ]
    result = evaluate_liveaboard_eligibility(
        candidate_offers=offers,
        group_limiting_tier="L1",
        group_min_logged_dives=15,
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert result["status"] == "success"
    assert result["eligible_count"] == 1
    assert result["ineligible_count"] == 1
    assert result["evaluated_offers"][0]["vessel_name"] == "Northern Reef Cruiser"
    assert result["evaluated_offers"][0]["verdict"] == "eligible"
    assert result["evaluated_offers"][1]["vessel_name"] == "Brothers Explorer"
    assert result["evaluated_offers"][1]["verdict"] == "ineligible"


def test_calculate_liveaboard_quote_itemized_math() -> None:
    ctx = _fake_tool_context()
    quote = calculate_liveaboard_quote(
        vessel_name="Emperor Superior",
        destination="Red Sea North",
        departure_date="2026-10-12",
        duration_nights=7,
        diver_count=2,
        base_cabin_rate_per_diver=1250.0,
        currency="EUR",
        marine_park_and_port_fees_per_diver=120.0,
        nitrox_package_per_diver=70.0,
        nitrox_diver_count=2,
        full_gear_rental_per_diver=150.0,
        gear_rental_diver_count=1,
        deposit_percent=25.0,
        tool_context=ctx,  # type: ignore[arg-type]
    )
    assert quote["status"] == "success"
    # 2*1250 + 2*120 + 2*70 + 1*150 = 2500 + 240 + 140 + 150 = 3030
    assert quote["estimated_total"] == 3030.0
    assert quote["estimated_per_diver"] == 1515.0
    assert quote["estimated_deposit"] == 757.5
    assert quote["balance_due_amount"] == 2272.5
    assert "No payment is processed" in quote["non_binding_disclaimer"]
    assert ctx.state["quote_breakdown"]["estimated_total"] == 3030.0


def test_calculate_liveaboard_quote_guided_error_on_invalid_currency() -> None:
    err = calculate_liveaboard_quote(
        vessel_name="Test Boat",
        destination="Maldives",
        departure_date="2026-11-01",
        duration_nights=7,
        diver_count=2,
        base_cabin_rate_per_diver=2000.0,
        currency="BTC",
    )
    assert err["status"] == "error"
    assert err["error_code"] == "UNSUPPORTED_CURRENCY"
    assert "USD" in err["supported_values"]["currencies"]
