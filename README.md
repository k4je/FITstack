# FITstack

**FITstack — simple, sustainable fitness habits powered by an adaptive AI coach.**

Most fitness trackers fail the moment they turn into a second job. FITstack connects just a few effortless daily signals—wearing your watch and snapping quick meal photos—to an AI accountability coach that tracks the details you don't want to carry in your head, adapts as you progress, and turns insights into a shared household meal board (**Kitchen Picks**) and a private **Health Dashboard**.

- **Front end stays in Grok Bot:** Snap meal photos, text shorthand (`DC and hb`, `whey`), get adaptive coaching, workouts, 8 PM wrap-ups, and 8 AM data-only check-ins across phone and desktop.
- **5-Minute AI Coach Onboarding:** Download and drop [docs/fit-coach-setup-pack.md](docs/fit-coach-setup-pack.md) into your bot to run an 8-question personalization interview that auto-configures your goals and starter Kitchen Picks.
- **Google Health + Pixel Watch:** Zero-effort passive sensor capture (sleep stages, steps, AZM, RHR, HRV, exercises) and permanent nutrition/weight storage (including `DIETARY_FIBER` and `SUGAR`).
- **Self-hosted on `pi-server`:** Zero-dependency Python 3.12 + SQLite + Docker, Streamable HTTP MCP server (16 tools), automated daily scheduling + Bearer-authenticated webhooks, Kitchen Picks (`/`), and Health Dashboard (`/dashboard`) behind **Tailscale**.

Project overview & privacy policy: [k4je.github.io/fitstack](https://k4je.github.io/fitstack/)

---

## Architecture

```mermaid
flowchart LR
  Grok["Grok Bot (Phone / Desktop)"] <-->|"Streamable HTTP MCP (/mcp) + Bearer Token"| Funnel["Tailscale Funnel (/mcp & /api/* only)"]
  Funnel <--> Pi["pi-server: FITstack Docker + SQLite"]
  Pi -->|"8 AM & 8 PM Signed Webhooks"| Grok
  Pi <-->|"OAuth Pull + Staged Writes"| GH["Google Health API v4"]
  Pi -->|"LAN / Tailnet Only (/)"| KP["Kitchen Picks"]
  Pi -->|"LAN / Tailnet Only (/dashboard)"| Dash["Health Dashboard"]
```

---

## Quick Start

FITstack requires **Python 3.11+ with zero external runtime dependencies** (or Docker).

### 1. Configure Environment

```bash
cp .env.example .env
# Generate a strong API/MCP Bearer token:
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Edit `.env` and fill in `FITSTACK_API_TOKEN`, `GOOGLE_HEALTH_CLIENT_ID`, and `GOOGLE_HEALTH_CLIENT_SECRET`. Never commit `.env` or anything inside `./data/`.

### 2. Run Locally or with Docker on `pi-server`

**Docker Compose (recommended on `pi-server`):**
```bash
docker compose up -d --build
```

**Bare-metal Python:**
```bash
python3 -m fitstack serve
```

Verify health:
```bash
curl http://127.0.0.1:8090/healthz
```

- **Kitchen Picks (LAN / Tailnet):** `http://pi-server.local:8090/`
- **Health Dashboard (LAN / Tailnet):** `http://pi-server.local:8090/dashboard`

---

## Google Health API v4 OAuth Setup

1. Generate the consent URL (includes read scopes + nutrition/weight write scopes):
   ```bash
   docker compose exec fitstack python3 -m fitstack consent-url
   ```
2. Open the URL, sign in with your Pixel Watch Google account, grant all scopes, and copy the `code=` parameter from the `https://www.google.com/?code=...` redirect URL.
3. Exchange the code and store `tokens.json` (mode `600`) privately in `/data`:
   ```bash
   docker compose exec fitstack python3 -m fitstack exchange-code --code "PASTE_CODE_HERE"
   ```
4. Test a pull (yesterday + today so last night's sleep is captured):
   ```bash
   docker compose exec fitstack python3 -m fitstack pull
   ```

> **Note:** An updated branding/privacy policy template lives in `docs/privacy-policy.html` for GitHub Pages (`<your-username>.github.io`). Never put health data or secrets on GitHub Pages or in this repository.

---

## Tailscale Setup (Private Dashboard + Locked-Down Funnel for Grok)

Tailscale lets you:
1. View **Kitchen Picks** (`/`) and your **Health Dashboard** (`/dashboard`) privately from anywhere on your Tailnet (`https://pi-server.<your-tailnet>.ts.net/dashboard`).
2. Expose **only** `/mcp` and `/api` to Grok Bot via **Tailscale Funnel**, protected by `Authorization: Bearer <FITSTACK_API_TOKEN>`.

On `pi-server`:
```bash
# Serve full UI + API privately to your Tailnet
tailscale serve --bg http://127.0.0.1:8090

# Expose ONLY /mcp and /api to the public internet via Funnel
tailscale funnel --bg --set-path /mcp http://127.0.0.1:8090/mcp
tailscale funnel --bg --set-path /api http://127.0.0.1:8090/api
```

As a second layer of defense, `FITSTACK_BLOCK_UI_ON_FUNNEL=true` (enabled by default) returns `403 Forbidden` on `/` and `/dashboard` if any request arrives with the `Tailscale-Funnel-Request` header.

---

## Connecting Grok Bot (MCP + Webhooks)

1. **Attach FITstack MCP Connector in Grok Bot:**
   - **Transport:** Streamable HTTP
   - **URL:** `https://pi-server.<your-tailnet>.ts.net/mcp`
   - **Auth:** Bearer token (`FITSTACK_API_TOKEN`)
2. **Test live connectivity:** Ask FIT to call `get_daily_totals` or `get_goals`. (If your Grok Bot workspace uses an egress allowlist, allowlist `pi-server.<your-tailnet>.ts.net`.)
3. **Wire up Reliable Routines via Webhooks:**
   - Create two webhook-triggered routines in Grok Bot:
     - **8:00 AM Daily Check-in:** receives `morning_daily_check` payload (already synced, pulled, and graded by `pi-server`) and sends a concise data-and-grade-only check-in.
     - **8:00 PM End-of-Day Wrap-up:** receives `eod_wrapup` payload (today's running totals + possible missing items like creatine/dinner) and prompts before the 8 PM food cutoff.
   - Add the webhook URLs and signing secrets to `.env` (`FITSTACK_MORNING_WEBHOOK_URL`, `FITSTACK_EOD_WEBHOOK_URL`, etc.) and restart the container.

---

## Migrating Legacy CSV/JSON Data

If you have an existing `/workspace/fit` export (`meals.csv`, `weight.csv`, `workouts/log.csv`, `data/*.json`, `kitchen/suggestions.json`), import it locally without touching git:

```bash
python3 scripts/migrate_legacy.py --source /path/to/legacy-fit --db ./data/fitstack.db
```

Historical meals before today are automatically marked `synced` so they are never double-written to Google Health.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Security & Privacy
- Never commit `.env`, `tokens.json`, `tokens.bak.json`, `client_id.txt`, `*.db`, or personal health CSV/JSON files.
- Nightly online SQLite backups run automatically at `03:00` local time into `FITSTACK_BACKUP_DIR` with 30-day rotation.
