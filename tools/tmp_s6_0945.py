#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""task-89-0945 临时回测：S6 弱势(score==0)卖出时间 10:00 → 09:45。

- score==0：涨停/止损扫描窗口改为 9:35–09:45（9:45 那根 5m 收盘前），未触发则按 **09:45 收盘**卖出；
  卖出后不再检查。
- score==1、score>=2、回退逻辑不变（仍按现行 S6：score==1 宽度分支/score>=2 14:55）。
- 对比现行 S6：每月盈亏、累计/回撤/盈亏比/盈利因子；受影响交易（09:45 vs 10:00 价差、
  9:45–10:00 之间旧口径会触发的止损）；5 笔样例。
- 只做临时回测，不改默认/一条龙/UI；报告 journals/experiments/strategy_reports/S6_WEAK_0945_STATS.md。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

AIDATA = os.path.join(ROOT, "AIData")
REPORT_PATH = os.path.join(ROOT, "journals", "experiments", "strategy_reports", "S6_WEAK_0945_STATS.md")
ENGINE = None


def log(t):
    print(t, flush=True)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _bar_at(bars, hm):
    return next((b for b in bars if b[0] == hm), None)


def sell_s6(engine, e):
    score, width = e["score"], e["width10"]
    if score is None:
        sp = engine._fallback_sell(e["buy"], e["bars"])
        return sp, "fallback"
    return engine._bplus_sell(e["bars"], e["buy"], e["env_good"], width, e["code"], 2, "s6", score)


def sell_0945(engine, e):
    """score==0 → 09:45 卖出；其余沿用 S6。"""
    if e["score"] != 0:
        return sell_s6(engine, e)
    bars, buy, code = e["bars"], e["buy"], e["code"]
    limit = engine._limit_price(buy, engine._limit_ratio(code))
    stop = buy * 0.95
    for minute, _o, hi, _lo, cl in bars:
        if minute < 9 * 60 + 35:
            continue
        if minute > 9 * 60 + 45:
            break
        if hi >= limit:
            return limit, "涨停价卖"
        if cl <= stop:
            return cl, "止损卖"
    b = _bar_at(bars, 9 * 60 + 45) or next(
        (x for x in bars if 9 * 60 + 35 <= x[0] <= 9 * 60 + 45), bars[-1])
    return b[4], "S6-09:45卖出"


def complete(daily, d):
    rows = daily.get(d) or []
    if not rows:
        return False
    code = rows[0][0]
    close_ok = False
    try:
        for line in ENGINE._read_text(os.path.join(ROOT, "AIData", "1D", code)).splitlines():
            parts = line.strip().split("|")
            if parts and parts[0] == d:
                try:
                    close_ok = float(parts[4]) > 0
                except (IndexError, ValueError):
                    close_ok = False
                break
    except OSError:
        close_ok = False
    if not close_ok:
        return False
    bars = (ENGINE._lc5_days(code) or {}).get(d) or []
    return len(bars) >= 48


def entries_for(engine, strategy):
    daily = engine._load_strategy(ROOT, strategy)
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    sdates = [d for d in sorted(daily) if d <= today and complete(daily, d)]
    if not sdates:
        sdates = sorted(daily)
    latest = __import__("datetime").datetime.strptime(sdates[-1], "%Y%m%d")
    cutoff = (latest - __import__("datetime").timedelta(days=12 * 31)).strftime("%Y%m%d")
    dates = [d for d in sdates if d >= cutoff]
    idx = engine._load_index_data(ROOT, "s6", "s6")
    out = []
    for d in dates:
        row = (daily.get(d) or [None])[0]
        if row is None:
            continue
        code = row[0]
        buy = engine._raw_buy_price(code, d)
        bars = (engine._lc5_days(code) or {}).get(d)
        if not buy or not bars:
            continue
        out.append({"date": d, "code": code, "name": row[1] if len(row) > 1 else "",
                    "buy": buy, "bars": bars, "score": idx["env_score"].get(d),
                    "width10": idx["width10"].get(d), "env_good": bool(idx["env_good"].get(d))})
    return dates, out


def replay(engine, entries, dates, mode):
    trades = []
    by_date = {}
    for e in entries:
        sp, reason = sell_0945(engine, e) if mode == "new" else sell_s6(engine, e)
        if sp is None:
            continue
        ret = sp / e["buy"] - 1.0
        trades.append({"date": e["date"], "code": e["code"], "name": e["name"], "score": e["score"],
                       "buy": e["buy"], "bars": e["bars"], "sell": sp, "ret": ret, "reason": reason})
        by_date[e["date"]] = ret
    capital = 1.0
    curve = []
    for d in dates:
        r = by_date.get(d)
        if r is not None:
            capital *= (1 + r)
        curve.append((d, capital))
    return trades, curve


def summary(trades, curve):
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    total = curve[-1][1] - 1.0 if curve else 0.0
    peak = None
    mdd = 0.0
    for _d, cap in curve:
        if peak is None or cap > peak:
            peak = cap
        if peak:
            mdd = max(mdd, (peak - cap) / peak)
    avg_w = sum(wins) / len(wins) if wins else 0.0
    avg_l = sum(losses) / len(losses) if losses else 0.0
    return {"count": len(rets),
            "winRate": round(len(wins) / len(rets) * 100, 1) if rets else 0.0,
            "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
            "avgWin": round(avg_w * 100, 2), "avgLoss": round(avg_l * 100, 2),
            "plRatio": round(avg_w / abs(avg_l), 2) if (wins and losses and avg_l != 0) else None,
            "profitFactor": round(sum(wins) / abs(sum(losses)), 2) if (wins and losses and sum(losses) != 0) else None,
            "cumRet": round(total * 100, 2), "drawdown": round(mdd * 100, 2)}


def months(trades, curve):
    caps = {}
    for d, c in curve:
        caps[d[:6]] = c
    rows = []
    prev = 1.0
    for ym in sorted(caps):
        cap = caps[ym]
        mret = cap / prev - 1.0
        ts = [t for t in trades if t["date"][:6] == ym]
        rets = [t["ret"] for t in ts]
        rows.append({"month": ym, "count": len(ts),
                     "winRate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1) if rets else 0.0,
                     "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
                     "monthRet": round(mret * 100, 2), "cumRet": round((cap - 1) * 100, 2)})
        prev = cap
    return rows


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    global ENGINE
    engine = ENGINE = _load("bplus_engine", os.path.join(TOOLS, "bplus_engine.py"))
    results = {}
    md = ["# task-89-0945：S6 弱势(score==0)卖出时间 10:00 → 09:45（临时回测）", ""]
    for strategy in ("TPO_M5_PLUS", "TPO_M5"):
        dates, entries = entries_for(engine, strategy)
        old_t, old_c = replay(engine, entries, dates, "old")
        new_t, new_c = replay(engine, entries, dates, "new")
        eng = engine.run_bplus(ROOT, strategy, months=12, refresh=False)
        old_s = summary(old_t, old_c)
        new_s = summary(new_t, new_c)
        old_m = months(old_t, old_c)
        new_m = months(new_t, new_c)
        results[strategy] = {"dates": dates, "entries": entries, "oldT": old_t, "newT": new_t,
                             "oldS": old_s, "newS": new_s, "oldM": old_m, "newM": new_m, "engine": eng}
        log(f"\n=== {strategy}（{dates[0]}~{dates[-1]}，{len(entries)} 笔；引擎 {eng.get('metrics',{}).get('totalReturn')}%）===")
        log(f"{'':<6}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
        for label, s in (("S6(10:00)", old_s), ("09:45", new_s)):
            log(f"{label:<9}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
                f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}")

        # 受影响交易（仅 score==0；旧卖点/收益 vs 新）
        old_by = {(t["date"], t["code"]): t for t in old_t}
        affected = []
        stop_cases = []
        for n in new_t:
            if n["score"] != 0:
                continue
            o = old_by.get((n["date"], n["code"]))
            if o is None:
                continue
            if abs(o["ret"] - n["ret"]) > 1e-9 or o["sell"] != n["sell"]:
                b995 = _bar_at(n["bars"], 9 * 60 + 45)
                b1000 = _bar_at(n["bars"], 10 * 60)
                affected.append({"date": n["date"], "code": n["code"], "name": n["name"],
                                 "oldSell": o["sell"], "newSell": n["sell"],
                                 "oldRet": o["ret"], "newRet": n["ret"],
                                 "oldReason": o["reason"], "newReason": n["reason"],
                                 "p945": b995[4] if b995 else None,
                                 "p1000": b1000[4] if b1000 else None})
                if o["reason"] == "止损卖":
                    stop_cases.append({"date": n["date"], "code": n["code"], "name": n["name"],
                                       "oldSell": o["sell"], "oldRet": o["ret"],
                                       "newSell": n["sell"], "newRet": n["ret"]})
        delta = sum(a["newRet"] - a["oldRet"] for a in affected) * 100
        log(f"[受影响] score==0 共 {sum(1 for e in entries if e['score']==0)} 笔；差异 {len(affected)} 笔；"
            f"单笔收益合计变化 {delta:+.2f}pp；其中旧口径 9:45–10:00 触发止损 {len(stop_cases)} 笔")
        for a in affected:
            log(f"  {a['date']} {a['code']} {a['name']} | 09:45 {a['p945']:.2f} / 10:00 {a['p1000']:.2f} | "
                f"旧 {a['oldReason']} @{a['oldSell']:.2f} {a['oldRet']*100:+.2f}% → 新 {a['newReason']} "
                f"@{a['newSell']:.2f} {a['newRet']*100:+.2f}%")
        log("每月（旧→新，当月复利）：" + "；".join(
            f"{r['month']} {r['count']}笔 {r['monthRet']:+.2f}%→{nm['monthRet']:+.2f}%"
            for r, nm in zip(old_m, new_m)))

        # md
        md += [f"## {strategy}", "",
               f"- 窗口 `{dates[0]}~{dates[-1]}`，{len(entries)} 笔；引擎 S6 基线 {eng.get('metrics',{}).get('totalReturn')}%"
               f"（{eng.get('metrics',{}).get('count')} 笔）",
               "", "### 汇总对比", "",
               "| 口径 | 累计 | 笔数 | 胜率 | 平均收益 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 最大回撤 |",
               "|---|---|---|---|---|---|---|---|---|---|"]
        for label, s in (("现行 S6（10:00 卖）", old_s), ("变体（09:45 卖）", new_s)):
            md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                      f"{s['avgWin']}% | {s['avgLoss']}% | {s['plRatio']} | {s['profitFactor']} | {s['drawdown']}% |")
        md += ["", "### 每月盈亏对比", "",
               "| 月份 | 旧笔数 | 旧胜率 | 旧平均 | 旧当月复利 | 旧累计 | 新笔数 | 新胜率 | 新平均 | 新当月复利 | 新累计 |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        om = {r["month"]: r for r in old_m}
        nm = {r["month"]: r for r in new_m}
        for ym in sorted(set(om) | set(nm)):
            o = om.get(ym, {}); n = nm.get(ym, {})
            md.append(f"| {ym} | {o.get('count',0)} | {o.get('winRate',0)}% | {o.get('avgRet',0)}% | "
                      f"{o.get('monthRet',0)}% | {o.get('cumRet',0)}% | {n.get('count',0)} | {n.get('winRate',0)}% | "
                      f"{n.get('avgRet',0)}% | {n.get('monthRet',0)}% | {n.get('cumRet',0)}% |")
        md += ["", f"### 受影响交易（score==0；共 {len(affected)} 笔，单笔收益合计 {delta:+.2f}pp）", "",
               "| 日期 | 代码 | 名称 | 09:45 价 | 10:00 价 | 旧卖法 | 旧卖价 | 旧收益 | 新卖法 | 新卖价 | 新收益 |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for a in affected:
            p945 = f"{a['p945']:.2f}" if a['p945'] is not None else "-"
            p1000 = f"{a['p1000']:.2f}" if a['p1000'] is not None else "-"
            md.append("| " + " | ".join([a['date'], a['code'], a['name'], p945, p1000, a['oldReason'],
                      f"{a['oldSell']:.2f}", f"{a['oldRet']*100:+.2f}%", a['newReason'],
                      f"{a['newSell']:.2f}", f"{a['newRet']*100:+.2f}%"]) + " |")

        md += ["", "### 9:45–10:00 间旧口径触发止损的交易", ""]
        if stop_cases:
            for c in stop_cases:
                md.append(f"- {c['date']} {c['code']} {c['name']}：旧 止损 @{c['oldSell']:.2f}"
                          f"（{c['oldRet']*100:+.2f}%）→ 新 09:45 @{c['newSell']:.2f}（{c['newRet']*100:+.2f}%）")
        else:
            md.append("- 无（旧口径在 9:45–10:00 未发生止损）")
        # 样例 5 笔：affected 中前 5
        samples = affected[:5]
        md += ["", "### 样例（5 笔）", "",
               "| 日期 | 代码 | 名称 | 09:45 价 | 10:00 价 | 旧卖法 | 旧卖价 | 旧收益 | 新卖法 | 新卖价 | 新收益 |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for a in samples:
            p945 = f"{a['p945']:.2f}" if a["p945"] is not None else "-"
            p1000 = f"{a['p1000']:.2f}" if a["p1000"] is not None else "-"
            md.append(f"| {a['date']} | {a['code']} | {a['name']} | {p945} | {p1000} | {a['oldReason']} | "
                      f"{a['oldSell']:.2f} | {a['oldRet']*100:+.2f}% | {a['newReason']} | "
                      f"{a['newSell']:.2f} | {a['newRet']*100:+.2f}% |")
        md.append("")
        log("样例：" + "；".join(f"{a['date']} {a['code']} {a['name']} "
                                f"{a['oldRet']*100:+.2f}%→{a['newRet']*100:+.2f}%" for a in samples))
    md += ["## 说明", "",
           "- 临时回测脚本 `tools/tmp_s6_0945.py`；score==0 的涨停/止损窗口改为 9:35–09:45，"
           "未触发按 09:45 收盘卖；score==1、score>=2、回退逻辑完全不变；不改默认/一条龙/UI。",
           "- 旧口径 S6（task-86 后）：score==0 扫描 9:35–10:00，未触发按 10:00 收盘卖。",
           "- 受影响判定：score==0 且旧卖价/收益 ≠ 新卖价/收益（含 9:45–10:00 间旧口径止损的情况）。"]
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))
    log(f"\n[报告] {REPORT_PATH}")
    print("S6_0945_JSON " + json.dumps({
        "TPO_M5_PLUS": {"old": results["TPO_M5_PLUS"]["oldS"], "new": results["TPO_M5_PLUS"]["newS"],
                        "engine": results["TPO_M5_PLUS"]["engine"].get("metrics", {})},
        "TPO_M5": {"old": results["TPO_M5"]["oldS"], "new": results["TPO_M5"]["newS"],
                   "engine": results["TPO_M5"]["engine"].get("metrics", {})},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
