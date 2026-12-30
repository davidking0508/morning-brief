from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
import requests
from dotenv import load_dotenv
from google import genai
from market_data import fetch_stock_fundamentals, resolve_yfinance_symbol

load_dotenv()
client = genai.Client()

BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
HISTORY_PATH = BASE_DIR / "history.json"
MODEL = "gemini-helium"
TAVILY_URL = "https://api.tavily.com/search"

# Block low-signal automated finance content farms
EXCLUDE_DOMAINS = [
    "247wallst.com",
    "fool.com",
    "benzinga.com",
    "insidermonkey.com",
    "simplywall.st",
    "zacks.com",
    "investorplace.com",
    "tipranks.com",
    "tracxn.com",
    "crunchbase.com",
    "pitchbook.com",
    "stockanalysis.com",
    "macrotrends.net",
    "companiesmarketcap.com",
    "marketscreener.com",
]

NEWS_SYSTEM_INSTRUCTION = """You are a ruthless, high-signal intelligence analyst writing a daily briefing for an investor and future business founder in South Africa.

STRICT EDITORIAL RULES:
1. HARD FACTS & REAL CONTEXT: Report major concrete developments—geopolitical crises, military actions, bills/legislation, central bank moves, tariffs, corporate earnings, M&A, infrastructure shifts, and frontier AI releases. Give real substance, numbers, and cause-and-effect so the reader truly understands what happened—never shallow one-liners, and never bloated walls of text.
2. EVENT RECENCY (CRITICAL): Verify when the underlying event ACTUALLY happened—not just the article's publish date. Strictly skip resolved incidents from weeks earlier (e.g., an old cyberattack or earnings recap) being mentioned inside a year-end retrospective, only reports within the last week are eligible, unless providing an update on an ongoing situation of significance that begun outside that window.
3. ZERO NOISE: Strictly ban opinion columns, "Person of the Year" awards, culture-war/activism fluff, lifestyle pieces, and clickbait.
4. ZERO REPETITION:
   - Never repeat stories listed under RECENTLY COVERED unless there is a major net-new development today.
   - Never repeat a story between sections (if Nvidia/SpaceX/Anthropic is covered in Frontier AI, do NOT repeat it in Why Today's Movers Moved).
   - Never include "Quiet Radar" or "No updates for X, Y, Z" filler lines.
5. CLEAN MOBILE STRUCTURE: Always separate distinct paragraphs with TWO newlines (a full blank line). Format every major bullet as:
   - **Factual Title:** 2–3 tight sentences with key numbers and context. **Why it matters:** 1 sharp sentence on the real-world/market impact. [Source](exact_url_from_excerpts)
6. GROUNDED ONLY: Only use facts and URLs present in the provided search results. Never contradict the verified live prices provided."""

OPPORTUNITY_SYSTEM_INSTRUCTION = """You are a disciplined, Buffett-inspired equity research scout helping a South African investor and future founder discover under-the-radar public companies to study.

STRICT SCOUTING RULES:
1. NO WATCHLIST REPEATS, NO MEGA-CAPS, NO RECENTLY PITCHED TICKERS: Never pick anything on the excluded list or obvious household mega-caps.
2. REAL PROFITABLE / REVENUE-GENERATING PUBLIC STOCKS ONLY: Must trade on a major exchange (JSE, NYSE, NASDAQ, LSE, etc.). No pre-revenue hype stocks, meme coins, or penny pumps.
3. MUST FIT A REAL INVESTOR SETUP anchored by a concrete catalyst in the provided articles:
   - Mispriced Quality (strong business hit by temporary fear)
   - Fundamental Inflection (earnings beat, contract win, turnaround, spin-off, regulatory tailwind)
   - Picks & Shovels (quiet supplier capturing cash flow from a major wave)
4. STAY SKEPTICAL: Give equal weight to the upside AND the bear case. Never cite automated analyst price targets as proof a stock is cheap.
5. OUTPUT STRICT VALID JSON ONLY (no markdown prose outside the JSON object)."""


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_history() -> dict:
    if not HISTORY_PATH.exists():
        return {"covered_stories": [], "pitched_tickers": []}
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"covered_stories": [], "pitched_tickers": []}


def save_history(history: dict) -> None:
    # Keep the file lean: last 45 covered story titles & last 30 pitched tickers
    history["covered_stories"] = history.get("covered_stories", [])[-45:]
    history["pitched_tickers"] = history.get("pitched_tickers", [])[-30:]
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def call_gemini(
    system_instruction: str,
    prompt: str,
    thinking_level: str = "high",
    attempts: int = 2,
) -> str:
    """Calls Gemini at high thinking with a 6-min timeout so deep runs never cut off early."""
    for attempt in range(1, attempts + 1):
        start = time.time()
        try:
            print(
                f"   -> Calling Gemini ({thinking_level} thinking, attempt {attempt}/{attempts})...",
                flush=True,
            )
            interaction = client.interactions.create(
                model=MODEL,
                system_instruction=system_instruction,
                input=prompt,
                generation_config={"thinking_level": thinking_level},
                timeout=360.0,
            )
            elapsed = time.time() - start
            print(f"   -> Gemini responded in {elapsed:.1f}s.", flush=True)
            return interaction.output_text
        except Exception as e:
            if attempt == attempts:
                raise
            print(f"   -> Gemini call failed ({e}). Waiting 30s before retry...", flush=True)
            time.sleep(30)


def tavily_search(
    query: str,
    max_results: int = 5,
    time_range: str = "day",
    fallback_week: bool = False,
) -> str:
    """Searches live news via Tavily, filters content farms, and returns excerpts + URLs."""
    tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
    headers = {"Content-Type": "application/json"}

    if tavily_key:
        headers["Authorization"] = f"Bearer {tavily_key}"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"

    def _run_query(window: str) -> list[dict]:
        payload = {
            "query": query,
            "topic": "news",
            "search_depth": "basic",
            "time_range": window,
            "max_results": max_results,
            "exclude_domains": EXCLUDE_DOMAINS,
        }
        resp = requests.post(TAVILY_URL, headers=headers, json=payload, timeout=20)
        if resp.status_code == 429:
            print(
                "Note: Tavily limit hit. Add a free key (1,000/mo, no card) "
                "from app.tavily.com as TAVILY_API_KEY=tvly-... in .env"
            )
            return []
        resp.raise_for_status()
        return resp.json().get("results", [])

    try:
        results = _run_query(time_range)
        # If a strict 24h window is quiet (e.g., holiday/weekend), automatically widen to 7 days
        if fallback_week and time_range == "day" and len(results) < 2:
            time.sleep(0.4)
            results = _run_query("week")

        if not results:
            return "No recent articles found."

        formatted = []
        for item in results:
            title = item.get("title", "Untitled")
            date = item.get("published_date", "")
            url = item.get("url", "")
            content = item.get("content", "").strip()[:850]
            formatted.append(
                f"- TITLE: {title} ({date})\n  URL: {url}\n  EXCERPT: {content}"
            )
        return "\n".join(formatted)
    except Exception as e:
        print(f"Warning: search failed for '{query}' ({e})")
        return "Search unavailable."


def gather_news_context(notable_movers: list[dict]) -> str:
    """Runs 6 targeted searches covering world crises, SA, macro, AI, stock movers, and crypto."""
    equity_movers = [m["name"] for m in notable_movers if not m["symbol"].endswith("-USD")]
    mover_names = " ".join(equity_movers[:4]) if equity_movers else "ASML Impala Platinum Alibaba Tesla"

    searches = [
        (
            "GLOBAL FLASHPOINTS & MAJOR WORLD EVENTS (24H)",
            "major breaking world news military strike conflict war sanctions government crisis diplomacy",
            "day",
            False,
            6,
        ),
        (
            "SOUTH AFRICA ECONOMY, POLICY & BUSINESS",
            "South Africa economy SARB Eskom JSE Treasury legislation business news",
            "day",
            True,
            5,
        ),
        (
            "US & GLOBAL MACRO / MARKETS",
            "Federal Reserve interest rates inflation S&P 500 Treasury yields tariffs oil commodities",
            "day",
            False,
            5,
        ),
        (
            "FRONTIER AI & COMPUTE",
            "Anthropic OpenAI Nvidia Google DeepMind xAI SpaceXSI AI model release chips compute",
            "day",
            True,
            6,
        ),
        (
            "TODAY'S BIGGEST STOCK MOVERS",
            f"{mover_names} stock price surge drop earnings analyst catalyst why moved",
            "day",
            True,
            6,
        ),
        (
            "CRYPTO MARKET PULSE",
            "Bitcoin Ethereum Solana crypto market ETF flows on-chain liquidation news",
            "day",
            False,
            5,
        ),
    ]

    blocks = []
    for label, query, window, fb_week, limit in searches:
        blocks.append(f"=== SOURCE ARTICLES: {label} ===")
        blocks.append(
            tavily_search(query, max_results=limit, time_range=window, fallback_week=fb_week)
        )
        blocks.append("")
        time.sleep(0.4)

    return "\n".join(blocks)


def _record_covered_titles(brief_text: str) -> None:
    """Extracts today's headline titles and saves them to history.json to stop repeats."""
    titles = re.findall(r"-\s+\*\*(.+?):\*\*", brief_text)
    if not titles:
        return
    history = load_history()
    today_iso = datetime.now().strftime("%Y-%m-%d")
    existing = {item["title"] for item in history["covered_stories"]}
    for t in titles:
        clean = t.strip()
        if clean not in existing:
            history["covered_stories"].append({"date": today_iso, "title": clean})
    save_history(history)


def get_hard_news(
    market_snapshot: str = "", notable_movers: list[dict] | None = None
) -> str:
    """Call 1: Synthesizes high-signal world, SA, macro, AI, mover, and crypto news."""
    today = datetime.now().strftime("%A, %d %B %Y")
    notable_movers = notable_movers or []
    history = load_history()

    recent_titles = [item["title"] for item in history.get("covered_stories", [])[-18:]]
    recent_block = (
        "RECENTLY COVERED STORIES (DO NOT REPEAT unless there is a major net-new development today):\n"
        + "\n".join(f"- {t}" for t in recent_titles)
        if recent_titles
        else "RECENTLY COVERED STORIES: None yet."
    )

    movers_summary = (
        "\n".join(
            f"- {m['name']} ({m['symbol']}): {m.get('formatted_price', '')} "
            f"({m['pct_1d']:+.2f}% 1D, {m['pct_5d']:+.1f}% 5D, Z={m['z_score']:+.1f}σ)"
            for m in notable_movers
        )
        if notable_movers
        else "None specified."
    )

    print("   -> Pulling live articles across 5 intelligence feeds...", flush=True)
    raw_articles = gather_news_context(notable_movers)

    prompt = f"""Today is {today}. Read the live article excerpts below and write a rich, high-signal, well-structured morning briefing. Keep real depth, key numbers, and context—just cut filler, fluff, and repetition.

{recent_block}

LIVE VERIFIED MARKET DASHBOARD (SINGLE SOURCE OF TRUTH — never contradict these prices):
{market_snapshot}

TODAY'S BIGGEST / UNUSUAL STOCK MOVERS TO EXPLAIN:
{movers_summary}

{raw_articles}

Organize your response into these exact sections (with a `---` divider between sections and blank lines between paragraphs):

### 1. 🌍 GLOBAL FLASHPOINTS & MAJOR WORLD EVENTS
- 2–3 of the most important breaking geopolitical, military, diplomatic, or major legislative events globally (including major non-US crises, wars, strikes, sanctions, or shifts in global power). Give real factual context + why it matters + clickable `[Source](url)`.

### 2. 🇿🇦 SOUTH AFRICA — ECONOMY, POLICY & BUSINESS
- 2–3 concrete SA economic, policy, infrastructure, or JSE corporate updates (skip anything already in RECENTLY COVERED unless there is a brand-new development). Include clickable `[Source](url)`.

### 3. 📈 US & GLOBAL MACRO / MARKETS
- 2–3 substantive market-moving macro stories (Fed/rates, inflation, tariffs, commodities, or major equity/sector drivers). Include clickable `[Source](url)`.

### 4. 🤖 FRONTIER AI DEEP-DIVE
Write 2 crisp, clearly separated paragraphs (leave a blank line between them!) covering concrete model launches, compute/silicon deals, or strategic shifts across Anthropic, OpenAI, Nvidia, Google DeepMind, SpaceXSI, or rising labs—ending with **who captures the value**. Include clickable `[Source](url)`.

### 5. ⚡ WHY TODAY'S MOVERS MOVED
- Explain the actual catalysts behind 2–3 of today's biggest/unusual stock movers listed above (or a major sector/corporate shift like Pepkor entering banking). STRICTLY DO NOT repeat anything already in Section 4, and NEVER list quiet stocks with no news.

### 6. ₿ CRYPTO PULSE
Write exactly 3 concise bullets (NO wall-of-text paragraph):
- **Primary Driver:** What actually moved BTC/ETH/SOL over the last 24h (using verified live prices).
- **Flows & On-Chain Signal:** Key ETF flow, miner, or institutional move with the 1–2 numbers that matter most.
- **Takeaway:** 1 sentence on what this signals for risk appetite. [Source](url)

### 7. 🧠 CAPITAL ALLOCATOR'S BOTTOM LINE
Write 2–3 sharp sentences tying today's biggest geopolitical, macro, and tech shifts together—explicitly naming who is gaining pricing power or leverage, and who is getting squeezed.
"""

    brief = call_gemini(NEWS_SYSTEM_INSTRUCTION, prompt)
    _record_covered_titles(brief)
    return brief


def get_opportunity_radar() -> str:
    """
    Call 2: Alternates SA/JSE (odd days) and Global/US (even days) to surface
    1 deeply analyzed, non-obvious stock idea, then verifies live price & valuation
    multiples deterministically via yfinance.
    """
    now = datetime.now()
    today = now.strftime("%A, %d %B %Y")
    is_sa_day = (now.timetuple().tm_yday % 2) == 1

    cfg = load_config()
    history = load_history()

    excluded_assets = list(cfg["stock_universe"].keys()) + [
        "Meta", "Netflix", "Berkshire Hathaway", "Bitcoin", "Ethereum", "Solana"
    ]
    pitched_before = history.get("pitched_tickers", [])

    if is_sa_day:
        focus_label = "South Africa / JSE (or Africa-exposed listed stock)"
        query = (
            "JSE South Africa company earnings results contract win expansion "
            "acquisition trading statement SENS"
        )
    else:
        focus_label = "Global / US (mid-cap or non-obvious large-cap industrial, tech, or picks-and-shovels)"
        query = (
            "mid-cap stock earnings beat major contract win spin-off "
            "AI infrastructure power grid industrial supplier selloff"
        )

    print(f"   -> Scouting 1 high-conviction {focus_label} idea...", flush=True)
    sources = tavily_search(query, max_results=6, time_range="week")

    prompt = f"""Today is {today}. Using ONLY the real corporate news excerpts below, pick **ONE** high-potential, non-obvious publicly traded stock worth studying further in this region:
**Region Focus:** {focus_label}

STRICT EXCLUSIONS (DO NOT PICK ANY OF THESE):
- Already tracked / mega-caps: {', '.join(excluded_assets)}
- Previously pitched tickers: {', '.join(pitched_before) if pitched_before else 'None'}

=== CANDIDATE NEWS EXCERPTS ===
{sources}

Return ONLY a valid JSON object with these exact keys:
{{
  "company_name": "Full company name",
  "ticker": "Exact stock ticker symbol (e.g. SNPS or SHP.JO)",
  "exchange": "Exchange name (e.g. NASDAQ, NYSE, JSE)",
  "setup_type": "Mispriced Quality OR Fundamental Inflection OR Picks & Shovels",
  "why_now": "2-3 sentences on the concrete catalyst from the articles with real numbers.",
  "business_and_moat": "2-3 plain-English sentences on how it makes money and its competitive advantage.",
  "bear_case": "2-3 skeptical sentences on the #1 risk or flaw that could make this a value trap.",
  "first_metric_to_check": "One specific financial figure or question to investigate next.",
  "source_name": "Short publisher name (e.g. Reuters, Moneyweb)",
  "source_url": "Exact URL from the excerpts above"
}}
"""

    raw = call_gemini(OPPORTUNITY_SYSTEM_INSTRUCTION, prompt)

    # Parse Gemini's JSON and enrich it with deterministic yfinance fundamentals
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return raw

    try:
        idea = json.loads(match.group(0))
        ticker = idea.get("ticker", "").strip()
        exchange = idea.get("exchange", "").strip()
        resolved_sym = resolve_yfinance_symbol(ticker, exchange)

        # Save ticker to history so it won't repeat
        if resolved_sym and resolved_sym not in history["pitched_tickers"]:
            history["pitched_tickers"].append(resolved_sym)
            save_history(history)

        verified_box = fetch_stock_fundamentals(ticker, exchange)
        source_link = (
            f"[{idea.get('source_name', 'Source')}]({idea['source_url']})"
            if idea.get("source_url", "").startswith("http")
            else ""
        )

        region_tag = "🇿🇦 SA / JSE Focus" if is_sa_day else "🌎 Global / US Focus"
        return (
            f"*{region_tag} · 1 Deep Pick/Day (Alternating SA & Global)*\n\n"
            f"**{idea['company_name']} (`{resolved_sym}` — {exchange})**\n"
            f"**Setup:** {idea['setup_type']}\n\n"
            f"{verified_box}\n\n"
            f"- **Why Now (The Catalyst):** {idea['why_now']} {source_link}\n\n"
            f"- **The Business & Moat:** {idea['business_and_moat']}\n\n"
            f"- **What Could Break It (Bear Case):** {idea['bear_case']}\n\n"
            f"- **First Metric to Check:** {idea['first_metric_to_check']}"
        )
    except Exception as e:
        print(f"Warning: JSON parse fallback in Opportunity Radar ({e})")
        return raw


if __name__ == "__main__":
    print("Testing upgraded news + verified Opportunity Radar...")
    print(get_hard_news())
    print("\n" + "=" * 50 + "\n")
    print(get_opportunity_radar())