#!/usr/bin/env python3
"""
길길이 데일리 증시 브리핑 자동 수집 & 단일 HTML 빌드 스크립트 (v3.0)
- 기본 모드 (0토큰): yfinance + FRED CSV + Upbit + CoinGecko + OKX + Google News RSS
  + 순수 파이썬 기술지표(볼린저 %B, 스토캐스틱, CCI, RSI, ATR) & 거시 방어 룰 엔진
- 선택 모드 (Way C): 환경변수 GEMINI_API_KEY가 설정된 경우에만 하루 1회 REST 호출로
  모닝 브리핑 요약을 보강 (키 미설정 / 한도 초과 / 오류 시 자동으로 0토큰 요약 사용)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = ROOT / "template.html"
INDEX_PATH = ROOT / "index.html"
LATEST_JSON_PATH = ROOT / "data" / "latest.json"
ARCHIVE_DIR = ROOT / "data" / "archive"

KST = timezone(timedelta(hours=9))
HEADERS = {"User-Agent": "DailyMarketBriefBot/3.0 (+https://github.com)"}
DAYS_KR = ["월", "화", "수", "목", "금", "토", "일"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def load_previous_data() -> Dict[str, Any]:
    if LATEST_JSON_PATH.exists():
        with open(LATEST_JSON_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    raise FileNotFoundError(f"기준 데이터 파일이 없습니다: {LATEST_JSON_PATH}")


def safe_float(val: Any) -> Optional[float]:
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def fmt_num(val: float, decimals: int = 2) -> str:
    if decimals == 0:
        return f"{round(val):,}"
    return f"{val:,.{decimals}f}"


def fmt_signed(val: float, decimals: int = 2) -> str:
    sign = "+" if val > 0 else ""
    if decimals == 0:
        return f"{sign}{round(val):,}"
    return f"{sign}{val:,.{decimals}f}"


def find_prev_item(items: List[Dict[str, Any]], item_id: str) -> Dict[str, Any]:
    for x in items:
        if x.get("id") == item_id:
            return dict(x)
    return {}


# ---------------------------------------------------------------------------
# Data Fetchers (All Free / No API Key Required)
# ---------------------------------------------------------------------------
def fetch_yf_history(symbol: str, period: str = "1y") -> Optional[pd.DataFrame]:
    try:
        import yfinance as yf
        df = yf.Ticker(symbol).history(period=period, auto_adjust=False)
        if df is None or df.empty:
            return None
        df = df.dropna(subset=["Close"])
        return df if len(df) >= 2 else None
    except Exception as exc:
        print(f"[WARN] yfinance failed ({symbol}): {exc}", file=sys.stderr)
        return None


def extract_last_change(df: Optional[pd.DataFrame]) -> Optional[Tuple[float, float, float, str]]:
    if df is None or len(df) < 2:
        return None
    cur = safe_float(df["Close"].iloc[-1])
    prev = safe_float(df["Close"].iloc[-2])
    if cur is None or prev is None or prev == 0:
        return None
    diff = cur - prev
    pct = (diff / prev) * 100.0
    dt_str = df.index[-1].strftime("%Y-%m-%d")
    return cur, diff, pct, dt_str


def fetch_fred_rows(series_id: str) -> List[Tuple[str, float]]:
    """All valid (date, value) observations from the official public FRED CSV."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        rows: List[Tuple[str, float]] = []
        reader = csv.reader(io.StringIO(resp.text))
        next(reader, None)  # header
        for row in reader:
            if len(row) >= 2 and row[1] not in ("", "."):
                v = safe_float(row[1])
                if v is not None:
                    rows.append((row[0], v))
        return rows
    except Exception as exc:
        print(f"[WARN] FRED failed ({series_id}): {exc}", file=sys.stderr)
        return []


def fetch_fred_latest(series_id: str) -> Optional[Tuple[float, float, str]]:
    """Latest value, change from the previous observation, and its date."""
    rows = fetch_fred_rows(series_id)
    if not rows:
        return None
    last_date, last_val = rows[-1]
    prev_val = rows[-2][1] if len(rows) >= 2 else last_val
    return last_val, last_val - prev_val, last_date


# ---------------------------------------------------------------------------
# Liquidity commentary (free data, no AI needed)
# ---------------------------------------------------------------------------
def load_baseline_crypto(today: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """Crypto liquidity saved on the most recent earlier day, so reruns on one day do not reset the change."""
    for path in sorted(ARCHIVE_DIR.glob("*.json"), reverse=True):
        if path.stem >= today:
            continue
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            # The first snapshot used another source with different definitions
            if old["meta"].get("summaryMode") == "초기 스냅샷":
                return None, ""
            return old["crypto"]["liquidity"], path.stem[5:].replace("-", "/")
        except (OSError, ValueError, KeyError):
            continue
    return None, ""


def compute_usd_liquidity() -> Optional[Dict[str, Any]]:
    """US net liquidity = Fed assets - Treasury account - reverse repo (weekly, trillion USD)."""
    assets, tga, rrp = (fetch_fred_rows(s) for s in ("WALCL", "WTREGEN", "RRPONTSYD"))
    tga_map = dict(tga)
    points: List[Tuple[str, float]] = []
    for day, value in assets[-12:]:
        rrp_then = [v for d, v in rrp if d <= day]
        if day in tga_map and rrp_then:
            points.append((day, (value - tga_map[day] - rrp_then[-1] * 1000.0) / 1e6))
    if len(points) < 5:
        return None
    date, now_t = points[-1]
    return {
        "date": date,
        "netT": round(now_t, 3),
        "week": round((now_t - points[-2][1]) * 1000),
        "month": round((now_t - points[-5][1]) * 1000),
    }


def usd_liquidity_text(usd: Optional[Dict[str, Any]]) -> str:
    if not usd:
        return ""
    m = usd["month"]
    # Under 50B USD in four weeks (below 1% of the total) is treated as flat
    view = ("시장에 도는 달러가 늘어나는 쪽이라 위험자산에 우호적인 환경" if m >= 50
            else "시장에 도는 달러가 줄어드는 쪽이라 위험자산에 부담이 되는 환경" if m <= -50
            else "큰 방향 변화가 없는 중립 구간")
    return (f"미국 달러 순유동성은 약 {usd['netT']:.2f}조 달러로 4주 전보다 {m * 10:+,}억 달러"
            + f", 1주 전보다 {usd['week'] * 10:+,}억 달러입니다. {view}입니다. (연준 자료 {usd['date'][5:].replace('-', '/')} 기준)")


def crypto_liquidity_text(liq: Dict[str, Any]) -> str:
    total, stable, btcd, base = liq["total"], liq["stableD"], liq["btcD"], liq.get("base", "")
    text = f"코인 전체 시총은 {total['val']}로 24시간 전보다 {total['pct']:+.2f}%입니다. "
    if base:
        s, b = stable["pct"], btcd["pct"]
        text += f"대기 자금 성격인 스테이블코인 비중은 {stable['val']}({base} 대비 {s:+.2f}%p)로 "
        text += ("낮아져 코인을 사는 쪽으로 기운 신호입니다. " if s <= -0.1
                 else "높아져 관망하거나 위험을 줄이는 신호입니다. " if s >= 0.1 else "거의 그대로입니다. ")
        text += f"비트코인 비중은 {btcd['val']}({b:+.2f}%p)로 "
        text += ("커져 알트코인보다 비트코인에 자금이 몰리고 있습니다." if b >= 0.2
                 else "줄어 알트코인 쪽으로 자금이 옮겨 가고 있습니다." if b <= -0.2 else "큰 변화가 없습니다.")
    else:
        text += (f"스테이블코인 비중은 {stable['val']}, 비트코인 비중은 {btcd['val']}입니다. "
                 "같은 출처의 전날 기록이 쌓이면 자금 방향도 함께 해석합니다.")
    return text


def fetch_crypto_bundle(
    prev_crypto: Dict[str, Any], base: Optional[Dict[str, Any]] = None, base_date: str = ""
) -> Dict[str, Any]:
    """US-server friendly crypto fetcher: CoinGecko + Upbit + OKX."""
    crypto = json.loads(json.dumps(prev_crypto))

    # 1. CoinGecko Global (TOTAL, BTC.D, Stablecoin Dominance)
    try:
        g = requests.get("https://api.coingecko.com/api/v3/global", headers=HEADERS, timeout=15)
        g.raise_for_status()
        gd = g.json().get("data", {})
        total_usd = safe_float(gd.get("total_market_cap", {}).get("usd"))
        total_chg = safe_float(gd.get("market_cap_change_percentage_24h_usd")) or 0.0
        pct_map = gd.get("market_cap_percentage", {})
        btc_d = safe_float(pct_map.get("btc"))
        eth_d = safe_float(pct_map.get("eth"))
        usdt_d = safe_float(pct_map.get("usdt")) or 0.0
        usdc_d = safe_float(pct_map.get("usdc")) or 0.0

        if total_usd and total_usd > 0:
            total_b = total_usd / 1e9
            total_t = total_usd / 1e12
            prev_total_b = total_b / (1 + total_chg / 100.0) if (1 + total_chg / 100.0) != 0 else total_b
            diff_b = total_b - prev_total_b
            crypto["liquidity"]["total"] = {
                "label": "전체 크립토 시총 (TOTAL)",
                "val": f"${total_t:.3f}T",
                "diff": f"{'+' if diff_b >= 0 else ''}${diff_b:.2f}B",
                "pct": round(total_chg, 2),
                "rawB": round(total_b, 2),
            }
            if btc_d is not None and eth_d is not None:
                total3_b = total_b * max(0.0, (100.0 - btc_d - eth_d)) / 100.0
                crypto["liquidity"]["total3"] = {
                    "label": "알트코인 시총 (TOTAL3)",
                    "val": f"${total3_b:.2f}B",
                    "diff": "BTC·ETH 제외",
                    "pct": round(total_chg, 2),
                    "rawB": round(total3_b, 2),
                }
            if btc_d is not None:
                crypto["liquidity"]["base"] = base_date if base else ""
                prev_btcd = safe_float(str(base["btcD"]["val"]).replace("%", "")) if base else None
                diff_btcd = (btc_d - prev_btcd) if prev_btcd is not None else 0.0
                crypto["liquidity"]["btcD"] = {
                    "label": "비트코인 도미넌스 (BTC.D)",
                    "val": f"{btc_d:.2f}%",
                    "diff": f"{fmt_signed(diff_btcd, 2)}%p" if base else "비교 자료 쌓는 중",
                    "pct": round(diff_btcd, 2),
                }
            stable_d = usdt_d + usdc_d
            if stable_d > 0:
                prev_st = safe_float(str(base["stableD"]["val"]).replace("%", "")) if base else None
                diff_st = (stable_d - prev_st) if prev_st is not None else 0.0
                crypto["liquidity"]["stableD"] = {
                    "label": "스테이블 도미넌스 (USDT+USDC)",
                    "val": f"{stable_d:.2f}%",
                    "diff": f"{fmt_signed(diff_st, 2)}%p" if base else "비교 자료 쌓는 중",
                    "pct": round(diff_st, 2),
                }
    except Exception as exc:
        print(f"[WARN] CoinGecko global failed: {exc}", file=sys.stderr)

    # 2. CoinGecko Simple Prices (BTC, ETH, XRP, DOGE, SHIB)
    cg_prices: Dict[str, Dict[str, float]] = {}
    try:
        ids = "bitcoin,ethereum,ripple,dogecoin,shiba-inu"
        r = requests.get(
            f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd&include_24hr_change=true",
            headers=HEADERS,
            timeout=15,
        )
        r.raise_for_status()
        cg_prices = r.json()
    except Exception as exc:
        print(f"[WARN] CoinGecko prices failed: {exc}", file=sys.stderr)

    # 3. Upbit KRW-BTC (for Kimchi Premium)
    krw_btc_price = crypto["btc"]["krwPrice"]
    krw_btc_diff = crypto["btc"]["krwDiff"]
    krw_btc_pct = crypto["btc"]["krwPct"]
    try:
        u = requests.get("https://api.upbit.com/v1/ticker?markets=KRW-BTC", headers=HEADERS, timeout=15)
        u.raise_for_status()
        ud = u.json()[0]
        p = safe_float(ud.get("trade_price"))
        c_diff = safe_float(ud.get("signed_change_price")) or 0.0
        c_rate = (safe_float(ud.get("signed_change_rate")) or 0.0) * 100.0
        if p:
            krw_btc_price = int(round(p))
            krw_btc_diff = fmt_signed(c_diff, 0)
            krw_btc_pct = round(c_rate, 2)
    except Exception as exc:
        print(f"[WARN] Upbit KRW-BTC failed: {exc}", file=sys.stderr)

    # 4. OKX BTC-USDT Perpetual Swap (US-friendly basis reference)
    perp_usd = crypto["btc"]["perpUsd"]
    perp_pct = crypto["btc"]["perpPct"]
    try:
        o = requests.get(
            "https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT-SWAP",
            headers=HEADERS,
            timeout=15,
        )
        o.raise_for_status()
        od = o.json().get("data", [{}])[0]
        last_p = safe_float(od.get("last"))
        open_p = safe_float(od.get("open24h"))
        if last_p:
            perp_usd = round(last_p, 1)
            if open_p and open_p > 0:
                perp_pct = round(((last_p - open_p) / open_p) * 100.0, 2)
    except Exception as exc:
        print(f"[WARN] OKX perp failed: {exc}", file=sys.stderr)

    # Assemble BTC block & Coin table
    btc_usd = safe_float(cg_prices.get("bitcoin", {}).get("usd")) or crypto["btc"]["spotUsd"]
    btc_pct = safe_float(cg_prices.get("bitcoin", {}).get("usd_24h_change"))
    if btc_pct is None:
        btc_pct = crypto["btc"]["spotPct"]

    crypto["btc"] = {
        "spotUsd": round(btc_usd, 2),
        "spotPct": round(btc_pct, 2),
        "perpUsd": perp_usd if perp_usd else round(btc_usd, 1),
        "perpPct": perp_pct,
        "krwPrice": krw_btc_price,
        "krwDiff": krw_btc_diff,
        "krwPct": krw_btc_pct,
    }

    coin_specs = [
        ("BTCUSDT", "비트코인 (BTC/USDT)", "bitcoin", 2),
        ("ETHUSDT", "이더리움 (ETH/USDT)", "ethereum", 2),
        ("XRPUSDT", "리플 (XRP/USDT)", "ripple", 4),
        ("DOGEUSDT", "도지코인 (DOGE/USDT)", "dogecoin", 5),
        ("SHIBUSDT", "시바이누 (SHIB/USDT)", "shiba-inu", 8),
    ]
    coins_out: List[Dict[str, Any]] = []
    for cid, cname, cg_id, dec in coin_specs:
        prev_c = find_prev_item(prev_crypto.get("coins", []), cid)
        p = safe_float(cg_prices.get(cg_id, {}).get("usd"))
        ch = safe_float(cg_prices.get(cg_id, {}).get("usd_24h_change"))
        if p is not None and ch is not None:
            prev_p = p / (1 + ch / 100.0) if (1 + ch / 100.0) != 0 else p
            coins_out.append({
                "id": cid,
                "name": cname,
                "price": f"${p:,.{dec}f}",
                "diff": fmt_signed(p - prev_p, dec),
                "pct": round(ch, 2),
            })
        elif prev_c:
            coins_out.append(prev_c)

        if cid == "BTCUSDT":
            coins_out.append({
                "id": "BTCKRW",
                "name": "비트코인 원화 (BTC/KRW)",
                "price": f"{krw_btc_price:,}원",
                "diff": krw_btc_diff,
                "pct": krw_btc_pct,
            })
            coins_out.append({
                "id": "BTCUSDT.P",
                "name": "비트코인 선물 (BTC Perp)",
                "price": f"${crypto['btc']['perpUsd']:,.1f}",
                "diff": "OKX Perp",
                "pct": crypto["btc"]["perpPct"],
            })

    crypto["coins"] = coins_out
    return crypto


def fetch_rss_headlines(limit: int = 8) -> List[Dict[str, str]]:
    """Fetch free public RSS financial headlines (no API key)."""
    feeds = [
        ("한국증시", "https://news.google.com/rss/search?q=%EC%BD%94%EC%8A%A4%ED%94%BC+%ED%99%98%EC%9C%A8+%EC%82%BC%EC%84%B1%EC%A0%84%EC%9E%90+%ED%98%84%EB%8C%80%EC%B0%A8&hl=ko&gl=KR&ceid=KR:ko"),
        ("글로벌매크로", "https://news.google.com/rss/search?q=%EB%AF%B8%EA%B5%AD+%EA%B5%AD%EC%B1%84%EA%B8%88%EB%A6%AC+%EB%82%98%EC%8A%A4%EB%8B%A5+%EB%B9%84%ED%8A%B8%EC%BD%94%EC%9D%B8&hl=ko&gl=KR&ceid=KR:ko"),
    ]
    now = datetime.now(KST)
    results: List[Dict[str, str]] = []
    seen: set = set()
    for tag, url in feeds:
        try:
            # Prefer the last 2 days; widen for long weekends, never older than a week
            for days in (2, 4, 7):
                resp = requests.get(url.replace("&hl=", f"+when:{days}d&hl=", 1), headers=HEADERS, timeout=12)
                resp.raise_for_status()
                found = []
                for item in ET.fromstring(resp.content).findall(".//item"):
                    title = (item.findtext("title") or "").strip()
                    try:
                        when = parsedate_to_datetime(item.findtext("pubDate") or "").astimezone(KST)
                    except (TypeError, ValueError):
                        continue
                    if title and title not in seen and now - when <= timedelta(days=days):
                        found.append((when, title, item))
                if len(found) >= 3 or days == 7:
                    break
            # Keep the search engine's relevance order for picking, newest first for display
            for when, title, item in sorted(found[:limit // 2], key=lambda x: x[0], reverse=True):
                seen.add(title)
                results.append({
                    "title": title,
                    "source": f"{tag} · {item.findtext('source') or tag}",
                    "link": (item.findtext("link") or "#").strip(),
                    "published": when.strftime("%m/%d %H:%M"),
                })
        except Exception as exc:
            print(f"[WARN] RSS failed ({tag}): {exc}", file=sys.stderr)
    return results[:limit]


# ---------------------------------------------------------------------------
# Pure-Pandas Technical Indicator Engine (0 Tokens)
# ---------------------------------------------------------------------------
def compute_stock_technicals(df: pd.DataFrame, currency: str) -> Optional[Dict[str, Any]]:
    if df is None or len(df) < 25:
        return None

    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)

    cur = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    diff = cur - prev
    pct = (diff / prev) * 100.0 if prev else 0.0

    # Bollinger %B (20, 2)
    ma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    upper = ma20 + 2 * std20
    lower = ma20 - 2 * std20
    band_w = (upper - lower).iloc[-1]
    pct_b = ((cur - lower.iloc[-1]) / band_w * 100.0) if (band_w and band_w > 0) else 50.0

    # Stochastic %K (14)
    low14 = low.rolling(14).min()
    high14 = high.rolling(14).max()
    denom = (high14 - low14).iloc[-1]
    stoch_k = ((cur - low14.iloc[-1]) / denom * 100.0) if (denom and denom > 0) else 50.0

    # CCI (20)
    tp = (high + low + close) / 3.0
    tp_ma = tp.rolling(20).mean()
    md = tp.rolling(20).apply(lambda x: np.mean(np.abs(x - np.mean(x))), raw=True)
    cci = ((tp.iloc[-1] - tp_ma.iloc[-1]) / (0.015 * md.iloc[-1])) if (md.iloc[-1] and md.iloc[-1] > 0) else 0.0

    # RSI (14)
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain.iloc[-1] / loss.iloc[-1] if (loss.iloc[-1] and loss.iloc[-1] > 0) else 100.0
    rsi = 100.0 - (100.0 / (1.0 + rs))

    # ATR (14) & Moving Averages
    tr = pd.concat([
        (high - low),
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs(),
    ], axis=1).max(axis=1)
    atr = float(tr.rolling(14).mean().iloc[-1])
    atr_pct = (atr / cur * 100.0) if cur > 0 else 0.0

    ma100 = float(close.rolling(100).mean().iloc[-1]) if len(close) >= 100 else float(ma20.iloc[-1])
    vs_ma100 = ((cur / ma100) - 1.0) * 100.0 if ma100 > 0 else 0.0

    # Buy / Sell 4 conditions
    buy_hits = sum([pct_b <= 2, stoch_k <= 15, cci <= -130, rsi <= 28])
    sell_hits = sum([pct_b >= 96, stoch_k >= 88, cci >= 140, rsi >= 75])

    # ATR-based reference guardrails
    breakout = cur + 2.0 * atr
    target1 = cur + 1.5 * atr
    support = max(0.0, cur - 1.5 * atr)
    stop_loss = max(0.0, cur - 2.5 * atr)

    dec = 0 if currency == "원" else 2
    unit_pre = "$" if currency == "$" else ""
    unit_suf = "원" if currency == "원" else ""

    def fmt_p(v: float) -> str:
        return f"{unit_pre}{fmt_num(v, dec)}{unit_suf}"

    if buy_hits >= 3:
        verdict = f"과매도 반등 주시 ({buy_hits}/4)"
    elif sell_hits >= 3:
        verdict = f"과열 · 분할 익절 검토 ({sell_hits}/4)"
    elif pct >= 2.0:
        verdict = "강세 마감 · 추격 주의"
    elif pct <= -2.0:
        verdict = "약세 마감 · 지지선 확인"
    else:
        verdict = "중립 · 추세 관찰"

    return {
        "priceNum": round(cur, dec),
        "price": fmt_p(cur),
        "diff": fmt_signed(diff, dec),
        "pct": round(pct, 2),
        "baseDate": df.index[-1].strftime("%Y-%m-%d"),
        "verdict": verdict,
        "sub": f"100일선({fmt_p(ma100)}) 대비 {fmt_signed(vs_ma100, 1)}% · ATR {atr_pct:.1f}% · RSI {rsi:.1f}",
        "condSummary": f"매수 {buy_hits}/4 · 매도 {sell_hits}/4 (일봉 실측)",
        "guards": [
            ["상단 돌파선 (+2ATR)", fmt_p(breakout), f"현재 대비 +{((breakout/cur)-1)*100:.1f}%"],
            ["1차 익절선 (+1.5ATR)", fmt_p(target1), f"현재 대비 +{((target1/cur)-1)*100:.1f}%"],
            ["핵심 지지선 (-1.5ATR)", fmt_p(support), f"현재 대비 {((support/cur)-1)*100:.1f}%"],
            ["최종 손절선 (-2.5ATR)", fmt_p(stop_loss), f"현재 대비 {((stop_loss/cur)-1)*100:.1f}%"],
        ],
        "buys": [
            ["볼린저 %B ≤ 2", f"현재 {pct_b:.1f}"],
            ["스토캐스틱 ≤ 15", f"현재 {stoch_k:.1f}"],
            ["CCI ≤ -130", f"현재 {cci:.1f}"],
            ["RSI ≤ 28", f"현재 {rsi:.1f}"],
        ],
        "sells": [
            ["볼린저 %B ≥ 96", f"현재 {pct_b:.1f}"],
            ["스토캐스틱 ≥ 88", f"현재 {stoch_k:.1f}"],
            ["CCI ≥ +140", f"현재 {cci:.1f}"],
            ["RSI ≥ 75", f"현재 {rsi:.1f}"],
        ],
        "note": f"자동 산출 기준({df.index[-1].strftime('%m/%d')} 종가): 매수조건 {buy_hits}/4, 매도조건 {sell_hits}/4, 14일 일중 변동폭(ATR) {atr_pct:.1f}%.",
    }


def compute_nasdaq_fear_greed(df_ixic: Optional[pd.DataFrame], prev_fg: Dict[str, Any]) -> Dict[str, Any]:
    if df_ixic is None or len(df_ixic) < 200:
        return prev_fg
    close = df_ixic["Close"].astype(float)
    cur = float(close.iloc[-1])

    def clamp(v: float) -> int:
        return int(max(0, min(100, round(v))))

    ma20 = float(close.rolling(20).mean().iloc[-1])
    ma50 = float(close.rolling(50).mean().iloc[-1])
    ma200 = float(close.rolling(200).mean().iloc[-1])
    hi52 = float(close.rolling(252, min_periods=120).max().iloc[-1])
    lo52 = float(close.rolling(252, min_periods=120).min().iloc[-1])

    ret20 = ((cur / float(close.iloc[-21])) - 1.0) * 100.0
    mom_score = clamp(50 + ret20 * 5.0)

    down_ret = close.pct_change().clip(upper=0).rolling(20).std().iloc[-1] * np.sqrt(252) * 100.0
    vol_score = clamp(100 - down_ret * 3.2)

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean().iloc[-1]
    loss = (-delta.clip(upper=0)).rolling(14).mean().iloc[-1]
    rsi = 100.0 - (100.0 / (1.0 + (gain / loss))) if loss and loss > 0 else 50.0
    rsi_score = clamp(rsi)

    pos52 = ((cur - lo52) / (hi52 - lo52) * 100.0) if hi52 > lo52 else 50.0
    pos52_score = clamp(pos52)

    short_t = clamp(50 + ((cur / ma20) - 1.0) * 800.0)
    long_t = clamp(50 + ((ma50 / ma200) - 1.0) * 400.0)

    total = clamp(np.mean([mom_score, vol_score, rsi_score, pos52_score, short_t, long_t]))
    if total >= 75:
        lbl, col = "극단적 탐욕 · 나스닥", "var(--red)"
    elif total >= 56:
        lbl, col = "탐욕 · 나스닥", "var(--amber)"
    elif total >= 45:
        lbl, col = "중립 · 나스닥", "var(--green)"
    elif total >= 25:
        lbl, col = "공포 · 나스닥", "var(--amber)"
    else:
        lbl, col = "극단적 공포 · 나스닥", "var(--red)"

    return {
        "score": total,
        "label": lbl,
        "color": col,
        "history": [
            ["현재", str(total)],
            ["20일선 대비", f"{((cur/ma20)-1)*100:+.1f}%"],
            ["200일선 대비", f"{((cur/ma200)-1)*100:+.1f}%"],
            ["RSI(14)", f"{rsi:.1f}"],
        ],
        "axes": [
            ["지수 모멘텀", mom_score],
            ["하락 변동성", vol_score],
            ["RSI", rsi_score],
            ["52주 위치", pos52_score],
            ["단기 추세", short_t],
            ["장기 추세", long_t],
        ],
        "note": f"나스닥 종합(^IXIC) 일봉 6축 자동 산출 ({df_ixic.index[-1].strftime('%Y-%m-%d')})",
    }


# ---------------------------------------------------------------------------
# 0-Token Rule-Based Macro Judgment Engine + Optional 1-Call Gemini Summary
# ---------------------------------------------------------------------------
def evaluate_macro_rules(
    vix_val: Optional[float],
    vix_chg: Optional[float],
    vix_below25_days: int,
    dxy_val: Optional[float],
    dxy_chg: Optional[float],
    us10y_val: Optional[float],
    us10y_chg: Optional[float],
    us02y_val: Optional[float],
    usdkrw_val: Optional[float],
    hy_val: Optional[float],
    hy_date: str,
    qqq_below_100ma: Optional[bool],
    spx_above_50ma: Optional[bool],
    spx_above_200ma: Optional[bool],
) -> Dict[str, Any]:
    warnings: List[str] = []
    if dxy_val is not None and dxy_val >= 106.0:
        warnings.append(f"DXY ≥106 ({dxy_val:.2f})")
    if us10y_val is not None and us10y_val >= 4.5:
        warnings.append(f"US10Y ≥4.5% ({us10y_val:.2f}%)")
    if hy_val is not None and hy_val >= 4.0:
        warnings.append(f"하이일드 ≥4.0% ({hy_val:.2f}%)")
    if qqq_below_100ma is True:
        warnings.append("QQQ 100일선 하회")

    w_cnt = len(warnings)
    if w_cnt >= 3:
        esc_stage, badge_lvl, action_txt = f"탈출 {w_cnt}단계", "red", "강력 방어 · 현금 버퍼 최우선"
    elif w_cnt == 2:
        esc_stage, badge_lvl, action_txt = "탈출 2단계", "amber", "방어 주의 · 분할 접근만 허용"
    elif w_cnt == 1:
        esc_stage, badge_lvl, action_txt = "탈출 1단계", "amber", "경계 관찰 · 추격 매수 자제"
    else:
        esc_stage, badge_lvl, action_txt = "정상 구간", "green", "거시 경고 0/4 · 추세 대응 가능"

    rec_hits = sum([
        vix_below25_days >= 5,
        bool(spx_above_50ma),
        bool(spx_above_200ma),
    ])
    rec_stage = f"회복 {rec_hits}단계"

    spread_txt = ""
    if us10y_val is not None and us02y_val is not None:
        spread_txt = f" (10Y-2Y {us10y_val - us02y_val:+.2f}%p)"

    checks = [
        {
            "id": "VIX",
            "level": "green" if (vix_val is not None and vix_val < 18) else ("amber" if (vix_val is not None and vix_val < 25) else "red"),
            "title": "VIX · 시장 변동성",
            "desc": f"최근 {vix_below25_days}거래일 연속 25 미만 유지" if vix_below25_days > 0 else "변동성 확대 구간(25 이상) 경계",
            "num": f"{vix_val:.2f}" if vix_val is not None else "—",
            "sub": f"{vix_chg:+.2f}%" if vix_chg is not None else "—",
            "subClass": "up" if (vix_chg is not None and vix_chg <= 0) else "red",
        },
        {
            "id": "DXY",
            "level": "red" if (dxy_val is not None and dxy_val >= 106) else ("amber" if (dxy_val is not None and dxy_val >= 103) else "green"),
            "title": "달러인덱스 (DXY)",
            "desc": f"106 이상 강달러 압박 (USDKRW {usdkrw_val:,.2f}원)" if (dxy_val and dxy_val >= 106 and usdkrw_val) else f"원/달러 {usdkrw_val:,.2f}원 연동 체크" if usdkrw_val else "달러 흐름 점검",
            "num": f"{dxy_val:.3f}" if dxy_val is not None else "—",
            "sub": f"{dxy_chg:+.2f}%" if dxy_chg is not None else "—",
            "subClass": "flat",
        },
        {
            "id": "US10Y",
            "level": "red" if (us10y_val is not None and us10y_val >= 4.5) else ("amber" if (us10y_val is not None and us10y_val >= 4.2) else "green"),
            "title": "미 10년물 국채금리",
            "desc": f"4.5% 이상 성장주 할인율 부담{spread_txt}" if (us10y_val and us10y_val >= 4.5) else f"금리 안정 구간{spread_txt}",
            "num": f"{us10y_val:.2f}%" if us10y_val is not None else "—",
            "sub": f"{us10y_chg:+.2f}%" if us10y_chg is not None else "—",
            "subClass": "red" if (us10y_val and us10y_val >= 4.5) else "green",
        },
        {
            "id": "HY",
            "level": "red" if (hy_val is not None and hy_val >= 4.0) else ("amber" if (hy_val is not None and hy_val >= 3.3) else "green"),
            "title": f"하이일드 가산금리 (FRED {hy_date})",
            "desc": f"경보선 4.00% 대비 {4.0 - hy_val:+.2f}%p 여유" if hy_val is not None else "신용 스프레드 참고",
            "num": f"{hy_val:.2f}%" if hy_val is not None else "—",
            "sub": "경보" if (hy_val and hy_val >= 4.0) else ("주의" if (hy_val and hy_val >= 3.3) else "안정"),
            "subClass": "red" if (hy_val and hy_val >= 4.0) else ("amber" if (hy_val and hy_val >= 3.3) else "green"),
        },
    ]

    warn_str = ", ".join(warnings) if warnings else "특이 경고 없음"
    macro_summary = f"{esc_stage}(경고 {w_cnt}/4: {warn_str}) / {rec_stage}(충족 {rec_hits}/3). {action_txt}."

    return {
        "verdictStage": f"{esc_stage} (경고 {w_cnt}/4) · {rec_stage}",
        "verdictShort": esc_stage,
        "verdictSub": f"{rec_stage} · {action_txt.split(' · ')[0]}",
        "macroBadge": f"{esc_stage} · 경고 {w_cnt}/4",
        "macroBadgeLevel": badge_lvl,
        "macroSummary": macro_summary,
        "checks": checks,
    }


def build_rule_based_note(data: Dict[str, Any], now_kst: datetime) -> Tuple[str, str]:
    """0-token deterministic daily morning briefing generator."""
    idx_map = {x["id"]: x for x in data["indices"]}
    com_map = {x["id"]: x for x in data["commodities"]}
    kr_stocks = [s for s in data["stocks"] if s.get("cat") == "kr"]

    spx = idx_map.get("SPX", {})
    sox = idx_map.get("SOX", {})
    kospi = idx_map.get("KOSPI", {})
    fx = com_map.get("USDKRW", {})
    us10 = com_map.get("US10Y", {})
    btc = data["crypto"]["btc"]
    liq = data["crypto"]["liquidity"]

    title = (
        f"[자동룰] {data['meta']['verdictShort']} · "
        f"S&P500 {spx.get('pct', 0):+.2f}%, SOX {sox.get('pct', 0):+.2f}%, "
        f"환율 {fx.get('value', '—')}원, US10Y {us10.get('value', '—')}%"
    )

    kr_sorted = sorted(kr_stocks, key=lambda x: x.get("pct", 0), reverse=True)
    kr_summary = ", ".join(f"{s['name']}({s.get('pct', 0):+.2f}%)" for s in kr_sorted)
    top_news = data.get("news", [])[:2]
    news_line = " / ".join(n["title"] for n in top_news) if top_news else "수집된 뉴스 없음"

    body = (
        f"1) 거시 판정: {data['meta']['macroSummary']}\n"
        f"2) 지수·환율: 코스피 {kospi.get('value', '—')}({kospi.get('pct', 0):+.2f}%), "
        f"S&P500 {spx.get('value', '—')}({spx.get('pct', 0):+.2f}%), "
        f"필라델피아 반도체(SOX) {sox.get('value', '—')}({sox.get('pct', 0):+.2f}%), "
        f"원/달러 {fx.get('value', '—')}원({fx.get('pct', 0):+.2f}%), 미 10년물 {us10.get('value', '—')}%.\n"
        f"3) 관심 한국주: {kr_summary}.\n"
        f"4) 크립토: BTC ${btc['spotUsd']:,.0f}({btc['spotPct']:+.2f}%), "
        f"TOTAL {liq['total']['val']}, 스테이블 도미넌스 {liq['stableD']['val']}.\n"
        f"5) 참고 헤드라인: {news_line}"
    )
    return title, body


# Why AI attempts failed in this run (never contains the key); saved to meta.aiErrors
AI_ERRORS: List[str] = []


def maybe_generate_gemini_note(
    data: Dict[str, Any],
    fallback_title: str,
    fallback_body: str,
) -> Tuple[str, str, str]:
    """
    Optional Way C: A few REST calls at most per run, ONLY IF GEMINI_API_KEY is set.
    - Never sends personal seed/memo data (only public market metrics & RSS headlines).
    - Automatically falls back to 0-token rule note on ANY error or quota limit.
    """
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return fallback_title, fallback_body, "0토큰 룰 엔진"

    model = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    models = [model, model, "gemini-3.8-flash"]

    news_titles = "\n".join(f"- {n['title']}" for n in data.get("news", [])[:6])
    prompt = (
        "너는 객관적이고 과장 없는 금융 데일리 브리핑 편집자다. "
        "아래 공개 지표와 헤드라인만 바탕으로 한국어 모닝 브리핑을 작성하라. "
        "없는 숫자를 지어내지 말고, 매수/매도 추천 문구는 쓰지 마라.\n\n"
        f"[지표 요약]\n{fallback_body}\n\n"
        f"[유동성]\n{data.get('liquidity', {}).get('usdText', '')}\n{data.get('liquidity', {}).get('cryptoText', '')}\n\n"
        f"[최근 헤드라인]\n{news_titles}\n\n"
        "출력 형식 (반드시 2줄 구성):\n"
        "TITLE: (40자 이내 핵심 제목)\n"
        "BODY: (5~6문장으로 시장 핵심, 유동성이 주는 의미, 리스크, 한국 관심 4종목 관전 포인트 정리)"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
    }
    reason = "알 수 없음"
    AI_ERRORS.clear()
    for name in models:
        config = {"maxOutputTokens": 4096}
        if name == "gemini-3.8-flash":
            config["thinkingConfig"] = {"thinkingLevel": "low"}
        try:
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{name}:generateContent",
                json={**payload, "generationConfig": config}, headers={"x-goog-api-key": api_key}, timeout=75,
            )
            if resp.status_code != 200:
                try:
                    detail = resp.json()["error"]["message"]
                except Exception:
                    detail = ""
                raise RuntimeError(f"HTTP {resp.status_code} {detail}")
            first = resp.json()["candidates"][0]
            finish = first.get("finishReason", "STOP")
            # The answer may arrive in several parts: join them all, skipping thoughts
            parts = first.get("content", {}).get("parts", [])
            cand = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            m_title = re.search(r"TITLE:\**[ \t]*(.+)", cand)
            m_body = re.search(r"BODY:\**\s*(.+)", cand, re.S)
            if finish != "STOP" or not (m_title and m_body):
                raise RuntimeError(f"답변이 불완전함 (finish={finish}, parts={len(parts)}, {len(cand)}자)")
            return m_title.group(1).strip(" *"), m_body.group(1).strip(), f"AI 요약 ({name})"
        except Exception as exc:
            # The log is public: never let the key or a multi-line message through
            msg = " ".join(str(exc).replace(api_key, "***").split())[:300]
            if isinstance(exc, (requests.exceptions.InvalidHeader, UnicodeError)):
                msg = "키에 줄바꿈이나 한글 같은 잘못된 문자가 있음"
            reason = f"{name}: {type(exc).__name__} {msg}"
            AI_ERRORS.append(reason)
            print(f"::warning title=AI 해설 실패::{reason}")
    print("[WARN] AI 해설 실패 -> 룰 해설로 대체", file=sys.stderr)
    return fallback_title, fallback_body, "0토큰 룰 엔진 (API 폴백)"


# ---------------------------------------------------------------------------
# Main Pipeline & Single-File HTML Builder
# ---------------------------------------------------------------------------
def build_html(data: Dict[str, Any]) -> None:
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    pattern = re.compile(r"/\* __DATA_START__ \*/.*?/\* __DATA_END__ \*/", re.S)
    if not pattern.search(tpl):
        raise RuntimeError("template.html에서 __DATA_START__ / __DATA_END__ 마커를 찾을 수 없습니다.")
    json_payload = json.dumps(data, ensure_ascii=False, indent=2)
    # Escape </script> defensively in case an RSS title ever contains it
    json_payload = json_payload.replace("</", "<\\/")
    replacement = f"/* __DATA_START__ */\n{json_payload}\n  /* __DATA_END__ */"
    built = pattern.sub(lambda _: replacement, tpl, count=1)

    INDEX_PATH.write_text(built, encoding="utf-8")
    LATEST_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    LATEST_JSON_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    date_tag = data["meta"]["dateShort"][:10].replace(".", "-")
    (ARCHIVE_DIR / f"{date_tag}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run_live_update(prev_data: Dict[str, Any]) -> Dict[str, Any]:
    now_kst = datetime.now(KST)
    data = json.loads(json.dumps(prev_data))

    # 1. Indices
    idx_specs = [
        ("KOSPI", "코스피", "^KS11", 2),
        ("KOSDAQ", "코스닥", "^KQ11", 2),
        ("SPX", "S&P 500 (SPX)", "^GSPC", 2),
        ("NDQ", "US 100 (NDQ)", "^NDX", 2),
        ("SOX", "필라델피아 반도체", "^SOX", 2),
        ("NQ_F", "나스닥100 선물 (NQ)", "NQ=F", 2),
        ("ES_F", "S&P500 선물 (ES)", "ES=F", 2),
        ("IXIC", "나스닥 종합", "^IXIC", 2),
    ]
    histories: Dict[str, Optional[pd.DataFrame]] = {}
    new_indices: List[Dict[str, Any]] = []
    for iid, name, sym, dec in idx_specs:
        df = fetch_yf_history(sym, period="1y")
        histories[iid] = df
        res = extract_last_change(df)
        prev_item = find_prev_item(prev_data.get("indices", []), iid)
        if res:
            cur, diff, pct, dt = res
            new_indices.append({
                "id": iid, "name": name, "value": fmt_num(cur, dec),
                "diff": fmt_signed(diff, dec), "pct": round(pct, 2), "note": f"{dt} 기준",
            })
        elif prev_item:
            new_indices.append(prev_item)

    # Preserve K200 futures from previous snapshot if unavailable via free Yahoo feed
    for keep_id in ("K200_D", "K200_N"):
        prev_k = find_prev_item(prev_data.get("indices", []), keep_id)
        if prev_k:
            if "자동갱신 안 됨" not in prev_k.get("note", ""):
                prev_k["note"] = f"{prev_k.get('note', '')} · 자동갱신 안 됨"
            new_indices.insert(2, prev_k)
    data["indices"] = new_indices

    # 2. FX, Yields, Commodities
    com_specs = [
        ("USDKRW", "원/달러 환율 (USDKRW)", "KRW=X", "원", 2),
        ("DXY", "달러 인덱스 (DXY)", "DX-Y.NYB", "", 3),
        ("US10Y", "미 국채 10년물 (US10Y)", "^TNX", "%", 2),
        ("GOLD", "금 (GOLD)", "GC=F", "$", 2),
        ("CL1", "WTI 원유 선물 (CL1!)", "CL=F", "$", 2),
        ("COPPER", "구리 선물 (COPPER)", "HG=F", "$", 4),
        ("NGAS", "천연가스 선물 (NGAS)", "NG=F", "$", 4),
    ]
    com_values: Dict[str, Tuple[float, float]] = {}
    new_coms: List[Dict[str, Any]] = []
    for cid, name, sym, unit, dec in com_specs:
        df = fetch_yf_history(sym, period="3mo")
        res = extract_last_change(df)
        prev_item = find_prev_item(prev_data.get("commodities", []), cid)
        if res:
            cur, diff, pct, dt = res
            com_values[cid] = (cur, pct)
            new_coms.append({
                "id": cid, "name": name, "value": fmt_num(cur, dec), "unit": unit,
                "diff": fmt_signed(diff, dec), "pct": round(pct, 2), "note": f"{dt} 기준",
            })
        elif prev_item:
            new_coms.append(prev_item)

    # FRED US02Y, High Yield OAS, DFII10 (Real Yield)
    fred_us02y = fetch_fred_latest("DGS2")
    if fred_us02y:
        v2, d2, dt2 = fred_us02y
        com_values["US02Y"] = (v2, (d2 / (v2 - d2) * 100.0) if (v2 - d2) else 0.0)
        new_coms.insert(3, {
            "id": "US02Y", "name": "미 국채 2년물 (US02Y)", "value": f"{v2:.2f}", "unit": "%",
            "diff": fmt_signed(d2, 2), "pct": round(com_values["US02Y"][1], 2), "note": f"FRED {dt2}",
        })
    else:
        prev_2y = find_prev_item(prev_data.get("commodities", []), "US02Y")
        if prev_2y:
            new_coms.insert(3, prev_2y)

    data["commodities"] = new_coms
    if "USDKRW" in com_values:
        data["meta"]["usdkrw"] = round(com_values["USDKRW"][0], 2)

    # 3. Extended Macro (USDJPY, EWY, RUT, MOVE, DFII10, DJI)
    ext_yf_map = {
        "USDJPY": ("JPY=X", 2),
        "EWY": ("EWY", 2),
        "RUT": ("^RUT", 2),
        "MOVE": ("^MOVE", 2),
        "DJI": ("^DJI", 2),
    }
    fred_real10 = fetch_fred_latest("DFII10")
    sox_item = find_prev_item(data["indices"], "SOX")
    for item in data.get("extendedMacro", []):
        eid = item["id"]
        if eid == "SOX" and sox_item:
            item["value"] = f"{sox_item['value']} ({sox_item['pct']:+.2f}%)"
        elif eid in ext_yf_map:
            sym, dec = ext_yf_map[eid]
            res = extract_last_change(fetch_yf_history(sym, period="1mo"))
            if res:
                item["value"] = f"{fmt_num(res[0], dec)} ({res[2]:+.2f}%)"
                item["readonly"] = True
        elif eid == "DFII10" and fred_real10:
            item["value"] = f"{fred_real10[0]:.2f}% ({fred_real10[2]})"
            item["readonly"] = True

    # 4. Macro Checklist & Rule Engine (VIX, QQQ 100MA, SPX 50/200MA, FRED HY)
    df_vix = fetch_yf_history("^VIX", period="3mo")
    vix_res = extract_last_change(df_vix)
    vix_val = vix_res[0] if vix_res else None
    vix_chg = vix_res[2] if vix_res else None
    vix_streak = 0
    if df_vix is not None:
        for v in reversed(df_vix["Close"].tolist()):
            if v < 25.0:
                vix_streak += 1
            else:
                break

    df_qqq = fetch_yf_history("QQQ", period="1y")
    qqq_below_100 = None
    if df_qqq is not None and len(df_qqq) >= 100:
        qqq_below_100 = float(df_qqq["Close"].iloc[-1]) < float(df_qqq["Close"].rolling(100).mean().iloc[-1])

    df_spx = histories.get("SPX")
    spx_a50 = spx_a200 = None
    if df_spx is not None and len(df_spx) >= 200:
        c_spx = float(df_spx["Close"].iloc[-1])
        spx_a50 = c_spx >= float(df_spx["Close"].rolling(50).mean().iloc[-1])
        spx_a200 = c_spx >= float(df_spx["Close"].rolling(200).mean().iloc[-1])

    fred_hy = fetch_fred_latest("BAMLH0A0HYM2")
    hy_val = fred_hy[0] if fred_hy else None
    hy_date = fred_hy[2] if fred_hy else "최근"

    dxy_val, dxy_chg = com_values.get("DXY", (None, None))
    us10_val, us10_chg = com_values.get("US10Y", (None, None))
    us02_val, _ = com_values.get("US02Y", (None, None))
    fx_val, _ = com_values.get("USDKRW", (data["meta"]["usdkrw"], 0.0))

    macro_eval = evaluate_macro_rules(
        vix_val, vix_chg, vix_streak,
        dxy_val, dxy_chg,
        us10_val, us10_chg, us02_val,
        fx_val, hy_val, hy_date,
        qqq_below_100, spx_a50, spx_a200,
    )
    data["macroChecks"] = macro_eval["checks"]
    data["meta"].update({
        "dateShort": now_kst.strftime("%Y.%m.%d %H:%M"),
        "updatedAt": now_kst.strftime("%Y-%m-%d %H:%M KST"),
        "fgDate": now_kst.strftime("%Y-%m-%d 기준"),
        "verdictStage": macro_eval["verdictStage"],
        "verdictShort": macro_eval["verdictShort"],
        "verdictSub": macro_eval["verdictSub"],
        "macroBadge": macro_eval["macroBadge"],
        "macroBadgeLevel": macro_eval["macroBadgeLevel"],
        "macroSummary": macro_eval["macroSummary"],
    })

    # 5. Fear & Greed (Nasdaq 6-axis calculated locally)
    data["fearGreed"]["nasdaq"] = compute_nasdaq_fear_greed(
        histories.get("IXIC"), data["fearGreed"]["nasdaq"]
    )

    # 6. Crypto Bundle
    base, base_date = load_baseline_crypto(now_kst.strftime("%Y-%m-%d"))
    data["crypto"] = fetch_crypto_bundle(prev_data["crypto"], base, base_date)

    # 6-1. Liquidity commentary (keeps the last weekly figure if FRED is down)
    old_liq = prev_data.get("liquidity", {})
    usd_liq = compute_usd_liquidity() or old_liq.get("usd")
    data["liquidity"] = {
        "usd": usd_liq,
        "usdText": usd_liquidity_text(usd_liq),
        "cryptoText": crypto_liquidity_text(data["crypto"]["liquidity"]),
    }

    # 7. Watchlist Stocks + Technical Indicators
    stock_yf_map = {
        "005380": "005380.KS",
        "005930": "005930.KS",
        "000660": "000660.KS",
        "006400": "006400.KS",
        "009150": "009150.KS",
        "GOOGL": "GOOGL",
        "BTCUSDT": "BTC-USD",
        "ETHUSDT": "ETH-USD",
    }
    for s in data["stocks"]:
        sym = stock_yf_map.get(s["id"])
        if not sym:
            continue
        df_s = fetch_yf_history(sym, period="1y")
        tech = compute_stock_technicals(df_s, s.get("currency", "원"))
        if tech:
            s.update(tech)

    # 8. RSS News Headlines (0 Tokens)
    news = fetch_rss_headlines(limit=8)
    if news:
        data["news"] = news

    # 9. Daily Briefing Note (0-Token Rule Engine + Optional 1-Call Gemini Flash)
    rule_title, rule_body = build_rule_based_note(data, now_kst)
    final_title, final_body, mode_label = maybe_generate_gemini_note(data, rule_title, rule_body)
    liq_lines = [f"· {label}: {data['liquidity'][key]}" for label, key in (("달러", "usdText"), ("코인", "cryptoText"))
                 if data["liquidity"][key]]
    final_body += "\n\n[유동성 해설]\n" + "\n".join(liq_lines)
    data["meta"]["summaryMode"] = mode_label
    data["meta"]["aiErrors"] = list(AI_ERRORS)

    kr_line = " · ".join(
        f"{s['name']}({s.get('pct', 0):+.2f}%)" for s in data["stocks"] if s.get("cat") == "kr"
    )
    data["meta"]["mailboxSummary"] = (
        f"• 판정: {data['meta']['verdictStage']}\n"
        f"• 요약({mode_label}): {final_title}\n"
        f"• 환율/금리: USDKRW {fx_val:,.2f}원, US10Y {f'{us10_val:.2f}' if us10_val else '—'}%, DXY {f'{dxy_val:.2f}' if dxy_val else '—'}\n"
        f"• 한국 4선: {kr_line}"
    )

    note_id = f"n_{now_kst.strftime('%Y%m%d')}"
    new_note = {
        "id": note_id,
        "date": now_kst.strftime("%m.%d"),
        "day": DAYS_KR[now_kst.weekday()],
        "month": now_kst.strftime("%Y-%m"),
        "tag": "AI" if "AI" in mode_label else "자동",
        "title": final_title,
        "body": final_body,
    }
    existing_notes = [n for n in data.get("notes", []) if n.get("id") != note_id]
    data["notes"] = [new_note] + existing_notes[:29]

    return data


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Market Brief Updater & Single-File HTML Builder")
    parser.add_argument("--dry-run", action="store_true", help="네트워크 호출 없이 현재 latest.json으로 index.html만 재빌드")
    args = parser.parse_args()

    prev = load_previous_data()
    if args.dry_run:
        build_html(prev)
        print("[OK] dry-run 완료: template.html + data/latest.json -> index.html 빌드 성공")
        return

    updated = run_live_update(prev)
    build_html(updated)
    print(f"[OK] 업데이트 완료: {updated['meta']['updatedAt']} ({updated['meta']['summaryMode']})")


if __name__ == "__main__":
    main()
