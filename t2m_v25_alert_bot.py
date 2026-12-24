"""
Trader2me v2.5 Final (Run 9 Sniper) — Free Cloud Alert Bot
Zero external dependencies (Python 3.9+ stdlib only) for instant GitHub Actions runs.

Logic (1:1 parity with Trader2me_v25.mq5 / Run 9 Sniper):
  - Pair        : EURUSD (M5 entry, H1/H4/D1 BOS + H1 ADX + H1/H4 Opposing S&R >= 1.5R)
  - Session ICT : Tue-Fri | 14:00-16:00 & 20:00-21:30 ICT (UTC+7)
  - HTF Bias    : D1 + H4 + H1 BOS(2,2) all aligned AND 20 < H1 ADX(14) <= 45
  - Entry (M5)  : Closed Sto(9,3,3) exits <30 (BUY) or >70 (SELL) + RelVol >= 1.3x SMA20 (last 3 bars)
  - SL / TP     : M5 Swing(3,3) +- 0.5 ATR(14) | Validated 1.5-4.0 ATR & 5-25 pips
  - S&R Gate    : Unbroken opposing H1(3,3)/H4(2,2) S&R must be >= 1.5R ahead (or Blue Sky)
  - News Guard  : ForexFactory Red EUR/USD news within +-30 mins (auto-warns/blocks)
  - Notifiers   : Telegram Bot API and/or Discord Webhook (set via environment variables)
"""

import json
import os
import random
import subprocess
import sys
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

ICT = timezone(timedelta(hours=7))

# --- Strategy v2.5 Final Constants (Locked Run 9) ---
PIVOT_BOS_LR   = 2
PIVOT_SR_H1_LR = 3
PIVOT_SR_H4_LR = 2
ADX_PERIOD     = 14
ADX_MIN        = 20.0
ADX_MAX        = 45.0
STO_K          = 9
STO_SLOW       = 3
STO_LOW        = 30.0
STO_HIGH       = 70.0
RELVOL_LEN     = 20
RELVOL_MULT    = 1.30
RELVOL_LB      = 3
SWING_LR       = 3
SWING_LB       = 20
ATR_PERIOD     = 14
ATR_BUF        = 0.50
MIN_SL_ATR     = 1.50
MAX_SL_ATR     = 4.00
MIN_SL_PIPS    = 5.0
MAX_SL_PIPS    = 25.0
MIN_SR_ROOM_R  = 1.50
TP1_R          = 2.0
TP2_R          = 3.0
NEWS_BUF_MINS  = 30
PIP_SIZE       = 0.0001


def http_get_json(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "Trader2me-v25-Bot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_binance_klines(interval, limit=250):
    """Fetch closed+open klines from Binance global market data mirror (no geo-block, no API key)."""
    endpoints = [
        f"https://data-api.binance.vision/api/v3/klines?symbol=EURUSDT&interval={interval}&limit={limit}",
        f"https://api.binance.com/api/v3/klines?symbol=EURUSDT&interval={interval}&limit={limit}",
    ]
    last_err = None
    for url in endpoints:
        try:
            raw = http_get_json(url, timeout=12)
            bars = []
            for k in raw:
                bars.append({
                    "ts": int(k[0]) // 1000,
                    "close_ts": int(k[6]) // 1000,
                    "o": float(k[1]),
                    "h": float(k[2]),
                    "l": float(k[3]),
                    "c": float(k[4]),
                    "v": float(k[5]),
                })
            return bars
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Failed fetching Binance {interval}: {last_err}")


def fetch_spot_eurusd_price():
    """Fetch live Spot EURUSD reference price from Yahoo Finance to adjust EURUSDT basis offset."""
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/EURUSD=X?interval=5m&range=1d"
        data = http_get_json(url, timeout=10)
        meta = data["chart"]["result"][0]["meta"]
        return float(meta["regularMarketPrice"])
    except Exception:
        return None


def drop_forming_bar(bars, now_ts):
    """Return strictly CLOSED bars only (zero-repaint)."""
    return [b for b in bars if b["close_ts"] <= now_ts]


def get_bos_trend(closed_bars, left=2, right=2):
    n = len(closed_bars)
    if n < left + right + 5:
        return 0
    last_sh = last_sl = None
    trend = 0
    for i in range(n):
        p = i - right
        if p >= left:
            ph = closed_bars[p]["h"]
            pl = closed_bars[p]["l"]
            is_sh = all(ph > closed_bars[p - k]["h"] for k in range(1, left + 1)) and \
                    all(ph >= closed_bars[p + k]["h"] for k in range(1, right + 1))
            is_sl = all(pl < closed_bars[p - k]["l"] for k in range(1, left + 1)) and \
                    all(pl <= closed_bars[p + k]["l"] for k in range(1, right + 1))
            if is_sh: last_sh = ph
            if is_sl: last_sl = pl
        c = closed_bars[i]["c"]
        if last_sh is not None and c > last_sh:
            trend = 1
        elif last_sl is not None and c < last_sl:
            trend = -1
    return trend


def get_nearest_opposing_sr(closed_bars, pivot_lr, direction, entry_price):
    n = len(closed_bars)
    if n < 2 * pivot_lr + 5:
        return None
    break_buf = 8.0 * PIP_SIZE
    levels = []
    for i in range(n):
        p = i - pivot_lr
        if p >= pivot_lr:
            if direction == 1:
                ph = closed_bars[p]["h"]
                if all(ph >= closed_bars[p - k]["h"] and ph >= closed_bars[p + k]["h"] for k in range(1, pivot_lr + 1)):
                    levels.append({"price": ph, "broken": False})
            else:
                pl = closed_bars[p]["l"]
                if all(pl <= closed_bars[p - k]["l"] and pl <= closed_bars[p + k]["l"] for k in range(1, pivot_lr + 1)):
                    levels.append({"price": pl, "broken": False})
        c = closed_bars[i]["c"]
        for lv in levels:
            if lv["broken"]:
                continue
            if direction == 1 and c > lv["price"] + break_buf:
                lv["broken"] = True
            elif direction == -1 and c < lv["price"] - break_buf:
                lv["broken"] = True

    unbroken = [lv["price"] for lv in levels if not lv["broken"]][-12:]
    ahead = [((p - entry_price) if direction == 1 else (entry_price - p)) for p in unbroken]
    ahead = [d for d in ahead if d > 0]
    return min(ahead) if ahead else None


def calc_adx_last(closed_bars, period=14):
    n = len(closed_bars)
    if n < period * 2 + 2:
        return 0.0
    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        h, l, pc = closed_bars[i]["h"], closed_bars[i]["l"], closed_bars[i - 1]["c"]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        up = closed_bars[i]["h"] - closed_bars[i - 1]["h"]
        dn = closed_bars[i - 1]["l"] - closed_bars[i]["l"]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
    atr_s = sum(tr[1:period + 1])
    p_s = sum(pdm[1:period + 1])
    m_s = sum(mdm[1:period + 1])
    adx = 0.0
    dx_list = []
    for i in range(period, n):
        if i > period:
            atr_s = atr_s - atr_s / period + tr[i]
            p_s = p_s - p_s / period + pdm[i]
            m_s = m_s - m_s / period + mdm[i]
        pdi = 100.0 * p_s / atr_s if atr_s > 0 else 0.0
        mdi = 100.0 * m_s / atr_s if atr_s > 0 else 0.0
        dx = 100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
        dx_list.append(dx)
        if len(dx_list) == period:
            adx = sum(dx_list) / period
        elif len(dx_list) > period:
            adx = (adx * (period - 1) + dx) / period
    return adx


def calc_atr_last(closed_bars, period=14):
    n = len(closed_bars)
    if n <= period:
        return 0.0
    trs = [0.0] * n
    for i in range(1, n):
        h, l, pc = closed_bars[i]["h"], closed_bars[i]["l"], closed_bars[i - 1]["c"]
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
    val = sum(trs[1:period + 1]) / period
    for i in range(period + 1, n):
        val = (val * (period - 1) + trs[i]) / period
    return val


def calc_sto_k_series(closed_bars, k_len=9, slow=3):
    n = len(closed_bars)
    raw = [50.0] * n
    for i in range(k_len - 1, n):
        hh = max(closed_bars[j]["h"] for j in range(i - k_len + 1, i + 1))
        ll = min(closed_bars[j]["l"] for j in range(i - k_len + 1, i + 1))
        raw[i] = 100.0 * (closed_bars[i]["c"] - ll) / (hh - ll) if hh > ll else 50.0
    k = [50.0] * n
    for i in range(k_len + slow - 2, n):
        k[i] = sum(raw[i - slow + 1:i + 1]) / slow
    return k


def calc_swing_sl(closed_m5, direction, atr_val):
    n = len(closed_m5)
    last_idx = n - 1
    swing_p = None
    for p in range(last_idx - SWING_LR, max(last_idx - SWING_LB, SWING_LR), -1):
        if direction == 1:
            pl = closed_m5[p]["l"]
            if all(pl < closed_m5[p - k]["l"] and pl <= closed_m5[p + k]["l"] for k in range(1, SWING_LR + 1)):
                swing_p = pl
                break
        else:
            ph = closed_m5[p]["h"]
            if all(ph > closed_m5[p - k]["h"] and ph >= closed_m5[p + k]["h"] for k in range(1, SWING_LR + 1)):
                swing_p = ph
                break
    if swing_p is None:
        tail = closed_m5[-10:]
        swing_p = min(b["l"] for b in tail) if direction == 1 else max(b["h"] for b in tail)
    return (swing_p - ATR_BUF * atr_val) if direction == 1 else (swing_p + ATR_BUF * atr_val)


def check_red_news_ff(now_utc):
    """Check ForexFactory public weekly calendar for High-Impact EUR/USD news within +-30 mins."""
    try:
        events = http_get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=10)
        near = []
        for ev in events:
            if ev.get("impact") != "High":
                continue
            if ev.get("country") not in ("EUR", "USD"):
                continue
            dt_str = ev.get("date", "")
            if not dt_str:
                continue
            ev_dt = datetime.fromisoformat(dt_str).astimezone(timezone.utc)
            diff_min = abs((ev_dt - now_utc).total_seconds()) / 60.0
            if diff_min <= NEWS_BUF_MINS:
                near.append(f"{ev['country']} {ev['title']} ({ev_dt.astimezone(ICT).strftime('%H:%M')} ICT)")
        return near
    except Exception:
        return []  # Fail-open with reminder note if FF temporarily rate-limits


def is_in_killzone_ict(dt_ict):
    # Tue=1 .. Fri=4
    if dt_ict.weekday() not in (1, 2, 3, 4):
        return False
    hr, mn = dt_ict.hour, dt_ict.minute
    in_kz1 = (14 <= hr < 16)
    in_kz2 = (hr == 20) or (hr == 21 and mn < 30)
    return in_kz1 or in_kz2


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


def send_discord(text):
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return False
    # Convert basic HTML bold to Discord markdown
    md = text.replace("<b>", "**").replace("</b>", "**")
    payload = json.dumps({"username": "เมย์ (May) 🎀", "content": md}).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "Trader2me-v25-Bot/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        return resp.status in (200, 204)


def get_days_since_last_commit(now_ts):
    """Return integer days since latest git commit (for GitHub Actions 60-day inactivity rule)."""
    try:
        out = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct"],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode("utf-8").strip()
        commit_ts = int(out)
        return max(0, (now_ts - commit_ts) // 86400)
    except Exception:
        return None


def notify_all(text):
    sent = []
    if send_telegram(text):
        sent.append("Telegram")
    if send_discord(text):
        sent.append("Discord")
    return sent


def main():
    dry_run = ("--dry-run" in sys.argv) or (os.getenv("DRY_RUN", "").lower() == "true")
    force_test = ("--test-notify" in sys.argv) or (os.getenv("TEST_NOTIFY", "").lower() == "true")
    briefing_mode = ("--briefing" in sys.argv) or (os.getenv("BRIEFING_MODE", "").lower() == "true")
    ignore_session = ("--ignore-session" in sys.argv) or dry_run or briefing_mode

    now_utc = datetime.now(timezone.utc)
    now_ict = now_utc.astimezone(ICT)
    now_ts = int(now_utc.timestamp())

    if force_test:
        msg = (
            "🎀 <b>สวัสดีค่ะนายท่าน เมย์พร้อมเฝ้ากราฟให้แล้วนะคะ!</b>\n"
            f"🕒 เวลาตอนนี้: {now_ict.strftime('%Y-%m-%d %H:%M')} ICT\n"
            "☕ เมย์จะคอยดู EURUSD รอบอังคาร–ศุกร์ (14:00–16:00 และ 20:00–21:30 น.) ให้เองค่ะ มีสัญญาณเมื่อไหร่จะรีบมาเรียกนายท่านทันทีเลยนะคะ"
        )
        sent = notify_all(msg)
        print(f"Test notification sent via: {sent or 'NONE (no secrets configured)'}")
        return

    in_kz = is_in_killzone_ict(now_ict)
    if not in_kz and not ignore_session:
        print(f"[{now_ict.strftime('%Y-%m-%d %H:%M')} ICT] Outside Killzone (Tue-Fri 14-16 & 20:00-21:30). Exiting.")
        return

    # Fetch live bars
    m5 = drop_forming_bar(fetch_binance_klines("5m", 120), now_ts)
    h1 = drop_forming_bar(fetch_binance_klines("1h", 150), now_ts)
    h4 = drop_forming_bar(fetch_binance_klines("4h", 150), now_ts)
    d1 = drop_forming_bar(fetch_binance_klines("1d", 150), now_ts)

    spot_px = fetch_spot_eurusd_price()
    raw_entry = m5[-1]["c"]
    basis = (spot_px - raw_entry) if spot_px is not None else 0.0
    if abs(basis) > 0.0050:  # Guard against stale quote
        basis = 0.0

    # Evaluate HTF & M5 indicators
    t_d1 = get_bos_trend(d1, PIVOT_BOS_LR, PIVOT_BOS_LR)
    t_h4 = get_bos_trend(h4, PIVOT_BOS_LR, PIVOT_BOS_LR)
    t_h1 = get_bos_trend(h1, PIVOT_BOS_LR, PIVOT_BOS_LR)
    trend = 1 if (t_d1 == 1 and t_h4 == 1 and t_h1 == 1) else (-1 if (t_d1 == -1 and t_h4 == -1 and t_h1 == -1) else 0)

    adx_h1 = calc_adx_last(h1, ADX_PERIOD)
    adx_ok = (ADX_MIN < adx_h1 <= ADX_MAX)

    sto_k = calc_sto_k_series(m5, STO_K, STO_SLOW)
    k1, k2 = sto_k[-1], sto_k[-2]
    sto_buy = (k2 < STO_LOW and k1 >= STO_LOW)
    sto_sell = (k2 > STO_HIGH and k1 <= STO_HIGH)
    sto_standby_buy = (k2 >= STO_LOW and k1 < STO_LOW)
    sto_standby_sell = (k2 <= STO_HIGH and k1 > STO_HIGH)

    # RelVol >= 1.3x SMA20 on Shift 1..3
    rel_vals = []
    for s in range(RELVOL_LB):
        idx = len(m5) - 1 - s
        avg_v = sum(m5[j]["v"] for j in range(idx - RELVOL_LEN, idx)) / RELVOL_LEN
        rel_vals.append(m5[idx]["v"] / avg_v if avg_v > 0 else 0.0)
    vol_ok = any(rv >= RELVOL_MULT for rv in rel_vals)

    atr_m5 = calc_atr_last(m5, ATR_PERIOD)
    near_news = check_red_news_ff(now_utc)

    # Print clean status snapshot
    def t_lbl(t): return "BULL" if t == 1 else ("BEAR" if t == -1 else "NEUT")
    last_bar_ict = datetime.fromtimestamp(m5[-1]["ts"], tz=ICT).strftime("%Y-%m-%d %H:%M")
    print(f"=== Trader2me v2.5 Sniper Scan | {now_ict.strftime('%Y-%m-%d %H:%M')} ICT ===")
    print(f"  Last Closed M5 : {last_bar_ict} ICT | EURUSDT={raw_entry:.5f} | Spot={spot_px if spot_px else 'N/A'} (Basis {basis*10000:+.1f}p)")
    print(f"  Killzone Active: {'YES' if in_kz else 'NO (Dry-Run)'}")
    print(f"  BOS D1/H4/H1   : {t_lbl(t_d1)} / {t_lbl(t_h4)} / {t_lbl(t_h1)} -> Bias={t_lbl(trend)}")
    print(f"  H1 ADX(14)     : {adx_h1:.1f} ({'OK' if adx_ok else 'WAIT'}, Band 20-45)")
    print(f"  M5 Sto(9,3,3)  : S2={k2:.1f} -> S1={k1:.1f} | RelVol={rel_vals[0]:.2f}x (Max3={max(rel_vals):.2f}x, {'OK' if vol_ok else 'LOW'})")
    print(f"  Red News +-30m : {near_news if near_news else 'CLEAR'}")

    if briefing_mode:
        ready = (trend != 0 and adx_ok)
        if ready:
            hdr = random.choice([
                "🎀🔥 <b>นายท่านคะ รอบนี้กราฟ EURUSD พร้อมรบแล้วค่ะ!</b>",
                "🎀🔥 <b>มารายงานค่ะนายท่าน เทรนด์รอบนี้ตรงกันสวยเลยนะคะ!</b>",
            ])
            tail = "เดี๋ยวเมย์เฝ้าแท่ง 5M ให้ต่อนะคะ ถ้าเข้าโซนเมื่อไหร่จะรีบส่งสัญญาณ STANDBY มาเรียกนายท่านทันทีเลยค่ะ ☕"
        else:
            hdr = random.choice([
                "🎀☕ <b>มารายงานก่อนเปิดรอบค่ะนายท่าน รอบนี้ยังพักผ่อนได้นะคะ</b>",
                "🎀☕ <b>นายท่านคะ รอบนี้กราฟยังไม่สวยเท่าไหร่ค่ะ พักสายตาก่อนได้เลย</b>",
            ])
            tail = "เทรนด์หรือ ADX ยังไม่เข้าแผนค่ะ นายท่านไปทำอย่างอื่นต่อได้สบายเลย เดี๋ยวเมย์คอยดูไว้ให้เองนะคะ"
        news_str = ", ".join(near_news) if near_news else "ปลอดข่าวแดงค่ะ ✨"
        days_idle = get_days_since_last_commit(now_ts)
        gh_warn = ""
        if days_idle is not None and days_idle >= 56 and now_ict.hour < 16:
            days_left = max(0, 60 - days_idle)
            gh_warn = (
                f"\n\n⏰ <b>ขออนุญาตเตือนเรื่องสำคัญค่ะนายท่าน! (กฎ 60 วัน GitHub เหลืออีก {days_left} วัน)</b>\n"
                f"Repo ไม่ได้อัปเดตมา {days_idle} วันแล้วค่ะ รบกวนนายท่านเข้าไปกด Edit/Commit นิดนึง หรือกด Enable workflow เพื่อต่ออายุให้เมย์ทำงานต่อได้อีก 60 วันนะคะ 🥺"
            )
        bmsg = (
            f"{hdr}\n"
            f"🕒 {now_ict.strftime('%Y-%m-%d %H:%M')} ICT\n"
            f"📊 BOS D1/H4/H1: <b>{t_lbl(t_d1)} / {t_lbl(t_h4)} / {t_lbl(t_h1)}</b>\n"
            f"📈 H1 ADX(14): <b>{adx_h1:.1f}</b> ({'ผ่านเกณฑ์ 20–45' if adx_ok else 'ยังไม่ผ่านเกณฑ์'})\n"
            f"📰 ข่าวแดง ±30 นาที: {news_str}\n"
            f"💬 {tail}"
            f"{gh_warn}"
        )
        print("\n=== BRIEFING MESSAGE ===")
        print(bmsg)
        if not dry_run:
            sent = notify_all(bmsg)
            print(f"Briefing delivered via: {sent or 'NONE'}")
        return

    # --- Check STANDBY (Early Warning: Sto just entered <30 or >70 in aligned trend) ---
    # Fires strictly ONCE on entry into zone (zero spam) giving 5-15 mins heads-up to open broker app!
    standby_sig = 1 if (trend == 1 and sto_standby_buy) else (-1 if (trend == -1 and sto_standby_sell) else 0)
    if standby_sig != 0 and adx_ok and not near_news:
        est_sl_raw = calc_swing_sl(m5, standby_sig, atr_m5)
        est_sl_dist = abs(raw_entry - est_sl_raw)
        est_sl_pips = est_sl_dist / PIP_SIZE
        d_h1_sb = get_nearest_opposing_sr(h1, PIVOT_SR_H1_LR, standby_sig, raw_entry)
        d_h4_sb = get_nearest_opposing_sr(h4, PIVOT_SR_H4_LR, standby_sig, raw_entry)
        opp_sb = [x for x in (d_h1_sb, d_h4_sb) if x is not None]
        min_opp_sb = min(opp_sb) if opp_sb else None
        room_sb = (min_opp_sb / est_sl_dist) if (min_opp_sb is not None and est_sl_dist > 0) else 99.0

        if est_sl_dist > 0 and est_sl_pips <= (MAX_SL_PIPS + 5.0) and room_sb >= 1.20:
            sb_dir = "BUY" if standby_sig == 1 else "SELL"
            watch_txt = "Sto %K ตัดกลับ ≥ 30" if standby_sig == 1 else "Sto %K ตัดกลับ ≤ 70"
            est_px = raw_entry + basis
            est_sl_px = est_sl_raw + basis
            room_sb_str = "ทางโล่ง (Blue Sky)" if room_sb >= 50.0 else f"{room_sb:.2f}R"
            sb_intro = random.choice([
                f"🟡🎀 <b>นายท่านคะ เตรียมตัวไว้นะคะ! [STANDBY {sb_dir}] EURUSD (M5)</b>",
                f"🟡🎀 <b>ใกล้ได้จังหวะแล้วค่ะนายท่าน! [STANDBY {sb_dir}] EURUSD (M5)</b>",
            ])
            sb_msg = (
                f"{sb_intro}\n"
                f"🕒 แท่ง 5M: {last_bar_ict} ICT | ราคาตอนนี้ ~<b>{est_px:.5f}</b>\n"
                f"📍 คาดการณ์ SL: ~<b>{est_sl_px:.5f}</b> (~{est_sl_pips:.1f} pips)\n"
                f"📊 เทรนด์ D1/H4/H1: <b>{t_lbl(trend)}</b> | H1 ADX: {adx_h1:.1f} | ระยะถึงแนวขวาง: {room_sb_str}\n"
                f"⏳ ตอนนี้กำลังรอ: <b>{watch_txt} + RelVol ≥ 1.3x</b>\n"
                f"📲 นายท่านเปิดแอป Exness / MT5 เตรียมคำนวณ Lot รอไว้ก่อนได้เลยนะคะ <b>ยังไม่ต้องกดเข้า</b> เดี๋ยวถ้าปิดแท่งสวยเมย์จะรีบมาส่งสัญญาณ <b>{'🟢 BUY' if standby_sig == 1 else '🔴 SELL'}</b> ให้ทันทีค่ะ!"
            )
            print("\n=== STANDBY TRIGGERED ===")
            print(sb_msg)
            if not dry_run:
                sent = notify_all(sb_msg)
                print(f"Standby delivered via: {sent or 'NONE'}")
            return

    # Check confirmed entry signal gate
    sig = 1 if (trend == 1 and sto_buy) else (-1 if (trend == -1 and sto_sell) else 0)
    if sig == 0 or not adx_ok or not vol_ok or near_news:
        print("  Result         : NO SIGNAL")
        return

    # SL & S&R Clearance check
    sl_raw = calc_swing_sl(m5, sig, atr_m5)
    sl_dist = abs(raw_entry - sl_raw)
    sl_pips = sl_dist / PIP_SIZE
    sl_atr = sl_dist / atr_m5 if atr_m5 > 0 else 0.0
    if not (MIN_SL_PIPS <= sl_pips <= MAX_SL_PIPS) or not (MIN_SL_ATR <= sl_atr <= MAX_SL_ATR):
        print(f"  Result         : BLOCKED BY SL BOUNDS ({sl_pips:.1f}p, {sl_atr:.2f} ATR)")
        return

    d_h1 = get_nearest_opposing_sr(h1, PIVOT_SR_H1_LR, sig, raw_entry)
    d_h4 = get_nearest_opposing_sr(h4, PIVOT_SR_H4_LR, sig, raw_entry)
    opp_cands = [x for x in (d_h1, d_h4) if x is not None]
    min_opp = min(opp_cands) if opp_cands else None
    room_r = (min_opp / sl_dist) if min_opp is not None else 99.0
    if room_r < MIN_SR_ROOM_R:
        print(f"  Result         : BLOCKED BY OPPOSING H1/H4 S&R ({room_r:.2f}R < {MIN_SR_ROOM_R}R)")
        return

    # Format spot-adjusted alert levels
    entry_px = raw_entry + basis
    sl_px = sl_raw + basis
    tp1_px = entry_px + sig * TP1_R * sl_dist
    tp2_px = entry_px + sig * TP2_R * sl_dist
    dir_str = "BUY" if sig == 1 else "SELL"
    emoji = "🟢" if sig == 1 else "🔴"
    room_str = "ทางโล่ง (Blue Sky)" if room_r >= 50.0 else f"{room_r:.2f}R"
    sig_intro = random.choice([
        f"{emoji}🎀 <b>ได้จังหวะแล้วค่ะนายท่าน! สัญญาณ {dir_str} EURUSD (M5) มาแล้วค่ะ!</b>",
        f"{emoji}🎀 <b>นายท่านคะ ครบทุกเงื่อนไขแล้ว! ลุย {dir_str} EURUSD (M5) ได้เลยค่ะ!</b>",
    ])
    msg = (
        f"{sig_intro}\n"
        f"🕒 แท่ง 5M: {last_bar_ict} ICT\n"
        f"📍 Entry  : <b>{entry_px:.5f}</b>\n"
        f"🛑 SL     : <b>{sl_px:.5f}</b> ({sl_pips:.1f} pips)\n"
        f"🎯 TP1 1:2: <b>{tp1_px:.5f}</b> (ถึงแล้วแบ่งปิด 50% + เลื่อนกันทุนนะคะ)\n"
        f"🏆 TP2 1:3: <b>{tp2_px:.5f}</b> (เป้าสุดท้ายค่ะ)\n"
        f"📊 H1 ADX: {adx_h1:.1f} | RelVol: {max(rel_vals):.2f}x | ระยะแนวขวาง: {room_str}\n"
        f"🎀 เมย์ฝากเช็กข่าวแดงอีกทีแล้วคุม Lot ตามแผนด้วยนะคะ ขอให้ไม้นี้กำไรปัง ๆ ค่ะนายท่าน! ✨"
    )
    print("\n=== SIGNAL TRIGGERED ===")
    print(msg)
    if not dry_run:
        sent = notify_all(msg)
        print(f"Delivered via: {sent or 'NONE (set TELEGRAM/DISCORD secrets)'}")


if __name__ == "__main__":
    main()
