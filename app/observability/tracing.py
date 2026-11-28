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

"""OpenTelemetry distributed tracing helpers for end-to-end span linkage."""

from __future__ import annotations

import os
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

_TRACER_INITIALIZED = False


def configure_tracing(service_name: str = "scuba-booking-agent") -> trace.Tracer:
    """Initialize OpenTelemetry TracerProvider (with optional GCP Cloud Trace export)."""
    global _TRACER_INITIALIZED
    if not _TRACER_INITIALIZED:
        current_provider = trace.get_tracer_provider()
        if not isinstance(current_provider, TracerProvider):
            resource = Resource.create(
                {
                    "service.name": os.getenv("OTEL_SERVICE_NAME", service_name),
                    "service.version": os.getenv("COMMIT_SHA", "dev"),
                }
            )
            provider = TracerProvider(resource=resource)
            enable_gcp_trace = (
                os.getenv("GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY", "").lower()
                in ("true", "1")
                and os.getenv("INTEGRATION_TEST", "").lower() != "true"
            )
            if enable_gcp_trace:
                try:
                    from opentelemetry.exporter.cloud_trace import (
                        CloudTraceSpanExporter,
                    )

                    provider.add_span_processor(
                        BatchSpanProcessor(CloudTraceSpanExporter())
                    )
                except Exception:
                    # Keep in-process tracing active even without GCP credentials.
                    pass
            trace.set_tracer_provider(provider)
        _TRACER_INITIALIZED = True
    return trace.get_tracer("scuba_booking_agent")


def get_tracer() -> trace.Tracer:
    """Return the configured OpenTelemetry tracer."""
    return configure_tracing()


def current_trace_context() -> tuple[str | None, str | None]:
    """Return `(trace_id_hex, span_id_hex)` for the active OpenTelemetry span."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        return (f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}")
    return (None, None)


def set_safe_span_attributes(span: Any, attributes: dict[str, Any]) -> None:
    """Attach primitive OpenTelemetry attributes safely to a span."""
    if span is None:
        return
    for key, value in attributes.items():
        if value is None:
            continue
        if isinstance(value, (str, bool, int, float)):
            span.set_attribute(key, value)
        else:
            span.set_attribute(key, str(value))
