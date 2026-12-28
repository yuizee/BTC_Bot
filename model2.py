"""BTC 模型 2:4h 大方向、1h 中方向、15m RSI 進場。"""
import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Railway 上把 DATA_DIR 指到 Volume;本機不設就用專案資料夾
DATA = Path(os.environ.get("DATA_DIR") or Path(__file__).parent)
LOG = DATA / "logs" / "model2.jsonl"
EPIC, VERSION = "BTCUSD", "m2-v1"
TICK = 0.05                    # 最小報價步長


def to_step(value, step=TICK):
    return round(round(value / step) * step, 2)


def mid(p):
    return (p["bid"] + p["ask"]) / 2


def write_log(event, data):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    row = {"logged_at": datetime.now(timezone.utc).isoformat(), "event": event, **data}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def bars(api, resolution, minutes, count):
    """只回傳已收完的 K 棒。"""
    rows = api.get(f"/prices/{EPIC}", resolution=resolution, max=count)["prices"]
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        t = datetime.fromisoformat(r["snapshotTimeUTC"]).replace(tzinfo=timezone.utc)
        if t + timedelta(minutes=minutes) <= now:
            out.append({"t": r["snapshotTimeUTC"], "h": mid(r["highPrice"]),
                        "l": mid(r["lowPrice"]), "c": mid(r["closePrice"])})
    return out


def ema(values, n):
    e = sum(values[:n]) / n
    for v in values[n:]:
        e += (v - e) * 2 / (n + 1)
    return e


def wilder(values, n):
    e = sum(values[:n]) / n
    out = [e]
    for v in values[n:]:
        e = (e * (n - 1) + v) / n
        out.append(e)
    return out


def rsi(closes, n=14):
    diff = [b - a for a, b in zip(closes, closes[1:])]
    up = wilder([max(d, 0) for d in diff], n)
    down = wilder([max(-d, 0) for d in diff], n)
    return [100 if d == 0 else 100 - 100 / (1 + u / d) for u, d in zip(up, down)]


def atr(rows, n=14):
    tr = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"]))
          for a, b in zip(rows, rows[1:])]
    return wilder(tr, n)[-1]


def compute(api, state):
    """每根 15 分 K 只判斷一次;沒有訊號回傳 None。"""
    m15 = bars(api, "MINUTE_15", 15, 200)
    if not m15 or m15[-1]["t"] == state["last_bar"]:
        return None
    end = datetime.fromisoformat(m15[-1]["t"]).replace(tzinfo=timezone.utc) + timedelta(minutes=15)
    fresh = datetime.now(timezone.utc) - end < timedelta(minutes=3)
    h1 = bars(api, "HOUR", 60, 300)
    h4 = bars(api, "HOUR_4", 240, 1000)
    if len(h4) < 200 or len(h1) < 60:
        raise ValueError("K 線不足")
    state["last_bar"] = m15[-1]["t"]
    if not fresh:                      # 剛啟動或斷線後,不追舊訊號
        return None

    prev, cur = rsi([b["c"] for b in m15])[-2:]
    closes = [b["c"] for b in h1]
    mid_side = 1 if ema(closes, 20) > ema(closes, 50) else -1
    if not ((mid_side == 1 and prev < 40 <= cur) or
            (mid_side == -1 and prev > 60 >= cur)):
        return None
    big = [b["c"] for b in h4]
    aligned = (1 if big[-1] > ema(big, 200) else -1) == mid_side
    tier, risk = ("保守", 0.01) if aligned else ("激進", 0.005)

    market = api.get(f"/markets/{EPIC}")
    snap, rules = market["snapshot"], market["dealingRules"]
    entry = snap["offer"] if mid_side == 1 else snap["bid"]
    dist = to_step(max(1.5 * atr(h1), 0.008 * entry))
    bal = api.checked_account()["balance"]
    lev = api.get("/accounts/preferences")["leverages"]["CRYPTOCURRENCIES"]["current"]
    step = rules["minSizeIncrement"]["value"]
    size = min(bal["balance"] * risk / dist, bal["available"] * 0.10 * lev / entry)
    size = round(math.floor(size / step) * step, 6)
    if size < rules["minDealSize"]["value"]:
        return None
    return {"model": VERSION, "action": "BUY" if mid_side == 1 else "SELL",
            "tier": tier, "entry": entry, "stop_dist": dist,
            "stop": to_step(entry - mid_side * dist),
            "target": to_step(entry + mid_side * 2 * dist),
            "size": size, "risk_usd": round(size * dist, 2),
            "rsi": round(cur, 1), "spread": round(snap["offer"] - snap["bid"], 2),
            "status": snap["marketStatus"]}