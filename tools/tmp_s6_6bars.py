#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""task-92 临时回测：S6 弱势(score==0) 卖出时点网格（6 根 5m：09:35/40/45/50/55/10:00）。

- 对每个候选时点 T：score==0 的涨停/止损扫描窗口 = 9:35–T（含该根），未触发则按 T 那根 5m 收盘卖出；
  卖出后不再检查。
- score==1、score>=2、回退逻辑不变（现行 S6：score==1 宽度分支/score>=2 14:55）。
- 对比现行 S6（T=10:00），输出 6 时点指标/每月盈亏 + 各时点相对 10:00 的差异来源（34 笔 score==0 价差合计）。

只做临时回测，不改默认/一条龙/UI；报告 journals/experiments/strategy_reports/S6_WEAK_6BARS.md。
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

REPORT_PATH = os.path.join(ROOT, "journals", "experiments", "strategy_reports", "S6_WEAK_6BARS.md")
TIMES = [(9, 35), (9, 40), (9, 45), (9, 50), (9, 55), (10, 0)]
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


def _fmt_hm(hm):
    return f"{hm // 60:02d}:{hm % 60:02d}"


def sell_s6(engine, e):
    score, width = e["score"], e["width10"]
    if score is None:
        return engine._fallback_sell(e["buy"], e["bars"]), "fallback"
    return engine._bplus_sell(e["bars"], e["buy"], e["env_good"], width, e["code"], 2, "s6", score)


def sell_at(engine, e, hm):
    """score==0 按指定 5m 时点卖出；其余走现行 S6。"""
    if e["score"] != 0:
        return sell_s6(engine, e)
    buy, bars, code = e["buy"], e["bars"], e["code"]
    limit = engine._limit_price(buy, engine._limit_ratio(code))
    stop = buy * 0.95
    for minute, _o, hi, _lo, cl in bars:
        if minute < 9 * 60 + 35:
            continue
        if minute > hm:
            break
        if hi >= limit:
            return limit, "涨停价卖"
        if cl <= stop:
            return cl, "止损卖"
    b = _bar_at(bars, hm) or next((x for x in bars if 9 * 60 + 35 <= x[0] <= hm), bars[-1])
    return b[4], f"S6-{_fmt_hm(hm)}卖出"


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


def entries_for(engine, strategy="TPO_M5_PLUS"):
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


def replay(engine, entries, dates, hm):
    trades = []
    by_date = {}
    for e in entries:
        sp, reason = sell_at(engine, e, hm)
        if sp is None:
            continue
        ret = sp / e["buy"] - 1.0
        trades.append({"date": e["date"], "code": e["code"], "name": e["name"], "score": e["score"],
                       "buy": e["buy"], "sell": sp, "ret": ret, "reason": reason})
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
    dates, entries = entries_for(engine)
    baseline = engine.run_bplus(ROOT, "TPO_M5_PLUS", months=12, refresh=False)
    log(f"窗口 {dates[0]}~{dates[-1]}，{len(entries)} 笔；引擎 S6 基线 {baseline.get('metrics',{}).get('totalReturn')}%"
        f"（{baseline.get('metrics',{}).get('count')} 笔）")

    results = {}
    for hm in [h * 60 + m for h, m in TIMES]:
        trades, curve = replay(engine, entries, dates, hm)
        results[hm] = {"trades": trades, "curve": curve,
                       "summary": summary(trades, curve), "months": months(trades, curve)}

    # 每个时点相对 10:00 的差异来源（34 笔 score==0 价差合计 + 止损/涨停触发变化）
    zero_trades = {}
    for hm in results:
        zero_trades[hm] = {t["date"]: t for t in results[hm]["trades"] if t["score"] == 0}
    ref = zero_trades[10 * 60]
    diffs = {}
    for hm in results:
        price_sum = 0.0
        trig = 0
        for d, t in zero_trades[hm].items():
            r = ref.get(d)
            if r is None:
                continue
            price_sum += (t["ret"] - r["ret"]) * 100
            if t["reason"] in ("涨停价卖", "止损卖") and r["reason"] != t["reason"]:
                trig += 1
        diffs[hm] = {"priceSum": round(price_sum, 2), "triggered": trig}

    # 控制台
    log("")
    log(f"{'时点':<7}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}{'价差合计pp':>11}{'触发':>5}")
    for hm in results:
        s = results[hm]["summary"]
        d = diffs[hm]
        log(f"{_fmt_hm(hm):<7}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
            f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}{d['priceSum']:>11}{d['triggered']:>5}")

    async_month = {}
    for hm in results:
        async_month[hm] = {r["month"]: r for r in results[hm]["months"]}

    # md
    md = ["# task-92：S6 弱势(score==0) 卖出时点网格（09:35–10:00 共 6 根 5m）", ""]
    md.append(f"- 窗口 `{dates[0]}~{dates[-1]}`，{len(entries)} 笔；引擎 S6 基线 {baseline.get('metrics',{}).get('totalReturn')}%"
              f"（{baseline.get('metrics',{}).get('count')} 笔，胜率 {baseline.get('metrics',{}).get('win')}%，"
              f"回撤 {baseline.get('metrics',{}).get('drawdown')}%）")
    md.append("- 规则：仅 score==0 变动——涨停/止损扫描窗口 9:35–所选时点（含该根），未触发按该根收盘卖出；"
              "卖出后不再检查；score==1、score>=2、回退逻辑不变。")
    md.append("- 数据到最新（" + dates[-1] + "）；6 个时点：09:35/09:40/09:45/09:50/09:55/10:00（10:00 即现行 S6）。")
    md += ["", "## 汇总（6 时点）", "",
           "| 时点 | 累计 | 笔数 | 胜率 | 平均收益 | 最大回撤 | 盈亏比 | 盈利因子 | 相对10:00价差合计(pp) | 触发涨停/止损数 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for hm in results:
        s = results[hm]["summary"]
        d = diffs[hm]
        md.append(f"| {_fmt_hm(hm)} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['drawdown']}% | {s['plRatio']} | {s['profitFactor']} | {d['priceSum']} | {d['triggered']} |")
    md += ["", "## 每月盈亏（当月复利，%；10:00 = 现行 S6）", "",
           "| 月份 | " + " | ".join(_fmt_hm(hm) for hm in results) + " |",
           "|---|" + "---|" * len(results)]
    all_months = sorted(set().union(*[set(m) for m in async_month.values()]))
    for ym in all_months:
        cells = []
        for hm in results:
            r = async_month[hm].get(ym)
            cells.append(f"{r['monthRet']:+.2f}" if r else "-")
        md.append(f"| {ym} | " + " | ".join(cells) + " |")
    md += ["", "## 每月累计（%）", "",
           "| 月份 | " + " | ".join(_fmt_hm(hm) for hm in results) + " |",
           "|---|" + "---|" * len(results)]
    for ym in all_months:
        cells = []
        for hm in results:
            r = async_month[hm].get(ym)
            cells.append(f"{r['cumRet']:+.2f}" if r else "-")
        md.append(f"| {ym} | " + " | ".join(cells) + " |")
    md += ["", "## 每月笔数/胜率/平均收益（各时点相同或仅 score==0 受影响）", "",
           "| 月份 | 笔数 | " + " | ".join(_fmt_hm(hm) for hm in results) + " (平均收益) |",
           "|---|---|" + "---|" * len(results)]
    for ym in all_months:
        cnt = None
        cells = []
        for hm in results:
            r = async_month[hm].get(ym)
            if r:
                cnt = r["count"]
                cells.append(f"{r['avgRet']:+.2f}")
        md.append(f"| {ym} | {cnt if cnt is not None else 0} | " + " | ".join(cells) + " |")
    md += ["", "## 差异来源（相对 10:00）", "",
           "| 时点 | score==0 笔数 | 价差合计(pp) | 涨停/止损触发数差 | 累计差(pp) |",
           "|---|---|---|---|---|"]
    base_cum = results[10 * 60]["summary"]["cumRet"]
    for hm in results:
        s = results[hm]["summary"]
        d = diffs[hm]
        md.append(f"| {_fmt_hm(hm)} | {len(zero_trades[hm])} | {d['priceSum']} | {d['triggered']} | "
                  f"{round(s['cumRet'] - base_cum, 2)} |")
    md += ["", "## 说明", "",
           "- 临时回测脚本 `tools/tmp_s6_6bars.py`；不改默认 S6/一条龙/UI。",
           "- 价差合计 = Σ(该时点收益 − 10:00 收益)（仅 score==0 交易，pp）；由于复利，累计差 ≠ 价差合计。",
           "- 触发数 = 该时点窗口中触发涨停/止损而 10:00（现行 S6）未触发的 score==0 交易数。"]
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))
    log(f"\n[报告] {REPORT_PATH}")
    print("S6_6BARS_JSON " + json.dumps({
        "baseline": baseline.get("metrics", {}),
        "grid": {_fmt_hm(hm): {**results[hm]["summary"], **diffs[hm]} for hm in results},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
