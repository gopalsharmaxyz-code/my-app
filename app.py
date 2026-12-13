from datetime import datetime, timedelta, timezone

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from SmartApi import SmartConnect

IST = timezone(timedelta(hours=5, minutes=30))
INTERVALS = {"5 min": ("FIVE_MINUTE", 5), "15 min": ("FIFTEEN_MINUTE", 15)}
PIVOT = 10

st.set_page_config(page_title="CALL / PUT Signal", layout="wide")
st.title("CALL / PUT Signal")

# ---------- Login ----------
if "api" not in st.session_state:
    key = st.text_input("SmartAPI Key", type="password")
    client = st.text_input("Client Code")
    pin = st.text_input("MPIN", type="password")
    totp = st.text_input("TOTP (6 digit)")
    if st.button("Login"):
        try:
            api = SmartConnect(key)
            res = api.generateSession(client, pin, totp)
            if res.get("status"):
                st.session_state.api = api
                st.rerun()
            st.error(res.get("message", "Login fail"))
        except Exception as e:
            st.error(f"Login error: {e}")
    st.stop()

api = st.session_state.api

# ---------- Symbol ----------
choice = st.selectbox("Market", ["NIFTY 50", "BANK NIFTY", "Stock search"])
tf = st.radio("Timeframe", list(INTERVALS), horizontal=True)

if choice == "NIFTY 50":
    exchange, token = "NSE", "99926000"
elif choice == "BANK NIFTY":
    exchange, token = "NSE", "99926009"
else:
    exchange = st.selectbox("Exchange", ["NSE", "BSE", "MCX", "NFO"])
    text = st.text_input("Symbol likhein (jaise SBIN)").strip().upper()
    if not text:
        st.stop()
    found = (api.searchScrip(exchange, text) or {}).get("data") or []
    if not found:
        st.warning("Symbol nahi mila")
        st.stop()
    names = {x["tradingsymbol"]: x["symboltoken"] for x in found}
    token = names[st.selectbox("Symbol chunein", list(names))]


def load(exchange, token, tf):
    interval, minutes = INTERVALS[tf]
    now = datetime.now(IST)
    res = api.getCandleData({
        "exchange": exchange,
        "symboltoken": token,
        "interval": interval,
        "fromdate": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M"),
        "todate": now.strftime("%Y-%m-%d %H:%M"),
    })
    if not res.get("data"):
        raise ValueError(res.get("message", "Data nahi mila"))
    df = pd.DataFrame(res["data"], columns=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"])
    # chalti hui (adhuri) candle hata dein
    return df[df["time"] + timedelta(minutes=minutes) <= now].reset_index(drop=True)


def paper_trades(df):
    """Purani candles par har signal ka nateeja (index/stock points me)."""
    trades, pos = [], None
    for i in range(21, len(df)):
        row, prev = df.iloc[i], df.iloc[i - 1]
        next_day = i + 1 < len(df) and df.iloc[i + 1]["time"].date() != row["time"].date()
        if pos:
            d = pos["d"]
            exit_price = None
            if (d == 1 and row["low"] <= pos["sl"]) or (d == -1 and row["high"] >= pos["sl"]):
                # gap khulne par stop se kharab price milta hai
                exit_price = min(row["open"], pos["sl"]) if d == 1 else max(row["open"], pos["sl"])
                reason = "Stop-loss"
            elif row["sig"] == -d:
                exit_price, reason = row["close"], "Ulta signal"
            elif next_day:
                exit_price, reason = row["close"], "Din khatam"
            if exit_price is not None:
                trades.append({"Entry time": pos["time"], "Side": "CALL" if d == 1 else "PUT",
                               "Entry": pos["entry"], "Stop-loss": pos["sl"], "Exit": exit_price,
                               "Points": round((exit_price - pos["entry"]) * d, 2), "Reason": reason})
                pos = None
        if not pos and not next_day and row["sig"] != 0 and row["sig"] != prev["sig"]:
            sl = stop_level(df.iloc[:i + 1], row["sig"])
            pos = {"d": row["sig"], "entry": row["close"], "sl": sl,
                   "time": row["time"].strftime("%d %b %H:%M")}
    return pd.DataFrame(trades)


def stop_level(df, side):
    # CALL: pichli 10 candles ka low, PUT: pichli 10 candles ka high
    return float(df["low"].tail(10).min() if side == 1 else df["high"].tail(10).max())


def send_telegram(text):
    if not (tg_token and tg_chat):
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{tg_token}/sendMessage",
                          data={"chat_id": tg_chat, "text": text}, timeout=10)
        return r.ok
    except requests.RequestException:
        return False


with st.expander("Telegram notification"):
    tg_token = st.text_input("Bot token", type="password")
    tg_chat = st.text_input("Chat ID")
    if st.button("Test message bhejein"):
        st.write("Bhej diya" if send_telegram("Test: app connected") else "Fail, token/ID check karein")


def last_pivot(series, find_max):
    for i in range(len(series) - PIVOT - 1, PIVOT - 1, -1):
        window = series.iloc[i - PIVOT:i + PIVOT + 1]
        if series.iloc[i] == (window.max() if find_max else window.min()):
            return float(series.iloc[i])
    return None


@st.fragment(run_every="60s")
def dashboard():
    try:
        df = load(exchange, token, tf)
    except Exception as e:
        st.error(f"Error: {e}")
        return
    if len(df) < 30:
        st.warning("Data kam hai")
        return

    df["ema9"] = df["close"].ewm(span=9, adjust=False).mean()
    df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
    day = df["time"].dt.date
    tpv = (df[["high", "low", "close"]].mean(axis=1) * df["volume"]).groupby(day).cumsum()
    df["vwap"] = tpv / df["volume"].groupby(day).cumsum()

    bull = (df["close"] > df["ema9"]) & (df["ema9"] > df["ema21"]) & (df["vwap"].isna() | (df["close"] > df["vwap"]))
    bear = (df["close"] < df["ema9"]) & (df["ema9"] < df["ema21"]) & (df["vwap"].isna() | (df["close"] < df["vwap"]))
    df["sig"] = bull.astype(int) - bear.astype(int)

    last = df.iloc[-1]
    side = int(last["sig"])
    if side == 1:
        st.success(f"🟢 CALL side | Stop-loss: {stop_level(df, side):.2f}")
    elif side == -1:
        st.error(f"🔴 PUT side | Stop-loss: {stop_level(df, side):.2f}")
    else:
        st.warning("🟡 WAIT (market clear nahi)")

    # naya signal aur taaza candle ho tabhi notification
    key = f"{token}-{tf}-{last['time']}"
    fresh = datetime.now(IST) - last["time"] < timedelta(minutes=2 * INTERVALS[tf][1] + 1)
    if side and side != df.iloc[-2]["sig"] and fresh and st.session_state.get("sent") != key:
        name = "CALL" if side == 1 else "PUT"
        if send_telegram(f"{name} side ({choice}, token {token}, {tf})\nPrice: {last['close']:.2f}\nStop-loss: {stop_level(df, side):.2f}"):
            st.session_state.sent = key

    res_level = last_pivot(df["high"], True)
    sup_level = last_pivot(df["low"], False)
    a, b, c = st.columns(3)
    a.metric("Price", f"{last['close']:.2f}")
    b.metric("Resistance", f"{res_level:.2f}" if res_level else "-")
    c.metric("Support", f"{sup_level:.2f}" if sup_level else "-")

    view = df.tail(100)
    x = view["time"].dt.strftime("%d %b %H:%M")
    fig = go.Figure(go.Candlestick(x=x, open=view["open"], high=view["high"],
                                   low=view["low"], close=view["close"], name="Price"))
    fig.add_scatter(x=x, y=view["ema9"], name="EMA 9")
    fig.add_scatter(x=x, y=view["ema21"], name="EMA 21")
    if res_level:
        fig.add_hline(y=res_level, line_color="red")
    if sup_level:
        fig.add_hline(y=sup_level, line_color="green")
    fig.update_layout(xaxis_rangeslider_visible=False, xaxis_type="category",
                      height=450, margin=dict(l=0, r=0, t=10, b=0))
    st.plotly_chart(fig)
    st.caption(f"Last candle: {last['time']:%d %b %H:%M}")

    st.subheader("Paper trade record (pichle 15 din)")
    t = paper_trades(df)
    if t.empty:
        st.write("Koi band trade nahi")
    else:
        x1, x2, x3 = st.columns(3)
        x1.metric("Trades", len(t))
        x2.metric("Faayde wale", f"{(t['Points'] > 0).mean() * 100:.0f}%")
        x3.metric("Total points", f"{t['Points'].sum():.2f}")
        st.dataframe(t.iloc[::-1], hide_index=True)
        st.download_button("CSV download", t.to_csv(index=False), "paper_trades.csv")
    st.caption("Ye index/stock ke points hain, option premium ke nahi. Brokerage, tax aur slippage shamil nahi.")


dashboard()
