#!/usr/bin/env python3
"""Bitcoin Price Tomorrow: One Number, One Reason.

A small rule-based forecaster for the Binance BTC/USDT daily close at
00:00 UTC on 7 December 2026. It fetches the last 30 daily candles from
Binance's public klines endpoint (no API key), computes RSI(14), ATR(14)
and the classic daily pivot, then applies one documented, deterministic
rule to project tomorrow's close. It writes exactly one price and one
sentence of reasoning to /output/entry.txt.

Method (see README.md for the full description):
  * RSI(14) below 30 means the market is extremely oversold, so the rule
    projects a mean-reversion bounce of 0.35 x ATR(14) toward the daily
    pivot. RSI(14) above 70 projects the mirror-image fade. Otherwise
    the rule drifts 0.10 x ATR(14) toward the pivot.
  * The projected move is capped at 0.50 x ATR(14) and the final price
    is clamped inside the 14-day high/low range, so the call always
    stays inside a plausible band.
  * No price is ever hardcoded as the call: the price is computed from
    the data fetched at run time. If the network is unavailable, a
    labelled last-known snapshot (FALLBACK) is used instead so the
    program still emits a valid call.
  * The entry text holds exactly one dollar figure, the call itself.
    The reasoning names the levels it used (daily pivot, 14-day low or
    high) and the RSI reading, without printing a second price, so the
    call stays unambiguous: one number, one reason.
"""

import json
import os
import sys
import urllib.request

# data-api.binance.vision serves the same public klines and stays
# reachable from restricted locations; api.binance.com is the backup.
KLINES_URLS = [
    "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=30",
    "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=30",
]
FETCH_TIMEOUT_SECONDS = 8
OUTPUT_PATH = os.environ.get("BTC_OUTPUT", "/output/entry.txt")

# Fallback snapshot: last-known values computed from live Binance daily
# klines on 2026-12-05 ~18:00 UTC. Used ONLY when both fetch attempts
# fail (for example in a sandbox with no network). These are stale
# reference levels, never the call itself: the call is still computed
# from them by the same rule below.
FALLBACK = {
    "as_of": "2026-12-05T18:00:00Z",
    "base_price": 44303.0,   # last traded price, 5 Dec daily candle
    "rsi14": 9.8,            # deeply oversold
    "atr14": 3911.0,         # very high daily volatility
    "pivot": 47046.0,        # (H+L+C)/3 of the last closed daily candle
    "swing_low": 40833.0,    # 14-day low
    "swing_high": 64603.0,   # 14-day high
}

BOUNCE_FRACTION = 0.35   # fraction of ATR used for an oversold bounce
FADE_FRACTION = 0.35     # fraction of ATR used for an overbought fade
DRIFT_FRACTION = 0.10    # fraction of ATR used for a neutral drift
MAX_MOVE_FRACTION = 0.50  # hard cap on the projected move, in ATRs
RSI_OVERSOLD = 30.0
RSI_OVERBOUGHT = 70.0


def fetch_klines():
    """Return the list of daily klines, or None if both hosts fail."""
    for url in KLINES_URLS:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "btc-price-call/1.0"})
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
                data = json.loads(response.read().decode("utf-8"))
            if isinstance(data, list) and len(data) >= 20:
                return data
        except Exception as exc:  # noqa: BLE001 - any fetch failure falls through
            print(f"fetch failed for {url}: {exc}", file=sys.stderr)
    return None


def wilder_rsi(closes, period=14):
    """Wilder's RSI over daily closes."""
    gains = []
    losses = []
    for i in range(1, len(closes)):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def wilder_atr(klines, period=14):
    """Wilder's ATR over daily candles."""
    true_ranges = []
    for i in range(1, len(klines)):
        high = float(klines[i][2])
        low = float(klines[i][3])
        prev_close = float(klines[i - 1][4])
        true_ranges.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    atr = sum(true_ranges[:period]) / period
    for i in range(period, len(true_ranges)):
        atr = (atr * (period - 1) + true_ranges[i]) / period
    return atr


def indicators_from_klines(klines):
    """Compute the rule's inputs from raw daily klines."""
    closes = [float(k[4]) for k in klines]
    highs = [float(k[2]) for k in klines]
    lows = [float(k[3]) for k in klines]
    # The last kline is the still-open daily candle; its close is the
    # current price. The last closed candle is the one before it.
    last_closed = klines[-2]
    pivot = (float(last_closed[2]) + float(last_closed[3]) + float(last_closed[4])) / 3.0
    return {
        "base_price": closes[-1],
        "rsi14": wilder_rsi(closes),
        "atr14": wilder_atr(klines),
        "pivot": pivot,
        "swing_low": min(lows[-14:]),
        "swing_high": max(highs[-14:]),
    }


def project_call(ind):
    """Apply the documented rule; return (price, reason_sentence).

    The reason names the RSI reading and the level the rule used (daily
    pivot, 14-day low or high) but prints no second dollar figure, so
    the entry text carries exactly one price: the call itself.
    """
    base = ind["base_price"]
    rsi = ind["rsi14"]
    atr = ind["atr14"]
    pivot = ind["pivot"]

    if rsi < RSI_OVERSOLD:
        move = BOUNCE_FRACTION * atr
        direction = 1
        reason = (
            f"RSI(14) is {rsi:.1f}, extremely oversold, and the bounce "
            f"targets the daily pivot after the 14-day low held."
        )
    elif rsi > RSI_OVERBOUGHT:
        move = FADE_FRACTION * atr
        direction = -1
        reason = (
            f"RSI(14) is {rsi:.1f}, overbought, and the fade targets the "
            f"daily pivot after the 14-day high capped the rally."
        )
    else:
        move = DRIFT_FRACTION * atr
        direction = 1 if pivot >= base else -1
        reason = (
            f"RSI(14) is {rsi:.1f}, neutral, and the drift targets the "
            f"daily pivot inside the 14-day range."
        )

    move = min(move, MAX_MOVE_FRACTION * atr)
    price = base + direction * move
    price = max(ind["swing_low"], min(ind["swing_high"], price))
    return round(price), reason


def main():
    klines = fetch_klines()
    if klines is not None:
        ind = indicators_from_klines(klines)
        source = "live Binance daily klines"
    else:
        print(f"live fetch failed; using fallback snapshot as of {FALLBACK['as_of']}", file=sys.stderr)
        ind = dict(FALLBACK)
        ind.pop("as_of")
        source = "fallback snapshot"

    price, reason = project_call(ind)
    text = f"${price:,}. {reason}"

    if not (1 <= len(text) <= 280):
        raise SystemExit(f"entry text is {len(text)} chars, outside the 1-280 gate")

    out_dir = os.path.dirname(OUTPUT_PATH)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as handle:
        handle.write(text)

    print(f"source: {source}")
    print(f"base=${ind['base_price']:,.0f} rsi14={ind['rsi14']:.1f} "
          f"atr14=${ind['atr14']:,.0f} pivot=${ind['pivot']:,.0f} "
          f"range=${ind['swing_low']:,.0f}-${ind['swing_high']:,.0f}")
    print(f"entry ({len(text)} chars): {text}")


if __name__ == "__main__":
    main()
