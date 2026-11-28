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

"""PII redaction and payment-credential detection pipeline.

Scrubs sensitive data before structured JSON logging, OpenTelemetry attributes,
and asynchronous Memory Bank persistence. Supports Google Cloud Sensitive Data
Protection (Cloud DLP) when `ENABLE_CLOUD_DLP=true` with a deterministic regex
scrubber always applied as defense-in-depth and offline fallback.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

_STD_LOGGER = logging.getLogger(__name__)

# Ordered from most specific/highest sensitivity to general identifiers.
_PAYMENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "CREDIT_CARD",
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
    ),
    (
        "CVV",
        re.compile(r"(?i)\b(?:cvv|cvc|security\s*code)\s*[:=#-]?\s*\d{3,4}\b"),
    ),
    (
        "IBAN",
        re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"),
    ),
]

_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    *_PAYMENT_PATTERNS,
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "PASSPORT_NUMBER",
        re.compile(
            r"(?i)\b(?:passport(?:\s*(?:no|num|number|#))?\s*[:=#-]?\s*[A-Z0-9]{6,12})\b"
        ),
    ),
    (
        "PHONE_NUMBER",
        re.compile(
            r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?)\d{3,4}[\s.-]?\d{3,4}(?!\w)"
        ),
    ),
]

_DLP_INFO_TYPES: tuple[str, ...] = (
    "CREDIT_CARD_NUMBER",
    "IBAN_CODE",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PASSPORT",
    "PERSON_NAME",
)


def _passes_luhn(digits_only: str) -> bool:
    """Validate candidate card numbers with Luhn check to avoid false positives."""
    if not digits_only.isdigit() or not (13 <= len(digits_only) <= 19):
        return False
    total = 0
    reverse_digits = digits_only[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def detect_payment_credentials(text: str) -> list[str]:
    """Detect forbidden payment credentials (card numbers, CVV, IBAN) in text.

    Args:
        text: Untrusted user message or tool input string.

    Returns:
        Sorted list of matched payment credential category labels (empty if clean).
    """
    if not text:
        return []
    matched: set[str] = set()
    for label, pattern in _PAYMENT_PATTERNS:
        for match in pattern.finditer(text):
            raw = match.group(0)
            if label == "CREDIT_CARD":
                digits = re.sub(r"\D", "", raw)
                if _passes_luhn(digits):
                    matched.add(label)
            else:
                matched.add(label)
    return sorted(matched)


def mask_email_for_display(email: str) -> str:
    """Return a partially masked email safe for confirmation displays and logs."""
    if "@" not in email:
        return "[REDACTED_EMAIL]"
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = "*" * len(local)
    else:
        masked_local = f"{local[0]}***{local[-1]}"
    return f"{masked_local}@{domain}"


class PiiRedactor:
    """Active PII scrubber backed by optional Google Cloud DLP + deterministic regex."""

    def __init__(
        self,
        *,
        use_cloud_dlp: bool | None = None,
        project_id: str | None = None,
        dlp_client: Any | None = None,
    ) -> None:
        env_flag = os.getenv("ENABLE_CLOUD_DLP", "false").lower() in (
            "1",
            "true",
            "yes",
        )
        self._use_cloud_dlp = env_flag if use_cloud_dlp is None else use_cloud_dlp
        self._project_id = project_id or os.getenv("GOOGLE_CLOUD_PROJECT")
        self._dlp_client = dlp_client

    def _get_dlp_client(self) -> Any | None:
        if not self._use_cloud_dlp or not self._project_id:
            return None
        if self._dlp_client is None:
            try:
                from google.cloud import dlp_v2

                self._dlp_client = dlp_v2.DlpServiceClient()
            except Exception as exc:  # pragma: no cover - optional cloud client
                _STD_LOGGER.warning(
                    "Cloud DLP client init failed; falling back to regex: %s", exc
                )
                self._use_cloud_dlp = False
                return None
        return self._dlp_client

    def _redact_with_dlp(self, text: str) -> str:
        client = self._get_dlp_client()
        if client is None:
            return text
        try:
            parent = f"projects/{self._project_id}/locations/global"
            inspect_config = {
                "info_types": [{"name": t} for t in _DLP_INFO_TYPES],
            }
            deidentify_config = {
                "info_type_transformations": {
                    "transformations": [
                        {
                            "primitive_transformation": {
                                "replace_with_info_type_config": {}
                            }
                        }
                    ]
                }
            }
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": deidentify_config,
                    "inspect_config": inspect_config,
                    "item": {"value": text},
                }
            )
            return str(response.item.value)
        except Exception as exc:  # pragma: no cover - network/quota fallback
            _STD_LOGGER.warning(
                "Cloud DLP deidentify failed; using regex fallback: %s", exc
            )
            return text

    @staticmethod
    def _redact_with_regex(text: str) -> str:
        scrubbed = text
        for label, pattern in _PII_PATTERNS:
            if label == "CREDIT_CARD":

                def _cc_replace(m: re.Match[str]) -> str:
                    digits = re.sub(r"\D", "", m.group(0))
                    return (
                        "[REDACTED_CREDIT_CARD]" if _passes_luhn(digits) else m.group(0)
                    )

                scrubbed = pattern.sub(_cc_replace, scrubbed)
            else:
                scrubbed = pattern.sub(f"[REDACTED_{label}]", scrubbed)
        return scrubbed

    def redact_text(self, text: str) -> str:
        """Scrub PII from a string via Cloud DLP (when enabled) + regex defense-in-depth."""
        if not text:
            return text
        after_dlp = self._redact_with_dlp(text)
        return self._redact_with_regex(after_dlp)

    def redact_data(self, payload: Any) -> Any:
        """Recursively scrub PII from nested dicts, lists, tuples, and strings."""
        if isinstance(payload, str):
            return self.redact_text(payload)
        if isinstance(payload, dict):
            redacted_dict: dict[str, Any] = {}
            for key, value in payload.items():
                key_lower = str(key).lower()
                if (
                    any(
                        sensitive in key_lower
                        for sensitive in (
                            "email",
                            "phone",
                            "passport",
                            "card",
                            "cvv",
                            "iban",
                            "secret",
                            "token",
                            "api_key",
                        )
                    )
                    and isinstance(value, str)
                    and value
                ):
                    if "confirmation_token" in key_lower:
                        redacted_dict[key] = value
                    else:
                        redacted_dict[key] = "[REDACTED_SENSITIVE_FIELD]"
                else:
                    redacted_dict[key] = self.redact_data(value)
            return redacted_dict
        if isinstance(payload, list):
            return [self.redact_data(item) for item in payload]
        if isinstance(payload, tuple):
            return tuple(self.redact_data(item) for item in payload)
        return payload


_DEFAULT_REDACTOR = PiiRedactor()


def redact_text(text: str) -> str:
    """Scrub PII from plain text using the default PiiRedactor."""
    return _DEFAULT_REDACTOR.redact_text(text)


def redact_data(payload: Any) -> Any:
    """Recursively scrub PII from structured data using the default PiiRedactor."""
    return _DEFAULT_REDACTOR.redact_data(payload)
