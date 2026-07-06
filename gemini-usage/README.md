# gemini-usage

Diagnostic CLI for a Google Cloud project's **Gemini API usage**. It answers two questions:

1. **Tier & limits** — what Gemini API tier is the project on, and what are the per-model
   RPM / TPM / RPD limits? (via the **Cloud Quotas API** on `generativelanguage.googleapis.com`,
   which exposes tier-named metrics such as `generate_content_free_tier_requests`).
2. **Real serving concurrency** — how many concurrent requests can each model actually serve in
   each region before returning `429 RESOURCE_EXHAUSTED`? (a **ramp-to-first-429** probe on the
   **Vertex AI** regional endpoints, e.g. `global` and `us-central1`).

> The tier lives on the Gemini Developer API; regional concurrency is a Vertex AI concept.
> The tool spans both surfaces using the same credentials + project.

The two features are **independent**: each command requires only the permissions it uses, so you
can measure concurrency even without quota-read access. Run `doctor` to see a feature-availability
table of exactly what will work — see [Per-command scope & partial access](#per-command-scope--partial-access-degraded-mode).

---

## Requirements

- Python **3.10+**
- Access to a GCP project with billing, and credentials for it (see **Auth modes**)
- `gcloud` CLI (only needed for the interactive ADC-login fallback)

---

## Install & run

```bash
cd gemini-usage
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"        # installs the package + ruff/pytest

gemini-usage --help            # console entry point
# or, without activating the venv:
.venv/bin/gemini-usage --help
```

Quick start:

```bash
gemini-usage doctor --project my-proj          # verify auth + APIs + permissions
gemini-usage tier   --project my-proj          # tier & per-model quota limits
gemini-usage probe  --project my-proj --models gemini-2.5-flash --regions us-central1 --yes
gemini-usage run    --project my-proj --models gemini-2.5-flash,gemini-2.5-pro   # both
```

---

## Auth modes

Credentials are resolved in this **precedence order**:

| # | Mode | How to select | Notes |
|---|------|---------------|-------|
| 1 | **VM / attached service account** | `--vm-sa` flag or `GEMINI_USAGE_USE_VM_SA=1` | Uses the GCE metadata server (the SA attached to the VM). |
| 2 | **Service-account key file** | `--key-file <path>`, `GEMINI_USAGE_SA_KEY`, or `GOOGLE_APPLICATION_CREDENTIALS` | Tried before ADC when set. |
| 3 | **Application Default Credentials (ADC)** | *(default)* | From `gcloud auth application-default login`. |
| 4 | **Interactive login fallback** | *(automatic)* | If nothing usable is found, the tool offers to run `gcloud auth application-default login`. |

**Auto-fallback to the VM service account:** if ADC is present but **expired/invalid** (a stale
`gcloud auth application-default login`), the tool automatically switches to the VM's attached
service account when running on GCE — so it "just works" on a VM. You can also force it with
`--vm-sa`.

```bash
# On a GCE VM, explicitly use the attached service account:
gemini-usage doctor --project my-proj --vm-sa

# Use a service-account key file:
gemini-usage tier --project my-proj --key-file /path/to/sa-key.json
# equivalently:
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/sa-key.json
gemini-usage tier --project my-proj
```

The auth line printed at the top of every run tells you which identity is in use, e.g.
`Auth: vm_service_account (…-compute@developer.gserviceaccount.com) | project: my-proj`.

---

## Required APIs & permissions

The **`doctor`**/preflight step checks these up front and can auto-enable disabled APIs (with
your consent) when the account holds `serviceusage.services.enable`.

### APIs
| API | Needed for |
|-----|-----------|
| `generativelanguage.googleapis.com` | `tier` |
| `cloudquotas.googleapis.com` | `tier` |
| `aiplatform.googleapis.com` | `probe` |

### IAM permissions (and the roles that grant them)
| Permission | Needed for | Suggested role |
|-----------|-----------|----------------|
| `cloudquotas.quotas.get` | `tier` (read quota/limits) | `roles/cloudquotas.viewer` |
| `aiplatform.endpoints.predict` | `probe` (call models) | `roles/aiplatform.user` |
| `serviceusage.services.enable` | auto-enabling disabled APIs only | `roles/serviceusage.serviceUsageAdmin` |

Grant example:

```bash
SA=my-sa@my-proj.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding my-proj --member="serviceAccount:$SA" --role="roles/cloudquotas.viewer"
gcloud projects add-iam-policy-binding my-proj --member="serviceAccount:$SA" --role="roles/aiplatform.user"
```

> **Note:** the default Compute Engine service account typically has `aiplatform.endpoints.predict`
> (so `probe` works) but **not** `cloudquotas.quotas.get`, so `tier` needs
> `roles/cloudquotas.viewer` added.

### Per-command scope & partial access (degraded mode)

The two features are **decoupled** — each command requires only the capability it uses, so
missing tier permissions never block the concurrency probe:

| Capability | APIs | Permission | Powers |
|-----------|------|-----------|--------|
| **Tier & limits** | `cloudquotas.googleapis.com`, `generativelanguage.googleapis.com` | `cloudquotas.quotas.get` | `tier`, enriches `run` |
| **Concurrency probe** | `aiplatform.googleapis.com` | `aiplatform.endpoints.predict` | `probe`, `run` |

- `probe` only needs the **Concurrency probe** capability — it runs even if you lack
  `cloudquotas.quotas.get` (no `--skip-preflight` needed).
- `tier` only needs the **Tier & limits** capability.
- `run` requires the probe and treats tier as a **bonus**: if quota permissions are missing it
  still reports concurrency and shows the RPM/TPM/RPD columns as `n/a` instead of aborting.
- `doctor` never hard-fails on a single feature — it prints a **feature-availability table**
  showing exactly what will work and what's blocking the rest.

Preflight exits non-zero only when a command's **own** capability is unmet (it then prints just
that capability's required APIs/permissions). Use `--skip-preflight` to bypass the checks
entirely.

---

## Environment variables

Copy `.env.example` to `.env` (auto-loaded) or export in your shell. **CLI flags always override
env vars.** Precedence for every value: **flag > env var > built-in fallback.**

| Variable | Purpose | Default |
|----------|---------|---------|
| `GEMINI_USAGE_PROJECT` / `GOOGLE_CLOUD_PROJECT` | Target project | credentials' quota/metadata project |
| `GEMINI_USAGE_SA_KEY` / `GOOGLE_APPLICATION_CREDENTIALS` | Service-account key file | — |
| `GEMINI_USAGE_USE_VM_SA` | Use the VM's attached SA (`1/true/yes/on`) | `false` |
| `GEMINI_USAGE_MODELS` | Models to probe (comma-separated) | *(required for `probe`/`run`)* |
| `GEMINI_USAGE_REGIONS` | Regions to probe (comma-separated) | `global,us-central1` |
| `GEMINI_USAGE_MAX_CONCURRENCY` | Ramp ceiling | `64` |
| `GEMINI_USAGE_PROMPT` | Probe prompt (keep tiny) | `ping` |
| `GEMINI_USAGE_MAX_OUTPUT_TOKENS` | Output cap per request | `4` |
| `GEMINI_USAGE_TIMEOUT` | Per-request timeout (seconds) | `60` |

---

## Commands

### `doctor` — go/no-go + feature availability
Resolves credentials, runs preflight (APIs + permissions), and prints a **feature-availability
table** so you can see up front what will work. Nothing billable.
```bash
gemini-usage doctor --project my-proj [--vm-sa] [--key-file KEY] [--json]
```
```text
Feature availability
┌────────────────────┬─────────────┬─────────────┬──────────────────────────────────────┐
│ Feature            │ Used by     │ Status      │ Blockers                             │
├────────────────────┼─────────────┼─────────────┼──────────────────────────────────────┤
│ Tier & limits      │ tier, run   │ unavailable │ missing perm: cloudquotas.quotas.get │
│ Concurrency probe  │ probe, run  │ available   │ —                                    │
└────────────────────┴─────────────┴─────────────┴──────────────────────────────────────┘
```
Exit code is `0` if at least one feature is available (`--json` emits the same per-feature data),
and `1` only if none are.

### `tier` — tier & quota limits
```bash
gemini-usage tier --project my-proj [--vm-sa] [--json] [--skip-preflight]
```
Prints the inferred tier and a table of per-model **RPM / TPM / RPD** limits.

### `probe` — concurrency (ramp to first 429)
```bash
gemini-usage probe --project my-proj \
  --models gemini-2.5-flash,gemini-2.5-pro \
  --regions global,us-central1 \
  --max-concurrency 64 --max-output-tokens 4 --timeout 60 \
  --yes            # skip the "this makes billable calls" confirmation
```
For each `(model, region)` it escalates concurrency `1,2,4,8,…` until a `429`, reporting **max
clean concurrency**, the level where throttling began, success/total, and p50/p95 latency.
`--json` emits machine-readable output.

### `run` — tier + probe in one report
```bash
gemini-usage run --project my-proj --models gemini-2.5-flash --regions us-central1 --yes
```
Prints the combined concurrency + per-model quota table, then the tier detail. If quota
permissions are missing it **degrades gracefully**: concurrency is still reported and the
RPM/TPM/RPD columns show `n/a`.

Common flags (all commands): `--project/-p`, `--key-file`, `--vm-sa`, `--json`.
Preflight-bearing commands also accept `--skip-preflight`; `probe`/`run` accept `--yes`.

---

## Pre-deployment checks

`scripts/pre-deploy.sh` is the quality gate — run it before executing/deploying:

```bash
./scripts/pre-deploy.sh
```

It sets up `.venv`, installs dependencies, runs **ruff lint** (fails on issues), applies **ruff
format**, and runs **pytest** (fails on test failures).

---

## Development

```bash
pytest                 # fully mocked — no real API calls, no billing
ruff check . && ruff format .
```

---

## Notes & caveats

- **Tier is inferred** from which tier-named quota metrics carry positive limits. Cross-check
  against the AI Studio console; Google changes tier limits over time (e.g. the Dec 2025
  free-tier cut).
- Some newer/preview models are **global-only** — probing them in a regional endpoint reports
  "model not available in region" for that cell (non-fatal).
- Newer models often use **Dynamic Shared Quota**, so there may be no fixed per-project quota to
  read — the **probe** is the real signal there.
- The probe makes **real, billable** calls. Defaults (tiny prompt + tiny output) keep cost
  minimal; `--yes` skips the confirmation for scripting.
