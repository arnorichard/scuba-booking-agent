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

"""Secret management abstraction backed by Google Cloud Secret Manager.

Adapted from the `long-horizon-harness` SecretStore pattern:
- Never hardcodes credentials or agency secrets in source code.
- Uses Google Cloud Secret Manager with an in-memory TTL cache in GCP.
- Degrades cleanly to environment variables / synthetic non-secret defaults in
  local development and CI tests (`SCUBA_SECRET_BACKEND=env`).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


@runtime_checkable
class SecretStore(Protocol):
    """Protocol for retrieving runtime secrets without leaking them to prompts."""

    def get_secret(self, secret_id: str, default: str | None = None) -> str | None: ...


class EnvSecretStore:
    """Local development / CI secret provider backed by environment variables."""

    def __init__(self, overrides: dict[str, str] | None = None) -> None:
        self._overrides = dict(overrides or {})

    def get_secret(self, secret_id: str, default: str | None = None) -> str | None:
        if secret_id in self._overrides:
            return self._overrides[secret_id]
        env_key = secret_id.upper().replace("-", "_")
        return os.environ.get(env_key, default)


class SecretManagerStore:
    """Google Cloud Secret Manager client with short TTL cache and safe fallback."""

    def __init__(
        self,
        *,
        project_id: str,
        client: Any | None = None,
        ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        fallback: SecretStore | None = None,
    ) -> None:
        self._project_id = project_id
        self._client = client
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._fallback = fallback or EnvSecretStore()
        self._cache: dict[str, tuple[float, str | None]] = {}

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def get_secret(self, secret_id: str, default: str | None = None) -> str | None:
        now = self._clock()
        cached = self._cache.get(secret_id)
        if cached is not None and cached[0] > now:
            return cached[1] if cached[1] is not None else default

        resource_name = (
            f"projects/{self._project_id}/secrets/{secret_id}/versions/latest"
        )
        try:
            response = self._get_client().access_secret_version(
                request={"name": resource_name}
            )
            value = response.payload.data.decode("utf-8").strip()
            self._cache[secret_id] = (now + self._ttl_seconds, value)
            return value
        except Exception as exc:
            logger.debug(
                "Secret Manager lookup for '%s' fell back to env store: %s",
                secret_id,
                type(exc).__name__,
            )
            fallback_val = self._fallback.get_secret(secret_id, default=default)
            self._cache[secret_id] = (now + 30.0, fallback_val)
            return fallback_val


@dataclass(frozen=True)
class BookingDeskConfig:
    """Synthetic agency booking-desk metadata loaded from Secret Manager."""

    agency_name: str
    booking_desk_email: str
    payment_desk_cc: str
    source: str


_SECRET_STORE_OVERRIDE: SecretStore | None = None


def set_secret_store(store: SecretStore | None) -> None:
    """Override the process-wide SecretStore (used in unit tests)."""
    global _SECRET_STORE_OVERRIDE
    _SECRET_STORE_OVERRIDE = store


def get_secret_store() -> SecretStore:
    """Return the active SecretStore based on environment configuration."""
    if _SECRET_STORE_OVERRIDE is not None:
        return _SECRET_STORE_OVERRIDE

    backend = os.getenv("SCUBA_SECRET_BACKEND", "auto").lower()
    project_id = os.getenv("GOOGLE_CLOUD_PROJECT")
    is_integration_test = os.getenv("INTEGRATION_TEST", "").lower() == "true"

    if backend == "secret_manager" and project_id:
        return SecretManagerStore(project_id=project_id)
    if (
        backend == "auto"
        and project_id
        and not is_integration_test
        and os.getenv("GOOGLE_CLOUD_AGENT_ENGINE_ID")
    ):
        return SecretManagerStore(project_id=project_id)
    return EnvSecretStore()


def get_booking_desk_config(store: SecretStore | None = None) -> BookingDeskConfig:
    """Load synthetic agency booking-desk contact metadata via Secret Manager.

    Reads the JSON secret `scuba-booking-desk-config` (provisioned by Terraform
    in Google Cloud Secret Manager) and falls back cleanly to synthetic example
    addresses in local dev/CI so zero secrets are hardcoded.
    """
    active_store = store or get_secret_store()
    secret_id = os.getenv("BOOKING_DESK_SECRET_ID", "scuba-booking-desk-config")
    raw_secret = active_store.get_secret(secret_id)
    source = (
        "secret_manager"
        if isinstance(active_store, SecretManagerStore)
        else "env_fallback"
    )

    if raw_secret:
        try:
            parsed = json.loads(raw_secret)
            if isinstance(parsed, dict):
                return BookingDeskConfig(
                    agency_name=str(
                        parsed.get(
                            "agency_name",
                            "DeepBlue Liveaboard Concierge (Synthetic Demo)",
                        )
                    ),
                    booking_desk_email=str(
                        parsed.get(
                            "booking_desk_email", "bookings@deepblue-demo.example"
                        )
                    ),
                    payment_desk_cc=str(
                        parsed.get(
                            "payment_desk_cc", "finance-requests@deepblue-demo.example"
                        )
                    ),
                    source=source,
                )
        except json.JSONDecodeError:
            logger.warning(
                "Invalid JSON in secret '%s'; using synthetic defaults.", secret_id
            )

    return BookingDeskConfig(
        agency_name="DeepBlue Liveaboard Concierge (Synthetic Demo)",
        booking_desk_email="bookings@deepblue-demo.example",
        payment_desk_cc="finance-requests@deepblue-demo.example",
        source="synthetic_default",
    )
