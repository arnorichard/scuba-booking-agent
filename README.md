# Scuba Diving Liveaboard Holiday Booking Agent (`scuba-booking-agent`)

An enterprise-grade, multi-agent **Scuba Diving Liveaboard Holiday Booking Concierge** built with the **Google Agent Development Kit (ADK)** in Python and scaffolded/deployed with **`agents-cli`** on **Vertex AI Agent Runtime**.

> **Synthetic Demo Notice:** This repository is a self-contained public educational/assessment project using strictly synthetic booking-desk contact metadata (`*.example` addresses). No real payments are ever accepted, processed, or stored.

---

## Problem & Solution

Planning a scuba diving liveaboard holiday for a group of divers is surprisingly error-prone:
- Divers often hold certifications from different organizations (**PADI, SSI, CMAS, FFESSM, ACUC**), each with different depth and autonomy limits (e.g., FFESSM Niveau 1 PE20 vs. CMAS 2-Star vs. PADI Divemaster).
- Liveaboard itineraries enforce strict minimum certification and logged-dive regulations (for example, Red Sea offshore marine parks like Brothers/Daedalus/Elphinstone require Advanced Open Water + 30–50 logged dives).
- Travellers need grounded liveaboard options, itemized cost breakdowns (marine park/harbor fees, Nitrox, gear rental, deposit), and a safe way to initiate a non-binding booking enquiry without exposing payment card credentials to an AI agent.

**DeepBlue Concierge** solves this end-to-end:
1. **Multi-Agency Certification Normalization** — Deterministically maps every diver's certification across PADI, SSI, CMAS, FFESSM, and ACUC to a canonical tier (`L1`–`L4`), PADI/ISO equivalent, depth limit, and the group's **limiting diver level**.
2. **Grounded Liveaboard Web Discovery** — Delegates live web searches to a dedicated Gemini Flash specialist equipped with built-in Google Search grounding, returning cited liveaboard vessels for any specific dive site, country, sea, or ocean.
3. **Dive-Safety Eligibility & Itemized Quotes** — Evaluates candidate vessels against the group's limiting tier and logged dives, and computes non-binding itemized per-diver & total trip quotes.
4. **Human-in-the-Loop (HITL) Booking Email Draft** — Enforces an explicit two-step code stop (booking summary confirmation token + ADK native `ToolConfirmation` hook) before generating a copy-ready non-binding **booking & payment-request email draft**.

---

## Architecture

```mermaid
flowchart TD
    User["Diver / Requester"] --> Plugins["Runner-Wide ADK Plugins<br/>SafetyAndPiiPlugin + ObservabilityPlugin"]
    Plugins --> Coord["concierge_coordinator<br/>(Root LlmAgent — Gemini Pro)"]
    Coord -->|"Deterministic Tools"| CertTools["normalize_diver_certifications<br/>evaluate_liveaboard_eligibility<br/>calculate_liveaboard_quote"]
    Coord -->|"AgentTool (Fast Tier)"| Search["liveaboard_search_agent<br/>(LlmAgent — Gemini Flash + google_search)"]
    Coord -->|"Sub-Agent Handoff (Pro Tier)"| Booking["booking_concierge_agent<br/>(LlmAgent — Gemini Pro)"]
    Booking -->|"Step 1: Pending Token"| Summary["prepare_booking_confirmation_summary"]
    Booking -->|"Step 2: HITL Code Stop"| Draft["draft_payment_request_email<br/>(ToolConfirmation + Secret Manager)"]
    Coord <-->|"PreloadMemoryTool + Async after_agent"| Mem["Persistent Sessions & Vertex AI Memory Bank<br/>(PII-Scrubbed + ScubaTripSummarizer Compaction)"]
    Plugins --> Obs["Structured JSON Logs + OpenTelemetry / Cloud Trace<br/>+ Cloud DLP / Regex PII Redactor"]
```

---

## AgentOps Architecture & Code Evidence

| Category | Capability | Code Location |
|---|---|---|
| **1. Tool & Interface Design** | Comprehensive Tool Docstrings | `app/tools/certifications.py`, `app/tools/eligibility.py`, `app/tools/booking.py` |
| | Descriptive Naming | `normalize_diver_certifications`, `evaluate_liveaboard_eligibility`, `calculate_liveaboard_quote`, `prepare_booking_confirmation_summary`, `draft_payment_request_email` |
| | Explicit JSON Schemas | Strict Pydantic v2 `BaseModel` schemas (`ConfigDict(extra="forbid")`) in `app/schemas.py` |
| | Guided Error Handling | `GuidedToolError` with `error_code`, `recovery_instructions`, and `supported_values` across all tools |
| **2. Context & Memory** | Robust System Instructions | Role constitutions & dive-safety rules in `app/prompts.py` |
| | History Compaction | `EventsCompactionConfig` + `ScubaTripSummarizer` (`app/memory/summarizer.py`) + `ContextCacheConfig` in `app/agent.py` |
| | Persistent Session State | `VertexAiSessionService` / `DatabaseSessionService` + `VertexAiMemoryBankService` (`app/app_utils/services.py`, `app/app_utils/memory_config.py`) |
| | Async Memory Operations | Non-blocking `asyncio.create_task` consolidation with PII scrubbing in `app/memory/async_memory.py` |
| **3. Orchestration & Logic** | Multi-Agent Patterns | Coordinator + isolated `AgentTool` search specialist + `booking_concierge_agent` sub-agent (`app/agent.py`) |
| | Strategic Model Routing | `ModelTier.FAST` (`gemini-3.8-flash`) for grounded web search & compaction; `ModelTier.REASONING` (`gemini-3.1-pro-preview`) for planning & booking (`app/config.py`) |
| | Guardrails & Policy Plugins | Runner-wide `SafetyAndPiiPlugin` (`app/observability/plugins.py`) with session-poisoning defense, payment-card blocking, prompt-injection checks, and optional Cloud Model Armor |
| | Human-in-the-Loop Hooks | `ResumabilityConfig(is_resumable=True)` + two-step `confirmation_token` + ADK `tool_context.request_confirmation()` in `app/tools/booking.py` |
| **4. Observability & Tracing** | Structured JSON Logging | Cloud-Logging-compatible `StructuredJsonFormatter` with trace correlation (`app/observability/logging.py`) |
| | Intent vs. Outcome Capture | `ObservabilityPlugin` logging `turn_intent`/`turn_outcome`, `model_intent`/`model_outcome`, `tool_intent`/`tool_outcome` (`app/observability/plugins.py`) |
| | Distributed Tracing | OpenTelemetry spans across turn → model → tool calls exported to Cloud Trace (`app/observability/tracing.py`) |
| | PII Redaction | `PiiRedactor` with optional Google Cloud DLP + deterministic regex fallback scrubbing logs & async memory (`app/security/pii_redactor.py`) |
| **5. Infrastructure & CI/CD** | Automated Evaluation Suites | Golden `agents-cli eval` datasets & metrics with enforced thresholds (`tests/eval/`) + unit/integration suites (`tests/unit/`, `tests/integration/`) |
| | Infrastructure as Code | Terraform modules for Agent Runtime, IAM, Secret Manager, Cloud DLP, BigQuery telemetry (`deployment/terraform/`) + GitHub Actions CI/CD (`.github/workflows/`) |
| | Secure Secret Management | `SecretStore` Protocol (`SecretManagerStore` + TTL cache) in `app/security/secrets.py` + Terraform `secrets.tf` (zero hardcoded secrets) |

---

## Project Structure

```text
scuba-booking-agent/
├── app/
│   ├── agent.py                     # Multi-agent graph + ADK App (plugins, compaction, caching, resumability)
│   ├── config.py                    # Strategic Flash/Pro model router & runtime config
│   ├── schemas.py                   # Strict Pydantic v2 I/O & GuidedToolError schemas
│   ├── prompts.py                   # System constitutions for coordinator, search, and booking agents
│   ├── fast_api_app.py              # FastAPI server wiring ADK Web, A2A, and Reasoning Engine routes
│   ├── tools/                       # Certification equivalency, eligibility, quote, and HITL booking tools
│   ├── memory/                      # Async PII-scrubbed memory consolidation & ScubaTripSummarizer
│   ├── security/                    # Cloud DLP + regex PiiRedactor & Secret Manager SecretStore
│   ├── observability/               # Structured JSON logger, OTel tracing, SafetyAndPiiPlugin, ObservabilityPlugin
│   └── app_utils/                   # Shared session/memory/artifact services, Memory Bank topics, A2A adapter
├── deployment/terraform/
│   ├── single-project/              # Single-project IaC (Agent Runtime, Secret Manager, DLP, BQ Telemetry)
│   └── cicd/                        # Multi-env Staging/Prod IaC + GitHub WIF
├── .github/workflows/               # PR checks, staging deploy, and production deploy workflows
├── tests/
│   ├── unit/                        # Deterministic tests for 5 dive agencies, quotes, HITL, PII, secrets, plugins
│   ├── integration/                 # End-to-end ADK Runner, SSE, A2A, and Reasoning Engine tests
│   └── eval/                        # Golden datasets, LLM-as-judge & policy metrics, eval_config.yaml
├── agents-cli-manifest.yaml         # Generated by agents-cli v1.16.0
├── GEMINI.md                        # AI coding guide
└── pyproject.toml                   # uv-managed Python dependencies & lint config
```

---

## Quick Start (`agents-cli`)

### Prerequisites
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**: Python dependency manager
- **[agents-cli](https://pypi.org/project/google-agents-cli/)**: `uv tool install google-agents-cli`
- **Google Cloud SDK (`gcloud`)** authenticated with Application Default Credentials (`gcloud auth application-default login`)
- **Terraform** (for infrastructure provisioning)

### 1. Install Dependencies
```bash
agents-cli install
```

### 2. Configure Local Environment
Copy `.env.example` to `.env` and set your GCP project ID (or `GEMINI_API_KEY` for AI Studio):
```bash
cp .env.example .env
```

### 3. Run Locally (CLI or Interactive Playground)
```bash
# Quick CLI smoke test
agents-cli run "We are 2 divers (FFESSM Niveau 1 with 15 dives, PADI Divemaster with 300 dives) looking for a 7-night Red Sea liveaboard in October 2026."

# Interactive web playground (with HITL confirmation UI)
agents-cli playground
```

### 4. Run Unit, Integration, Lint & Automated Evaluations
```bash
# Deterministic unit tests (all 5 dive agencies, HITL stops, PII redaction, SecretStore, async memory)
uv run pytest tests/unit -v

# Integration tests (ADK stream, FastAPI /run_sse, A2A JSON-RPC, Reasoning Engine adapter)
uv run pytest tests/integration -v

# Code quality checks
agents-cli lint

# Automated agent evaluation suite against golden dataset + thresholds
agents-cli eval run
```

### 5. Provision Infrastructure & Deploy to Vertex AI Agent Runtime
```bash
gcloud config set project <your-project-id>

# Provision Agent Runtime, Secret Manager secret, IAM, Cloud DLP & BigQuery Telemetry via Terraform
agents-cli infra single-project

# Deploy agent code & A2A card to Vertex AI Agent Runtime
agents-cli deploy
```

For full multi-environment GitHub Actions CI/CD setup, run:
```bash
agents-cli infra cicd
```
