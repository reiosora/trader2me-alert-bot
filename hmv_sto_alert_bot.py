"""
EURUSD 5M Simple Scanner — Heatmap Volume [xdecow] (610) Yellow+ & Stoch(9,3,3) >70 / <20
Zero external dependencies (Python 3.9+ stdlib only) for GitHub Actions.

Exact Conditions (NO other filters — manual review after alert):
  - Pair       : EURUSD 5M (closed candle only, zero-repaint)
  - Heatmap    : HMV [xdecow] (MA=610, Stdev=610) stdbar > 1.0 (Yellow / Orange / Red)
  - Stochastic : Stoch(9,3,3) %K > 70.0 (Overbought / Watch SELL) OR %K < 20.0 (Oversold / Watch BUY)
  - Notifier   : Uses DISCORD_WEBHOOK_HMV (separate channel) or falls back to DISCORD_WEBHOOK_URL / Telegram
"""

import json
import math
import os
import random
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ICT = timezone(timedelta(hours=7))

# --- Indicator Parameters (Match Screenshot Exactly) ---
HMV_LEN         = 610
HMV_YELLOW_TH   = 1.0
HMV_ORANGE_TH   = 2.5
HMV_RED_TH      = 4.0

STO_K_LEN       = 9
STO_SMOOTH_K    = 3
STO_SMOOTH_D    = 3
STO_HIGH_LEVEL  = 70.0   # Alert when %K > 70
STO_LOW_LEVEL   = 20.0   # Alert when %K < 20


def http_get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "Trader2me-HMV-Sto-Bot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_m5_klines(limit=700):
    endpoints = [
        f"https://data-api.binance.vision/api/v3/klines?symbol=EURUSDT&interval=5m&limit={limit}",
        f"https://api.binance.com/api/v3/klines?symbol=EURUSDT&interval=5m&limit={limit}",
    ]
    last_err = None
    for url in endpoints:
        try:
            raw = http_get_json(url, timeout=12)
            return [
                {
                    "ts": int(k[0]) // 1000,
                    "close_ts": int(k[6]) // 1000,
                    "o": float(k[1]),
                    "h": float(k[2]),
                    "l": float(k[3]),
                    "c": float(k[4]),
                    "v": float(k[5]),
                }
                for k in raw
            ]
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Failed fetching M5 klines: {last_err}")


def fetch_spot_eurusd():
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/EURUSD=X?interval=5m&range=1d"
        data = http_get_json(url, timeout=10)
        return float(data["chart"]["result"][0]["meta"]["regularMarketPrice"])
    except Exception:
        return None


def calc_hmv_stdbar(closed_bars, length=610):
    """Exact HMV [xdecow] (610, 610): stdbar = (vol - sma610) / stdev610."""
    if len(closed_bars) < length:
        return 0.0
    win = [b["v"] for b in closed_bars[-length:]]
    mean = sum(win) / length
    var = sum((v - mean) ** 2 for v in win) / length
    sd = math.sqrt(var)
    if sd <= 1e-12:
        return 0.0
    return (win[-1] - mean) / sd


def calc_stoch_933(closed_bars, k_len=9, smooth_k=3, smooth_d=3):
    """Exact TradingView Stoch(9,3,3): returns (k_series, d_series)."""
    n = len(closed_bars)
    raw = [50.0] * n
    for i in range(k_len - 1, n):
        hh = max(closed_bars[j]["h"] for j in range(i - k_len + 1, i + 1))
        ll = min(closed_bars[j]["l"] for j in range(i - k_len + 1, i + 1))
        raw[i] = 100.0 * (closed_bars[i]["c"] - ll) / (hh - ll) if hh > ll else 50.0
    k = [50.0] * n
    for i in range(k_len + smooth_k - 2, n):
        k[i] = sum(raw[i - smooth_k + 1:i + 1]) / smooth_k
    d = [50.0] * n
    for i in range(k_len + smooth_k + smooth_d - 3, n):
        d[i] = sum(k[i - smooth_d + 1:i + 1]) / smooth_d
    return k, d


def send_discord(text):
    # Prefer dedicated HMV channel webhook if configured, else fallback to main DISCORD_WEBHOOK_URL
    webhook = os.getenv("DISCORD_WEBHOOK_HMV", "").strip() or os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return False
    md = text.replace("<b>", "**").replace("</b>", "**")
    payload = json.dumps({"username": "เมย์ (May) 🎀", "content": md}).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Trader2me-HMV-Sto-Bot/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        return resp.status in (200, 204)


def send_telegram(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "parse_mode": "HTML"}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=12) as resp:
        return resp.status == 200


def notify_all(text):
    sent = []
    if send_discord(text):
        sent.append("Discord")
    if send_telegram(text):
        sent.append("Telegram")
    return sent


def main():
    dry_run = ("--dry-run" in sys.argv) or (os.getenv("DRY_RUN", "").lower() == "true")
    force_test = ("--test-notify" in sys.argv) or (os.getenv("TEST_NOTIFY", "").lower() == "true")

    now_utc = datetime.now(timezone.utc)
    now_ict = now_utc.astimezone(ICT)
    now_ts = int(now_utc.timestamp())

    if force_test:
        msg = (
            "🎀 <b>สวัสดีค่ะนายท่าน เมย์มาประจำห้อง Heatmap + Sto(9,3,3) ให้แล้วนะคะ!</b>\n"
            f"🕒 เวลาตอนนี้: {now_ict.strftime('%Y-%m-%d %H:%M')} ICT\n"
            f"👀 ถ้า EURUSD 5M มีแท่งเหลืองขึ้นไปพร้อม Sto > {STO_HIGH_LEVEL:.0f} หรือ < {STO_LOW_LEVEL:.0f} เมื่อไหร่ เมย์จะรีบมาสะกิดนายท่านทันทีเลยค่ะ!"
        )
        sent = notify_all(msg)
        print(f"Test sent via: {sent or 'NONE'}")
        return

    raw_bars = fetch_m5_klines(limit=700)
    closed = [b for b in raw_bars if b["close_ts"] <= now_ts]
    if len(closed) < HMV_LEN + 5:
        print(f"Not enough closed bars ({len(closed)} < {HMV_LEN}).")
        return

    stdbar = calc_hmv_stdbar(closed, HMV_LEN)
    k_arr, d_arr = calc_stoch_933(closed, STO_K_LEN, STO_SMOOTH_K, STO_SMOOTH_D)
    k1, k2 = k_arr[-1], k_arr[-2]
    d1, d2 = d_arr[-1], d_arr[-2]

    spot = fetch_spot_eurusd()
    raw_px = closed[-1]["c"]
    px = spot if (spot is not None and abs(spot - raw_px) <= 0.0050) else raw_px
    bar_ict = datetime.fromtimestamp(closed[-1]["ts"], tz=ICT).strftime("%Y-%m-%d %H:%M")

    if stdbar > HMV_RED_TH:
        hmv_lbl = "🟥 RED (Extra High)"
    elif stdbar > HMV_ORANGE_TH:
        hmv_lbl = "🟧 ORANGE (High)"
    elif stdbar > HMV_YELLOW_TH:
        hmv_lbl = "🟨 YELLOW (Medium)"
    else:
        hmv_lbl = "⬜ NORMAL/LOW"

    is_yellow_up = stdbar > HMV_YELLOW_TH
    is_high_zone = (k1 > STO_HIGH_LEVEL)
    is_low_zone = (k1 < STO_LOW_LEVEL)
    kd_cross_dn = (k2 >= d2 and k1 < d1)
    kd_cross_up = (k2 <= d2 and k1 > d1)

    print(f"=== EURUSD 5M HMV(610)+Sto(9,3,3) Scan | {now_ict.strftime('%Y-%m-%d %H:%M')} ICT ===")
    print(f"  Closed Bar : {bar_ict} ICT | Price ~{px:.5f}")
    print(f"  HMV(610)   : stdbar={stdbar:+.2f} -> {hmv_lbl}")
    print(f"  Sto(9,3,3) : %K={k1:.1f} (prev {k2:.1f}) | %D={d1:.1f} (prev {d2:.1f})")

    if is_yellow_up and (is_high_zone or is_low_zone):
        if is_high_zone:
            zone_hdr = random.choice([
                f"🔴🎀 <b>นายท่านคะ มาดูกราฟหน่อยค่ะ! Heatmap ขึ้นพร้อม Sto > {STO_HIGH_LEVEL:.0f} (โซนมอง SELL)</b>",
                f"🔴🎀 <b>ขออนุญาตสะกิดค่ะนายท่าน! EURUSD 5M แท่งเหลืองมาแล้ว + Sto สูงกว่า {STO_HIGH_LEVEL:.0f} ค่ะ</b>",
            ])
            cross_note = " ⚡ <b>เส้น %K เพิ่งตัดลงใต้ %D ด้วยนะคะ!</b>" if kd_cross_dn else ""
        else:
            zone_hdr = random.choice([
                f"🟢🎀 <b>นายท่านคะ มาดูกราฟหน่อยค่ะ! Heatmap ขึ้นพร้อม Sto < {STO_LOW_LEVEL:.0f} (โซนมอง BUY)</b>",
                f"🟢🎀 <b>ขออนุญาตสะกิดค่ะนายท่าน! EURUSD 5M แท่งเหลืองมาแล้ว + Sto ต่ำกว่า {STO_LOW_LEVEL:.0f} ค่ะ</b>",
            ])
            cross_note = " ⚡ <b>เส้น %K เพิ่งตัดขึ้นเหนือ %D ด้วยนะคะ!</b>" if kd_cross_up else ""

        msg = (
            f"{zone_hdr}\n"
            f"🕒 แท่ง 5M: {bar_ict} ICT | ราคา ~<b>{px:.5f}</b>\n"
            f"🔥 Heatmap (610): <b>{hmv_lbl}</b> (std={stdbar:.2f})\n"
            f"📊 Sto(9,3,3): <b>%K = {k1:.1f}</b> | %D = {d1:.1f}{cross_note}\n"
            f"☕ นายท่านลองเปิดกราฟเช็กโครงสร้างต่อเองได้เลยนะคะ เมย์มารอรายงานแค่นี้ก่อนค่ะ"
        )
        print("\n=== ALERT TRIGGERED ===")
        print(msg)
        if not dry_run:
            sent = notify_all(msg)
            print(f"Delivered via: {sent or 'NONE'}")
    else:
        print("  Result     : NO ALERT")


if __name__ == "__main__":
    main()
