import json
import os
from datetime import datetime, timezone, timedelta
import yfinance as yf

IST = timezone(timedelta(hours=5, minutes=30))
WATCHLIST_PATH = "watchlist.txt"
OUTPUT_PATH = "data/eod_prices.json"


def load_symbols(path):
    if not os.path.exists(path):
        return []
    syms = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip().upper().replace("-EQ", "")
            if s and not s.startswith("#"):
                syms.append(s)
    return sorted(set(syms))


def get_fast_info_val(fi, *keys):
    for k in keys:
        try:
            val = fi[k] if hasattr(fi, "__getitem__") else getattr(fi, k, None)
            if val is not None and float(val) > 0:
                return float(val)
        except Exception:
            continue
    return None


def fetch_symbol(symbol):
    for suffix in (".NS", ".BO"):
        try:
            ticker = yf.Ticker(f"{symbol}{suffix}")
            hist = ticker.history(period="3mo", interval="1d", auto_adjust=False)
            if hist is None or hist.empty:
                continue
            hist = hist.dropna(subset=["Open", "High", "Low", "Close"])
            if hist.empty:
                continue

            if hist.index.tz is not None:
                hist.index = hist.index.tz_convert(IST)

            candles = []
            for idx, row in hist.tail(65).iterrows():
                candles.append({
                    "time": int(idx.timestamp() * 1000),
                    "date": idx.strftime("%Y-%m-%d"),
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                })

            # Layer 2: Merge latest session from 15m intraday data if 1d lags by 1 day
            try:
                intra = ticker.history(period="5d", interval="15m", auto_adjust=False)
                if intra is not None and not intra.empty:
                    intra = intra.dropna(subset=["Open", "High", "Low", "Close"])
                    if not intra.empty:
                        if intra.index.tz is not None:
                            intra.index = intra.index.tz_convert(IST)
                        latest_intra_date = intra.index[-1].strftime("%Y-%m-%d")
                        day_df = intra[intra.index.strftime("%Y-%m-%d") == latest_intra_date]
                        if not day_df.empty:
                            synth = {
                                "time": int(day_df.index[-1].timestamp() * 1000),
                                "date": latest_intra_date,
                                "open": round(float(day_df["Open"].iloc[0]), 2),
                                "high": round(float(day_df["High"].max()), 2),
                                "low": round(float(day_df["Low"].min()), 2),
                                "close": round(float(day_df["Close"].iloc[-1]), 2),
                            }
                            if latest_intra_date > candles[-1]["date"]:
                                candles.append(synth)
                            elif latest_intra_date == candles[-1]["date"]:
                                candles[-1]["high"] = max(candles[-1]["high"], synth["high"])
                                candles[-1]["low"] = min(candles[-1]["low"], synth["low"])
                                candles[-1]["close"] = synth["close"]
            except Exception as exc:
                print(f"[INFO] {symbol}{suffix} 15m fallback skipped: {exc}")

            # Layer 3: Cross-check fast_info for official NSE closing price
            try:
                fi = ticker.fast_info
                fi_ltp = get_fast_info_val(fi, "lastPrice", "last_price")
                fi_prev = get_fast_info_val(fi, "previousClose", "previous_close", "regularMarketPreviousClose")
                fi_open = get_fast_info_val(fi, "open")
                fi_high = get_fast_info_val(fi, "dayHigh", "day_high")
                fi_low = get_fast_info_val(fi, "dayLow", "day_low")

                if fi_ltp is not None:
                    fi_ltp_r = round(fi_ltp, 2)
                    # If 1d & 15m both missed the latest session, fast_info previousClose matches candles[-1]
                    if (
                        fi_prev is not None
                        and abs(round(fi_prev, 2) - candles[-1]["close"]) <= 0.05
                        and abs(fi_ltp_r - candles[-1]["close"]) > 0.02
                    ):
                        next_dt = datetime.now(IST)
                        if next_dt.weekday() == 5:  # Saturday -> Friday
                            next_dt -= timedelta(days=1)
                        elif next_dt.weekday() == 6:  # Sunday -> Friday
                            next_dt -= timedelta(days=2)
                        next_date = next_dt.strftime("%Y-%m-%d")
                        if next_date > candles[-1]["date"]:
                            candles.append({
                                "time": int(next_dt.replace(hour=15, minute=30, second=0, microsecond=0).timestamp() * 1000),
                                "date": next_date,
                                "open": round(fi_open or fi_ltp_r, 2),
                                "high": round(fi_high or fi_ltp_r, 2),
                                "low": round(fi_low or fi_ltp_r, 2),
                                "close": fi_ltp_r,
                            })
                    else:
                        # Refine latest candle close with official lastPrice
                        candles[-1]["close"] = fi_ltp_r
                        candles[-1]["high"] = max(candles[-1]["high"], fi_ltp_r)
                        candles[-1]["low"] = min(candles[-1]["low"], fi_ltp_r)
            except Exception as exc:
                print(f"[INFO] {symbol}{suffix} fast_info skipped: {exc}")

            candles = candles[-65:]
            latest = candles[-1]
            prev = candles[-2]["close"] if len(candles) >= 2 else latest["open"]
            chg_pct = round(((latest["close"] - prev) / prev) * 100, 2) if prev else 0.0

            return {
                "symbol": symbol,
                "exchange": "NSE" if suffix == ".NS" else "BSE",
                "ltp": latest["close"],
                "prevClose": prev,
                "changePct": chg_pct,
                "asOf": latest["date"],
                "ohlc": candles,
            }
        except Exception as exc:
            print(f"[WARN] {symbol}{suffix}: {exc}")
    return None


def main():
    symbols = load_symbols(WATCHLIST_PATH)
    out = {
        "updatedAt": datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
        "count": 0,
        "prices": {},
    }

    for sym in symbols:
        data = fetch_symbol(sym)
        if data:
            out["prices"][sym] = data
            print(f"[OK] {sym} ({data['asOf']}): {data['ltp']} ({data['changePct']:+.2f}%)")
        else:
            print(f"[MISS] {sym}: no data")

    out["count"] = len(out["prices"])
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)

    print(f"Saved {out['count']} symbols to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
