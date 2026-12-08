"""Server-rendered HTML views for FITstack:
  - /           Kitchen Picks (actionable, visual household meal & grocery board, zero journal leaks)
  - /dashboard  Private Health Dashboard (macros, trends, sleep, HRV/RHR, weight, creatine, lifts, grades)
"""

from __future__ import annotations

import html
import math
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fitstack.grading import format_grade_strip, format_sleep, parse_local_dt
from fitstack.service import FitStackService


def esc(text: Any) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def _grade_class(letter: str | None) -> str:
    if not letter:
        return "grade-none"
    head = letter[0].upper()
    if head == "A":
        return "grade-a"
    if head == "B":
        return "grade-b"
    if head == "C":
        return "grade-c"
    return "grade-low"


# ---------------------------------------------------------------------------
# Kitchen Picks (/) — Actionable, Visual, Mobile-First
# ---------------------------------------------------------------------------


def _next_practice_callout(practice_dates: list[str], today: date) -> str:
    upcoming: list[tuple[int, date]] = []
    for raw in practice_dates or []:
        try:
            d = date.fromisoformat(str(raw).strip())
        except ValueError:
            continue
        delta = (d - today).days
        if 0 <= delta <= 3:
            upcoming.append((delta, d))
    if not upcoming:
        return ""
    upcoming.sort()
    delta, d = upcoming[0]
    when = "Today" if delta == 0 else ("Tomorrow" if delta == 1 else d.strftime("%a %b %-d"))
    return (
        f'<div class="callout-pill">'
        f'<span class="callout-dot"></span>'
        f"<strong>Practice {esc(when)}</strong> &middot; Quick carbs 1h before, protein after"
        f"</div>"
    )


def _nutrition_focus_headline(report: dict[str, Any], goals: dict[str, Any]) -> str:
    hint = report.get("food_hint")
    prot = report.get("protein_g")
    fib = report.get("fiber_g")
    p_tgt = int(goals.get("protein_target_g", 140))
    f_tgt = int(goals.get("fiber_target_g", 30))

    if hint == "fiber low" and fib is not None:
        return f"Fiber gap yesterday ({fib:.0f}g / {f_tgt}g) — add beans, berries, or greens today"
    if hint == "protein low" and prot is not None:
        return f"Protein gap yesterday ({prot:.0f}g / {p_tgt}g) — anchor lunch &amp; dinner with lean protein"
    if hint == "ate late":
        return "Late dinner yesterday — aim to wrap up eating by 8:00 PM tonight"
    if hint == "missed pre-fuel":
        return "Missed pre-training fuel — pack quick carbs 1–2h before practice or lifting"
    if hint == "quality":
        return "Keep swaps simple today — whole-food sides &amp; lighter dressings"
    if hint == "overeating":
        return "Calories ran high yesterday — lean into high-protein, high-fiber plates today"
    if report.get("food_letter"):
        return f"Yesterday's food scored {esc(report['food_letter'])} — keep high-protein, high-fiber staples stocked"
    return "Tap any stock item below to build your grocery list, or pick tonight's dinner"


def _render_swap_card(text: str) -> str:
    # Try to parse "Swap X for Y" or "X instead of Y" into a visual before -> after card
    m = re.match(r"(?i)^swap\s+(.+?)\s+for\s+(.+?)\.?$", text.strip())
    if m:
        old, new = m.group(1), m.group(2)
        return (
            '<div class="swap-card">'
            f'<span class="swap-old">{esc(old)}</span>'
            '<span class="swap-arrow">&rarr;</span>'
            f'<span class="swap-new">{esc(new)}</span>'
            "</div>"
        )
    m2 = re.match(r"(?i)^(.+?)\s+instead of\s+(.+?)\.?$", text.strip())
    if m2:
        new, old = m2.group(1), m2.group(2)
        return (
            '<div class="swap-card">'
            f'<span class="swap-old">{esc(old)}</span>'
            '<span class="swap-arrow">&rarr;</span>'
            f'<span class="swap-new">{esc(new)}</span>'
            "</div>"
        )
    return f'<div class="swap-card"><span class="swap-new">{esc(text)}</span></div>'


def render_kitchen_picks(service: FitStackService, *, as_of: date | None = None) -> str:
    """Render the actionable, visual Kitchen Picks board directly from SQLite."""
    today = as_of or service.today_local()
    yesterday = today - timedelta(days=1)
    picks = service.get_kitchen_picks()
    goals = service.get_goals()
    report = service.compute_grade_for_day(yesterday)

    title = picks.get("title") or "Kitchen Picks"
    updated = today.strftime("%b %-d, %Y")
    keep = picks.get("keep_stocked") or {}
    snacks_raw = picks.get("snacks") or {}
    dinners_raw = picks.get("dinner_ideas") or {}
    swaps_raw = picks.get("swaps") or {}
    snack_items = (snacks_raw.get("items") if isinstance(snacks_raw, dict) else snacks_raw) or []
    dinner_items = (dinners_raw.get("items") if isinstance(dinners_raw, dict) else dinners_raw) or []
    swap_items = (swaps_raw.get("items") if isinstance(swaps_raw, dict) else swaps_raw) or []

    # Action cards (interactive check-off)
    action_cards = []
    for idx, item in enumerate(picks.get("actions") or []):
        do_txt = str(item.get("do") or "").strip()
        why_txt = str(item.get("why") or "").strip()
        aid = f"act-{idx}-{abs(hash(do_txt)) % 100000}"
        why_block = (
            f'<details class="why-pop"><summary>Why?</summary><p>{esc(why_txt)}</p></details>'
            if why_txt
            else ""
        )
        action_cards.append(
            f'<div class="action-card" data-action-id="{esc(aid)}">'
            f'  <button type="button" class="check-btn" onclick="toggleAction(\'{esc(aid)}\')" aria-label="Mark done"></button>'
            f'  <div class="action-body">'
            f'    <div class="action-title">{esc(do_txt)}</div>'
            f"    {why_block}"
            f"  </div>"
            f"</div>"
        )

    # Interactive grocery/stock chips grouped by aisle
    stock_groups = []
    for heading, key, icon in (
        ("Protein", "protein", "P"),
        ("Produce", "produce", "V"),
        ("Pantry", "pantry", "G"),
    ):
        items = keep.get(key) or []
        if not items:
            continue
        chips = "".join(
            f'<button type="button" class="stock-chip" data-item="{esc(x)}" onclick="toggleGrocery(this)">'
            f'<span class="chip-plus">+</span> {esc(x)}</button>'
            for x in items
        )
        stock_groups.append(
            f'<div class="aisle">'
            f'  <div class="aisle-head"><span class="aisle-icon">{icon}</span>{heading}</div>'
            f'  <div class="chip-wrap">{chips}</div>'
            f"</div>"
        )

    # Dinner idea cards
    dinner_cards = []
    for idx, item in enumerate(dinner_items):
        if isinstance(item, str):
            name, notes, flag = item, "", ""
        else:
            name = str(item.get("name") or "")
            notes = str(item.get("notes") or "")
            flag = str(item.get("flag") or "").strip()
        did = f"din-{idx}-{abs(hash(name)) % 100000}"
        is_fav_default = "true" if flag.lower() == "make again" else "false"
        flag_badge = f'<span class="pill-flag">{esc(flag)}</span>' if flag else ""
        dinner_cards.append(
            f'<div class="dinner-card" data-dinner-id="{esc(did)}" data-default-fav="{is_fav_default}">'
            f'  <div class="dinner-top">'
            f'    <div class="dinner-name">{esc(name)}</div>'
            f'    <button type="button" class="fav-btn" onclick="toggleFav(\'{esc(did)}\')" title="Save favorite">&#9825;</button>'
            f"  </div>"
            f'  <div class="dinner-notes">{esc(notes)}</div>'
            f'  <div class="dinner-tags">{flag_badge}<span class="pill-gf">GF</span></div>'
            f"</div>"
        )

    snack_chips = "".join(f'<span class="snack-chip">{esc(x)}</span>' for x in snack_items)
    swap_cards = "".join(_render_swap_card(str(x)) for x in swap_items)

    # Yesterday grade badges
    def _gbadge(label: str, letter: str | None) -> str:
        return (
            f'<div class="gbadge {_grade_class(letter)}">'
            f'<span class="gbadge-lbl">{label}</span>'
            f'<span class="gbadge-val">{esc(letter or "—")}</span>'
            f"</div>"
        )

    grade_badges = (
        _gbadge("Overall", report.get("overall"))
        + _gbadge("Food", report.get("food_letter"))
        + _gbadge("Sleep", report.get("sleep_letter"))
        + _gbadge("Activity", report.get("activity_letter"))
    )
    focus_line = _nutrition_focus_headline(report, goals)
    practice_banner = _next_practice_callout(picks.get("practice_dates") or [], today)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <title>{esc(title)} &middot; FITstack</title>
  <style>
    :root {{
      --bg: #f6f8f7;
      --surface: #ffffff;
      --surface-soft: #eef4f0;
      --ink: #16211c;
      --muted: #5a6b62;
      --line: #dde5e0;
      --emerald: #1f7a53;
      --emerald-soft: #e6f4ed;
      --amber: #b45309;
      --amber-soft: #fef3c7;
      --sky: #0369a1;
      --sky-soft: #e0f2fe;
      --coral: #be123c;
      --coral-soft: #ffe4e6;
      --radius: 14px;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      line-height: 1.45;
      padding-bottom: 5rem;
    }}
    .wrap {{
      max-width: 920px;
      margin: 0 auto;
      padding: 1rem 1rem 2rem;
    }}
    header {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      margin-bottom: 0.95rem;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 0.55rem;
    }}
    h1 {{
      margin: 0;
      font-size: 1.35rem;
      letter-spacing: -0.02em;
    }}
    .gf-badge {{
      font-size: 0.7rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--emerald);
      background: var(--emerald-soft);
      padding: 0.18rem 0.5rem;
      border-radius: 999px;
    }}
    .nav {{
      display: flex;
      align-items: center;
      gap: 0.45rem;
    }}
    .nav-pill {{
      text-decoration: none;
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--muted);
      background: var(--surface);
      border: 1px solid var(--line);
      padding: 0.35rem 0.75rem;
      border-radius: 999px;
    }}
    .nav-pill.active, .nav-pill:hover {{
      color: var(--emerald);
      border-color: var(--emerald);
      background: var(--emerald-soft);
    }}
    .hero {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 1rem 1.1rem;
      margin-bottom: 0.9rem;
      display: grid;
      gap: 0.75rem;
    }}
    .hero-top {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }}
    .grades-row {{
      display: flex;
      gap: 0.45rem;
      flex-wrap: wrap;
    }}
    .gbadge {{
      display: flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.28rem 0.6rem;
      border-radius: 10px;
      font-size: 0.8rem;
      border: 1px solid var(--line);
      background: var(--bg);
    }}
    .gbadge-lbl {{ color: var(--muted); font-weight: 500; }}
    .gbadge-val {{ font-weight: 800; }}
    .grade-a {{ background: var(--emerald-soft); border-color: #a7dfc3; color: var(--emerald); }}
    .grade-b {{ background: var(--sky-soft); border-color: #bae6fd; color: var(--sky); }}
    .grade-c {{ background: var(--amber-soft); border-color: #fde68a; color: var(--amber); }}
    .grade-low {{ background: var(--coral-soft); border-color: #fecdd3; color: var(--coral); }}
    .updated {{ font-size: 0.8rem; color: var(--muted); }}
    .focus-headline {{
      font-size: 1.02rem;
      font-weight: 650;
      color: var(--ink);
      background: var(--surface-soft);
      border-left: 4px solid var(--emerald);
      padding: 0.6rem 0.85rem;
      border-radius: 8px;
    }}
    .callout-pill {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-size: 0.84rem;
      color: var(--amber);
      background: var(--amber-soft);
      border: 1px solid #fcd34d;
      padding: 0.4rem 0.75rem;
      border-radius: 10px;
      width: fit-content;
    }}
    .callout-dot {{
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--amber);
    }}
    .section {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 1rem 1.1rem;
      margin-bottom: 0.9rem;
    }}
    .sec-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      margin-bottom: 0.7rem;
    }}
    h2 {{
      margin: 0;
      font-size: 0.8rem;
      font-weight: 750;
      text-transform: uppercase;
      letter-spacing: 0.07em;
      color: var(--emerald);
    }}
    .sec-hint {{
      font-size: 0.76rem;
      color: var(--muted);
    }}
    /* Action cards */
    .actions-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
      gap: 0.6rem;
    }}
    .action-card {{
      display: flex;
      align-items: flex-start;
      gap: 0.65rem;
      background: var(--bg);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 0.7rem 0.75rem;
      transition: opacity 0.15s ease, border-color 0.15s ease;
    }}
    .action-card.done {{
      opacity: 0.58;
      border-color: #a7dfc3;
      background: var(--emerald-soft);
    }}
    .action-card.done .action-title {{ text-decoration: line-through; }}
    .check-btn {{
      flex: 0 0 22px;
      width: 22px;
      height: 22px;
      border-radius: 50%;
      border: 2px solid var(--emerald);
      background: var(--surface);
      cursor: pointer;
      margin-top: 2px;
      display: grid;
      place-items: center;
      padding: 0;
    }}
    .action-card.done .check-btn {{
      background: var(--emerald);
    }}
    .action-card.done .check-btn::after {{
      content: "\\2713";
      color: #fff;
      font-size: 0.75rem;
      font-weight: 800;
    }}
    .action-title {{ font-size: 0.92rem; font-weight: 600; }}
    .why-pop summary {{
      font-size: 0.74rem;
      color: var(--muted);
      cursor: pointer;
      margin-top: 0.22rem;
    }}
    .why-pop p {{
      font-size: 0.82rem;
      color: var(--muted);
      margin: 0.25rem 0 0;
    }}
    /* Interactive Grocery / Stock Chips */
    .aisles {{
      display: grid;
      gap: 0.75rem;
    }}
    .aisle-head {{
      font-size: 0.76rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      margin-bottom: 0.4rem;
      display: flex;
      align-items: center;
      gap: 0.4rem;
    }}
    .aisle-icon {{
      width: 18px;
      height: 18px;
      border-radius: 5px;
      background: var(--surface-soft);
      color: var(--emerald);
      display: inline-grid;
      place-items: center;
      font-size: 0.68rem;
      font-weight: 800;
    }}
    .chip-wrap {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.45rem;
    }}
    .stock-chip {{
      border: 1px solid var(--line);
      background: var(--bg);
      color: var(--ink);
      font-size: 0.86rem;
      font-weight: 500;
      padding: 0.4rem 0.72rem;
      border-radius: 999px;
      cursor: pointer;
      transition: all 0.12s ease;
    }}
    .stock-chip:hover {{ border-color: var(--emerald); }}
    .stock-chip.selected {{
      background: var(--amber-soft);
      border-color: #f59e0b;
      color: #92400e;
      font-weight: 650;
    }}
    .chip-plus {{ font-weight: 800; margin-right: 2px; }}
    /* Dinner cards */
    .filter-row {{
      display: flex;
      gap: 0.35rem;
    }}
    .filter-btn {{
      font-size: 0.75rem;
      font-weight: 650;
      padding: 0.22rem 0.6rem;
      border-radius: 999px;
      border: 1px solid var(--line);
      background: var(--bg);
      color: var(--muted);
      cursor: pointer;
    }}
    .filter-btn.active {{
      background: var(--emerald-soft);
      border-color: var(--emerald);
      color: var(--emerald);
    }}
    .dinners-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 0.65rem;
    }}
    .dinner-card {{
      background: var(--bg);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 0.75rem 0.85rem;
      display: flex;
      flex-direction: column;
      gap: 0.35rem;
    }}
    .dinner-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 0.5rem;
    }}
    .dinner-name {{ font-weight: 700; font-size: 0.96rem; }}
    .fav-btn {{
      border: none;
      background: transparent;
      font-size: 1.15rem;
      cursor: pointer;
      color: var(--muted);
      padding: 0;
      line-height: 1;
    }}
    .dinner-card.fav .fav-btn {{ color: #e11d48; }}
    .dinner-notes {{ font-size: 0.84rem; color: var(--muted); }}
    .dinner-tags {{ display: flex; gap: 0.35rem; margin-top: auto; padding-top: 0.2rem; }}
    .pill-flag {{
      font-size: 0.68rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      background: var(--amber-soft);
      color: var(--amber);
      padding: 0.12rem 0.45rem;
      border-radius: 999px;
    }}
    .pill-gf {{
      font-size: 0.68rem;
      font-weight: 700;
      background: var(--emerald-soft);
      color: var(--emerald);
      padding: 0.12rem 0.45rem;
      border-radius: 999px;
    }}
    /* Swaps & Snacks */
    .split-2 {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(270px, 1fr));
      gap: 0.9rem;
    }}
    .swaps-list {{ display: grid; gap: 0.45rem; }}
    .swap-card {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.4rem;
      background: var(--bg);
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 0.55rem 0.7rem;
      font-size: 0.86rem;
    }}
    .swap-old {{ color: var(--muted); text-decoration: line-through; }}
    .swap-arrow {{ color: var(--emerald); font-weight: 800; }}
    .swap-new {{ font-weight: 600; color: var(--ink); }}
    .snack-chip {{
      background: var(--surface-soft);
      border: 1px solid #cce2d5;
      color: var(--ink);
      font-size: 0.85rem;
      font-weight: 500;
      padding: 0.38rem 0.7rem;
      border-radius: 999px;
    }}
    /* Sticky Shopping List Bar */
    .shop-bar {{
      position: fixed;
      left: 0;
      right: 0;
      bottom: 0;
      background: #16211c;
      color: #fff;
      padding: 0.75rem 1rem;
      box-shadow: 0 -6px 24px rgba(0, 0, 0, 0.18);
      display: none;
      z-index: 50;
    }}
    .shop-bar.visible {{ display: block; }}
    .shop-inner {{
      max-width: 920px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.6rem;
    }}
    .shop-summary {{ font-size: 0.88rem; }}
    .shop-actions {{ display: flex; gap: 0.45rem; }}
    .btn-copy {{
      background: #34d399;
      color: #06281c;
      border: none;
      border-radius: 999px;
      padding: 0.42rem 0.9rem;
      font-weight: 700;
      font-size: 0.82rem;
      cursor: pointer;
    }}
    .btn-clear {{
      background: transparent;
      color: #cbd5e1;
      border: 1px solid #475569;
      border-radius: 999px;
      padding: 0.4rem 0.75rem;
      font-size: 0.8rem;
      cursor: pointer;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <h1>{esc(title)}</h1>
        <span class="gf-badge">Gluten-Free</span>
      </div>
      <nav class="nav">
        <a class="nav-pill active" href="/">Kitchen Picks</a>
        <a class="nav-pill" href="/dashboard">Health Dashboard</a>
      </nav>
    </header>

    <section class="hero">
      <div class="hero-top">
        <div class="grades-row">{grade_badges}</div>
        <span class="updated">Updated {esc(updated)}</span>
      </div>
      <div class="focus-headline">{focus_line}</div>
      {practice_banner}
    </section>

    <section class="section">
      <div class="sec-head">
        <h2>This Week's Focus</h2>
        <span class="sec-hint">Tap circle to check off</span>
      </div>
      <div class="actions-grid">
        {"".join(action_cards)}
      </div>
    </section>

    <section class="section">
      <div class="sec-head">
        <h2>Keep Stocked &amp; Grocery Picker</h2>
        <span class="sec-hint">Tap items you need to buy</span>
      </div>
      <div class="aisles">
        {"".join(stock_groups)}
      </div>
    </section>

    <section class="section">
      <div class="sec-head">
        <h2>Dinner Ideas</h2>
        <div class="filter-row">
          <button type="button" class="filter-btn active" onclick="filterDinners('all', this)">All</button>
          <button type="button" class="filter-btn" onclick="filterDinners('fav', this)">Favorites</button>
        </div>
      </div>
      <div class="dinners-grid">
        {"".join(dinner_cards)}
      </div>
    </section>

    <div class="split-2">
      <section class="section">
        <div class="sec-head">
          <h2>Smart Swaps</h2>
          <span class="sec-hint">Easy wins</span>
        </div>
        <div class="swaps-list">
          {swap_cards}
        </div>
      </section>

      <section class="section">
        <div class="sec-head">
          <h2>Grab-and-Go Snacks</h2>
          <span class="sec-hint">Ready anytime</span>
        </div>
        <div class="chip-wrap">
          {snack_chips}
        </div>
      </section>
    </div>
  </div>

  <div class="shop-bar" id="shopBar">
    <div class="shop-inner">
      <div class="shop-summary" id="shopSummary">Shopping List</div>
      <div class="shop-actions">
        <button type="button" class="btn-copy" id="copyBtn" onclick="copyGroceryList()">Copy List</button>
        <button type="button" class="btn-clear" onclick="clearGroceryList()">Clear</button>
      </div>
    </div>
  </div>

  <script>
    const SHOP_KEY = "fitstack_grocery_v1";
    const ACT_KEY = "fitstack_actions_v1";
    const FAV_KEY = "fitstack_favs_v1";

    function loadSet(key) {{
      try {{ return new Set(JSON.parse(localStorage.getItem(key) || "[]")); }}
      catch {{ return new Set(); }}
    }}
    function saveSet(key, set) {{
      localStorage.setItem(key, JSON.stringify([...set]));
    }}

    const grocery = loadSet(SHOP_KEY);
    const doneActions = loadSet(ACT_KEY);
    const favDinners = loadSet(FAV_KEY);

    function syncGroceryUI() {{
      document.querySelectorAll(".stock-chip").forEach(btn => {{
        const item = btn.dataset.item;
        const on = grocery.has(item);
        btn.classList.toggle("selected", on);
        btn.querySelector(".chip-plus").textContent = on ? "✓" : "+";
      }});
      const bar = document.getElementById("shopBar");
      const sum = document.getElementById("shopSummary");
      if (grocery.size > 0) {{
        bar.classList.add("visible");
        sum.textContent = "Shopping List (" + grocery.size + "): " + [...grocery].join(", ");
      }} else {{
        bar.classList.remove("visible");
      }}
    }}

    function toggleGrocery(btn) {{
      const item = btn.dataset.item;
      if (grocery.has(item)) grocery.delete(item);
      else grocery.add(item);
      saveSet(SHOP_KEY, grocery);
      syncGroceryUI();
    }}

    function copyGroceryList() {{
      const text = [...grocery].map(x => "- " + x).join("\\n");
      navigator.clipboard.writeText(text).then(() => {{
        const b = document.getElementById("copyBtn");
        b.textContent = "Copied!";
        setTimeout(() => b.textContent = "Copy List", 1500);
      }});
    }}

    function clearGroceryList() {{
      grocery.clear();
      saveSet(SHOP_KEY, grocery);
      syncGroceryUI();
    }}

    function syncActionsUI() {{
      document.querySelectorAll(".action-card").forEach(card => {{
        card.classList.toggle("done", doneActions.has(card.dataset.actionId));
      }});
    }}

    function toggleAction(id) {{
      if (doneActions.has(id)) doneActions.delete(id);
      else doneActions.add(id);
      saveSet(ACT_KEY, doneActions);
      syncActionsUI();
    }}

    function syncFavsUI() {{
      document.querySelectorAll(".dinner-card").forEach(card => {{
        const id = card.dataset.dinnerId;
        const on = favDinners.has(id) || (card.dataset.defaultFav === "true" && !localStorage.getItem(FAV_KEY));
        card.classList.toggle("fav", on);
        card.querySelector(".fav-btn").innerHTML = on ? "&#9829;" : "&#9825;";
      }});
    }}

    function toggleFav(id) {{
      if (!localStorage.getItem(FAV_KEY)) {{
        document.querySelectorAll(".dinner-card[data-default-fav='true']").forEach(c => favDinners.add(c.dataset.dinnerId));
      }}
      if (favDinners.has(id)) favDinners.delete(id);
      else favDinners.add(id);
      saveSet(FAV_KEY, favDinners);
      syncFavsUI();
    }}

    function filterDinners(mode, btn) {{
      document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      document.querySelectorAll(".dinner-card").forEach(card => {{
        card.style.display = (mode === "all" || card.classList.contains("fav")) ? "flex" : "none";
      }});
    }}

    syncGroceryUI();
    syncActionsUI();
    syncFavsUI();
  </script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Health Dashboard (/dashboard)
# ---------------------------------------------------------------------------


def _avg(values: list[float | int | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return (sum(clean) / len(clean)) if clean else None


def _stdev(values: list[float | int | None]) -> float | None:
    clean = [float(v) for v in values if v is not None]
    if len(clean) < 3:
        return None
    mean = sum(clean) / len(clean)
    var = sum((v - mean) ** 2 for v in clean) / len(clean)
    return math.sqrt(var)


def _latest(values: list[float | int | None]) -> float | None:
    for v in reversed(values):
        if v is not None:
            return float(v)
    return None


def _fmt_tick(val: float, unit: str = "") -> str:
    u = unit.strip()
    if u in ("steps", "kcal") and abs(val) >= 1000:
        k = val / 1000.0
        return f"{k:.0f}k" if abs(k - round(k)) < 0.08 else f"{k:.1f}k"
    if u == "h":
        return f"{val:.0f}h" if abs(val - round(val)) < 0.08 else f"{val:.1f}h"
    if abs(val - round(val)) < 0.05:
        return f"{int(round(val))}"
    return f"{val:.1f}"


def _parse_hhmm_time(raw: str | None, default: time) -> time:
    try:
        parts = str(raw or "").strip().split(":")
        return time(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError):
        return default


def _format_clock_12h(minutes_since_noon: float) -> str:
    total_min = int(round((12 * 60 + minutes_since_noon) % (24 * 60)))
    hh, mm = divmod(total_min, 60)
    ampm = "AM" if hh < 12 else "PM"
    h12 = hh % 12 or 12
    return f"{h12}:{mm:02d} {ampm}"


def _analyze_bedtimes(
    series: list[dict[str, Any]],
    tz: ZoneInfo,
    goals: dict[str, Any],
) -> tuple[str | None, list[str | None], list[bool]]:
    """Return (avg_bedtime_label, per_row_bed_label, per_row_late_weeknight_flag)."""
    cutoff_t = _parse_hhmm_time(goals.get("weeknight_bed_cutoff"), time(22, 0))
    movie_days = set(int(x) for x in (goals.get("movie_night_weekdays") or [4, 5]))
    mins_since_noon: list[float] = []
    labels: list[str | None] = []
    late_flags: list[bool] = []

    for row in series:
        dt = parse_local_dt(row.get("sleep_start"), tz)
        if dt is None:
            labels.append(None)
            late_flags.append(False)
            continue
        # Shift by -12h so 9:30 PM -> 570 and 12:30 AM -> 750 (averages cleanly across midnight)
        msn = ((dt.hour - 12) % 24) * 60 + dt.minute
        mins_since_noon.append(float(msn))
        labels.append(_format_clock_12h(msn))

        try:
            night_d = date.fromisoformat(str(row["date"]))
        except ValueError:
            late_flags.append(False)
            continue
        is_weeknight = night_d.weekday() not in movie_days
        cutoff_dt = datetime.combine(night_d, cutoff_t, tzinfo=tz)
        late_flags.append(bool(is_weeknight and dt >= cutoff_dt))

    avg_label = _format_clock_12h(_avg(mins_since_noon)) if mins_since_noon else None
    return avg_label, labels, late_flags


def _svg_bar_chart(
    points: list[tuple[str, float | None]],
    *,
    chart_id: str = "",
    target: float | None = None,
    band: tuple[float, float] | None = None,
    overlay_points: list[tuple[str, float | None]] | None = None,
    overlay_color: str = "#94a3b8",
    color: str = "#38bdf8",
    below_color: str = "#64748b",
    bar_colors: list[str | None] | None = None,
    tooltips: list[str | None] | None = None,
    unit: str = "",
    max_floor: float = 10.0,
) -> str:
    w, h = 440, 148
    pad_l, pad_r, pad_t, pad_b = 38, 10, 14, 20
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    vals = [float(v) for _, v in points if v is not None]
    ov_vals = [float(v) for _, v in (overlay_points or []) if v is not None]
    band_hi = band[1] if band else 0.0
    max_val = max([max_floor, target or 0.0, band_hi] + vals + ov_vals) * 1.12
    n = max(1, len(points))
    step = plot_w / n
    bar_w = max(3.0, min(18.0, step * 0.68))

    # Horizontal gridlines & Y-axis ticks (0, mid, top)
    grid_parts: list[str] = []
    for frac in (0.0, 0.5, 1.0):
        gv = max_val * frac
        gy = pad_t + plot_h - frac * plot_h
        stroke = "#2b3a4d" if frac == 0.0 else "#223041"
        dash = "" if frac == 0.0 else ' stroke-dasharray="2 3"'
        grid_parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" '
            f'stroke="{stroke}" stroke-width="1"{dash} />'
        )
        grid_parts.append(
            f'<text x="{pad_l - 5}" y="{gy + 3:.1f}" text-anchor="end" '
            f'fill="#7c8ea6" font-size="9.5">{esc(_fmt_tick(gv, unit))}</text>'
        )

    # Optional target range band (e.g., Calories 1500–2600)
    band_svg = ""
    if band is not None and max_val > 0:
        b_lo, b_hi = band
        y_hi = pad_t + plot_h - min(1.0, b_hi / max_val) * plot_h
        y_lo = pad_t + plot_h - min(1.0, b_lo / max_val) * plot_h
        bh_band = max(1.0, y_lo - y_hi)
        band_svg = (
            f'<rect x="{pad_l}" y="{y_hi:.1f}" width="{plot_w:.1f}" height="{bh_band:.1f}" '
            f'fill="#34d399" opacity="0.10" />'
            f'<line x1="{pad_l}" y1="{y_hi:.1f}" x2="{w - pad_r}" y2="{y_hi:.1f}" '
            f'stroke="#34d399" stroke-dasharray="3 3" stroke-width="1" opacity="0.55" />'
            f'<line x1="{pad_l}" y1="{y_lo:.1f}" x2="{w - pad_r}" y2="{y_lo:.1f}" '
            f'stroke="#34d399" stroke-dasharray="3 3" stroke-width="1" opacity="0.55" />'
        )

    target_line = ""
    if target is not None and max_val > 0:
        ty = pad_t + plot_h - (target / max_val) * plot_h
        target_line = (
            f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - pad_r}" y2="{ty:.1f}" '
            f'stroke="#f59e0b" stroke-dasharray="4 3" stroke-width="1.25" opacity="0.88" />'
        )

    rects: list[str] = []
    hits: list[str] = []
    for i, (label, val) in enumerate(points):
        col_x = pad_l + i * step
        x = col_x + (step - bar_w) / 2
        custom_tip = tooltips[i] if (tooltips and i < len(tooltips)) else None
        if val is None or val <= 0:
            tip = custom_tip or f"{label[5:]} · no data"
            rects.append(
                f'<rect x="{x:.1f}" y="{pad_t + plot_h - 2:.1f}" width="{bar_w:.1f}" height="2" rx="1" fill="#263240">'
                f"<title>{esc(tip)}</title></rect>"
            )
        else:
            bh = max(2.0, (val / max_val) * plot_h)
            y = pad_t + plot_h - bh
            override = bar_colors[i] if (bar_colors and i < len(bar_colors)) else None
            if override:
                fill = override
            elif band is not None:
                fill = color if (band[0] <= val <= band[1]) else "#f59e0b"
            else:
                fill = color if (target is None or val >= target) else below_color
            tip = custom_tip or f"{label[5:]} · {val:,.1f}{unit}"
            rects.append(
                f'<rect class="bar-el" x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{fill}">'
                f"<title>{esc(tip)}</title></rect>"
            )
        if chart_id:
            hits.append(
                f'<rect class="chart-hit" x="{col_x:.1f}" y="{pad_t}" width="{step:.1f}" height="{plot_h}" '
                f'fill="transparent" data-chart="{esc(chart_id)}" data-tip="{esc(tip)}">'
                f"<title>{esc(tip)}</title></rect>"
            )

    overlay_svg = ""
    if overlay_points and max_val > 0:
        ov_coords: list[str] = []
        for i, (_, ov_val) in enumerate(overlay_points):
            if ov_val is None or ov_val <= 0:
                continue
            cx = pad_l + i * step + step / 2
            cy = pad_t + plot_h - min(1.0, float(ov_val) / max_val) * plot_h
            ov_coords.append(f"{cx:.1f},{cy:.1f}")
        if len(ov_coords) >= 2:
            overlay_svg = (
                f'<polyline fill="none" stroke="{overlay_color}" stroke-width="1.6" '
                f'stroke-dasharray="4 3" opacity="0.8" points="{" ".join(ov_coords)}" />'
            )

    x_ticks: list[str] = []
    if points:
        x_ticks.append(
            f'<text x="{pad_l}" y="{h - 4}" fill="#8b9ab0" font-size="9.5">{esc(points[0][0][5:])}</text>'
        )
        if len(points) >= 6:
            mid_idx = len(points) // 2
            mid_x = pad_l + mid_idx * step + step / 2
            x_ticks.append(
                f'<text x="{mid_x:.1f}" y="{h - 4}" text-anchor="middle" fill="#8b9ab0" font-size="9.5">{esc(points[mid_idx][0][5:])}</text>'
            )
        x_ticks.append(
            f'<text x="{w - pad_r}" y="{h - 4}" text-anchor="end" fill="#8b9ab0" font-size="9.5">{esc(points[-1][0][5:])}</text>'
        )

    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img">'
        f"{''.join(grid_parts)}{band_svg}{target_line}{''.join(rects)}{overlay_svg}{''.join(hits)}{''.join(x_ticks)}"
        "</svg>"
    )


def _svg_line_chart(
    points: list[tuple[str, float | None]],
    *,
    chart_id: str = "",
    color: str = "#34d399",
    unit: str = "",
    show_baseline: bool = True,
    higher_is_better: bool | None = None,
    label_all_points: bool = False,
    precision: int = 0,
    tooltips: list[str | None] | None = None,
) -> str:
    w, h = 440, 152
    pad_l, pad_r, pad_t, pad_b = 38, 26, 18, 20
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    indexed = [(i, lbl, float(v)) for i, (lbl, v) in enumerate(points) if v is not None]
    if not indexed:
        return '<div class="empty-chart">No watch or log data in this window yet.</div>'

    vals = [v for _, _, v in indexed]
    mean = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / len(vals)) if len(vals) >= 3 else None

    lo = min(vals)
    hi = max(vals)
    if show_baseline and sd is not None:
        lo = min(lo, mean - sd)
        hi = max(hi, mean + sd)
    span = (hi - lo) if hi > lo else max(2.0, abs(hi) * 0.1)
    lo -= span * 0.18
    hi += span * 0.18
    if lo < 0 and min(vals) >= 0:
        lo = 0.0
    n = max(1, len(points) - 1)

    def _y(v: float) -> float:
        return pad_t + plot_h - ((v - lo) / (hi - lo)) * plot_h

    # Y-axis horizontal gridlines & labels (low, mid, high)
    grid_parts: list[str] = []
    for frac in (0.0, 0.5, 1.0):
        gv = lo + frac * (hi - lo)
        gy = pad_t + plot_h - frac * plot_h
        stroke = "#2b3a4d" if frac == 0.0 else "#223041"
        dash = "" if frac == 0.0 else ' stroke-dasharray="2 3"'
        grid_parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{w - pad_r}" y2="{gy:.1f}" '
            f'stroke="{stroke}" stroke-width="1"{dash} />'
        )
        lbl_val = f"{gv:.{precision}f}" if precision > 0 else f"{int(round(gv))}"
        grid_parts.append(
            f'<text x="{pad_l - 5}" y="{gy + 3:.1f}" text-anchor="end" '
            f'fill="#7c8ea6" font-size="9.5">{esc(lbl_val)}</text>'
        )

    # Personal baseline band (avg ± 1 SD) + dashed average line
    baseline_svg = ""
    if show_baseline:
        if sd is not None and sd > 0:
            y_band_top = _y(min(hi, mean + sd))
            y_band_bot = _y(max(lo, mean - sd))
            band_h = max(1.0, y_band_bot - y_band_top)
            baseline_svg += (
                f'<rect x="{pad_l}" y="{y_band_top:.1f}" width="{plot_w:.1f}" height="{band_h:.1f}" '
                f'fill="{color}" opacity="0.11" />'
            )
        y_avg = _y(mean)
        avg_txt = f"avg {mean:.{precision}f}"
        baseline_svg += (
            f'<line x1="{pad_l}" y1="{y_avg:.1f}" x2="{w - pad_r}" y2="{y_avg:.1f}" '
            f'stroke="#f59e0b" stroke-dasharray="4 3" stroke-width="1.25" opacity="0.85" />'
            f'<text x="{pad_l + 4}" y="{max(pad_t + 8, y_avg - 3.5):.1f}" text-anchor="start" '
            f'fill="#f59e0b" font-size="9" opacity="0.92">{esc(avg_txt)}</text>'
        )

    coords: list[str] = []
    dots: list[str] = []
    labels_svg: list[str] = []
    hits: list[str] = []
    last_pos = len(indexed) - 1
    thresh = max(sd or 0.0, 2.0 if unit.strip() == "ms" else 1.5)

    for pos, (idx, lbl, val) in enumerate(indexed):
        x = pad_l + (idx / n) * plot_w if len(points) > 1 else pad_l + plot_w / 2
        y = _y(val)
        coords.append(f"{x:.1f},{y:.1f}")

        dot_fill = color
        status_txt = ""
        if higher_is_better is True and len(indexed) >= 3:
            if val >= mean + 0.5 * thresh:
                dot_fill = "#34d399"
                status_txt = " · recovered"
            elif val <= mean - thresh:
                dot_fill = "#f59e0b"
                status_txt = " · below normal"
            else:
                dot_fill = color
        elif higher_is_better is False and len(indexed) >= 3:
            if val <= mean - 0.5 * thresh:
                dot_fill = "#34d399"
                status_txt = " · well recovered"
            elif val >= mean + thresh:
                dot_fill = "#ef4444"
                status_txt = " · elevated"
            else:
                dot_fill = color

        delta = val - mean
        delta_txt = (
            f" ({delta:+.{precision}f} vs avg)"
            if show_baseline and len(indexed) >= 2
            else ""
        )
        val_txt = f"{val:.{precision}f}"
        custom_tip = tooltips[idx] if (tooltips and idx < len(tooltips)) else None
        tip = custom_tip or f"{lbl[5:]} · {val_txt}{unit}{delta_txt}{status_txt}"

        if pos == last_pos:
            dots.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6.2" fill="{dot_fill}" opacity="0.22" />'
            )
        dots.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" fill="{dot_fill}" stroke="#0d131a" stroke-width="0.9">'
            f"<title>{esc(tip)}</title></circle>"
        )

        # Print direct value labels for Weight (<=12 points) or the latest point on HRV/RHR
        if (label_all_points and len(indexed) <= 12) or pos == last_pos:
            lbl_y = y - 7.5 if y > pad_t + 16 else y + 13.5
            anchor = "end" if x > w - pad_r - 18 else ("start" if x < pad_l + 14 else "middle")
            labels_svg.append(
                f'<text x="{x:.1f}" y="{lbl_y:.1f}" text-anchor="{anchor}" '
                f'fill="#e8eef5" font-size="9.5" font-weight="600">{esc(val_txt)}</text>'
            )

        if chart_id:
            hits.append(
                f'<circle class="chart-hit" cx="{x:.1f}" cy="{y:.1f}" r="11" fill="transparent" '
                f'data-chart="{esc(chart_id)}" data-tip="{esc(tip)}">'
                f"<title>{esc(tip)}</title></circle>"
            )

    poly = (
        f'<polyline fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round" '
        f'stroke-linecap="round" opacity="0.9" points="{" ".join(coords)}" />'
        if len(coords) >= 2
        else ""
    )

    x_ticks: list[str] = [
        f'<text x="{pad_l}" y="{h - 4}" fill="#8b9ab0" font-size="9.5">{esc(indexed[0][1][5:])}</text>',
        f'<text x="{w - pad_r}" y="{h - 4}" text-anchor="end" fill="#8b9ab0" font-size="9.5">{esc(indexed[-1][1][5:])}</text>',
    ]
    if len(points) >= 6:
        mid_lbl = points[len(points) // 2][0][5:]
        x_ticks.append(
            f'<text x="{pad_l + plot_w / 2:.1f}" y="{h - 4}" text-anchor="middle" fill="#8b9ab0" font-size="9.5">{esc(mid_lbl)}</text>'
        )

    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img">'
        f"{''.join(grid_parts)}{baseline_svg}{poly}{''.join(dots)}{''.join(labels_svg)}{''.join(hits)}{''.join(x_ticks)}"
        "</svg>"
    )


def _progress_bar(label: str, current: float, target: float, unit: str, color: str) -> str:
    pct = min(100.0, (current / target) * 100.0) if target > 0 else 0.0
    return f"""
      <div class="prog-row">
        <div class="prog-head">
          <span>{esc(label)}</span>
          <span class="mono">{current:.0f}{esc(unit)} / {target:.0f}{esc(unit)}</span>
        </div>
        <div class="prog-track">
          <div class="prog-fill" style="width:{pct:.1f}%;background:{color}"></div>
        </div>
      </div>"""


def _render_meal_rows(items: list[dict[str, Any]], empty_msg: str) -> str:
    rows: list[str] = []
    for m in items:
        sync_badge = f'<span class="badge badge-{esc(m["sync_status"])}">{esc(m["sync_status"])}</span>'
        rows.append(
            "<tr>"
            f'<td class="mono">{esc(m["time"])}</td>'
            f"<td>{esc(m['name'])}</td>"
            f'<td class="mono num">{m["calories"]:.0f}</td>'
            f'<td class="mono num">{m["protein_g"]:.0f}g</td>'
            f'<td class="mono num">{m["fiber_g"]:.0f}g</td>'
            f'<td class="mono num">{m["net_carbs_g"]:.0f}g</td>'
            f"<td>{sync_badge}</td>"
            "</tr>"
        )
    return "\n".join(rows) if rows else f'<tr><td colspan="7" class="muted">{esc(empty_msg)}</td></tr>'


def render_dashboard(service: FitStackService, *, days: int = 30) -> str:
    days = max(7, min(180, int(days)))
    data = service.get_dashboard_data(days=days)
    series = data["series"]
    goals = data["goals"]
    today_totals = data["today_totals"]
    yesterday_totals = data.get("yesterday_totals") or {"date": "", "calories": 0.0, "items": []}
    sync_sched = data.get("sync_schedule") or {}
    yg = data["yesterday_grade"]
    weights = data["weights"]
    workouts = data["recent_workouts"]

    avg_steps = _avg([r["steps"] for r in series])
    avg_sleep = _avg([r["sleep_min"] for r in series])
    avg_protein = _avg([r["protein_g"] for r in series])
    avg_fiber = _avg([r["fiber_g"] for r in series])
    avg_cals = _avg([r["calories_in"] for r in series])
    avg_rhr = _avg([r["resting_hr"] for r in series])
    avg_hrv = _avg([r["hrv_ms"] for r in series])
    latest_rhr = _latest([r["resting_hr"] for r in series])
    latest_hrv = _latest([r["hrv_ms"] for r in series])

    steps_hit_days = sum(
        1 for r in series if r["steps"] is not None and float(r["steps"]) >= float(goals["baseline_steps"])
    )
    steps_tracked_days = sum(1 for r in series if r["steps"] is not None)

    avg_bed_lbl, bed_labels, late_bed_flags = _analyze_bedtimes(series, service.settings.tz, goals)

    creatine_days = sum(1 for r in series if r.get("creatine_logged"))
    logged_meal_days = sum(1 for r in series if r.get("calories_in") is not None)
    creatine_today = bool(series and series[-1].get("creatine_logged"))

    latest_weight = weights[-1]["lbs"] if weights else None
    weight_delta = (
        round(weights[-1]["lbs"] - weights[0]["lbs"], 1) if len(weights) >= 2 else None
    )
    weight_delta_txt = (
        f"{weight_delta:+.1f} lb vs start" if weight_delta is not None else "Sunday weigh-ins"
    )

    # Recovery KPI (latest + delta vs window average)
    rec_val_rhr = f"{latest_rhr:.0f}" if latest_rhr is not None else "—"
    rec_val_hrv = f"{latest_hrv:.0f}" if latest_hrv is not None else "—"
    rec_sub_parts: list[str] = []
    if latest_rhr is not None and avg_rhr is not None:
        rec_sub_parts.append(f"RHR {latest_rhr - avg_rhr:+.0f} vs {avg_rhr:.0f}")
    if latest_hrv is not None and avg_hrv is not None:
        rec_sub_parts.append(f"HRV {latest_hrv - avg_hrv:+.0f} vs {avg_hrv:.0f}")
    rec_sub = " · ".join(rec_sub_parts) if rec_sub_parts else "bpm / ms vs baseline"

    pills = []
    for opt in (7, 14, 30, 90):
        cls = "pill active" if opt == days else "pill"
        pills.append(f'<a class="{cls}" href="/dashboard?days={opt}">{opt}d</a>')

    grade_tiles = []
    for row in series[-14:]:
        ov = row["overall_grade"] or "—"
        cls = _grade_class(row["overall_grade"])
        tip = (
            f"{row['date']} · Overall {ov} | "
            f"Sleep {row['sleep_grade'] or '—'} | "
            f"Activity {row['activity_grade'] or '—'} | "
            f"Food {row['food_grade'] or '—'}"
            + (f" ({row['food_hint']})" if row.get("food_hint") else "")
        )
        grade_tiles.append(
            f'<div class="gtile {cls}" title="{esc(tip)}">'
            f'<div class="gtile-date">{esc(row["date"][5:])}</div>'
            f'<div class="gtile-letter">{esc(ov)}</div>'
            f'<div class="gtile-sub">S:{esc(row["sleep_grade"] or "—")} A:{esc(row["activity_grade"] or "—")} F:{esc(row["food_grade"] or "—")}</div>'
            "</div>"
        )

    today_meals_body = _render_meal_rows(
        today_totals["items"], "No meals logged today yet. Snap a photo in Grok Bot!"
    )
    yesterday_meals_body = _render_meal_rows(
        yesterday_totals["items"], "No meals logged yesterday."
    )
    if sync_sched.get("scheduler_enabled"):
        sync_note = f"Daily Google Health sync: {sync_sched.get('morning_check_time', '07:15')} ET"
    else:
        sync_note = "Manual sync mode (scheduler disabled)"

    workout_rows = []
    for w in workouts[:20]:
        workout_rows.append(
            "<tr>"
            f'<td class="mono">{esc(w["date"])}</td>'
            f'<td><strong>{esc(w["workout"])}</strong></td>'
            f'<td>{esc(w["exercise"])}</td>'
            f'<td class="mono">{esc(w["set_label"])}</td>'
            f'<td class="mono">{esc(w["weight"])}</td>'
            f'<td class="mono">{esc(w["reps"])}</td>'
            f'<td class="muted">{esc(w["notes"])}</td>'
            "</tr>"
        )
    workouts_table_body = (
        "\n".join(workout_rows)
        if workout_rows
        else '<tr><td colspan="7" class="muted">No lift sets logged yet.</td></tr>'
    )

    # Rich tooltips & bar colors for Sleep and Calories
    sleep_tooltips: list[str | None] = []
    sleep_bar_colors: list[str | None] = []
    sleep_target_h = float(goals["sleep_target_min"]) / 60.0
    for idx, r in enumerate(series):
        smin = r.get("sleep_min")
        if smin is None:
            sleep_tooltips.append(f"{r['date'][5:]} · no sleep data")
            sleep_bar_colors.append(None)
            continue
        parts = [f"{r['date'][5:]} · {format_sleep(smin)}"]
        if bed_labels[idx]:
            parts.append(f"Bed {bed_labels[idx]}")
        if r.get("sleep_awake_min") is not None:
            parts.append(f"Awake {int(r['sleep_awake_min'])}m")
        if late_bed_flags[idx]:
            parts.append("(late weeknight)")
            sleep_bar_colors.append("#f59e0b")
        else:
            sleep_bar_colors.append("#a78bfa" if (smin / 60.0) >= sleep_target_h else "#64748b")
        sleep_tooltips.append(" · ".join(parts))

    cal_low = float(goals.get("calorie_low_kcal", 1500))
    cal_high = float(goals.get("calorie_high_kcal", 2600))
    cal_tooltips: list[str | None] = []
    for r in series:
        cin = r.get("calories_in")
        cburn = r.get("calories_burned")
        if cin is None:
            tip = f"{r['date'][5:]} · no food logged"
            if cburn is not None:
                tip += f" · Burned {float(cburn):,.0f} kcal"
            cal_tooltips.append(tip)
        else:
            tip = f"{r['date'][5:]} · In {float(cin):,.0f} kcal"
            if cburn is not None:
                diff = float(cin) - float(cburn)
                tip += f" · Burned {float(cburn):,.0f} ({diff:+,.0f})"
            cal_tooltips.append(tip)

    steps_tooltips = [
        f"{r['date'][5:]} · {int(round(r['steps'])):,} steps"
        if r["steps"] is not None
        else f"{r['date'][5:]} · no watch data"
        for r in series
    ]
    protein_tooltips = [
        f"{r['date'][5:]} · {r['protein_g']:.0f}g protein"
        if r["protein_g"] is not None
        else f"{r['date'][5:]} · no food logged"
        for r in series
    ]
    fiber_tooltips = [
        f"{r['date'][5:]} · {r['fiber_g']:.0f}g fiber"
        if r["fiber_g"] is not None
        else f"{r['date'][5:]} · no food logged"
        for r in series
    ]

    hrv_chart = _svg_line_chart(
        [(r["date"], r["hrv_ms"]) for r in series],
        chart_id="hrv",
        color="#2dd4bf",
        unit=" ms",
        show_baseline=True,
        higher_is_better=True,
        precision=0,
    )
    rhr_chart = _svg_line_chart(
        [(r["date"], r["resting_hr"]) for r in series],
        chart_id="rhr",
        color="#fb7185",
        unit=" bpm",
        show_baseline=True,
        higher_is_better=False,
        precision=0,
    )
    sleep_chart = _svg_bar_chart(
        [(r["date"], round(r["sleep_min"] / 60.0, 2) if r["sleep_min"] is not None else None) for r in series],
        chart_id="sleep",
        target=sleep_target_h,
        color="#a78bfa",
        bar_colors=sleep_bar_colors,
        tooltips=sleep_tooltips,
        unit=" h",
        max_floor=8.5,
    )
    steps_chart = _svg_bar_chart(
        [(r["date"], r["steps"]) for r in series],
        chart_id="steps",
        target=float(goals["baseline_steps"]),
        color="#38bdf8",
        tooltips=steps_tooltips,
        unit=" steps",
        max_floor=8000,
    )
    calories_chart = _svg_bar_chart(
        [(r["date"], r["calories_in"]) for r in series],
        chart_id="calories",
        band=(cal_low, cal_high),
        overlay_points=[(r["date"], r["calories_burned"]) for r in series],
        overlay_color="#94a3b8",
        color="#38bdf8",
        tooltips=cal_tooltips,
        unit=" kcal",
        max_floor=cal_high,
    )
    protein_chart = _svg_bar_chart(
        [(r["date"], r["protein_g"]) for r in series],
        chart_id="protein",
        target=float(goals["protein_target_g"]),
        color="#34d399",
        tooltips=protein_tooltips,
        unit=" g",
        max_floor=160,
    )
    fiber_chart = _svg_bar_chart(
        [(r["date"], r["fiber_g"]) for r in series],
        chart_id="fiber",
        target=float(goals["fiber_target_g"]),
        color="#4ade80",
        tooltips=fiber_tooltips,
        unit=" g",
        max_floor=35,
    )
    weight_chart = _svg_line_chart(
        [(w["date"], w["lbs"]) for w in weights],
        chart_id="weight",
        color="#fbbf24",
        unit=" lb",
        show_baseline=False,
        higher_is_better=None,
        label_all_points=True,
        precision=1,
    )

    hrv_default = (
        f"Latest {latest_hrv:.0f} ms · Avg {avg_hrv:.0f} ms"
        if latest_hrv is not None and avg_hrv is not None
        else "No data yet"
    )
    rhr_default = (
        f"Latest {latest_rhr:.0f} bpm · Avg {avg_rhr:.0f} bpm"
        if latest_rhr is not None and avg_rhr is not None
        else "No data yet"
    )
    sleep_default = (
        f"Avg {format_sleep(avg_sleep)}" + (f" · Bed {avg_bed_lbl}" if avg_bed_lbl else "")
        if avg_sleep is not None
        else f"Target {sleep_target_h:.1f}h"
    )
    steps_default = (
        f"Avg {int(round(avg_steps)):,} · Target {int(goals['baseline_steps']):,}"
        if avg_steps is not None
        else f"Target {int(goals['baseline_steps']):,}"
    )
    cals_default = (
        f"Avg {avg_cals:,.0f} kcal · Zone {int(cal_low):,}–{int(cal_high):,}"
        if avg_cals is not None
        else f"Zone {int(cal_low):,}–{int(cal_high):,} kcal"
    )
    protein_default = (
        f"Avg {avg_protein:.0f}g · Target {int(goals['protein_target_g'])}g"
        if avg_protein is not None
        else f"Target {int(goals['protein_target_g'])}g"
    )
    fiber_default = (
        f"Avg {avg_fiber:.0f}g · Target {int(goals['fiber_target_g'])}g"
        if avg_fiber is not None
        else f"Target {int(goals['fiber_target_g'])}g"
    )
    weight_default = (
        f"Latest {latest_weight:.1f} lb ({weight_delta_txt})"
        if latest_weight is not None
        else "Sunday weigh-ins"
    )

    cutoff_t = _parse_hhmm_time(goals.get("weeknight_bed_cutoff"), time(22, 0))
    cutoff_lbl = _format_clock_12h(((cutoff_t.hour - 12) % 24) * 60 + cutoff_t.minute)
    sleep_kpi_sub = f"Target {format_sleep(goals['sleep_target_min'])}" + (
        f" · Avg bed {avg_bed_lbl}" if avg_bed_lbl else ""
    )
    steps_kpi_sub = f"Baseline {int(goals['baseline_steps']):,}" + (
        f" · {steps_hit_days}/{steps_tracked_days}d hit" if steps_tracked_days else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>FITstack — Health Dashboard</title>
  <style>
    :root {{
      --bg: #0d131a;
      --card: #151e28;
      --card-2: #1b2634;
      --border: #263445;
      --text: #e8eef5;
      --muted: #8b9ab0;
      --accent: #38bdf8;
      --green: #34d399;
      --amber: #f59e0b;
      --coral: #fb7185;
      --violet: #a78bfa;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      line-height: 1.45;
    }}
    .wrap {{
      max-width: 1180px;
      margin: 0 auto;
      padding: 1.25rem 1rem 3rem;
    }}
    header {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      margin-bottom: 1rem;
    }}
    .brand h1 {{ margin: 0; font-size: 1.4rem; letter-spacing: -0.02em; }}
    .brand p {{ margin: 0.15rem 0 0; font-size: 0.85rem; color: var(--muted); }}
    .nav {{ display: flex; align-items: center; gap: 0.4rem; flex-wrap: wrap; }}
    .pill {{
      color: var(--muted);
      text-decoration: none;
      background: var(--card);
      border: 1px solid var(--border);
      padding: 0.32rem 0.65rem;
      border-radius: 999px;
      font-size: 0.82rem;
      cursor: pointer;
      font-family: inherit;
    }}
    .pill.active, .pill:hover {{ color: var(--text); border-color: var(--accent); }}
    .banner {{
      background: linear-gradient(135deg, #162230, #192634);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 0.9rem 1.1rem;
      margin-bottom: 1rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }}
    .banner-strip {{ font-size: 0.95rem; font-weight: 500; }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 0.75rem;
      margin-bottom: 1rem;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 0.95rem 1.05rem;
    }}
    .card-gap {{ margin-bottom: 0.85rem; }}
    .kpi-label {{ font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
    .kpi-val {{ font-size: 1.42rem; font-weight: 700; margin: 0.2rem 0 0.12rem; font-variant-numeric: tabular-nums; }}
    .kpi-sub {{ font-size: 0.76rem; color: var(--muted); }}
    .grid-2 {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(330px, 1fr));
      gap: 0.85rem;
      margin-bottom: 0.85rem;
    }}
    h2 {{
      margin: 0 0 0.55rem;
      font-size: 0.83rem;
      text-transform: uppercase;
      letter-spacing: 0.07em;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: baseline;
      gap: 0.35rem 0.65rem;
    }}
    .chart-readout {{
      font-size: 0.78rem;
      text-transform: none;
      letter-spacing: 0;
      font-weight: 500;
      color: var(--text);
      font-variant-numeric: tabular-nums;
    }}
    .chart-readout.active-tip {{ color: var(--accent); }}
    .chart-legend {{
      margin: -0.25rem 0 0.45rem;
      font-size: 0.73rem;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      gap: 0.3rem 0.75rem;
      align-items: center;
    }}
    .lg-dot {{
      display: inline-block;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      margin-right: 0.25rem;
      vertical-align: middle;
    }}
    .mono {{ font-variant-numeric: tabular-nums; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
    .num {{ text-align: right; }}
    .muted {{ color: var(--muted); }}
    .prog-row {{ margin-bottom: 0.65rem; }}
    .prog-row:last-child {{ margin-bottom: 0; }}
    .prog-head {{ display: flex; justify-content: space-between; font-size: 0.85rem; margin-bottom: 0.22rem; }}
    .prog-track {{ height: 8px; background: var(--card-2); border-radius: 999px; overflow: hidden; }}
    .prog-fill {{ height: 100%; border-radius: 999px; }}
    .chart-svg {{ width: 100%; height: auto; display: block; }}
    .chart-hit {{ cursor: pointer; }}
    .empty-chart {{ color: var(--muted); font-size: 0.85rem; padding: 1.5rem 0; text-align: center; }}
    .grade-strip-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(74px, 1fr)); gap: 0.45rem; }}
    .gtile {{ border-radius: 10px; padding: 0.45rem 0.35rem; text-align: center; border: 1px solid var(--border); background: var(--card-2); }}
    .gtile-date {{ font-size: 0.68rem; color: var(--muted); }}
    .gtile-letter {{ font-size: 1.15rem; font-weight: 700; margin: 0.1rem 0; }}
    .gtile-sub {{ font-size: 0.62rem; color: var(--muted); }}
    .grade-a {{ border-color: rgba(52, 211, 153, 0.5); background: rgba(52, 211, 153, 0.1); }}
    .grade-b {{ border-color: rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.1); }}
    .grade-c {{ border-color: rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.1); }}
    .grade-low {{ border-color: rgba(251, 113, 133, 0.5); background: rgba(251, 113, 133, 0.1); }}
    .food-head {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      margin-bottom: 0.55rem;
    }}
    .food-head h2 {{ margin: 0; }}
    .food-tabs {{ display: flex; align-items: center; gap: 0.35rem; flex-wrap: wrap; }}
    .tab-btn {{
      background: var(--card-2);
      color: var(--muted);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 0.22rem 0.65rem;
      font-size: 0.76rem;
      cursor: pointer;
      font-family: inherit;
    }}
    .tab-btn.active {{ color: var(--text); border-color: var(--accent); background: rgba(56, 189, 248, 0.12); }}
    .sync-meta {{ font-size: 0.75rem; color: var(--muted); margin-bottom: 0.5rem; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.84rem; }}
    th, td {{ text-align: left; padding: 0.45rem 0.5rem; border-bottom: 1px solid var(--border); }}
    th {{ font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }}
    tr:last-child td {{ border-bottom: none; }}
    .table-wrap {{ overflow-x: auto; }}
    .badge {{ display: inline-block; font-size: 0.68rem; padding: 0.1rem 0.42rem; border-radius: 999px; text-transform: uppercase; letter-spacing: 0.04em; }}
    .badge-synced {{ background: rgba(52, 211, 153, 0.15); color: #34d399; }}
    .badge-pending {{ background: rgba(56, 189, 248, 0.15); color: #38bdf8; }}
    .badge-skipped {{ background: rgba(139, 154, 176, 0.15); color: #94a3b8; }}
    .badge-error {{ background: rgba(251, 113, 133, 0.18); color: #fb7185; }}
    .hidden {{ display: none; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <h1>FITstack</h1>
        <p>Personal Health Dashboard &middot; Updated {esc(data["today"])}</p>
      </div>
      <nav class="nav">
        {"".join(pills)}
        <a class="pill" href="/">Kitchen Picks</a>
      </nav>
    </header>

    <div class="banner">
      <div class="banner-strip">{esc(data["yesterday_grade_strip"])}</div>
      <div class="mono muted">Overall: <strong>{esc(yg.get("overall") or "—")}</strong></div>
    </div>

    <div class="kpi-grid">
      <div class="card">
        <div class="kpi-label">Avg Sleep ({days}d)</div>
        <div class="kpi-val">{esc(format_sleep(avg_sleep)) if avg_sleep is not None else "—"}</div>
        <div class="kpi-sub">{esc(sleep_kpi_sub)}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Avg Steps ({days}d)</div>
        <div class="kpi-val">{f"{int(round(avg_steps)):,}" if avg_steps is not None else "—"}</div>
        <div class="kpi-sub">{esc(steps_kpi_sub)}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Avg Protein / Fiber</div>
        <div class="kpi-val">{f"{avg_protein:.0f}g" if avg_protein is not None else "—"} / {f"{avg_fiber:.0f}g" if avg_fiber is not None else "—"}</div>
        <div class="kpi-sub">Target {int(goals["protein_target_g"])}g / {int(goals["fiber_target_g"])}g</div>
      </div>
      <div class="card">
        <div class="kpi-label">Recovery (RHR / HRV)</div>
        <div class="kpi-val">{esc(rec_val_rhr)} bpm · {esc(rec_val_hrv)} ms</div>
        <div class="kpi-sub">{esc(rec_sub)}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Creatine</div>
        <div class="kpi-val">{creatine_days}/{max(1, logged_meal_days)}d</div>
        <div class="kpi-sub">Today: {"Logged ✓" if creatine_today else "Not logged yet"}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Latest Weight</div>
        <div class="kpi-val">{f"{latest_weight:.1f} lb" if latest_weight is not None else "—"}</div>
        <div class="kpi-sub">{esc(weight_delta_txt)}</div>
      </div>
    </div>

    <div class="grid-2">
      <section class="card">
        <h2>Today's Macros <span class="mono">{today_totals["net_carbs_g"]:.0f}g net carbs</span></h2>
        {_progress_bar("Calories", today_totals["calories"], float(goals["calorie_high_kcal"]), " kcal", "#38bdf8")}
        {_progress_bar("Protein", today_totals["protein_g"], float(goals["protein_target_g"]), "g", "#34d399")}
        {_progress_bar("Fiber", today_totals["fiber_g"], float(goals["fiber_target_g"]), "g", "#4ade80")}
      </section>

      <section class="card">
        <h2>Recent Daily Grades (14d)</h2>
        <div class="grade-strip-grid">
          {"".join(grade_tiles)}
        </div>
      </section>
    </div>

    <div class="grid-2">
      <section class="card">
        <h2>Heart Rate Variability <span class="chart-readout" id="readout-hrv" data-default="{esc(hrv_default)}">{esc(hrv_default)}</span></h2>
        <div class="chart-legend">
          <span>Higher = better recovery</span>
          <span><i class="lg-dot" style="background:#34d399"></i>recovered</span>
          <span><i class="lg-dot" style="background:#f59e0b"></i>dipped</span>
          <span>band = normal &plusmn;1 SD</span>
        </div>
        {hrv_chart}
      </section>

      <section class="card">
        <h2>Resting Heart Rate <span class="chart-readout" id="readout-rhr" data-default="{esc(rhr_default)}">{esc(rhr_default)}</span></h2>
        <div class="chart-legend">
          <span>Lower = better recovery</span>
          <span><i class="lg-dot" style="background:#34d399"></i>low</span>
          <span><i class="lg-dot" style="background:#ef4444"></i>elevated</span>
          <span>band = normal &plusmn;1 SD</span>
        </div>
        {rhr_chart}
      </section>

      <section class="card">
        <h2>Sleep Hours <span class="chart-readout" id="readout-sleep" data-default="{esc(sleep_default)}">{esc(sleep_default)}</span></h2>
        <div class="chart-legend">
          <span>dashed = {sleep_target_h:.1f}h target</span>
          <span><i class="lg-dot" style="background:#f59e0b"></i>late weeknight bed (&ge; {esc(cutoff_lbl)})</span>
        </div>
        {sleep_chart}
      </section>

      <section class="card">
        <h2>Steps <span class="chart-readout" id="readout-steps" data-default="{esc(steps_default)}">{esc(steps_default)}</span></h2>
        {steps_chart}
      </section>

      <section class="card">
        <h2>Daily Calories <span class="chart-readout" id="readout-calories" data-default="{esc(cals_default)}">{esc(cals_default)}</span></h2>
        <div class="chart-legend">
          <span>shaded = target zone ({int(cal_low):,}–{int(cal_high):,})</span>
          <span>dashed = watch burn</span>
        </div>
        {calories_chart}
      </section>

      <section class="card">
        <h2>Daily Protein (g) <span class="chart-readout" id="readout-protein" data-default="{esc(protein_default)}">{esc(protein_default)}</span></h2>
        {protein_chart}
      </section>

      <section class="card">
        <h2>Daily Fiber (g) <span class="chart-readout" id="readout-fiber" data-default="{esc(fiber_default)}">{esc(fiber_default)}</span></h2>
        {fiber_chart}
      </section>

      <section class="card">
        <h2>Weight Trend <span class="chart-readout" id="readout-weight" data-default="{esc(weight_default)}">{esc(weight_default)}</span></h2>
        {weight_chart}
      </section>
    </div>

    <section class="card card-gap">
      <div class="food-head">
        <h2>Food Log</h2>
        <div class="food-tabs">
          <button type="button" class="tab-btn active" id="tab-today" onclick="switchFoodDay('today')">Today ({today_totals["calories"]:.0f} kcal)</button>
          <button type="button" class="tab-btn" id="tab-yesterday" onclick="switchFoodDay('yesterday')">Yesterday ({yesterday_totals["calories"]:.0f} kcal)</button>
        </div>
      </div>
      <div class="sync-meta">{esc(sync_note)} &middot; Tap or hover any chart bar/dot for exact values.</div>
      <div class="table-wrap" id="food-today">
        <table>
          <thead>
            <tr><th>Time</th><th>Item</th><th class="num">Cal</th><th class="num">Pro</th><th class="num">Fib</th><th class="num">Net C</th><th>Sync</th></tr>
          </thead>
          <tbody>
            {today_meals_body}
          </tbody>
        </table>
      </div>
      <div class="table-wrap hidden" id="food-yesterday">
        <table>
          <thead>
            <tr><th>Time</th><th>Item</th><th class="num">Cal</th><th class="num">Pro</th><th class="num">Fib</th><th class="num">Net C</th><th>Sync</th></tr>
          </thead>
          <tbody>
            {yesterday_meals_body}
          </tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <h2>Recent Lift Logs</h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Date</th><th>Workout</th><th>Exercise</th><th>Set</th><th>Weight</th><th>Reps</th><th>Notes</th></tr>
          </thead>
          <tbody>
            {workouts_table_body}
          </tbody>
        </table>
      </div>
    </section>
  </div>
  <script>
    function setChartReadout(chartId, text, active) {{
      const el = document.getElementById("readout-" + chartId);
      if (!el) return;
      el.textContent = active ? text : (el.dataset.default || "");
      el.classList.toggle("active-tip", !!active);
    }}
    document.querySelectorAll(".chart-hit").forEach(hit => {{
      const cid = hit.dataset.chart;
      const tip = hit.dataset.tip || "";
      hit.addEventListener("mouseenter", () => setChartReadout(cid, tip, true));
      hit.addEventListener("mouseleave", () => setChartReadout(cid, "", false));
      hit.addEventListener("click", (e) => {{
        e.stopPropagation();
        setChartReadout(cid, tip, true);
      }});
    }});
    document.addEventListener("click", () => {{
      document.querySelectorAll(".chart-readout.active-tip").forEach(el => {{
        el.textContent = el.dataset.default || "";
        el.classList.remove("active-tip");
      }});
    }});
    function switchFoodDay(which) {{
      const isToday = which === "today";
      document.getElementById("food-today").classList.toggle("hidden", !isToday);
      document.getElementById("food-yesterday").classList.toggle("hidden", isToday);
      document.getElementById("tab-today").classList.toggle("active", isToday);
      document.getElementById("tab-yesterday").classList.toggle("active", !isToday);
    }}
  </script>
</body>
</html>
"""
