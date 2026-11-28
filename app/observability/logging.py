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

"""Cloud-Logging-compatible structured JSON logger with automatic PII redaction."""

from __future__ import annotations

import datetime
import json
import logging
import os
from typing import Any

from app.observability.tracing import current_trace_context
from app.security.pii_redactor import redact_data, redact_text

_SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "scuba-booking-agent")


class StructuredJsonFormatter(logging.Formatter):
    """Formats every log record as single-line JSON with OTel trace correlation."""

    def format(self, record: logging.LogRecord) -> str:
        trace_id, span_id = current_trace_context()
        project_id = os.getenv("GOOGLE_CLOUD_PROJECT")

        payload: dict[str, Any] = {
            "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            "severity": record.levelname,
            "service": _SERVICE_NAME,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        if trace_id:
            payload["trace_id"] = trace_id
            if project_id:
                payload["logging.googleapis.com/trace"] = (
                    f"projects/{project_id}/traces/{trace_id}"
                )
        if span_id:
            payload["span_id"] = span_id
            payload["logging.googleapis.com/spanId"] = span_id

        structured_fields = getattr(record, "structured_fields", None)
        if isinstance(structured_fields, dict):
            payload.update(redact_data(structured_fields))

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, ensure_ascii=False)


def get_structured_logger(name: str = "scuba_booking_agent") -> logging.Logger:
    """Return a logger configured with `StructuredJsonFormatter`."""
    logger = logging.getLogger(name)
    if not any(
        isinstance(handler.formatter, StructuredJsonFormatter)
        for handler in logger.handlers
    ):
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredJsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
        logger.propagate = False
    return logger


def log_structured_event(
    event_type: str,
    message: str,
    *,
    level: int = logging.INFO,
    logger_name: str = "scuba_booking_agent",
    **fields: Any,
) -> dict[str, Any]:
    """Emit a PII-scrubbed structured JSON log record and return the redacted dict.

    Returning the sanitized record dict allows tests and observability hooks to
    inspect emitted events deterministically without scraping stdout.
    """
    logger = get_structured_logger(logger_name)
    trace_id, span_id = current_trace_context()
    sanitized_fields = redact_data(
        {
            "event_type": event_type,
            "trace_id": trace_id,
            "span_id": span_id,
            **fields,
        }
    )
    sanitized_message = redact_text(message)
    logger.log(
        level,
        sanitized_message,
        extra={"structured_fields": sanitized_fields},
    )
    return {
        "message": sanitized_message,
        **sanitized_fields,
    }
