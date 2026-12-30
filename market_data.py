import json
from pathlib import Path
import yfinance as yf

CONFIG_PATH = Path(__file__).parent / "config.json"


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _extract_closes(df, symbol: str, multi: bool):
    """Safely pulls a clean Close price series from a yf.download DataFrame."""
    try:
        series = df[symbol]["Close"] if multi else df["Close"]
        return series.dropna()
    except Exception:
        return None


def _get_jo_scale(symbol: str) -> tuple[float, str]:
    """Checks if a .JO ticker is quoted in cents (ZAc) and returns divisor + prefix."""
    if not symbol.endswith(".JO"):
        return 1.0, "$"
    try:
        currency = yf.Ticker(symbol).info.get("currency", "")
        if currency == "ZAc":
            return 100.0, "R"
    except Exception:
        pass
    return 1.0, "R"


def _format_price(symbol: str, raw_price: float) -> str:
    """Formats prices cleanly with commas and appropriate units."""
    if symbol == "^TNX":
        return f"{raw_price:.2f}%"
    if symbol in ("^GSPC", "^IXIC", "^VIX"):
        return f"{raw_price:,.2f}"
    if symbol == "USDZAR=X":
        return f"R{raw_price:.2f}"
    if symbol.endswith(".JO"):
        divisor, prefix = _get_jo_scale(symbol)
        return f"{prefix}{raw_price / divisor:,.2f}"
    if symbol.endswith((".DE", ".PA")):
        return f"€{raw_price:,.2f}"
    return f"${raw_price:,.2f}"


def _dot(pct: float, invert: bool = False) -> str:
    """Color indicator (inverted for VIX / USDZAR where up usually means stress)."""
    if abs(pct) < 0.05:
        return "⚪"
    is_good = pct < 0 if invert else pct > 0
    return "🟢" if is_good else "🔴"


def _analyze_series(name: str, symbol: str, closes) -> dict | None:
    """Computes 1D %, 5D %, and 30-day rolling volatility Z-score."""
    if closes is None or len(closes) < 6:
        return None

    latest = float(closes.iloc[-1])
    prev = float(closes.iloc[-2])
    pct_1d = ((latest - prev) / prev) * 100
    pct_5d = ((latest - float(closes.iloc[-6])) / float(closes.iloc[-6])) * 100

    daily_rets = closes.pct_change().dropna()
    z_score = 0.0
    if len(daily_rets) >= 12:
        # Use prior 30 trading days (excluding today) so an outlier doesn't skew its own std
        baseline = daily_rets.iloc[-31:-1]
        std = float(baseline.std())
        if std > 0:
            z_score = (float(daily_rets.iloc[-1]) - float(baseline.mean())) / std

    return {
        "name": name,
        "symbol": symbol,
        "raw_price": latest,
        "pct_1d": round(pct_1d, 2),
        "pct_5d": round(pct_5d, 2),
        "z_score": round(z_score, 2),
    }


def get_market_dashboard() -> tuple[str, list[dict]]:
    """
    Scans macro benchmarks, US sectors, and the 28-stock universe.
    Returns:
      - Formatted Telegram dashboard text
      - List of today's notable/unusual movers so news.py can explain WHY they moved
    """
    cfg = load_config()
    macro_map = cfg["macro_benchmarks"]
    sector_map = cfg["sector_etfs"]
    universe_map = cfg["stock_universe"]

    all_symbols = list(
        dict.fromkeys(
            list(macro_map.values())
            + list(sector_map.values())
            + list(universe_map.values())
        )
    )

    df = yf.download(
        all_symbols,
        period="2mo",
        group_by="ticker",
        auto_adjust=True,
        progress=False,
        threads=True,
    )
    multi = len(all_symbols) > 1

    lines = []

    # 1. MACRO VITAL SIGNS
    lines.append("**🌍 MACRO VITAL SIGNS**")
    for name, sym in macro_map.items():
        stats = _analyze_series(name, sym, _extract_closes(df, sym, multi))
        if not stats:
            continue
        price_str = _format_price(sym, stats["raw_price"])
        invert = sym in ("^VIX", "USDZAR=X", "^TNX")
        dot = _dot(stats["pct_1d"], invert=invert)
        s1 = "+" if stats["pct_1d"] >= 0 else ""
        s5 = "+" if stats["pct_5d"] >= 0 else ""
        lines.append(
            f"{dot} **{name}:** {price_str} ({s1}{stats['pct_1d']:.2f}% | 5D: {s5}{stats['pct_5d']:.1f}%)"
        )

    # 2. US SECTOR ROTATION (Top 2 vs Bottom 2)
    sector_stats = []
    for name, sym in sector_map.items():
        s = _analyze_series(name, sym, _extract_closes(df, sym, multi))
        if s:
            sector_stats.append(s)

    if len(sector_stats) >= 4:
        sector_stats.sort(key=lambda x: x["pct_1d"], reverse=True)
        leaders = ", ".join(
            f"{s['name']} ({'+' if s['pct_1d'] >= 0 else ''}{s['pct_1d']:.2f}%)"
            for s in sector_stats[:2]
        )
        laggards = ", ".join(
            f"{s['name']} ({'+' if s['pct_1d'] >= 0 else ''}{s['pct_1d']:.2f}%)"
            for s in sector_stats[-2:]
        )
        lines.append("")
        lines.append("**🧭 US SECTOR ROTATION**")
        lines.append(f"🟢 **Leading:** {leaders}")
        lines.append(f"🔴 **Lagging:** {laggards}")

    # 3. BIGGEST & STATISTICALLY UNUSUAL MOVERS (SA + GLOBAL + AI)
    universe_stats = []
    for name, sym in universe_map.items():
        s = _analyze_series(name, sym, _extract_closes(df, sym, multi))
        if s:
            universe_stats.append(s)

    unusual = sorted(
        [s for s in universe_stats if abs(s["z_score"]) >= 1.5],
        key=lambda x: abs(x["z_score"]),
        reverse=True,
    )
    by_pct = sorted(universe_stats, key=lambda x: x["pct_1d"], reverse=True)
    top_gainers = by_pct[:3]
    top_losers = list(reversed(by_pct[-3:]))

    def _fmt_mover(s: dict) -> str:
        price_str = _format_price(s["symbol"], s["raw_price"])
        s1 = "+" if s["pct_1d"] >= 0 else ""
        s5 = "+" if s["pct_5d"] >= 0 else ""
        z_tag = f" | ⚡{s['z_score']:+.1f}σ" if abs(s["z_score"]) >= 1.5 else ""
        return (
            f"{_dot(s['pct_1d'])} **{s['name']}** (`{s['symbol']}`): "
            f"{price_str} ({s1}{s['pct_1d']:.2f}% | 5D: {s5}{s['pct_5d']:.1f}%{z_tag})"
        )

    lines.append("")
    lines.append(f"**⚡ BIGGEST & UNUSUAL MOVERS ({len(universe_stats)}-Asset Scan)**")
    if unusual:
        lines.append("*Statistically Unusual (≥1.5σ vs 30D vol):*")
        for s in unusual[:4]:
            lines.append(_fmt_mover(s))
        lines.append("")

    # Show top gainers & losers (avoiding duplicates already printed under Unusual)
    shown_syms = {s["symbol"] for s in unusual[:4]}
    extra_gainers = [s for s in top_gainers if s["symbol"] not in shown_syms]
    extra_losers = [s for s in top_losers if s["symbol"] not in shown_syms]

    if extra_gainers:
        lines.append("*Top Gainers:*")
        for s in extra_gainers:
            lines.append(_fmt_mover(s))
    if extra_losers:
        lines.append("*Top Losers:*")
        for s in extra_losers:
            lines.append(_fmt_mover(s))

    # Build deduplicated list of notable movers to hand to news.py
    notable = []
    seen = set()
    for s in unusual[:4] + top_gainers[:2] + top_losers[:2]:
        if s["symbol"] not in seen:
            seen.add(s["symbol"])
            s["formatted_price"] = _format_price(s["symbol"], s["raw_price"])
            notable.append(s)

    return "\n".join(lines), notable


def resolve_yfinance_symbol(ticker: str, exchange: str = "") -> str:
    """Normalizes a ticker from Gemini into a valid Yahoo Finance symbol."""
    clean = ticker.strip().upper().replace("JO:", "").replace("JSE:", "")
    if any(k in exchange.upper() for k in ("JSE", "JOHANNESBURG")) and not clean.endswith(".JO"):
        clean = f"{clean}.JO"
    return clean


def _fmt_large_num(val: float | None, prefix: str = "$") -> str:
    if not val:
        return "N/A"
    if val >= 1e12:
        return f"{prefix}{val / 1e12:.2f}T"
    if val >= 1e9:
        return f"{prefix}{val / 1e9:.2f}B"
    if val >= 1e6:
        return f"{prefix}{val / 1e6:.0f}M"
    return f"{prefix}{val:,.0f}"


def fetch_stock_fundamentals(ticker: str, exchange: str = "") -> str:
    """Pulls verified live price & valuation ratios from yfinance for Opportunity Radar."""
    sym = resolve_yfinance_symbol(ticker, exchange)
    try:
        info = yf.Ticker(sym).info
        price = info.get("currentPrice") or info.get("regularMarketPrice")
        if not price:
            return f"📊 *Verified Snapshot (`{sym}`): Live yfinance fundamentals unavailable.*"

        currency = info.get("currency", "USD")
        high_52w = info.get("fiftyTwoWeekHigh")

        # Compute % off 52-week high BEFORE converting cents so units match
        off_high = ""
        if high_52w and high_52w > 0:
            pct_off = ((price - high_52w) / high_52w) * 100
            off_high = f"{pct_off:+.1f}% vs 52W High"

        if currency == "ZAc":
            price /= 100.0
            currency = "ZAR"

        prefix = "R" if currency == "ZAR" else ("$" if currency == "USD" else f"{currency} ")
        mcap = _fmt_large_num(info.get("marketCap"), prefix=prefix)
        pe = f"{info['trailingPE']:.1f}x" if info.get("trailingPE") else "N/A"
        fpe = f"{info['forwardPE']:.1f}x" if info.get("forwardPE") else "N/A"
        margin = f"{info['profitMargins'] * 100:.1f}%" if info.get("profitMargins") is not None else "N/A"
        rev_g = f"{info['revenueGrowth'] * 100:+.1f}%" if info.get("revenueGrowth") is not None else "N/A"

        return (
            f"📊 **Verified Snapshot (`{sym}`)**\n"
            f"• **Price:** {prefix}{price:,.2f}" + (f" ({off_high})" if off_high else "") + "\n"
            f"• **Market Cap:** {mcap} | **P/E:** {pe} (Fwd: {fpe})\n"
            f"• **Net Margin:** {margin} | **Rev Growth (YoY):** {rev_g}"
        )
    except Exception as e:
        return f"📊 *Verified Snapshot (`{sym}`): Lookup skipped ({e}).*"


if __name__ == "__main__":
    print("Running 3-layer market scan...\n")
    text, movers = get_market_dashboard()
    print(text)
    print("\nMovers handed to news.py:", [(m["name"], m["pct_1d"], m["z_score"]) for m in movers])