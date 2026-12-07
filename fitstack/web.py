"""Server-rendered HTML views for FITstack:
  - /           Kitchen Picks (actionable, visual household meal & grocery board, zero journal leaks)
  - /dashboard  Private Health Dashboard (macros, trends, sleep, HRV/RHR, weight, creatine, lifts, grades)
"""

from __future__ import annotations

import html
import re
from datetime import date, timedelta
from typing import Any

from fitstack.grading import format_grade_strip, format_sleep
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


def _svg_bar_chart(
    points: list[tuple[str, float | None]],
    *,
    target: float | None = None,
    color: str = "#38bdf8",
    unit: str = "",
    max_floor: float = 10.0,
) -> str:
    w, h = 420, 120
    pad_l, pad_r, pad_t, pad_b = 8, 8, 12, 18
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    vals = [v for _, v in points if v is not None]
    max_val = max([max_floor, target or 0.0] + vals) * 1.12
    n = max(1, len(points))
    step = plot_w / n
    bar_w = max(3.0, min(18.0, step * 0.68))

    rects = []
    for i, (label, val) in enumerate(points):
        x = pad_l + i * step + (step - bar_w) / 2
        if val is None or val <= 0:
            rects.append(
                f'<rect x="{x:.1f}" y="{pad_t + plot_h - 2:.1f}" width="{bar_w:.1f}" height="2" rx="1" fill="#263240">'
                f"<title>{esc(label)}: no data</title></rect>"
            )
            continue
        bh = max(2.0, (val / max_val) * plot_h)
        y = pad_t + plot_h - bh
        fill = color if (target is None or val >= target) else "#64748b"
        rects.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{fill}">'
            f"<title>{esc(label)}: {val:,.1f}{esc(unit)}</title></rect>"
        )

    target_line = ""
    if target is not None and max_val > 0:
        ty = pad_t + plot_h - (target / max_val) * plot_h
        target_line = (
            f'<line x1="{pad_l}" y1="{ty:.1f}" x2="{w - pad_r}" y2="{ty:.1f}" '
            f'stroke="#f59e0b" stroke-dasharray="4 3" stroke-width="1.2" opacity="0.85" />'
        )

    first_lbl = points[0][0][5:] if points else ""
    last_lbl = points[-1][0][5:] if points else ""
    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img">'
        f"{target_line}{''.join(rects)}"
        f'<text x="{pad_l}" y="{h - 3}" fill="#8b9ab0" font-size="10">{esc(first_lbl)}</text>'
        f'<text x="{w - pad_r}" y="{h - 3}" text-anchor="end" fill="#8b9ab0" font-size="10">{esc(last_lbl)}</text>'
        "</svg>"
    )


def _svg_line_chart(
    points: list[tuple[str, float | None]],
    *,
    color: str = "#34d399",
    unit: str = "",
) -> str:
    w, h = 420, 120
    pad_l, pad_r, pad_t, pad_b = 10, 10, 14, 18
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b
    indexed = [(i, lbl, float(v)) for i, (lbl, v) in enumerate(points) if v is not None]
    if not indexed:
        return '<div class="empty-chart">No watch or log data in this window yet.</div>'
    vals = [v for _, _, v in indexed]
    lo = min(vals)
    hi = max(vals)
    span = (hi - lo) if hi > lo else max(1.0, hi * 0.1)
    lo -= span * 0.15
    hi += span * 0.15
    n = max(1, len(points) - 1)

    coords = []
    dots = []
    for idx, lbl, val in indexed:
        x = pad_l + (idx / n) * plot_w if len(points) > 1 else pad_l + plot_w / 2
        y = pad_t + plot_h - ((val - lo) / (hi - lo)) * plot_h
        coords.append(f"{x:.1f},{y:.1f}")
        dots.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.2" fill="{color}">'
            f"<title>{esc(lbl)}: {val:.1f}{esc(unit)}</title></circle>"
        )

    poly = (
        f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(coords)}" />'
        if len(coords) >= 2
        else ""
    )
    first_lbl = indexed[0][1][5:]
    last_lbl = indexed[-1][1][5:]
    return (
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img">'
        f"{poly}{''.join(dots)}"
        f'<text x="{pad_l}" y="{h - 3}" fill="#8b9ab0" font-size="10">{esc(first_lbl)}</text>'
        f'<text x="{w - pad_r}" y="{h - 3}" text-anchor="end" fill="#8b9ab0" font-size="10">{esc(last_lbl)}</text>'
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


def render_dashboard(service: FitStackService, *, days: int = 30) -> str:
    days = max(7, min(180, int(days)))
    data = service.get_dashboard_data(days=days)
    series = data["series"]
    goals = data["goals"]
    today_totals = data["today_totals"]
    yg = data["yesterday_grade"]
    weights = data["weights"]
    workouts = data["recent_workouts"]

    avg_steps = _avg([r["steps"] for r in series])
    avg_sleep = _avg([r["sleep_min"] for r in series])
    avg_protein = _avg([r["protein_g"] for r in series])
    avg_fiber = _avg([r["fiber_g"] for r in series])
    avg_rhr = _avg([r["resting_hr"] for r in series])
    avg_hrv = _avg([r["hrv_ms"] for r in series])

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

    today_meal_rows = []
    for m in today_totals["items"]:
        sync_badge = f'<span class="badge badge-{esc(m["sync_status"])}">{esc(m["sync_status"])}</span>'
        today_meal_rows.append(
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
    meals_table_body = (
        "\n".join(today_meal_rows)
        if today_meal_rows
        else '<tr><td colspan="7" class="muted">No meals logged today yet. Snap a photo in Grok Bot!</td></tr>'
    )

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

    steps_chart = _svg_bar_chart(
        [(r["date"], r["steps"]) for r in series],
        target=float(goals["baseline_steps"]),
        color="#38bdf8",
        unit=" steps",
        max_floor=8000,
    )
    sleep_chart = _svg_bar_chart(
        [(r["date"], round(r["sleep_min"] / 60.0, 2) if r["sleep_min"] is not None else None) for r in series],
        target=float(goals["sleep_target_min"]) / 60.0,
        color="#a78bfa",
        unit=" h",
        max_floor=8.5,
    )
    protein_chart = _svg_bar_chart(
        [(r["date"], r["protein_g"]) for r in series],
        target=float(goals["protein_target_g"]),
        color="#34d399",
        unit=" g",
        max_floor=160,
    )
    fiber_chart = _svg_bar_chart(
        [(r["date"], r["fiber_g"]) for r in series],
        target=float(goals["fiber_target_g"]),
        color="#4ade80",
        unit=" g",
        max_floor=35,
    )
    hrv_chart = _svg_line_chart([(r["date"], r["hrv_ms"]) for r in series], color="#2dd4bf", unit=" ms")
    rhr_chart = _svg_line_chart([(r["date"], r["resting_hr"]) for r in series], color="#fb7185", unit=" bpm")
    weight_chart = _svg_line_chart([(w["date"], w["lbs"]) for w in weights], color="#fbbf24", unit=" lb")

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
      grid-template-columns: repeat(auto-fit, minmax(165px, 1fr));
      gap: 0.75rem;
      margin-bottom: 1rem;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 0.95rem 1.05rem;
    }}
    .kpi-label {{ font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
    .kpi-val {{ font-size: 1.48rem; font-weight: 700; margin: 0.2rem 0 0.1rem; font-variant-numeric: tabular-nums; }}
    .kpi-sub {{ font-size: 0.78rem; color: var(--muted); }}
    .grid-2 {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(330px, 1fr));
      gap: 0.85rem;
      margin-bottom: 0.85rem;
    }}
    h2 {{
      margin: 0 0 0.65rem;
      font-size: 0.85rem;
      text-transform: uppercase;
      letter-spacing: 0.07em;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      align-items: center;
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
        <div class="kpi-sub">Target {format_sleep(goals["sleep_target_min"])}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Avg Steps ({days}d)</div>
        <div class="kpi-val">{f"{int(round(avg_steps)):,}" if avg_steps is not None else "—"}</div>
        <div class="kpi-sub">Baseline {int(goals["baseline_steps"]):,}</div>
      </div>
      <div class="card">
        <div class="kpi-label">Avg Protein / Fiber</div>
        <div class="kpi-val">{f"{avg_protein:.0f}g" if avg_protein is not None else "—"} / {f"{avg_fiber:.0f}g" if avg_fiber is not None else "—"}</div>
        <div class="kpi-sub">Target {int(goals["protein_target_g"])}g / {int(goals["fiber_target_g"])}g</div>
      </div>
      <div class="card">
        <div class="kpi-label">Avg RHR / HRV</div>
        <div class="kpi-val">{f"{avg_rhr:.0f}" if avg_rhr is not None else "—"} / {f"{avg_hrv:.0f}" if avg_hrv is not None else "—"}</div>
        <div class="kpi-sub">bpm / ms RMSSD</div>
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
        <h2>Steps <span class="muted">dashed = {int(goals["baseline_steps"]):,}</span></h2>
        {steps_chart}
      </section>
      <section class="card">
        <h2>Sleep Hours <span class="muted">dashed = {goals["sleep_target_min"] / 60:.1f}h</span></h2>
        {sleep_chart}
      </section>
      <section class="card">
        <h2>Daily Protein (g) <span class="muted">dashed = {int(goals["protein_target_g"])}g</span></h2>
        {protein_chart}
      </section>
      <section class="card">
        <h2>Daily Fiber (g) <span class="muted">dashed = {int(goals["fiber_target_g"])}g</span></h2>
        {fiber_chart}
      </section>
      <section class="card">
        <h2>HRV (ms RMSSD)</h2>
        {hrv_chart}
      </section>
      <section class="card">
        <h2>Resting Heart Rate (bpm)</h2>
        {rhr_chart}
      </section>
    </div>

    <div class="grid-2">
      <section class="card">
        <h2>Today's Food Log <span class="mono">{today_totals["calories"]:.0f} kcal</span></h2>
        <div class="table-wrap">
          <table>
            <thead>
              <tr><th>Time</th><th>Item</th><th class="num">Cal</th><th class="num">Pro</th><th class="num">Fib</th><th class="num">Net C</th><th>Sync</th></tr>
            </thead>
            <tbody>
              {meals_table_body}
            </tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <h2>Weight Trend (Sunday Weigh-Ins)</h2>
        {weight_chart}
      </section>
    </div>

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
</body>
</html>
"""
