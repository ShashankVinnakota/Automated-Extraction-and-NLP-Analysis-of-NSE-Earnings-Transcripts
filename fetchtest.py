import re
import sys
import json
import time
import datetime

try:
    import yfinance as yf
except ImportError:
    sys.exit("[ERROR] Run: pip install yfinance")

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    sys.exit("[ERROR] Run: pip install requests beautifulsoup4")

try:
    from tabulate import tabulate
    TABULATE = True
except ImportError:
    TABULATE = False


# COMPANY REGISTRY

COMPANIES = [
    {"name": "TCS",           "ticker": "TCS.NS",        "screener": "TCS"},
    {"name": "HDFC Bank",     "ticker": "HDFCBANK.NS",   "screener": "HDFCBANK"},
    {"name": "ICICI Bank",    "ticker": "ICICIBANK.NS",  "screener": "ICICIBANK"},
    {"name": "Reliance",      "ticker": "RELIANCE.NS",   "screener": "RELIANCE"},
    {"name": "Bajaj Finance", "ticker": "BAJFINANCE.NS", "screener": "BAJFINANCE"},
    {"name": "Asian Paints",  "ticker": "ASIANPAINT.NS", "screener": "ASIANPAINT"},
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

SCREENER_BASE = "https://www.screener.in/company/{symbol}/consolidated/"

TODAY = datetime.date.today()


# 1.  EARNINGS DATE — strictly past quarters only

def get_latest_past_earnings_date(ticker: str) -> str | None:
    """
    Returns the most recent earnings date that has ALREADY passed.
    Iterates through yfinance earnings_dates rows and picks the
    first one whose date is strictly before today.
    """
    stock = yf.Ticker(ticker)

    # ── primary: earnings_dates DataFrame ────────────────────────────────────
    try:
        ed = stock.earnings_dates
        if ed is not None and not ed.empty:
            for ts in ed.index:
                d = ts.date() if hasattr(ts, "date") else datetime.date.fromisoformat(str(ts)[:10])
                if d < TODAY:                       # ← strict past-only filter
                    return str(d)
    except Exception as e:
        print(f"  [DEBUG] earnings_dates error: {e}")

    # ── fallback: last 2 years of quarterly history ───────────────────────────
    # yfinance stores quarterly earnings in `.quarterly_earnings`
    try:
        qe = stock.quarterly_earnings
        if qe is not None and not qe.empty:
            # index is like "3Q2024", "4Q2024" — convert to approx date
            # we use income history dates instead
            pass
    except Exception:
        pass

    # ── fallback 2: derive from income statement dates ────────────────────────
    try:
        inc = stock.quarterly_income_stmt
        if inc is not None and not inc.empty:
            for col in inc.columns:
                d = col.date() if hasattr(col, "date") else datetime.date.fromisoformat(str(col)[:10])
                if d < TODAY:
                    return str(d)
    except Exception as e:
        print(f"  [DEBUG] income_stmt fallback error: {e}")

    return None


# 2.  MARKET DATA — price window around a confirmed past earnings date

def fetch_market_data(ticker: str, call_date: str) -> dict:
    date_obj  = datetime.date.fromisoformat(call_date)
    pre_start = (date_obj - datetime.timedelta(days=8)).isoformat()
    post_end  = (date_obj + datetime.timedelta(days=8)).isoformat()

    # safety: post_end must not exceed today
    if datetime.date.fromisoformat(post_end) > TODAY:
        post_end = TODAY.isoformat()

    stock = yf.Ticker(ticker)
    hist  = stock.history(start=pre_start, end=post_end)

    if hist.empty:
        return {"error": "No price data returned"}

    closes    = {str(k.date()): round(v, 2) for k, v in hist["Close"].items()}
    pre_week  = {d: p for d, p in closes.items() if d <  call_date}
    post_week = {d: p for d, p in closes.items() if d >= call_date}

    pre_prices  = list(pre_week.values())
    post_prices = list(post_week.values())

    if pre_prices and post_prices:
        pct = round((post_prices[0] - pre_prices[-1]) / pre_prices[-1] * 100, 2)
    else:
        pct = None

    return {
        "pre_week":         pre_week,
        "post_week":        post_week,
        "price_change_pct": pct,
        "pre_close":        pre_prices[-1]  if pre_prices  else None,
        "post_open":        post_prices[0]  if post_prices else None,
    }


# 3.  SCREENER.IN — transcript / concall links

def scrape_transcript(symbol: str) -> dict:
    url = SCREENER_BASE.format(symbol=symbol.upper())

    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
    except requests.RequestException as e:
        return {"error": str(e), "status": None}

    if resp.status_code != 200:
        return {"error": f"HTTP {resp.status_code}", "status": resp.status_code}

    soup  = BeautifulSoup(resp.text, "html.parser")
    links = []

    for a in soup.find_all("a", href=True):
        text = a.get_text(strip=True).lower()
        href = a["href"]
        if any(kw in text for kw in ("concall", "transcript", "earnings call", "investor presentation")):
            full = href if href.startswith("http") else "https://www.screener.in" + href
            links.append({"text": a.get_text(strip=True), "url": full})

    section = soup.find(id="documents") or soup.find(class_="documents")
    raw     = section.get_text(" ", strip=True) if section else (
                  soup.find("body").get_text(" ", strip=True) if soup.find("body") else "")
    preview = re.sub(r"\s{2,}", " ", raw)[:400]

    return {
        "status":           resp.status_code,
        "transcript_links": links[:5],
        "links_found":      len(links),
        "preview":          preview,
    }


# RUNNER

def run_all(companies: list) -> list:
    results = []

    for co in companies:
        name     = co["name"]
        ticker   = co["ticker"]
        screener = co["screener"]

        print(f"\n{'═'*60}")
        print(f"  {name}  ({ticker})")
        print(f"{'═'*60}")

        record = {"company": name, "ticker": ticker}

        # ── step 1: most recent PAST earnings date ───────────────────────────
        print(f"  ➤  Detecting most recent past earnings date ...")
        call_date = get_latest_past_earnings_date(ticker)
        record["earnings_date"] = call_date

        if call_date:
            print(f"  ✔  Earnings date  : {call_date}  (confirmed past)")
        else:
            # last resort: use most recent quarter-end before today
            # Q3 FY26 ended Jan 2026 for most Indian companies
            call_date = "2025-01-15"
            record["earnings_date"] = call_date + " (hardcoded fallback)"
            print(f"  ✘  Could not detect — using fallback {call_date}")

        # guard: never allow a future date
        if datetime.date.fromisoformat(call_date[:10]) >= TODAY:
            call_date = "2025-01-15"
            record["earnings_date"] = call_date + " (future date corrected)"
            print(f"  ⚠  Future date detected — corrected to {call_date}")

        # ── step 2: market data ──────────────────────────────────────────────
        print(f"  ➤  Fetching price window ({call_date} ±8 days) ...")
        mkt = fetch_market_data(ticker, call_date)
        record["market"] = mkt

        if "error" not in mkt:
            arrow = "▲" if (mkt["price_change_pct"] or 0) >= 0 else "▼"
            print(f"  ✔  Pre-close      : ₹{mkt['pre_close']}")
            print(f"  ✔  Post-open      : ₹{mkt['post_open']}")
            print(f"  ✔  Δ Price        : {arrow} {mkt['price_change_pct']}%")
            print(f"  ✔  Pre-week  prices : {mkt['pre_week']}")
            print(f"  ✔  Post-week prices : {mkt['post_week']}")
        else:
            print(f"  ✘  Market error   : {mkt['error']}")

        # ── step 3: screener scrape ──────────────────────────────────────────
        print(f"  ➤  Scraping Screener.in /{screener}/ ...")
        time.sleep(1.5)
        tr = scrape_transcript(screener)
        record["transcript"] = tr

        if "error" not in tr:
            print(f"  ✔  HTTP {tr['status']} — {tr['links_found']} transcript link(s) found")
            for lnk in tr["transcript_links"][:2]:
                print(f"       • {lnk['text']}")
                print(f"         {lnk['url']}")
        else:
            print(f"  ✘  Scrape error   : {tr['error']}")

        results.append(record)

    return results


# SUMMARY TABLE

def print_summary(results: list):
    print(f"\n\n{'═'*70}")
    print("  SUMMARY — all companies")
    print(f"{'═'*70}")

    rows = []
    for r in results:
        mkt = r.get("market", {})
        tr  = r.get("transcript", {})

        pct    = mkt.get("price_change_pct")
        arrow  = ("▲ +" if pct >= 0 else "▼ ") + str(abs(pct)) + "%" if pct is not None else "N/A"
        mkt_ok = "✔" if "error" not in mkt else "✘ " + mkt.get("error", "")[:30]
        scr_ok = f"✔  ({tr.get('links_found', '—')} links)" if "error" not in tr else "✘ " + tr.get("error", "")[:25]

        rows.append([
            r["company"],
            r.get("earnings_date", "N/A")[:10],
            f"₹{mkt.get('pre_close', 'N/A')}",
            f"₹{mkt.get('post_open', 'N/A')}",
            arrow,
            mkt_ok,
            scr_ok,
        ])

    hdrs = ["Company", "Earnings Date", "Pre-close", "Post-open", "Δ Price", "Market", "Screener"]

    if TABULATE:
        print(tabulate(rows, headers=hdrs, tablefmt="rounded_outline"))
    else:
        col_w = [max(len(str(r[i])) for r in rows + [hdrs]) + 2 for i in range(len(hdrs))]
        sep   = "+" + "+".join("-" * w for w in col_w) + "+"
        def fmt(row):
            return "|" + "|".join(f" {str(v):<{w-1}}" for v, w in zip(row, col_w)) + "|"
        print(sep); print(fmt(hdrs)); print(sep)
        for row in rows: print(fmt(row))
        print(sep)


# MAIN

if __name__ == "__main__":
    print("╔══════════════════════════════════════════════════════════╗")
    print("║   FinTech Earnings Analyzer — Phase 1 Fetch Test (Fixed) ║")
    print("╚══════════════════════════════════════════════════════════╝")
    print(f"Companies : {', '.join(c['name'] for c in COMPANIES)}")
    print(f"Today     : {TODAY}  ← earnings dates must be before this")
    print(f"Started   : {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    all_results = run_all(COMPANIES)

    print_summary(all_results)

    out_file = "fetch_results.json"
    with open(out_file, "w") as f:
        json.dump(all_results, f, indent=2, default=str)
    print(f"\n  Full results saved → {out_file}\n")