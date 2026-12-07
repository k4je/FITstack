# Grok Bot (FIT) Cutover & Instructions for FITstack

Once FITstack is running on `pi-server` behind Tailscale Funnel, follow these steps to switch your Grok Bot from local CSVs / Google Drive to the FITstack MCP server.

---

## 1. Attach the FITstack MCP Connector in Grok Bot

- **Connector type:** Remote MCP Server (Streamable HTTP)
- **Server URL:** `https://pi-server.<your-tailnet>.ts.net/mcp`
- **Authentication:** Bearer Token (value of `FITSTACK_API_TOKEN` from `~/FITstack/.env`)

*(If your Grok Bot workspace enforces an outbound egress allowlist, add `pi-server.<your-tailnet>.ts.net`.)*

---

## 2. Create Webhook-Triggered Routines in Grok Bot

Create two webhook-triggered routines and paste their webhook URLs + signing secrets into `~/FITstack/.env` on `pi-server` (`FITSTACK_MORNING_WEBHOOK_URL`, `FITSTACK_MORNING_WEBHOOK_SECRET`, `FITSTACK_EOD_WEBHOOK_URL`, `FITSTACK_EOD_WEBHOOK_SECRET`), then run `docker compose up -d`.

### Routine A — 8:00 AM Daily Check-In (Webhook Trigger)
> When triggered by the `morning_daily_check` webhook from FITstack, send the user a concise **data-and-grade-only** check-in (no pep talk) using `grade_strip`, sleep duration/bedtime, steps, resting HR/HRV, macro totals, and any `sync_errors`. Note any proposed rubric or Kitchen Picks updates briefly at the end.

### Routine B — 8:00 PM End-of-Day Wrap-Up (Webhook Trigger)
> When triggered by the `eod_wrapup` webhook from FITstack, share today's running totals (calories, protein, fiber, net carbs vs. targets) and briefly ask if anything in `possible_missing_items` (such as creatine, coffee, or dinner) was missed before wrapping up eating for the evening.

---

## 3. Paste This Cutover Prompt into FIT Chat

```text
We have moved the FIT backend to FITstack running on pi-server and attached it as an MCP server.

Going forward:
1. Do NOT edit local CSVs (/workspace/fit/meals.csv, weight.csv, workouts/log.csv), run gh.py, or upload Kitchen Picks HTML to Google Drive anymore.
2. Use the FITstack MCP tools for all reads and writes:
   - Meal photos / food texts -> call `log_meal` immediately with a unique UUID `idempotency_key`, including `fiber_g` (and `sugar_g` when known). Log creatine too (do NOT set skip_google_health=true for creatine).
   - Same-day edits or removals -> call `correct_meal` or `delete_meal` using the meal's `id`.
   - Running totals -> `get_daily_totals` (or use the `daily_totals` returned by `log_meal`).
   - Sunday weigh-ins -> `log_weight` (writes through to Google Health automatically).
   - Strength / lift sets -> `log_workout` and `get_workouts`.
   - Reviewing yesterday or any date's Pixel Watch data -> `get_day` (sleep is already aligned to the evening it started).
   - Updating household meal guidance -> `get_kitchen_picks` / `update_kitchen_picks` (updates pi-server immediately; keep everything gluten-free and 3–8 actions).
   - Private coaching notes -> `write_journal` (never shown on Kitchen Picks).
   - Morning check-ins and 8 PM wrap-ups are now triggered by pi-server via webhook.

First, test the connection by calling `get_goals` and confirming you can reach FITstack.
```
