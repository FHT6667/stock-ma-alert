import json
import os
import re
import smtplib
import time
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage

import pandas as pd
import requests
import yfinance as yf


TOP_N = int(os.getenv("TOP_N", "1000"))
INCLUDE_ETFS = os.getenv("INCLUDE_ETFS", "true").lower() in {"1", "true", "yes"}

STATE_FILE = os.getenv("STATE_FILE", "alert_state.json")

SMTP_HOST = os.environ["SMTP_HOST"]
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
EMAIL_USER = os.environ["EMAIL_USER"]
EMAIL_PASS = os.environ["EMAIL_PASS"]
EMAIL_TO = os.environ["EMAIL_TO"]

US_TZ = "America/New_York"
SGT = timezone(timedelta(hours=8))

DAILY_PERIOD = os.getenv("DAILY_PERIOD", "9mo")
HOURLY_PERIOD = os.getenv("HOURLY_PERIOD", "60d")

UNIVERSE_BATCH_SIZE = int(os.getenv("UNIVERSE_BATCH_SIZE", "250"))
SCAN_BATCH_SIZE = int(os.getenv("SCAN_BATCH_SIZE", "100"))

session = requests.Session()
session.headers.update({
    "User-Agent": "stock-ma-alert/1.0"
})


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"sent": {}, "universe": {}}

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, dict):
            return {"sent": {}, "universe": {}}

        data.setdefault("sent", {})
        data.setdefault("universe", {})

        return data
    except Exception:
        return {"sent": {}, "universe": {}}


def save_state(state):
    now_ms = int(time.time() * 1000)
    cutoff_ms = now_ms - 30 * 24 * 60 * 60 * 1000

    cleaned = {}

    for key, value in state.get("sent", {}).items():
        try:
            close_time = int(value.get("close_time", 0))
            if close_time >= cutoff_ms:
                cleaned[key] = value
        except Exception:
            continue

    state["sent"] = cleaned

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def send_email(subject, body):
    msg = EmailMessage()
    msg["From"] = EMAIL_USER
    msg["To"] = EMAIL_TO
    msg["Subject"] = subject
    msg.set_content(body)

    if SMTP_PORT == 465:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT) as smtp:
            smtp.login(EMAIL_USER, EMAIL_PASS)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as smtp:
            smtp.starttls()
            smtp.login(EMAIL_USER, EMAIL_PASS)
            smtp.send_message(msg)


def send_test_email_if_needed():
    test_email = os.getenv("TEST_EMAIL", "").lower()

    if test_email not in {"1", "true", "yes"}:
        return False

    now_sgt = datetime.now(SGT).strftime("%Y-%m-%d %H:%M:%S SGT")

    subject = "[测试] 美股趋势突破监控邮件"

    body = f"""这是一封测试邮件。

说明：
你的 GitHub Actions + Python + QQ邮箱 SMTP 可以正常发邮件。

当前美股策略：
1. 监控高成交额美股前 {TOP_N}
2. 先判断日线均线排列：
   - 多头排列：日线 MA21 > MA55 > MA120
   - 空头排列：日线 MA21 < MA55 < MA120
3. 再判断4H：
   - 如果日线多头排列，4H最新已收盘K线收盘价刚刚从下往上突破4H MA21，则提示
   - 如果日线空头排列，4H最新已收盘K线收盘价刚刚从上往下跌破4H MA21，则提示

测试时间：
{now_sgt}
"""

    send_email(subject, body)
    print("Test email sent.")
    return True


def chunked(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def normalize_yahoo_symbol(symbol):
    symbol = symbol.strip()

    if not symbol:
        return None

    if "$" in symbol or "^" in symbol or "/" in symbol:
        return None

    if not re.match(r"^[A-Z0-9.\-]+$", symbol):
        return None

    # Yahoo Finance 用 BRK-B 这种格式，不是 BRK.B
    symbol = symbol.replace(".", "-")

    return symbol


def fetch_nasdaq_trader_symbols():
    urls = [
        "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
        "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    ]

    symbols = []

    for url in urls:
        print(f"Downloading symbol list: {url}")
        response = session.get(url, timeout=30)
        response.raise_for_status()

        lines = response.text.splitlines()

        if len(lines) < 2:
            continue

        header = lines[0].split("|")

        for line in lines[1:]:
            if line.startswith("File Creation Time"):
                continue

            parts = line.split("|")

            if len(parts) != len(header):
                continue

            item = dict(zip(header, parts))

            raw_symbol = item.get("Symbol") or item.get("ACT Symbol")
            test_issue = item.get("Test Issue", "N")
            etf_flag = item.get("ETF", "N")

            if test_issue != "N":
                continue

            if not INCLUDE_ETFS and etf_flag == "Y":
                continue

            symbol = normalize_yahoo_symbol(raw_symbol)

            if symbol:
                symbols.append(symbol)

    unique_symbols = sorted(set(symbols))

    print(f"Loaded {len(unique_symbols)} raw US symbols.")

    return unique_symbols


def get_ticker_frame(data, symbol):
    if data is None or data.empty:
        return None

    if isinstance(data.columns, pd.MultiIndex):
        if symbol not in data.columns.get_level_values(0):
            return None

        df = data[symbol].copy()
    else:
        df = data.copy()

    if df.empty:
        return None

    df = df.dropna(how="all")

    if df.empty:
        return None

    return df


def download_batch(symbols, period, interval):
    if not symbols:
        return None

    tickers = " ".join(symbols)

    try:
        data = yf.download(
            tickers=tickers,
            period=period,
            interval=interval,
            group_by="ticker",
            auto_adjust=False,
            prepost=False,
            progress=False,
            threads=True,
        )
        return data
    except Exception as exc:
        print(f"Download failed for batch size {len(symbols)}: {exc}")
        return None


def build_high_volume_universe(state):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cached = state.get("universe", {})

    if (
        cached.get("date") == today
        and isinstance(cached.get("symbols"), list)
        and len(cached.get("symbols", [])) >= min(TOP_N, 200)
    ):
        symbols = cached["symbols"][:TOP_N]
        print(f"Using cached high-volume universe: {len(symbols)} symbols.")
        return symbols

    all_symbols = fetch_nasdaq_trader_symbols()

    ranked = []

    print("Ranking symbols by recent dollar volume...")

    for batch_no, batch in enumerate(chunked(all_symbols, UNIVERSE_BATCH_SIZE), start=1):
        print(f"Universe ranking batch {batch_no}: {len(batch)} symbols")

        data = download_batch(batch, period="10d", interval="1d")

        if data is None:
            continue

        for symbol in batch:
            df = get_ticker_frame(data, symbol)

            if df is None:
                continue

            if "Close" not in df.columns or "Volume" not in df.columns:
                continue

            df = df[["Close", "Volume"]].dropna()

            if df.empty:
                continue

            close = float(df["Close"].iloc[-1])
            volume = float(df["Volume"].iloc[-1])
            dollar_volume = close * volume

            if dollar_volume <= 0:
                continue

            ranked.append({
                "symbol": symbol,
                "dollar_volume": dollar_volume,
                "close": close,
                "volume": volume,
            })

        time.sleep(1)

    ranked.sort(key=lambda x: x["dollar_volume"], reverse=True)

    top = ranked[:TOP_N]
    symbols = [x["symbol"] for x in top]

    state["universe"] = {
        "date": today,
        "symbols": symbols,
        "top": top[:200],
    }

    print(f"Built high-volume universe: {len(symbols)} symbols.")

    return symbols


def sma(series, length):
    return series.rolling(length).mean()


def detect_daily_trends(symbols):
    trends = {}

    print("Downloading daily data and detecting daily trend alignment...")

    for batch_no, batch in enumerate(chunked(symbols, SCAN_BATCH_SIZE), start=1):
        print(f"Daily trend batch {batch_no}: {len(batch)} symbols")

        data = download_batch(batch, period=DAILY_PERIOD, interval="1d")

        if data is None:
            continue

        for symbol in batch:
            df = get_ticker_frame(data, symbol)

            if df is None:
                continue

            if "Close" not in df.columns:
                continue

            closes = df["Close"].dropna()

            if len(closes) < 120:
                continue

            ma21 = sma(closes, 21)
            ma55 = sma(closes, 55)
            ma120 = sma(closes, 120)

            latest_i = len(closes) - 1

            latest_ma21 = ma21.iloc[latest_i]
            latest_ma55 = ma55.iloc[latest_i]
            latest_ma120 = ma120.iloc[latest_i]

            if pd.isna(latest_ma21) or pd.isna(latest_ma55) or pd.isna(latest_ma120):
                continue

            if latest_ma21 > latest_ma55 > latest_ma120:
                trends[symbol] = {
                    "direction": "bull",
                    "trend": "日线多头排列",
                    "daily_ma21": float(latest_ma21),
                    "daily_ma55": float(latest_ma55),
                    "daily_ma120": float(latest_ma120),
                }

            elif latest_ma21 < latest_ma55 < latest_ma120:
                trends[symbol] = {
                    "direction": "bear",
                    "trend": "日线空头排列",
                    "daily_ma21": float(latest_ma21),
                    "daily_ma55": float(latest_ma55),
                    "daily_ma120": float(latest_ma120),
                }

        time.sleep(1)

    print(f"Daily aligned symbols: {len(trends)}")

    return trends


def make_4h_bars(hourly_df):
    if hourly_df is None or hourly_df.empty:
        return pd.DataFrame()

    required = {"Open", "High", "Low", "Close", "Volume"}

    if not required.issubset(set(hourly_df.columns)):
        return pd.DataFrame()

    df = hourly_df[list(required)].dropna().copy()

    if df.empty:
        return pd.DataFrame()

    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")

    df.index = df.index.tz_convert(US_TZ)

    # 只使用美股正常交易时段附近的数据
    df = df.between_time("09:30", "16:00")

    if df.empty:
        return pd.DataFrame()

    dates = df.index.date
    minutes = df.index.hour * 60 + df.index.minute
    minutes_from_open = minutes - (9 * 60 + 30)

    # 美股正常时段 6.5 小时：
    # 第一个4H bar：09:30 - 13:30
    # 第二个bar：13:30 - 16:00
    bucket = (minutes_from_open // 240).astype(int)

    work = df.copy()
    work["session_date"] = dates
    work["bucket"] = bucket

    grouped = work.groupby(["session_date", "bucket"])

    bars = grouped.agg({
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last",
        "Volume": "sum",
    })

    close_times = []

    for session_date, bucket_id in bars.index:
        date_str = str(session_date)

        if int(bucket_id) == 0:
            close_time = pd.Timestamp(f"{date_str} 13:30", tz=US_TZ)
        else:
            close_time = pd.Timestamp(f"{date_str} 16:00", tz=US_TZ)

        close_times.append(close_time)

    bars.index = pd.DatetimeIndex(close_times)
    bars = bars.sort_index()

    now_et = pd.Timestamp.now(tz=US_TZ)

    # 只保留已经结束的4H bar
    bars = bars[bars.index <= now_et]

    return bars


def detect_4h_breaks(symbols, trends, state):
    signals = []
    ranks = {symbol: i + 1 for i, symbol in enumerate(symbols)}

    aligned_symbols = [s for s in symbols if s in trends]

    print(f"Downloading hourly data for {len(aligned_symbols)} daily-aligned symbols...")

    for batch_no, batch in enumerate(chunked(aligned_symbols, SCAN_BATCH_SIZE), start=1):
        print(f"4H signal batch {batch_no}: {len(batch)} symbols")

        data = download_batch(batch, period=HOURLY_PERIOD, interval="60m")

        if data is None:
            continue

        for symbol in batch:
            df = get_ticker_frame(data, symbol)

            if df is None:
                continue

            bars4h = make_4h_bars(df)

            if len(bars4h) < 22:
                continue

            closes = bars4h["Close"].dropna()
            ma21 = sma(closes, 21)

            if len(closes) < 22:
                continue

            prev_close = closes.iloc[-2]
            curr_close = closes.iloc[-1]

            prev_ma21 = ma21.iloc[-2]
            curr_ma21 = ma21.iloc[-1]

            if pd.isna(prev_ma21) or pd.isna(curr_ma21):
                continue

            trend = trends[symbol]
            direction = trend["direction"]

            signal_text = None

            if direction == "bull":
                if prev_close <= prev_ma21 and curr_close > curr_ma21:
                    signal_text = "4H最新K线收盘价向上突破MA21"

            elif direction == "bear":
                if prev_close >= prev_ma21 and curr_close < curr_ma21:
                    signal_text = "4H最新K线收盘价向下跌破MA21"

            if signal_text is None:
                continue

            close_time = bars4h.index[-1]
            close_time_utc = close_time.tz_convert("UTC")
            close_time_ms = int(close_time_utc.timestamp() * 1000)

            alert_key = f"{symbol}:{direction}:{signal_text}:{close_time_ms}"
            is_new = alert_key not in state.get("sent", {})

            signals.append({
                "key": alert_key,
                "is_new": is_new,
                "rank": ranks.get(symbol),
                "symbol": symbol,
                "trend": trend["trend"],
                "direction": direction,
                "signal": signal_text,
                "close_time": close_time_ms,
                "time_et": close_time.strftime("%Y-%m-%d %H:%M:%S ET"),
                "time_sgt": close_time_utc.astimezone(SGT).strftime("%Y-%m-%d %H:%M:%S SGT"),
                "prev_close": float(prev_close),
                "curr_close": float(curr_close),
                "prev_4h_ma21": float(prev_ma21),
                "curr_4h_ma21": float(curr_ma21),
                "daily_ma21": trend["daily_ma21"],
                "daily_ma55": trend["daily_ma55"],
                "daily_ma120": trend["daily_ma120"],
            })

        time.sleep(1)

    return signals


def build_email(signals):
    signals = sorted(signals, key=lambda x: (not x["is_new"], x["rank"] or 999999))

    new_count = sum(1 for s in signals if s["is_new"])
    old_count = len(signals) - new_count

    if new_count == 1:
        first_new = next(s for s in signals if s["is_new"])
        subject = f"[美股趋势突破][新增] {first_new['symbol']} {first_new['trend']} + {first_new['signal']}"
    else:
        subject = f"[美股趋势突破][新增{new_count}个] 本次共{len(signals)}个信号"

    lines = []
    lines.append(f"本次扫描共有 {len(signals)} 个符合条件的美股信号。")
    lines.append(f"其中新增：{new_count} 个；已存在：{old_count} 个。")
    lines.append("")
    lines.append(f"监控范围：高成交额美股前 {TOP_N}")
    lines.append("日线趋势条件：MA21/MA55/MA120 多头或空头排列")
    lines.append("4H触发条件：最新已收盘4H K线收盘价刚刚突破/跌破4H MA21")
    lines.append("")
    lines.append("信号列表：")
    lines.append("")

    for s in signals:
        mark = "【新增】" if s["is_new"] else ""

        lines.append(f"{s['rank']}. {mark}{s['symbol']} | {s['trend']}")
        lines.append(f"   信号：{s['signal']}")
        lines.append(f"   4H信号时间：{s['time_et']} / {s['time_sgt']}")
        lines.append(f"   上一根4H收盘价：{s['prev_close']:.4f}")
        lines.append(f"   最新4H收盘价：{s['curr_close']:.4f}")
        lines.append(f"   上一根4H MA21：{s['prev_4h_ma21']:.4f}")
        lines.append(f"   最新4H MA21：{s['curr_4h_ma21']:.4f}")
        lines.append(f"   日线 MA21：{s['daily_ma21']:.4f}")
        lines.append(f"   日线 MA55：{s['daily_ma55']:.4f}")
        lines.append(f"   日线 MA120：{s['daily_ma120']:.4f}")
        lines.append("")

    lines.append("说明：")
    lines.append("【新增】表示这是第一次被系统记录到的信号。")
    lines.append("本提醒只代表条件触发，不构成交易建议。")

    return subject, "\n".join(lines)


def main():
    if send_test_email_if_needed():
        return

    state = load_state()

    print("Start stock MA monitor.")
    print(f"TOP_N={TOP_N}")
    print(f"INCLUDE_ETFS={INCLUDE_ETFS}")

    symbols = build_high_volume_universe(state)

    if not symbols:
        print("No symbols loaded.")
        save_state(state)
        return

    trends = detect_daily_trends(symbols)

    if not trends:
        print("No daily trend aligned symbols.")
        save_state(state)
        return

    signals = detect_4h_breaks(symbols, trends, state)

    if not signals:
        print("No signals.")
        save_state(state)
        return

    new_signals = [s for s in signals if s["is_new"]]

    if not new_signals:
        print("Signals exist, but no new signals. Email skipped.")
        save_state(state)
        return

    subject, body = build_email(signals)
    send_email(subject, body)

    for s in new_signals:
        state["sent"][s["key"]] = {
            "symbol": s["symbol"],
            "trend": s["trend"],
            "signal": s["signal"],
            "close_time": s["close_time"],
            "time_et": s["time_et"],
            "time_sgt": s["time_sgt"],
        }

    save_state(state)

    print(f"Sent email with {len(signals)} signal(s), {len(new_signals)} new.")


if __name__ == "__main__":
    main()
