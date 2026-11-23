#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""临时回测：分档止损网格（强势 score>=2 放宽；弱势 score<=1 收紧），TPO_M5+ / S6。

规则（其余与 S6 一致）：
- 强势 = score>=2；弱势 = score<=1（score 同 S6：沪深300上+1、创业板指上+1、中证银行<=MA60+1）
- 止损：强势候选 -5/-6/-7/-8%，弱势候选 -3/-4/-5%，4×3=12 组（-5/-5 即现行基线）
- 涨停价优先；score==1 看 10:00 宽度（沪深300+创指都红→14:55，否则 10:00）；
  score==0 → 10:00 卖；数据不足回退 14:55。
- 只做临时回测，不改默认 S6/一条龙/UI。

输出：12 组累计/笔数/胜率/回撤/盈亏比/盈利因子；最优 2~3 组每月收益 vs 基线；
各档止损触发比例/平均止损收益；报告 AIData/STRATEGY/_reports/STATE_STOP_GRID.md。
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
REPORT_PATH = os.path.join(REPORT_DIR, "STATE_STOP_GRID.md")
STRATEGY = "TPO_M5_PLUS"
STRONG_STOPS = (-5, -6, -7, -8)
WEAK_STOPS = (-3, -4, -5)


def log(t: str) -> None:
    print(t, flush=True)


def _engine():
    spec = importlib.util.spec_from_file_location("bplus_engine", os.path.join(TOOLS, "bplus_engine.py"))
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _window(engine, months: int = 12) -> list[str]:
    daily = engine._load_strategy(ROOT, STRATEGY)
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    all_dates = [d for d in sorted(daily) if d < today]
    latest = __import__("datetime").datetime.strptime(all_dates[-1], "%Y%m%d")
    cutoff = (latest - __import__("datetime").timedelta(days=months * 31)).strftime("%Y%m%d")
    return [d for d in all_dates if d >= cutoff]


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
        entries.append({
            "date": date, "code": code, "name": row[1] if len(row) > 1 else "",
            "buy": buy, "bars": bars,
            "score": idx["env_score"].get(date),
            "width10": idx["width10"].get(date),
        })
    return entries


def _bar_at(bars, hm):
    return next((b for b in bars if b[0] == hm), None)


def sell_tiered(engine, e: dict, strong_stop: int, weak_stop: int) -> dict:
    """按分档止损卖出；返回 {ret, reason, tier, stopped, sell}。"""
    buy, bars = e["buy"], e["bars"]
    score = e["score"]
    strong = score is not None and score >= 2
    tier = "strong" if strong else "weak"
    stop_pct = strong_stop if strong else weak_stop
    if score is None:
        sp, reason = engine._fallback_sell(buy, bars), "fallback"
        return {"sell": sp, "reason": reason, "tier": "none", "stopped": False,
                "ret": (sp / buy - 1.0) if sp else 0.0}
    limit = engine._limit_price(buy, engine._limit_ratio(e["code"]))
    stop_price = buy * (1 + stop_pct / 100.0)
    sp, reason, stopped = None, None, False
    for minute, _o, hi, _lo, cl in bars:
        if minute > 14 * 60 + 55:
            break
        if hi >= limit:
            sp, reason = limit, "涨停价卖"
            break
        if cl <= stop_price:
            sp, reason, stopped = cl, "止损卖", True
            break
    if sp is None:
        if strong:
            b = _bar_at(bars, 14 * 60 + 55) or next((x for x in reversed(bars) if x[0] <= 14 * 60 + 55), bars[-1])
            sp, reason = b[4], "S6持有到14:55"
        elif score == 1:
            if e["width10"] is not None and e["width10"] >= 2:
                b = _bar_at(bars, 14 * 60 + 55) or next((x for x in reversed(bars) if x[0] <= 14 * 60 + 55), bars[-1])
                sp, reason = b[4], "S6持有到14:55"
            else:
                b = _bar_at(bars, 10 * 60) or next((x for x in bars if x[0] >= 10 * 60), bars[-1])
                sp, reason = b[4], "S6-10:00卖出"
        else:
            b = _bar_at(bars, 10 * 60) or next((x for x in bars if x[0] >= 10 * 60), bars[-1])
            sp, reason = b[4], "S6-10:00卖出"
    return {"sell": sp, "reason": reason, "tier": tier, "stopped": stopped,
            "ret": sp / buy - 1.0}


def run_config(engine, entries: list[dict], dates: list[str], strong_stop: int, weak_stop: int) -> dict:
    trades = []
    by_date = {}
    for e in entries:
        r = sell_tiered(engine, e, strong_stop, weak_stop)
        trades.append({"date": e["date"], "code": e["code"], "score": e["score"], **r})
        by_date[e["date"]] = r["ret"]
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
    return {
        "count": len(rets),
        "winRate": round(len(wins) / len(rets) * 100, 1) if rets else 0.0,
        "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
        "avgWin": round(avg_win * 100, 2),
        "avgLoss": round(avg_loss * 100, 2),
        "plRatio": round(avg_win / abs(avg_loss), 2) if (wins and losses and avg_loss != 0) else None,
        "profitFactor": round(sum(wins) / abs(sum(losses)), 2) if (wins and losses and sum(losses) != 0) else None,
        "cumRet": round(total * 100, 2),
        "drawdown": round(mdd * 100, 2),
    }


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


def tier_stats(trades: list[dict], tier: str) -> dict:
    ts = [t for t in trades if t["tier"] == tier]
    stopped = [t for t in ts if t["stopped"]]
    rets = [t["ret"] for t in ts]
    srets = [t["ret"] for t in stopped]
    return {"tierCount": len(ts), "stopped": len(stopped),
            "ratio": round(len(stopped) / len(ts) * 100, 1) if ts else 0.0,
            "stopAvg": round(sum(srets) / len(srets) * 100, 2) if srets else 0.0,
            "allAvg": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    engine = _engine()
    dates = _window(engine)
    idx = engine._load_index_data(ROOT, "s6", "s6")
    entries = build_entries(engine, dates, idx)
    scores = [e["score"] for e in entries]
    strong_n = sum(1 for s in scores if s is not None and s >= 2)
    weak_n = sum(1 for s in scores if s is not None and s < 2)
    log(f"[回测] {STRATEGY} 窗口 {dates[0]}~{dates[-1]}，{len(dates)} 个策略日 / {len(entries)} 笔；"
        f"强势(score>=2) {strong_n} 笔、弱势(score<=1) {weak_n} 笔")

    base = engine.run_bplus(ROOT, STRATEGY, months=12, refresh=False)
    log(f"[基线] 引擎 S6：total={base['metrics'].get('totalReturn')}% count={base['metrics'].get('count')} "
        f"win={base['metrics'].get('win')}% dd={base['metrics'].get('drawdown')}%")

    results = {}
    for s in STRONG_STOPS:
        for w in WEAK_STOPS:
            res = run_config(engine, entries, dates, s, w)
            res["summary"] = _summary(res["trades"], res["curve"])
            res["months"] = _months(res["trades"], res["curve"])
            res["strongStop"], res["weakStop"] = s, w
            results[(s, w)] = res
    baseline = results[(-5, -5)]["summary"]
    log(f"[校验] 网格 -5/-5：{baseline['cumRet']}% / {baseline['count']} 笔 / 胜率 {baseline['winRate']}% / "
        f"回撤 {baseline['drawdown']}%（应与引擎一致）")

    # 各档止损触发统计（分档独立：只依赖本档止损值）
    stop_levels = []
    for s in STRONG_STOPS:
        st = tier_stats(results[(s, -5)]["trades"], "strong")
        stop_levels.append({"tier": "强势(score>=2)", "stop": s, **st})
    for w in WEAK_STOPS:
        st = tier_stats(results[(-5, w)]["trades"], "weak")
        stop_levels.append({"tier": "弱势(score<=1)", "stop": w, **st})

    # 最优 2~3 组（按累计收益）
    ranked = sorted(results.items(), key=lambda kv: kv[1]["summary"]["cumRet"], reverse=True)

    # 控制台
    log("")
    log("=== 12 组网格（行=强势止损，列=弱势止损；单元格=累计% / 回撤%）===")
    header = "强势\\弱势".ljust(10) + "".join(f"{w:>12}%" for w in WEAK_STOPS)
    log(header)
    for s in STRONG_STOPS:
        cells = []
        for w in WEAK_STOPS:
            sm = results[(s, w)]["summary"]
            cells.append(f"{sm['cumRet']:>8.1f}/{sm['drawdown']:>4.1f}")
        log(f"{s:>4}%".ljust(10) + "".join(c.center(13) for c in cells))
    log("")
    log("=== 各组汇总 ===")
    log(f"{'强势%':>6}{'弱势%':>6}{'累计%':>10}{'笔数':>6}{'胜率%':>7}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
    for s in STRONG_STOPS:
        for w in WEAK_STOPS:
            sm = results[(s, w)]["summary"]
            tag = "  ←基线" if (s, w) == (-5, -5) else ""
            log(f"{s:>6}{w:>6}{sm['cumRet']:>10}{sm['count']:>6}{sm['winRate']:>7}{sm['avgRet']:>8}"
                f"{sm['drawdown']:>8}{sm['plRatio']!s:>8}{sm['profitFactor']!s:>9}{tag}")
    log("")
    log("=== 各档止损触发统计 ===")
    log(f"{'档位':<14}{'止损%':>6}{'该档笔数':>8}{'触发笔数':>8}{'触发比例%':>10}{'触发平均收益%':>14}{'该档平均收益%':>14}")
    for row in stop_levels:
        log(f"{row['tier']:<14}{row['stop']:>6}{row['tierCount']:>8}{row['stopped']:>8}"
            f"{row['ratio']:>10}{row['stopAvg']:>14}{row['allAvg']:>14}")
    log("")
    top = ranked[:3]
    log("=== 最优 3 组每月收益（vs 基线 -5/-5）===")
    base_months = {r["month"]: r for r in baseline and results[(-5, -5)]["months"]}
    for (s, w), res in top:
        log(f"-- 强势 {s}% / 弱势 {w}%（累计 {res['summary']['cumRet']}%，回撤 {res['summary']['drawdown']}%）")
        log(f"   {'月份':<8}{'笔数':>6}{'胜率%':>7}{'平均%':>8}{'当月复利%':>10}{'累计%':>10}{'| 基线当月%':>12}{'基线累计%':>10}")
        bm = {r["month"]: r for r in results[(-5, -5)]["months"]}
        for row in res["months"]:
            b = bm.get(row["month"], {})
            log(f"   {row['month']:<8}{row['count']:>6}{row['winRate']:>7}{row['avgRet']:>8}"
                f"{row['monthRet']:>10}{row['cumRet']:>10}{b.get('monthRet', 0.0):>12}{b.get('cumRet', 0.0):>10}")

    # 报告 md
    os.makedirs(REPORT_DIR, exist_ok=True)
    md = ["# 分档止损网格（TPO_M5+ / S6：强势放宽、弱势收紧）", ""]
    md.append(f"- 生成时间：{__import__('datetime').datetime.now().isoformat(timespec='seconds')}")
    md.append(f"- 标的：`AIData/STRATEGY/{STRATEGY}`；窗口 {dates[0]}~{dates[-1]}（{len(dates)} 策略日，"
              f"{len(entries)} 笔）；强势(score>=2) {strong_n} 笔、弱势(score<=1) {weak_n} 笔")
    md.append("- 环境档位：score 同 S6（沪深300 在 MA60 上 +1、创业板指在 MA60 上 +1、中证银行 ≤MA60 +1）；"
              "强势 = score≥2；弱势 = score≤1。")
    md.append("- 止损：强势候选 -5/-6/-7/-8%，弱势候选 -3/-4/-5%，4×3=12 组；**强势分支其余不变（持到 14:55）**，"
              "**弱势分支：score==1 看 10:00 宽度（都红→14:55，否则 10:00）、score==0 → 10:00 卖**；"
              "涨停价优先、止损触发即卖。")
    md.append(f"- 引擎基线（S6 固定 -5%）：累计 {base['metrics'].get('totalReturn')}%、笔数 "
              f"{base['metrics'].get('count')}、胜率 {base['metrics'].get('win')}%、回撤 {base['metrics'].get('drawdown')}%")
    md += ["", "## 12 组网格结果", "",
           "| 强势止损 | 弱势止损 | 累计 | 笔数 | 胜率 | 平均收益 | 最大回撤 | 盈亏比 | 盈利因子 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for s in STRONG_STOPS:
        for w in WEAK_STOPS:
            sm = results[(s, w)]["summary"]
            tag = "（基线）" if (s, w) == (-5, -5) else ""
            md.append(f"| {s}%{tag} | {w}% | {sm['cumRet']}% | {sm['count']} | {sm['winRate']}% | "
                      f"{sm['avgRet']}% | {sm['drawdown']}% | {sm['plRatio']} | {sm['profitFactor']} |")
    md += ["", "## 各档止损触发统计（分档独立）", "",
           "| 档位 | 止损 | 该档笔数 | 触发笔数 | 触发比例 | 触发平均收益 | 该档平均收益 |",
           "|---|---|---|---|---|---|---|"]
    for row in stop_levels:
        md.append(f"| {row['tier']} | {row['stop']}% | {row['tierCount']} | {row['stopped']} | "
                  f"{row['ratio']}% | {row['stopAvg']}% | {row['allAvg']}% |")
    md += ["", "## 最优 3 组每月收益（vs 基线 -5/-5）", ""]
    bm = {r["month"]: r for r in results[(-5, -5)]["months"]}
    for (s, w), res in top:
        md += [f"### 强势 {s}% / 弱势 {w}%（累计 {res['summary']['cumRet']}%，回撤 "
               f"{res['summary']['drawdown']}%，盈亏比 {res['summary']['plRatio']}）", "",
               "| 月份 | 笔数 | 胜率 | 平均收益 | 当月复利 | 累计 | 基线当月复利 | 基线累计 |",
               "|---|---|---|---|---|---|---|---|"]
        for row in res["months"]:
            b = bm.get(row["month"], {})
            md.append(f"| {row['month']} | {row['count']} | {row['winRate']}% | {row['avgRet']}% | "
                      f"{row['monthRet']}% | {row['cumRet']}% | {b.get('monthRet', 0.0)}% | {b.get('cumRet', 0.0)}% |")
        md.append("")
    md += ["## 说明", "",
           "- 分档止损只替换 S6 的 -5% 固定止损：强势/弱势按卖出日 score 分档；其余卖法（涨停优先、"
           "score==1 宽度判 10:00/14:55、score==0 10:00）不变。",
           "- 临时回测脚本 `tools/tmp_state_stop_grid.py`，不改变默认 S6/一条龙/UI；"
           "成交价为 5m 收盘近似（无滑点/手续费）。",
           "- 触发平均收益为「被止损卖出的交易」的平均单笔收益（负数），该档平均收益为该档全部交易均值。"]
    try:
        with open(REPORT_PATH, "w", encoding="utf-8") as fh:
            fh.write("\n".join(md))
        log(f"\n[报告] 已写入 {REPORT_PATH}")
    except OSError as exc:
        log(f"[报告] 写入失败：{exc}")

    print("STATE_STOP_JSON " + json.dumps({
        "baseline": {f"{s}/{w}": results[(s, w)]["summary"] for (s, w) in results if (s, w) == (-5, -5)},
        "top": [{"strong": s, "weak": w, **res["summary"]} for (s, w), res in top],
        "stopLevels": stop_levels,
        "engineBaseline": base["metrics"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
