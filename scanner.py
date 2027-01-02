import os
import time
import math
import datetime
import requests

# ---------------------------------------------------------
# 1. ตั้งค่าการสแกนอัตโนมัติ (ปรับได้ตามต้องการ)
# ---------------------------------------------------------
# ถ้าอยากสแกนทุกคู่ USDT จริง ๆ ไม่สนวอลุ่ม: ตั้ง MIN_QUOTE_VOL_USD = 0 และ MAX_PAIRS = 600
# (แต่แนะนำให้ใช้ Repository แบบ Public หากสแกนเกิน 100 คู่ เพื่อไม่ให้กินโควต้า Private Repo 2,000 นาที/เดือน)
MIN_QUOTE_VOL_USD = 20_000_000  # วอลุ่ม 24 ชม. ขั้นต่ำ ($20M)
MAX_PAIRS = 600                  # จำนวนเหรียญสูงสุดที่สแกนต่อรอบ
SEND_HEARTBEAT = True            # True = ส่งแจ้งเตือนสถานะทุกรอบแม้ไม่พบสัญญาณ (0 signals)

EXCLUDED_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "USDE", "USD1", "RLUSD", "BUSD"}
MAJOR_COINS = {"BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "TRXUSDT"}
GOLD_COINS = {"PAXGUSDT", "XAUTUSDT"}

# สวิตช์ระบบ (1 = เปิด, 0 = ปิด)
SNIPER_MODE = 1
USE_VWAP = 1
USE_DISP = 1
USE_FVG = 1
USE_SWEEP = 0
USE_PD = 0
USE_KZ = 0  # แนะนำ 0 สำหรับคริปโต, หากต้องการกรองช่วงเวลา London/NY ให้ปรับเป็น 1

ADX_LEN = 14
ATR_LEN = 14

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()


def get_dynamic_symbols(min_quote_vol_usd: float = MIN_QUOTE_VOL_USD, max_pairs: int = MAX_PAIRS):
    url = "https://data-api.binance.vision/api/v3/ticker/24hr"
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    tickers = resp.json()

    candidates = []
    for t in tickers:
        sym = t.get("symbol", "")
        if not sym.endswith("USDT"):
            continue
        base = sym[:-4]
        if base in EXCLUDED_BASES or base.endswith(("UP", "DOWN", "BULL", "BEAR")):
            continue
        try:
            qvol = float(t.get("quoteVolume", 0))
        except (TypeError, ValueError):
            continue
        if qvol >= min_quote_vol_usd:
            candidates.append((sym, qvol))

    candidates.sort(key=lambda x: x[1], reverse=True)
    candidates = candidates[:max_pairs]

    symbols = {}
    for sym, _ in candidates:
        if sym in GOLD_COINS:
            symbols[sym] = 3
        elif sym in MAJOR_COINS:
            symbols[sym] = 1
        else:
            symbols[sym] = 2

    # บังคับใส่ PAXGUSDT ไว้ด้วยเผื่อวอลุ่มต่ำกว่าเกณฑ์
    symbols.setdefault("PAXGUSDT", 3)
    return symbols


def fetch_klines(symbol: str, interval: str = "1h", limit: int = 300):
    url = "https://data-api.binance.vision/api/v3/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    raw = resp.json()

    # ตัดแท่งปัจจุบันที่ยังไม่ปิดทิ้ง (raw[-1]) เพื่อกันสัญญาณ Repaint
    raw = raw[:-1]
    times = [int(x[0]) // 1000 for x in raw]
    opens = [float(x[1]) for x in raw]
    highs = [float(x[2]) for x in raw]
    lows = [float(x[3]) for x in raw]
    closes = [float(x[4]) for x in raw]
    vols = [float(x[5]) for x in raw]
    return times, opens, highs, lows, closes, vols


def ema(values, length):
    n = len(values)
    out = [float("nan")] * n
    if n < length:
        return out
    k = 2.0 / (length + 1)
    sma_init = sum(values[:length]) / length
    out[length - 1] = sma_init
    for i in range(length, n):
        out[i] = values[i] * k + out[i - 1] * (1.0 - k)
    return out


def sma(values, length):
    n = len(values)
    out = [float("nan")] * n
    for i in range(length - 1, n):
        window = values[i - length + 1 : i + 1]
        if all(math.isfinite(x) for x in window):
            out[i] = sum(window) / length
    return out


def calc_atr(highs, lows, closes, length):
    n = len(closes)
    tr = [0.0] * n
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    return ema(tr, length)


def calc_adx(highs, lows, closes, length):
    n = len(closes)
    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        pdm[i] = up if (up > down and up > 0) else 0.0
        mdm[i] = down if (down > up and down > 0) else 0.0
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    str_ = ema(tr, length)
    spdm = ema(pdm, length)
    smdm = ema(mdm, length)
    dx = [0.0] * n
    for i in range(1, n):
        if math.isfinite(str_[i]) and str_[i] > 0:
            pdi = (100.0 * spdm[i]) / str_[i]
            mdi = (100.0 * smdm[i]) / str_[i]
            s = pdi + mdi
            dx[i] = (100.0 * abs(pdi - mdi)) / s if s > 0 else 0.0
    return ema(dx, length)


def calc_rolling_vwap(highs, lows, closes, vols, length):
    n = len(closes)
    vwap = [float("nan")] * n
    pv_arr = [0.0] * n
    v_arr = [0.0] * n
    sum_pv = 0.0
    sum_v = 0.0
    for i in range(n):
        tp = (highs[i] + lows[i] + closes[i]) / 3.0
        v = vols[i] if vols[i] > 0 else 1.0
        pv_arr[i] = tp * v
        v_arr[i] = v
        sum_pv += pv_arr[i]
        sum_v += v_arr[i]
        if i >= length:
            sum_pv -= pv_arr[i - length]
            sum_v -= v_arr[i - length]
        if i >= length - 1 and sum_v > 0:
            vwap[i] = sum_pv / sum_v
    return vwap


def evaluate_symbol(symbol: str, asset_group: int):
    times, opens, highs, lows, closes, vols = fetch_klines(symbol, "1h", 300)
    n = len(closes)
    if n < 120:
        return None

    # Preset 1H ตามกลุ่มเหรียญ (ตรงกับ Prop Low-DD [Auto TF + ICT Fast])
    struct_len = 24
    retest_window = 12
    vwap_len = 72
    if asset_group == 1:  # BTC / ETH / Major
        adx_min, retest_buf, sl_atr, tp1_r, tp2_r = 24, 0.4, 1.8, 1.2, 2.0
        win_cd, loss_cd = 3, 12
    elif asset_group == 2:  # SOL / Altcoin
        adx_min, retest_buf, sl_atr, tp1_r, tp2_r = 25, 0.5, 2.0, 1.2, 2.2
        win_cd, loss_cd = 3, 12
    else:  # Gold (PAXG)
        adx_min, retest_buf, sl_atr, tp1_r, tp2_r = 20, 0.4, 1.5, 1.2, 2.0
        win_cd, loss_cd = 2, 8

    is_sniper = SNIPER_MODE == 1
    if is_sniper:
        tp1_r = 1.5
        tp2_r = 4.0 if asset_group in (1, 2) else 3.5
    max_risk_atr = 2.2 if is_sniper else 3.5

    atr = calc_atr(highs, lows, closes, ATR_LEN)
    atr_avg = sma(atr, 50)
    adx = calc_adx(highs, lows, closes, ADX_LEN)
    vwap = calc_rolling_vwap(highs, lows, closes, vols, vwap_len)

    pos = 0
    cur_entry = cur_sl = cur_tp1 = cur_tp2 = float("nan")
    hit_tp1 = False
    last_exit_idx = -999
    active_cd = win_cd
    pending_dir = 0
    broken_level = float("nan")
    break_idx = -999
    last_bull_fvg = -999
    last_bear_fvg = -999
    last_bull_sweep = -999
    last_bear_sweep = -999

    latest_signal = None
    pd_len = struct_len * 2
    start_idx = max(vwap_len, pd_len, 50) + 2

    for i in range(start_idx, n):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        a, aa, vw = atr[i], atr_avg[i], vwap[i]
        if not math.isfinite(a) or a <= 0:
            continue

        prev_high = max(highs[i - struct_len : i])
        prev_low = min(lows[i - struct_len : i])

        eq = c
        if USE_PD == 1:
            pd_high = max(highs[i - pd_len : i])
            pd_low = min(lows[i - pd_len : i])
            eq = (pd_high + pd_low) / 2.0

        if i >= 2:
            if l > highs[i - 2]:
                last_bull_fvg = i
            if h < lows[i - 2]:
                last_bear_fvg = i
        if l < prev_low and c > prev_low:
            last_bull_sweep = i
        if h > prev_high and c < prev_high:
            last_bear_sweep = i

        if pos == 1:
            if not hit_tp1 and h >= cur_tp1:
                hit_tp1 = True
                cur_sl = cur_entry
            if l <= cur_sl or h >= cur_tp2:
                stopped_out = (l <= cur_sl) and (not hit_tp1)
                pos = 0
                hit_tp1 = False
                last_exit_idx = i
                active_cd = loss_cd if stopped_out else win_cd
            continue

        if pos == -1:
            if not hit_tp1 and l <= cur_tp1:
                hit_tp1 = True
                cur_sl = cur_entry
            if h >= cur_sl or l <= cur_tp2:
                stopped_out = (h >= cur_sl) and (not hit_tp1)
                pos = 0
                hit_tp1 = False
                last_exit_idx = i
                active_cd = loss_cd if stopped_out else win_cd
            continue

        if pending_dir != 0 and (i - break_idx) > retest_window:
            pending_dir = 0
            broken_level = float("nan")

        cooldown_ok = (i - last_exit_idx) > active_cd
        adx_ok = math.isfinite(adx[i]) and adx[i] >= adx_min
        atr_ok = (not math.isfinite(aa)) or (aa * 0.75 <= a <= aa * 2.0)
        vwap_long_ok = USE_VWAP == 0 or (not math.isfinite(vw)) or c > vw
        vwap_short_ok = USE_VWAP == 0 or (not math.isfinite(vw)) or c < vw

        rng = h - l
        body_ratio = abs(c - o) / rng if rng > 0 else 0.0
        disp_ok = USE_DISP == 0 or (body_ratio >= 0.6 and rng >= a * 1.1)
        fvg_long_ok = USE_FVG == 0 or (i - last_bull_fvg) <= retest_window
        fvg_short_ok = USE_FVG == 0 or (i - last_bear_fvg) <= retest_window
        sweep_long_ok = USE_SWEEP == 0 or (i - last_bull_sweep) <= struct_len
        sweep_short_ok = USE_SWEEP == 0 or (i - last_bear_sweep) <= struct_len
        pd_long_ok = USE_PD == 0 or c <= eq
        pd_short_ok = USE_PD == 0 or c >= eq

        kz_ok = True
        if USE_KZ == 1:
            utc_hour = datetime.datetime.fromtimestamp(
                times[i], tz=datetime.timezone.utc
            ).hour
            kz_ok = (7 <= utc_hour <= 10) or (12 <= utc_hour <= 16)

        if pending_dir == 0 and cooldown_ok and adx_ok and atr_ok:
            if closes[i - 1] <= prev_high and c > prev_high and vwap_long_ok and disp_ok:
                pending_dir = 1
                broken_level = prev_high
                break_idx = i
                continue
            if closes[i - 1] >= prev_low and c < prev_low and vwap_short_ok and disp_ok:
                pending_dir = -1
                broken_level = prev_low
                break_idx = i
                continue

        if pending_dir == 1 and cooldown_ok:
            if c < broken_level - a * 0.8:
                pending_dir = 0
                continue
            if (
                l <= broken_level + a * retest_buf
                and c > broken_level
                and c > o
                and adx_ok
                and atr_ok
                and vwap_long_ok
                and fvg_long_ok
                and sweep_long_ok
                and pd_long_ok
                and kz_ok
            ):
                sl_price = (
                    min(l - a * 0.15, c - a * 0.4)
                    if is_sniper
                    else min(l - a * 0.3, c - a * sl_atr)
                )
                risk = c - sl_price
                if 0 < risk <= a * max_risk_atr:
                    pos = 1
                    hit_tp1 = False
                    cur_entry = c
                    cur_sl = sl_price
                    cur_tp1 = c + risk * tp1_r
                    cur_tp2 = c + risk * tp2_r
                    pending_dir = 0
                    if i == n - 1:
                        latest_signal = {
                            "symbol": symbol,
                            "side": "BUY (LONG)",
                            "entry": cur_entry,
                            "sl": cur_sl,
                            "tp1": cur_tp1,
                            "tp2": cur_tp2,
                            "rr": tp2_r,
                            "time": times[i],
                            "sniper": is_sniper,
                        }

        elif pending_dir == -1 and cooldown_ok:
            if c > broken_level + a * 0.8:
                pending_dir = 0
                continue
            if (
                h >= broken_level - a * retest_buf
                and c < broken_level
                and c < o
                and adx_ok
                and atr_ok
                and vwap_short_ok
                and fvg_short_ok
                and sweep_short_ok
                and pd_short_ok
                and kz_ok
            ):
                sl_price = (
                    max(h + a * 0.15, c + a * 0.4)
                    if is_sniper
                    else max(h + a * 0.3, c + a * sl_atr)
                )
                risk = sl_price - c
                if 0 < risk <= a * max_risk_atr:
                    pos = -1
                    hit_tp1 = False
                    cur_entry = c
                    cur_sl = sl_price
                    cur_tp1 = c - risk * tp1_r
                    cur_tp2 = c - risk * tp2_r
                    pending_dir = 0
                    if i == n - 1:
                        latest_signal = {
                            "symbol": symbol,
                            "side": "SELL (SHORT)",
                            "entry": cur_entry,
                            "sl": cur_sl,
                            "tp1": cur_tp1,
                            "tp2": cur_tp2,
                            "rr": tp2_r,
                            "time": times[i],
                            "sniper": is_sniper,
                        }

    return latest_signal


def fmt_price(p: float) -> str:
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:.4f}"
    return f"{p:.6f}"


def send_discord(sig: dict):
    if not WEBHOOK_URL:
        print("DISCORD_WEBHOOK_URL not set ->", sig)
        return
    ts_utc = datetime.datetime.fromtimestamp(
        sig["time"], tz=datetime.timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")
    color = 0x00E676 if "BUY" in sig["side"] else 0xFF1744
    mode_tag = "Sniper Mode" if sig["sniper"] else "Normal Mode"
    payload = {
        "embeds": [
            {
                "title": f"{sig['side']} — {sig['symbol']} (1H Spot)",
                "description": f"Prop Low-DD [Auto TF + ICT] | **{mode_tag}**",
                "color": color,
                "fields": [
                    {"name": "Entry", "value": f"`{fmt_price(sig['entry'])}`", "inline": True},
                    {"name": "SL", "value": f"`{fmt_price(sig['sl'])}`", "inline": True},
                    {"name": "TP1 (BE)", "value": f"`{fmt_price(sig['tp1'])}`", "inline": True},
                    {"name": f"TP2 ({sig['rr']}R)", "value": f"`{fmt_price(sig['tp2'])}`", "inline": True},
                    {"name": "Candle Close", "value": ts_utc, "inline": False},
                ],
            }
        ]
    }
    resp = requests.post(WEBHOOK_URL, json=payload, timeout=15)
    resp.raise_for_status()


def send_discord_heartbeat(total_scanned: int, found: int, errors: int):
    if not WEBHOOK_URL:
        print("DISCORD_WEBHOOK_URL not set -> heartbeat skipped")
        return
    tz_th = datetime.timezone(datetime.timedelta(hours=7))
    ts_th = datetime.datetime.now(tz=tz_th).strftime("%Y-%m-%d %H:%M (GMT+7)")
    mode_tag = "Sniper Mode" if SNIPER_MODE == 1 else "Normal Mode"
    payload = {
        "embeds": [
            {
                "title": "Heartbeat — 1H Spot Scanner",
                "description": f"Prop Low-DD [Auto TF + ICT] | **{mode_tag}**\nระบบยังทำงานปกติ",
                "color": 0x2962FF if errors == 0 else 0xFFA000,
                "fields": [
                    {"name": "Pairs Scanned", "value": f"`{total_scanned}`", "inline": True},
                    {"name": "Signals Found", "value": f"`{found}`", "inline": True},
                    {"name": "Errors", "value": f"`{errors}`", "inline": True},
                    {"name": "Checked At", "value": ts_th, "inline": False},
                ],
            }
        ]
    }
    resp = requests.post(WEBHOOK_URL, json=payload, timeout=15)
    resp.raise_for_status()
    print(f"Heartbeat sent to Discord (HTTP {resp.status_code})")


def main():
    symbols = get_dynamic_symbols()
    print(f"Scanning {len(symbols)} USDT Spot pairs...")
    found = 0
    errors = 0
    for sym, group in symbols.items():
        try:
            sig = evaluate_symbol(sym, group)
            if sig:
                send_discord(sig)
                found += 1
                print(f"[SIGNAL] {sym}: {sig['side']} @ {fmt_price(sig['entry'])}")
                time.sleep(0.5)  # กัน Discord Rate Limit
        except Exception as e:
            errors += 1
            print(f"[ERR] {sym}: {e}")
        time.sleep(0.05)  # เว้นจังหวะยิง API เล็กน้อย
    print(f"Done. Signals found: {found}, Errors: {errors}")

    if SEND_HEARTBEAT and found == 0:
        send_discord_heartbeat(len(symbols), found, errors)


if __name__ == "__main__":
    main()
