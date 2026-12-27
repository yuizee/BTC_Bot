"""BTC 模擬下單、風控與 24 小時出場。"""
from datetime import datetime, timedelta, timezone

import model2
from slippage_test import send


def block_reason(api, state):
    if state["paused"]:
        return "已暫停(/resume 恢復)"
    if api.get("/positions")["positions"]:
        return "已有持倉(一次一單)"
    bal = api.checked_account()["balance"]["balance"]
    today = str(datetime.now(timezone.utc).date())
    if state.get("day", {}).get("date") != today:
        state["day"] = {"date": today, "start": bal, "count": 0}
    state["peak"] = max(state.get("peak") or bal, bal)
    if (state["peak"] - bal) / state["peak"] > 0.10:
        state["paused"] = True
        return "回撤超過 10%,已暫停"
    if state["day"]["count"] >= 3:
        return "今天已達 3 筆"
    if bal <= state["day"]["start"] * 0.98:
        return "今天虧損達 2%"
    return None


def open_trade(api, state, s):
    if s["status"] != "TRADEABLE":
        return
    sign = 1 if s["action"] == "BUY" else -1
    state["day"]["count"] += 1          # 先計數,失敗也不重送
    try:
        c, ms = send(api, "POST", "/positions", epic=model2.EPIC,
                     direction=s["action"], size=s["size"],
                     stopDistance=s["stop_dist"],
                     profitDistance=round(2 * s["stop_dist"], 2))
        pid = c["affectedDeals"][0]["dealId"]
        model2.write_log("FILL", {"kind": "OPEN", "expected": s["entry"],
                                  "filled": c["level"], "latency_ms": round(ms),
                                  "slippage": round((c["level"] - s["entry"]) * sign, 4)})
    except Exception as e:
        model2.write_log("ERROR", {"error": f"下單:{e}"})
        found = api.get("/positions")["positions"]
        if not found:
            raise
        pid = found[0]["position"]["dealId"]
    state["model_pos"] = {"id": pid, "opened": datetime.now(timezone.utc).isoformat()}
    state.setdefault("model_pos_tier", {})[pid] = s["tier"]
    for p in api.get("/positions")["positions"]:
        x = p["position"]
        if x["dealId"] == pid and not (x.get("stopLevel") and x.get("profitLevel")):
            close_trade(api, state, pid, "NO_STOP")


def close_trade(api, state, pid, why):
    pos = next((p for p in api.get("/positions")["positions"]
                if p["position"]["dealId"] == pid), None)
    if pos is None:
        return
    buy = pos["position"]["direction"] == "BUY"
    expected = pos["market"]["bid" if buy else "offer"]
    c, ms = send(api, "DELETE", f"/positions/{pid}")
    state["exits"][pid] = why
    model2.write_log("FILL", {"kind": why, "expected": expected, "filled": c["level"],
                              "latency_ms": round(ms),
                              "slippage": round((expected - c["level"]) * (1 if buy else -1), 4)})


def manage(api, state):
    m = state.get("model_pos")
    if m and datetime.now(timezone.utc) - datetime.fromisoformat(m["opened"]) >= timedelta(hours=24):
        close_trade(api, state, m["id"], "TIME")
