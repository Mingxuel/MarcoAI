#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""task-86 前后对比：S6 卖出窗口修复（涨停/止损只扫到计划卖出时间之前）。

旧逻辑（bug）：涨停/止损扫描覆盖到 14:55，之后才按 score 决定 10:00/14:55 卖。
新逻辑：先定持有窗口（score==0 → 10:00；score==1 宽度<2 → 10:00、宽度≥2 → 14:55；
score≥2/回退 → 14:55），窗口内扫描涨停/止损，窗口结束按计划卖出，之后不再检查。

本脚本：对 TPO_M5 / TPO_M5+ 分别用旧/新逻辑回放，输出新旧指标、每月、受影响交易清单；
只读，不写数据，不接 UI。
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
MD_PATH = os.path.join(ROOT, ".tools", "debug", "s6_window_fix.md")
STRATEGIES = ("TPO_M5", "TPO_M5_PLUS")
ENGINE = None


def log(t: str) -> None:
    print(t, flush=True)


def _engine():
    spec = importlib.util.spec_from_file_location("bplus_engine", os.path.join(TOOLS, "bplus_engine.py"))
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _bar_at(bars, hm):
    return next((b for b in bars if b[0] == hm), None)


def old_sell(bars, buy, width10, code, score):
    """修复前逻辑（全窗口扫描止损/涨停，再决定卖点）。"""
    limit = ENGINE._limit_price(buy, ENGINE._limit_ratio(code))
    stop = buy * 0.95
    sell = None
    reason = None
    for minute, _o, hi, _lo, cl in bars:
        if minute > 14 * 60 + 55:
            break
        if hi >= limit:
            sell, reason = limit, "涨停价卖"
            break
        if cl <= stop:
            sell, reason = cl, "止损卖"
            break
    if sell is not None:
        return sell, reason
    if score is None or score >= 2:
        hold = True
    elif score == 0:
        hold = False
    else:
        hold = width10 is not None and width10 >= 2
    if hold:
        b = _bar_at(bars, 14 * 60 + 55) or next((x for x in reversed(bars) if x[0] <= 14 * 60 + 55), bars[-1])
        return b[4], "S6持有到14:55"
    b = _bar_at(bars, 10 * 60) or next((x for x in bars if x[0] >= 10 * 60), bars[-1])
    return b[4], "S6-10:00卖出"


def entries_for(engine, strategy):
    daily = engine._load_strategy(ROOT, strategy)
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    sdates = [d for d in sorted(daily) if d < today]
    latest = __import__("datetime").datetime.strptime(sdates[-1], "%Y%m%d")
    cutoff = (latest - __import__("datetime").timedelta(days=12 * 31)).strftime("%Y%m%d")
    dates = [d for d in sdates if d >= cutoff]
    idx = engine._load_index_data(ROOT, "s6", "s6")
    out = []
    for date in dates:
        rows = daily.get(date) or []
        if not rows:
            continue
        row = rows[0]
        code = row[0]
        buy = engine._raw_buy_price(code, date)
        bars = (engine._lc5_days(code) or {}).get(date)
        if not buy or not bars:
            continue
        out.append({"date": date, "code": code, "name": row[1] if len(row) > 1 else "",
                    "buy": buy, "bars": bars, "score": idx["env_score"].get(date),
                    "width10": idx["width10"].get(date), "env_good": bool(idx["env_good"].get(date))})
    return dates, out


def replay(engine, entries, dates, mode):
    trades = []
    by_date = {}
    for e in entries:
        if mode == "old":
            sp, reason = old_sell(e["bars"], e["buy"], e["width10"], e["code"], e["score"])
        else:
            sp, reason = engine._bplus_sell(e["bars"], e["buy"], e["env_good"], e["width10"],
                                           e["code"], 2, "s6", e["score"])
        if sp is None:
            continue
        ret = sp / e["buy"] - 1.0
        trades.append({**{k: e[k] for k in ("date", "code", "name", "buy", "score")},
                       "sell": sp, "ret": ret, "reason": reason})
        by_date[e["date"]] = ret
    capital = 1.0
    curve = []
    for d in dates:
        r = by_date.get(d)
        if r is not None:
            capital *= (1 + r)
        curve.append((d, capital))
    return {"trades": trades, "curve": curve}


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
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    return {"count": len(rets),
            "winRate": round(len(wins) / len(rets) * 100, 1) if rets else 0.0,
            "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
            "avgWin": round(avg_win * 100, 2), "avgLoss": round(avg_loss * 100, 2),
            "plRatio": round(avg_win / abs(avg_loss), 2) if (wins and losses and avg_loss != 0) else None,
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


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    global ENGINE
    engine = ENGINE = _engine()
    md = ["# task-86：S6 卖出窗口修复前后对比（旧：全窗口扫止损 → 新：只扫到计划卖出时间之前）", ""]
    results = {}
    for strategy in STRATEGIES:
        dates, entries = entries_for(engine, strategy)
        old = replay(engine, entries, dates, "old")
        new = replay(engine, entries, dates, "new")
        res = engine.run_bplus(ROOT, strategy, months=12, refresh=True)
        results[strategy] = {
            "dates": dates, "entries": entries,
            "old": {"summary": summary(old["trades"], old["curve"]), "months": months(old["trades"], old["curve"]),
                    "trades": old["trades"]},
            "new": {"summary": summary(new["trades"], new["curve"]), "months": months(new["trades"], new["curve"]),
                    "trades": new["trades"]},
            "engine": res.get("metrics", {}),
        }
        log(f"\n=== {strategy}（{dates[0]}~{dates[-1]}, {len(entries)} 笔）===")
        log(f"{'':<6}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
        for label, key in (("旧", "old"), ("新", "new")):
            s = results[strategy][key]["summary"]
            log(f"{label:<6}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
                f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}")
        m = results[strategy]["engine"]
        log(f"（引擎新口径：total={m.get('totalReturn')}% count={m.get('count')} win={m.get('win')}% "
            f"dd={m.get('drawdown')}%）")
        # 受影响交易
        old_by_key = {(t["date"], t["code"]): t for t in results[strategy]["old"]["trades"]}
        changed = []
        for t in results[strategy]["new"]["trades"]:
            o = old_by_key.get((t["date"], t["code"]))
            if o is None:
                continue
            if abs(o["ret"] - t["ret"]) > 1e-9:
                changed.append({"date": t["date"], "code": t["code"], "name": t["name"],
                                "score": t["score"], "buy": t["buy"],
                                "oldSell": o["sell"], "newSell": t["sell"],
                                "oldRet": o["ret"], "newRet": t["ret"],
                                "oldReason": o["reason"], "newReason": t["reason"]})
        changed.sort(key=lambda x: x["newRet"] - x["oldRet"], reverse=True)
        delta_sum = sum(c["newRet"] - c["oldRet"] for c in changed) * 100
        log(f"[受影响] {len(changed)} 笔（{len(changed)/max(1,len(entries))*100:.1f}%），"
            f"单笔收益合计变化 {delta_sum:+.2f}pp；总累计 {results[strategy]['old']['summary']['cumRet']}% → "
            f"{results[strategy]['new']['summary']['cumRet']}%")
        for c in changed[:8]:
            log(f"  {c['date']} {c['code']} {c['name']} score={c['score']} | 旧 {c['oldReason']} "
                f"@{c['oldSell']:.2f} {c['oldRet']*100:+.2f}% → 新 {c['newReason']} "
                f"@{c['newSell']:.2f} {c['newRet']*100:+.2f}%")
        # 每月
        log("每月（新）：" + "；".join(f"{r['month']} {r['count']}笔 {r['monthRet']:+.2f}%(累{r['cumRet']:+.2f}%)"
                                       for r in results[strategy]["new"]["months"]))
        md += [f"## {strategy}", "",
               f"窗口 {dates[0]}~{dates[-1]}，{len(entries)} 笔；引擎新口径 total={m.get('totalReturn')}% "
               f"count={m.get('count')} win={m.get('win')}% dd={m.get('drawdown')}%", "",
               "| 口径 | 累计 | 笔数 | 胜率 | 平均收益 | 最大回撤 | 盈亏比 | 盈利因子 |",
               "|---|---|---|---|---|---|---|---|"]
        for label, key in (("旧（bug）", "old"), ("新（修复）", "new")):
            s = results[strategy][key]["summary"]
            md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                      f"{s['drawdown']}% | {s['plRatio']} | {s['profitFactor']} |")
        md += ["", f"受影响交易 **{len(changed)} 笔**，单笔收益合计变化 {delta_sum:+.2f}pp", "",
               "| 日期 | 代码 | 名称 | score | 买价 | 旧卖法 | 旧卖价 | 旧收益 | 新卖法 | 新卖价 | 新收益 |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for c in changed:
            md.append(f"| {c['date']} | {c['code']} | {c['name']} | {c['score']} | {c['buy']:.2f} | "
                      f"{c['oldReason']} | {c['oldSell']:.2f} | {c['oldRet']*100:+.2f}% | "
                      f"{c['newReason']} | {c['newSell']:.2f} | {c['newRet']*100:+.2f}% |")
        md += ["", "每月（新）", "",
               "| 月份 | 笔数 | 胜率 | 平均收益 | 当月复利 | 累计 |", "|---|---|---|---|---|---|"]
        for r in results[strategy]["new"]["months"]:
            md.append(f"| {r['month']} | {r['count']} | {r['winRate']}% | {r['avgRet']}% | "
                      f"{r['monthRet']}% | {r['cumRet']}% |")
        md.append("")

    # 今日（最新交易日，引擎回测剔除、选股页会显示）交易：含 603629 验证
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    md += ["## 今日交易（选股页展示口径；引擎回测按设计剔除当日）", ""]
    for strategy in STRATEGIES:
        daily = engine._load_strategy(ROOT, strategy)
        rows = daily.get(today) or []
        if not rows:
            continue
        idx = engine._load_index_data(ROOT, "s6", "s6")
        for row in rows:
            code = row[0]
            buy = engine._raw_buy_price(code, today)
            bars = (engine._lc5_days(code) or {}).get(today)
            if not buy or not bars:
                continue
            score = idx["env_score"].get(today)
            width10 = idx["width10"].get(today)
            env_good = bool(idx["env_good"].get(today))
            osp, oreason = old_sell(bars, buy, width10, code, score)
            nsp, nreason = engine._bplus_sell(bars, buy, env_good, width10, code, 2, "s6", score)
            line = (f"{strategy} {today} {code} {row[1] if len(row) > 1 else ''} score={score} "
                    f"买价={buy:.2f} | 旧 {oreason} @{osp:.2f} ({osp/buy*100-100:+.2f}%) → "
                    f"新 {nreason} @{nsp:.2f} ({nsp/buy*100-100:+.2f}%)")
            log("[今日] " + line)
            md.append(f"- {line}")
    md.append("")

    # 抽查 5 笔不同分支（旧窗口 vs 新窗口）
    branch_samples = []
    for strategy in ("TPO_M5_PLUS",):
        for t in results[strategy]["new"]["trades"]:
            score = t["score"]
            reason = t["reason"]
            if score is not None and score >= 2:
                kind = "score>=2(14:55)"
            elif score == 1 and "14:55" in reason:
                kind = "score==1 宽度>=2(14:55)"
            elif score == 1:
                kind = "score==1 宽度<2(10:00)"
            elif score == 0:
                kind = "score==0(10:00)"
            else:
                kind = "fallback"
            if kind not in [b[0] for b in branch_samples]:
                branch_samples.append((kind, strategy, t))
    log("\n[抽查 5 笔不同分支]")
    md += ["## 抽查不同分支（新口径）", ""]
    for kind, strategy, t in branch_samples[:5]:
        log(f"  {kind}: {strategy} {t['date']} {t['code']} {t['name']} score={t['score']} "
            f"买入 {t['buy']:.2f} → {t['reason']} @{t['sell']:.2f} {t['ret']*100:+.2f}%")
        md.append(f"- {kind}: {strategy} {t['date']} {t['code']} {t['name']} score={t['score']} "
                  f"买入 {t['buy']:.2f} → {t['reason']} @{t['sell']:.2f} {t['ret']*100:+.2f}%")
    md.append("")

    os.makedirs(os.path.dirname(MD_PATH), exist_ok=True)
    with open(MD_PATH, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))
    log(f"\n[证据] {MD_PATH}")
    print("S6_WINDOW_JSON " + json.dumps({
        "TPO_M5": {"old": results["TPO_M5"]["old"]["summary"], "new": results["TPO_M5"]["new"]["summary"],
                   "engine": results["TPO_M5"]["engine"]},
        "TPO_M5_PLUS": {"old": results["TPO_M5_PLUS"]["old"]["summary"],
                        "new": results["TPO_M5_PLUS"]["new"]["summary"],
                        "engine": results["TPO_M5_PLUS"]["engine"]},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
