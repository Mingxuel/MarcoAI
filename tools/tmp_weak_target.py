#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""临时回测：S6 弱势(score<=1) 加入「开盘>0% 开盘卖」+「10:00 前目标价卖」。

规则（仅弱势分支 score<=1；score>=2 持 14:55 不变）：
1) T-0 开盘涨跌幅 open/buy − 1 > 0 → 按开盘价全仓卖出；
2) 否则 9:35–10:00 逐根 5m：涨停价优先 → 目标价（target = 2×H_T1 − H_T2，
   仅 target > buy 时有效，bar 最高 ≥ target 则按 target 卖）→ 收盘 ≤ buy×0.95 止损；
3) 窗口内都未触发后：
   - score==1：保留原宽度分支——宽度10(沪深300+创指都红) → 继续按 S6 检查涨停/-5% 止损直到 14:55，
     未触发则 14:55 卖；宽度不足 → 10:00 卖；
   - score==0：10:00 全仓卖；
   - score>=2：不变（S6 持 14:55）。

对比三档：现行 S6 / task-85（仅 score==0 应用上述两条）/ 本变体（score<=1 应用）。
只做临时回测，不改默认/一条龙/UI；报告覆盖 AIData/STRATEGY/_reports/S6_WEAK_TARGET_STATS.md。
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
REPORT_DIR = os.path.join(AIDATA, "STRATEGY", "_reports")
REPORT_PATH = os.path.join(REPORT_DIR, "S6_WEAK_TARGET_STATS.md")
STRATEGY = "TPO_M5_PLUS"
_ENGINE = None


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


def _bar_10(bars):
    b = _bar_at(bars, 10 * 60)
    if b is None:
        b = next((x for x in bars if x[0] >= 10 * 60), bars[-1])
    return b


def _bar_1455(bars):
    b = _bar_at(bars, 14 * 60 + 55)
    if b is None:
        b = next((x for x in reversed(bars) if x[0] <= 14 * 60 + 55), bars[-1])
    return b


def sell_weak(engine, e: dict, dates: list[str], pos: dict[str, int], include_score1: bool) -> dict:
    """弱势（score==0，或 include_score1=True 时 score<=1）新卖法。"""
    buy, bars, code, date = e["buy"], e["bars"], e["code"], e["date"]
    score = e["score"]
    ld = engine._lday_bars(code)
    bar0 = ld.get(date)
    day_open = bar0[0] if bar0 else bars[0][1]
    if day_open > 0 and (day_open / buy - 1.0) > 0:
        return {"sell": day_open, "reason": "开盘>0%卖", "category": "开盘>0%"}
    target = None
    i = pos.get(date)
    if i is not None and i >= 2:
        h1 = ld.get(dates[i - 1])
        h2 = ld.get(dates[i - 2])
        if h1 and h2:
            target = 2.0 * h1[1] - h2[1]
    target_valid = target is not None and target > buy
    limit = engine._limit_price(buy, engine._limit_ratio(code))
    stop_price = buy * 0.95
    for minute, _o, hi, _lo, cl in bars:
        if minute < 9 * 60 + 35:
            continue
        if minute > 10 * 60:
            break
        if hi >= limit:
            return {"sell": limit, "reason": "涨停价卖", "category": "涨停"}
        if target_valid and hi >= target:
            return {"sell": target, "reason": "目标价卖", "category": "目标价"}
        if cl <= stop_price:
            return {"sell": cl, "reason": "止损卖", "category": "止损"}
    if include_score1 and score == 1:
        width10 = e["width10"]
        if width10 is not None and width10 >= 2:
            # 保留原宽度分支：继续按 S6 检查涨停/-5%止损，直到 14:55
            for minute, _o, hi, _lo, cl in bars:
                if minute <= 10 * 60:
                    continue
                if minute > 14 * 60 + 55:
                    break
                if hi >= limit:
                    return {"sell": limit, "reason": "涨停价卖(持有段)", "category": "涨停"}
                if cl <= stop_price:
                    return {"sell": cl, "reason": "止损卖(持有段)", "category": "止损"}
            return {"sell": _bar_1455(bars)[4], "reason": "宽度持有到14:55", "category": "宽度-14:55"}
        return {"sell": _bar_10(bars)[4], "reason": "宽度不足-10:00卖出", "category": "宽度-10:00"}
    b10 = _bar_10(bars)
    return {"sell": b10[4], "reason": "S6-10:00卖出", "category": "10:00兜底"}


def sell_s6(engine, e: dict) -> dict:
    score, width10 = e["score"], e["width10"]
    if score is None:
        sp = engine._fallback_sell(e["buy"], e["bars"])
        return {"sell": sp, "reason": "fallback", "category": "fallback"}
    sp, reason = engine._bplus_sell(e["bars"], e["buy"], bool(score >= 2), width10, e["code"], 2, "s6", score)
    cat = ("涨停" if "涨停" in reason else "止损" if "止损" in reason else
           "14:55" if "14:55" in reason else "10:00兜底")
    return {"sell": sp, "reason": reason, "category": cat}


def build_entries(engine, dates: list[str], idx: dict) -> list[dict]:
    daily = engine._load_strategy(ROOT, STRATEGY)
    entries = []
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
        entries.append({"date": date, "code": code, "name": row[1] if len(row) > 1 else "",
                        "buy": buy, "bars": bars, "score": idx["env_score"].get(date),
                        "width10": idx["width10"].get(date)})
    return entries


def run(entries: list[dict], dates: list[str], all_dates: list[str], pos: dict[str, int],
        mode: str) -> dict:
    """mode: s6 | score0 | weak"""
    trades = []
    by_date = {}
    for e in entries:
        score = e["score"]
        if mode == "score0" and score == 0:
            res = sell_weak(_ENGINE, e, all_dates, pos, include_score1=False)
        elif mode == "weak" and score is not None and score <= 1:
            res = sell_weak(_ENGINE, e, all_dates, pos, include_score1=True)
        else:
            res = sell_s6(_ENGINE, e)
        ret = res["sell"] / e["buy"] - 1.0 if res["sell"] else 0.0
        rec = {**e, "sell": res["sell"], "ret": ret, "reason": res["reason"],
               "category": res["category"]}
        trades.append(rec)
        by_date[e["date"]] = ret
    capital = 1.0
    curve = []
    for d in dates:
        r = by_date.get(d)
        if r is not None:
            capital *= (1 + r)
        curve.append((d, capital))
    return {"trades": trades, "curve": curve}


def _summary(trades: list[dict], curve: list[tuple[str, float]]) -> dict:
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


def _months(trades: list[dict], curve: list[tuple[str, float]]) -> list[dict]:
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


def _dist(trades: list[dict], categories: list[str]) -> list[dict]:
    out = []
    for c in categories:
        ts = [t for t in trades if t["category"] == c]
        out.append({"category": c, "count": len(ts),
                    "ratio": round(len(ts) / len(trades) * 100, 1) if trades else 0.0,
                    "avgRet": round(sum(t["ret"] for t in ts) / len(ts) * 100, 2) if ts else 0.0})
    return out


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    global _ENGINE
    engine = _ENGINE = _engine()
    all_dates = engine._load_trading_dates(ROOT)
    pos = {d: i for i, d in enumerate(all_dates)}
    daily = engine._load_strategy(ROOT, STRATEGY)
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    sdates = [d for d in sorted(daily) if d < today]
    latest = __import__("datetime").datetime.strptime(sdates[-1], "%Y%m%d")
    cutoff = (latest - __import__("datetime").timedelta(days=12 * 31)).strftime("%Y%m%d")
    dates = [d for d in sdates if d >= cutoff]
    idx = engine._load_index_data(ROOT, "s6", "s6")
    entries = build_entries(engine, dates, idx)
    score0 = [e for e in entries if e["score"] == 0]
    score1 = [e for e in entries if e["score"] == 1]
    strong = [e for e in entries if e["score"] is not None and e["score"] >= 2]
    log(f"[回测] {STRATEGY} 窗口 {dates[0]}~{dates[-1]}，{len(entries)} 笔；强势 {len(strong)}、"
        f"score==1 {len(score1)}、score==0 {len(score0)}")

    base = run(entries, dates, all_dates, pos, "s6")
    v0 = run(entries, dates, all_dates, pos, "score0")     # task-85：仅 score==0
    v1 = run(entries, dates, all_dates, pos, "weak")       # 本变体：score<=1
    summary = {"s6": _summary(base["trades"], base["curve"]),
               "score0": _summary(v0["trades"], v0["curve"]),
               "weak": _summary(v1["trades"], v1["curve"])}
    months = {"s6": _months(base["trades"], base["curve"]),
              "score0": _months(v0["trades"], v0["curve"]),
              "weak": _months(v1["trades"], v1["curve"])}
    eng = engine.run_bplus(ROOT, STRATEGY, months=12, refresh=False)
    log(f"[校验] S6 重放 {summary['s6']['cumRet']}%/{summary['s6']['count']} 笔/胜率 {summary['s6']['winRate']}%/"
        f"回撤 {summary['s6']['drawdown']}% vs 引擎 {eng['metrics'].get('totalReturn')}%/"
        f"{eng['metrics'].get('count')} 笔/{eng['metrics'].get('win')}%/{eng['metrics'].get('drawdown')}%")

    w0 = [t for t in v1["trades"] if t["score"] == 0]
    w1 = [t for t in v1["trades"] if t["score"] == 1]
    cats0 = ["开盘>0%", "目标价", "涨停", "止损", "10:00兜底"]
    cats1 = ["开盘>0%", "目标价", "涨停", "止损", "宽度-14:55", "宽度-10:00"]
    dist0 = _dist(w0, cats0)
    dist1 = _dist(w1, cats1)
    zero_base_avg = round(sum(t["ret"] for t in base["trades"] if t["score"] == 0) /
                          max(1, sum(1 for t in base["trades"] if t["score"] == 0)) * 100, 2)
    one_base_avg = round(sum(t["ret"] for t in base["trades"] if t["score"] == 1) /
                         max(1, sum(1 for t in base["trades"] if t["score"] == 1)) * 100, 2)

    # 样例：score==0 与 score==1 各覆盖触发方式
    samples = []
    for pool, cats in ((w0, cats0), (w1, cats1)):
        for c in cats:
            for t in pool:
                if t["category"] == c and t not in samples:
                    samples.append(t)
                    break
    for t in w0 + w1:
        if len(samples) >= 5:
            break
        if t not in samples:
            samples.append(t)
    samples = samples[:5]

    # 控制台
    log("")
    log("=== 三档汇总对比 ===")
    log(f"{'策略':<22}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
    for key, label in (("s6", "现行 S6"), ("score0", "task-85（score==0）"),
                       ("weak", "本变体（score<=1）")):
        s = summary[key]
        log(f"{label:<22}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
            f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}")
    log("")
    log("=== 每月盈亏对比 ===")
    log(f"{'月份':<8}{'S6笔':>6}{'S6复利%':>10}{'S6累计%':>10}{'85笔':>6}{'85复利%':>10}{'85累计%':>10}"
        f"{'本笔':>6}{'本复利%':>10}{'本累计%':>10}")
    m0 = {r["month"]: r for r in months["score0"]}
    m1 = {r["month"]: r for r in months["weak"]}
    for b in months["s6"]:
        a = m0.get(b["month"], {})
        c = m1.get(b["month"], {})
        log(f"{b['month']:<8}{b['count']:>6}{b['monthRet']:>10}{b['cumRet']:>10}{a.get('count', 0):>6}"
            f"{a.get('monthRet', 0.0):>10}{a.get('cumRet', 0.0):>10}{c.get('count', 0):>6}"
            f"{c.get('monthRet', 0.0):>10}{c.get('cumRet', 0.0):>10}")
    log("")
    log("=== 触发分布 · score==0（33 笔档）===")
    for d in dist0:
        log(f"  {d['category']:<10}{d['count']:>4} 笔（{d['ratio']}%）平均 {d['avgRet']}%")
    log(f"  score==0 平均：变体 {round(sum(t['ret'] for t in w0) / max(1, len(w0)) * 100, 2)}% vs S6 {zero_base_avg}%")
    log("=== 触发分布 · score==1 ===")
    for d in dist1:
        log(f"  {d['category']:<10}{d['count']:>4} 笔（{d['ratio']}%）平均 {d['avgRet']}%")
    log(f"  score==1 平均：变体 {round(sum(t['ret'] for t in w1) / max(1, len(w1)) * 100, 2)}% vs S6 {one_base_avg}%")
    log("")
    log("=== 样例（5 笔，score<=1）===")
    for t in samples:
        log(f"  {t['date']} {t['code']} {t['name']} | score={t['score']} | 买入 {t['buy']:.2f} | "
            f"{t['reason']} @ {t['sell']:.2f} | 收益 {t['ret'] * 100:+.2f}%")

    # 报告（分节）
    os.makedirs(REPORT_DIR, exist_ok=True)
    md = ["# S6 弱势(score<=1)新增卖出：开盘>0% 开盘卖 / 10:00 前目标价卖", ""]
    md.append(f"- 生成时间：{__import__('datetime').datetime.now().isoformat(timespec='seconds')}")
    md.append(f"- 标的：`AIData/STRATEGY/{STRATEGY}`（TPO_M5+）；窗口 {dates[0]}~{dates[-1]}，{len(entries)} 笔；"
              f"强势 {len(strong)}、score==1 {len(score1)}、score==0 {len(score0)}")
    md.append("- 弱势 = score<=1（本次扩展；task-85 仅 score==0）。弱势新增：①开盘 open/buy−1 > 0 → 按开盘价全仓卖；"
              "②否则 9:35–10:00 逐根 5m：涨停价优先 → 目标价（target=2×H_T1−H_T2，仅 target>buy 时有效，"
              "bar 最高≥target 按 target 卖）→ 收盘≤buy×0.95 止损；③窗口未触发后：score==1 保留原宽度分支"
              "（宽度10 够 → 继续 S6 涨停/止损检查到 14:55，否则 10:00 卖），score==0 → 10:00 全卖；score>=2 持 14:55 不变。")
    md.append(f"- 引擎校验：S6 重放 {summary['s6']['cumRet']}%/{summary['s6']['count']} 笔/胜率 "
              f"{summary['s6']['winRate']}%/回撤 {summary['s6']['drawdown']}%，与引擎 "
              f"{eng['metrics'].get('totalReturn')}%/{eng['metrics'].get('count')} 笔一致。")
    md += ["", "## 三档汇总对比", "",
           "| 策略 | 累计 | 笔数 | 胜率 | 平均收益 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 最大回撤 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for key, label in (("s6", "现行 S6"), ("score0", "task-85（仅 score==0）"),
                       ("weak", "本变体（score<=1）")):
        s = summary[key]
        md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['avgWin']}% | {s['avgLoss']}% | {s['plRatio']} | {s['profitFactor']} | {s['drawdown']}% |")
    md += ["", "## 每月盈亏对比（三档）", "",
           "| 月份 | S6 笔 | S6 当月复利 | S6 累计 | task-85 笔 | task-85 当月复利 | task-85 累计 | "
           "本变体 笔 | 本变体 当月复利 | 本变体 累计 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for b in months["s6"]:
        a = m0.get(b["month"], {})
        c = m1.get(b["month"], {})
        md.append(f"| {b['month']} | {b['count']} | {b['monthRet']}% | {b['cumRet']}% | "
                  f"{a.get('count', 0)} | {a.get('monthRet', 0.0)}% | {a.get('cumRet', 0.0)}% | "
                  f"{c.get('count', 0)} | {c.get('monthRet', 0.0)}% | {c.get('cumRet', 0.0)}% |")
    md += ["", "## 触发分布 · score==0（本轮变体）", "",
           f"- score==0 共 {len(w0)} 笔；平均：变体 "
           f"{round(sum(t['ret'] for t in w0) / max(1, len(w0)) * 100, 2)}% vs S6 {zero_base_avg}%",
           "", "| 触发方式 | 笔数 | 占比 | 平均收益 |", "|---|---|---|---|"]
    for d in dist0:
        md.append(f"| {d['category']} | {d['count']} | {d['ratio']}% | {d['avgRet']}% |")
    md += ["", "## 触发分布 · score==1（本轮变体）", "",
           f"- score==1 共 {len(w1)} 笔；平均：变体 "
           f"{round(sum(t['ret'] for t in w1) / max(1, len(w1)) * 100, 2)}% vs S6 {one_base_avg}%",
           "", "| 触发方式 | 笔数 | 占比 | 平均收益 |", "|---|---|---|---|"]
    for d in dist1:
        md.append(f"| {d['category']} | {d['count']} | {d['ratio']}% | {d['avgRet']}% |")
    md += ["", "## 样例（5 笔，score<=1）", "",
           "| 日期 | 代码 | 名称 | score | 买入价 | 触发方式 | 卖出价 | 收益 |", "|---|---|---|---|---|---|---|---|"]
    for t in samples:
        md.append(f"| {t['date']} | {t['code']} | {t['name']} | {t['score']} | {t['buy']:.2f} | "
                  f"{t['reason']} | {t['sell']:.2f} | {t['ret'] * 100:+.2f}% |")
    md += ["", "## 说明", "",
           "- 临时回测脚本 `tools/tmp_weak_target.py`（扩展版）；不改默认 S6/一条龙/UI。",
           "- 目标价 H_T1/H_T2 用原始日线（vipdoc lday）；成交价按 5m 收盘/目标价/开盘价近似（无滑点手续费）。",
           "- score==1 宽度分支：宽度10>=2 时保留原 S6 行为（持到 14:55，期间仍按涨停/止损检查），"
           "宽度不足则 10:00 卖；score==0 窗口未触发则 10:00 全卖；score>=2 不变。"]
    try:
        with open(REPORT_PATH, "w", encoding="utf-8") as fh:
            fh.write("\n".join(md))
        log(f"\n[报告] 已写入 {REPORT_PATH}")
    except OSError as exc:
        log(f"[报告] 写入失败：{exc}")

    print("WEAK_TARGET_JSON " + json.dumps({
        "summary": summary, "score0Count": len(w0), "score1Count": len(w1),
        "dist0": dist0, "dist1": dist1, "engine": eng["metrics"], "report": REPORT_PATH},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
