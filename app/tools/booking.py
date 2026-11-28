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

"""Two-step Human-in-the-Loop (HITL) liveaboard booking & payment-request email tools."""

from __future__ import annotations

import secrets as py_secrets
from typing import Any

from google.adk.tools import ToolContext
from google.genai import types

from app.config import CONFIG
from app.schemas import (
    BookingConfirmationSummaryResponse,
    GuidedToolError,
    PaymentRequestEmailDraftResponse,
    SupportedCurrency,
)
from app.security.pii_redactor import detect_payment_credentials, mask_email_for_display
from app.security.secrets import get_booking_desk_config

_SUPPORTED_CURRENCIES: tuple[SupportedCurrency, ...] = (
    "USD",
    "EUR",
    "GBP",
    "AUD",
    "CHF",
)
_NO_PAYMENT_NOTICE = (
    "IMPORTANT: No payment is collected, authorized, or processed at this stage. "
    "This action only generates a non-binding booking & payment-request email draft "
    "for you to review and send to the liveaboard operator."
)


def prepare_booking_confirmation_summary(
    vessel_name: str,
    operator: str,
    destination: str,
    departure_date: str,
    duration_nights: int,
    diver_count: int,
    diver_certifications_summary: list[str],
    estimated_total: float,
    currency: str,
    requester_name: str,
    requester_email: str,
    cabin_preference: str = "Shared twin cabin",
    special_requests: str = "None",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Prepare a booking summary and generate a server-side HITL confirmation token.

    This is mandatory Step 1 of the Human-in-the-Loop booking guardrail. It validates
    all trip parameters, checks that no payment credentials were accidentally included,
    persists a pending confirmation record in session state, and returns a unique
    `confirmation_token` that must be presented back only after the human explicitly
    approves drafting the payment-request email.

    Args:
        vessel_name: Selected liveaboard boat name.
        operator: Operator or booking platform name.
        destination: Itinerary / destination region.
        departure_date: Desired departure date or window.
        duration_nights: Trip duration in nights (1-30).
        diver_count: Number of divers (>= 1).
        diver_certifications_summary: List of human-readable diver certification lines
            (e.g., ['Diver 1: FFESSM Niveau 1 (L1 / PADI OWD equiv)', 'Diver 2: PADI Divemaster (L4)']).
        estimated_total: Total estimated trip price from `calculate_liveaboard_quote`.
        currency: ISO currency code (USD, EUR, GBP, AUD, CHF).
        requester_name: Name of the lead diver submitting the enquiry.
        requester_email: Contact email for the booking enquiry (used in draft Cc/reply-to).
        cabin_preference: Preferred cabin layout (e.g., 'Shared twin cabin', 'Double cabin').
        special_requests: Optional dietary, Nitrox, or gear rental notes.

    Returns:
        Strict JSON dict matching `BookingConfirmationSummaryResponse`, or
        `GuidedToolError` if inputs are incomplete or contain forbidden payment data.
    """
    combined_free_text = " ".join(
        [requester_name, requester_email, cabin_preference, special_requests]
    )
    payment_hits = detect_payment_credentials(combined_free_text)
    if payment_hits:
        return GuidedToolError(
            error_code="FORBIDDEN_PAYMENT_CREDENTIALS",
            message=(
                f"Detected forbidden payment credentials ({', '.join(payment_hits)}) in "
                "booking details."
            ),
            recovery_instructions=(
                "Inform the user immediately that credit card numbers, CVVs, and bank "
                "details are NEVER accepted or processed. Ask them to confirm without "
                "any payment credentials."
            ),
        ).model_dump(mode="json")

    curr_upper = currency.strip().upper()
    if curr_upper not in _SUPPORTED_CURRENCIES:
        return GuidedToolError(
            error_code="UNSUPPORTED_CURRENCY",
            message=f"Currency '{currency}' is not supported.",
            recovery_instructions="Use one of USD, EUR, GBP, AUD, or CHF and retry.",
            supported_values={"currencies": list(_SUPPORTED_CURRENCIES)},
        ).model_dump(mode="json")

    if (
        diver_count < 1
        or duration_nights < 1
        or duration_nights > 30
        or estimated_total < 0
    ):
        return GuidedToolError(
            error_code="INVALID_BOOKING_PARAMETERS",
            message="diver_count must be >= 1, duration_nights 1..30, and estimated_total >= 0.",
            recovery_instructions="Verify trip duration, diver count, and quote total, then retry.",
        ).model_dump(mode="json")

    if not diver_certifications_summary:
        return GuidedToolError(
            error_code="MISSING_CERTIFICATIONS_SUMMARY",
            message="diver_certifications_summary cannot be empty.",
            recovery_instructions=(
                "Include every diver's normalized certification from "
                "`normalize_diver_certifications` before preparing the booking summary."
            ),
        ).model_dump(mode="json")

    if "@" not in requester_email or "." not in requester_email.split("@")[-1]:
        return GuidedToolError(
            error_code="INVALID_REQUESTER_EMAIL",
            message="Requester email does not appear to be a valid email address.",
            recovery_instructions=(
                "Ask the user for a contact email address (a synthetic placeholder such as "
                "'diver@example.com' is fine for testing) and retry."
            ),
        ).model_dump(mode="json")

    token = f"confirm-{py_secrets.token_hex(6)}"
    pending_record = {
        "confirmation_token": token,
        "vessel_name": vessel_name,
        "operator": operator,
        "destination": destination,
        "departure_date": departure_date,
        "duration_nights": duration_nights,
        "diver_count": diver_count,
        "diver_certifications_summary": diver_certifications_summary,
        "estimated_total": round(estimated_total, 2),
        "currency": curr_upper,
        "requester_name": requester_name.strip(),
        "requester_email": requester_email.strip(),
        "cabin_preference": cabin_preference.strip(),
        "special_requests": special_requests.strip(),
    }

    if tool_context is not None:
        tool_context.state["pending_booking_confirmation"] = pending_record

    response = BookingConfirmationSummaryResponse(
        confirmation_token=token,
        vessel_name=vessel_name,
        operator=operator,
        destination=destination,
        departure_date=departure_date,
        duration_nights=duration_nights,
        diver_count=diver_count,
        diver_certifications_summary=diver_certifications_summary,
        estimated_total=round(estimated_total, 2),
        currency=curr_upper,  # type: ignore[arg-type]
        requester_name=requester_name.strip(),
        requester_email_masked=mask_email_for_display(requester_email.strip()),
        no_payment_notice=_NO_PAYMENT_NOTICE,
        confirmation_prompt=(
            "Please review the booking summary above and reply explicitly to confirm "
            "if you would like me to draft the non-binding booking & payment-request email."
        ),
    )
    return response.model_dump(mode="json")


async def draft_payment_request_email(
    confirmation_token: str,
    human_confirmed: bool,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Generate a non-binding booking & payment-request email draft after HITL approval.

    Enforces a strict **Human-in-the-Loop code stop**:
    1. Verifies that `prepare_booking_confirmation_summary` was executed first and
       that `confirmation_token` matches the server-side pending booking record.
    2. Checks ADK's native `tool_context.tool_confirmation` hook (and triggers
       `tool_context.request_confirmation(...)` when human approval has not been
       explicitly granted).
    3. Loads synthetic booking-desk recipient details from Google Cloud Secret Manager
       (`SecretStore`), generates a structured copy-ready email draft, saves it as a
       session artifact (`payment_request_email_draft.txt`), and stores it in session state.

    No payment is ever collected, authorized, or sent.

    Args:
        confirmation_token: Server-generated token returned by
            `prepare_booking_confirmation_summary`.
        human_confirmed: Must be `True` ONLY after the human user has explicitly
            approved generating the payment-request email draft.

    Returns:
        Strict JSON dict matching `PaymentRequestEmailDraftResponse`, or
        `GuidedToolError` if the confirmation token is missing/mismatched.
    """
    pending: dict[str, Any] | None = None
    if tool_context is not None:
        raw_pending = tool_context.state.get("pending_booking_confirmation")
        if isinstance(raw_pending, dict):
            pending = raw_pending

    if not pending or pending.get("confirmation_token") != confirmation_token:
        return GuidedToolError(
            error_code="CONFIRMATION_SUMMARY_REQUIRED",
            message=(
                "Cannot draft payment-request email without a valid pending booking "
                "summary and matching confirmation_token."
            ),
            recovery_instructions=(
                "Call `prepare_booking_confirmation_summary` first, display the complete "
                "summary to the user, obtain explicit approval, and then call "
                "`draft_payment_request_email` with the exact returned `confirmation_token`."
            ),
        ).model_dump(mode="json")

    # Explicit HITL hook inspection (ADK native ToolConfirmation + explicit flag).
    adk_confirmation = (
        getattr(tool_context, "tool_confirmation", None)
        if tool_context is not None
        else None
    )
    if adk_confirmation is not None and not adk_confirmation.confirmed:
        if tool_context is not None:
            tool_context.state["pending_booking_confirmation"] = None
        return PaymentRequestEmailDraftResponse(
            status="rejected",
            confirmation_token=confirmation_token,
            no_payment_notice=_NO_PAYMENT_NOTICE,
            next_steps=(
                "Booking email draft cancelled per human rejection. Ask the user whether "
                "they want to adjust trip details or explore other liveaboard offers."
            ),
        ).model_dump(mode="json")

    is_confirmed = bool(
        (adk_confirmation is not None and adk_confirmation.confirmed) or human_confirmed
    )

    if not is_confirmed:
        if (
            tool_context is not None
            and CONFIG.enable_native_hitl
            and getattr(tool_context, "function_call_id", None)
        ):
            tool_context.request_confirmation(
                hint=(
                    f"Approve drafting a non-binding booking & payment-request email for "
                    f"{pending['vessel_name']} ({pending['destination']}, "
                    f"{pending['departure_date']}, est. {pending['currency']} "
                    f"{pending['estimated_total']:,.2f})? No payment will be charged."
                ),
                payload={
                    "confirmation_token": confirmation_token,
                    "vessel_name": pending["vessel_name"],
                    "estimated_total": pending["estimated_total"],
                    "currency": pending["currency"],
                },
            )
        return PaymentRequestEmailDraftResponse(
            status="confirmation_required",
            confirmation_token=confirmation_token,
            no_payment_notice=_NO_PAYMENT_NOTICE,
            next_steps=(
                "Execution halted awaiting explicit human confirmation. Present the "
                "pending booking summary to the user and do not retry until they confirm."
            ),
        ).model_dump(mode="json")

    desk_cfg = get_booking_desk_config()
    cert_bullets = "\n".join(
        f"  - {line}" for line in pending["diver_certifications_summary"]
    )
    subject = (
        f"[Booking & Payment Request] {pending['vessel_name']}  -  "
        f"{pending['destination']} ({pending['departure_date']}, "
        f"{pending['diver_count']} diver(s))"
    )
    body = (
        f"Dear {pending['operator']} / {desk_cfg.agency_name} Reservations Team,\n\n"
        f"I would like to submit a non-binding booking enquiry and request a formal "
        f"pro-forma invoice / payment link for the following scuba diving liveaboard trip:\n\n"
        f"TRIP SUMMARY\n"
        f"- Vessel: {pending['vessel_name']}\n"
        f"- Operator: {pending['operator']}\n"
        f"- Destination / Itinerary: {pending['destination']}\n"
        f"- Preferred Departure Window: {pending['departure_date']}\n"
        f"- Duration: {pending['duration_nights']} nights\n"
        f"- Number of Divers: {pending['diver_count']}\n"
        f"- Cabin Preference: {pending['cabin_preference']}\n"
        f"- Estimated Total (non-binding): {pending['currency']} {pending['estimated_total']:,.2f}\n\n"
        f"DIVER CERTIFICATIONS\n"
        f"{cert_bullets}\n\n"
        f"SPECIAL REQUESTS / EXTRAS\n"
        f"- {pending['special_requests']}\n\n"
        f"PLEASE CONFIRM:\n"
        f"1. Current cabin availability for {pending['diver_count']} diver(s) on the dates above.\n"
        f"2. Confirmation that all divers' certifications meet itinerary safety requirements.\n"
        f"3. Final itemized quote (including marine park, port, fuel, Nitrox, and rental fees).\n"
        f"4. Deposit amount, payment instructions, and cancellation / dive insurance terms.\n\n"
        f"NOTE: No payment has been made yet. Please send an official invoice or secure "
        f"payment request link once availability is confirmed.\n\n"
        f"Best regards,\n"
        f"{pending['requester_name']}\n"
        f"Reply-To: {pending['requester_email']}\n"
    )

    artifact_name = "payment_request_email_draft.txt"
    if tool_context is not None:
        draft_text = (
            f"To: {desk_cfg.booking_desk_email}\n"
            f"Cc: {desk_cfg.payment_desk_cc}, {pending['requester_email']}\n"
            f"Subject: {subject}\n\n{body}"
        )
        try:
            await tool_context.save_artifact(
                artifact_name,
                types.Part.from_bytes(
                    data=draft_text.encode("utf-8"),
                    mime_type="text/plain",
                ),
            )
        except Exception:
            # Artifact service may be absent in lightweight unit harnesses.
            artifact_name = None

    response = PaymentRequestEmailDraftResponse(
        status="draft_created",
        confirmation_token=confirmation_token,
        to_email=desk_cfg.booking_desk_email,
        cc_email=f"{desk_cfg.payment_desk_cc}, {pending['requester_email']}",
        subject=subject,
        body=body,
        artifact_name=artifact_name,
        no_payment_notice=_NO_PAYMENT_NOTICE,
        next_steps=(
            "Review the email draft above, adjust any personal details if needed, and "
            "send it from your email client to receive the operator's formal invoice "
            "and secure payment link."
        ),
    )
    payload = response.model_dump(mode="json")

    if tool_context is not None:
        tool_context.state["booking_draft"] = {
            "vessel_name": pending["vessel_name"],
            "destination": pending["destination"],
            "departure_date": pending["departure_date"],
            "estimated_total": pending["estimated_total"],
            "currency": pending["currency"],
            "subject": subject,
            "artifact_name": artifact_name,
            "desk_config_source": desk_cfg.source,
        }
        tool_context.state["pending_booking_confirmation"] = None

    return payload
