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

"""Observability package: structured JSON logging, OTel tracing, and ADK plugins."""

from app.observability.logging import get_structured_logger, log_structured_event
from app.observability.plugins import ObservabilityPlugin, SafetyAndPiiPlugin
from app.observability.tracing import current_trace_context, get_tracer

__all__ = [
    "ObservabilityPlugin",
    "SafetyAndPiiPlugin",
    "current_trace_context",
    "get_structured_logger",
    "get_tracer",
    "log_structured_event",
]
