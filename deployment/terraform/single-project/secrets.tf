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

# Secret Manager secret storing booking-desk routing metadata (synthetic demo
# defaults provisioned on initial apply; rotate out-of-band without drift).
resource "google_secret_manager_secret" "booking_desk_config" {
  project   = var.project_id
  secret_id = "scuba-booking-desk-config"

  replication {
    auto {}
  }

  depends_on = [google_project_service.services]
}

resource "google_secret_manager_secret_version" "booking_desk_config_initial" {
  secret = google_secret_manager_secret.booking_desk_config.id
  secret_data = jsonencode({
    agency_name        = "DeepBlue Liveaboard Concierge (Synthetic Demo)"
    booking_desk_email = "bookings@deepblue-demo.example"
    payment_desk_cc    = "finance-requests@deepblue-demo.example"
  })

  lifecycle {
    ignore_changes = [secret_data]
  }
}

# Least-privilege Secret Manager access for the Agent Runtime Agent Identity.
resource "google_secret_manager_secret_iam_member" "agent_identity_secret_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.booking_desk_config.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "principal://${google_vertex_ai_reasoning_engine.app.spec[0].effective_identity}"
}

# Grant Cloud DLP access for active PII redaction in logging & memory pipelines.
resource "google_project_iam_member" "agent_identity_dlp_user" {
  project    = var.project_id
  role       = "roles/dlp.user"
  member     = "principal://${google_vertex_ai_reasoning_engine.app.spec[0].effective_identity}"
  depends_on = [google_project_service.services]
}
