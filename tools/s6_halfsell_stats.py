#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""S6 弱势(score==0)卖出变体统计：半仓版(s6_half) / 两次全卖版(s6_half2) vs 现行 S6。

## 基准（现行 S6，sell_mode="bplus"）
涨停价优先 → -5% 止损 → score≥2 持 14:55；score==1 看 10:00 宽度（沪深300+创业板指都红→14:55，
否则 10:00 卖）；score==0 → 10:00 卖。

## 半仓版（临时 sell_mode="s6_half"，仅改 score==0）
9:30~10:00 每根 5m 收盘相对买入价 >0% → 该根收盘卖**一半**，剩余一半 10:00 卖；
若全程无 >0% → 10:00 全仓卖。涨停/止损仍全仓优先。

## 两次全卖版（临时 sell_mode="s6_half2"，仅改 score==0）
从 9:35 起每 5 分钟检查 5m 收盘相对买入价：
- 第 1 次 >0% → 卖出 50%；
- 第 2 次 >0% → 剩余 50% 全部卖出（清仓），第 3 次起无仓；
- 10:00 仍有剩余 → 全部卖出（0 次触发→10:00 全仓；1 次触发→10:00 卖剩余 50%）。
涨停/止损仍全仓优先。

## 输出
- 三档对比：总累计/回撤/盈亏比/盈利因子、每月盈亏表；
- 半仓版触发比例与触发/未触发平均收益；两次全卖版触发次数分布（0/1/2+ 次）及各组平均收益；
- 各 5 笔样例；
- 报告：`AIData/STRATEGY/_reports/S6_HALFSELL_STATS.md`（分两节：半仓版 / 两次全卖版）。

## 用法
    python tools/s6_halfsell_stats.py
    python tools/s6_halfsell_stats.py --months 12 --samples 5 --no-report
"""

from __future__ import annotations

import argparse
import datetime as dt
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
REPORT_PATH = os.path.join(REPORT_DIR, "S6_HALFSELL_STATS.md")
STRATEGY = "TPO_M5_PLUS"
MODES = (("bplus", "现行 S6"), ("s6_half", "半仓版"), ("s6_half2", "两次全卖版"))


def log(text: str) -> None:
    print(text, flush=True)


def _engine():
    spec = importlib.util.spec_from_file_location("bplus_engine", os.path.join(TOOLS, "bplus_engine.py"))
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _window(engine, months: int) -> list[str]:
    daily = engine._load_strategy(ROOT, STRATEGY)
    today = dt.datetime.now().strftime("%Y%m%d")
    all_dates = [d for d in sorted(daily) if d < today] or sorted(daily)
    latest = dt.datetime.strptime(all_dates[-1], "%Y%m%d")
    cutoff = (latest - dt.timedelta(days=months * 31)).strftime("%Y%m%d")
    return [d for d in all_dates if d >= cutoff]


def _btime(minute: int | None) -> str:
    if minute is None:
        return "-"
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _detail_half(bars, buy: float) -> dict:
    """半仓版 score==0 细节：首个 >0% 触发、10:00 价、两半收益。"""
    trigger = None
    for minute, _o, _hi, _lo, cl in bars:
        if minute < 9 * 60 + 30:
            continue
        if minute > 10 * 60:
            break
        if cl > buy:
            trigger = (minute, cl)
            break
    b10 = next((b for b in bars if b[0] == 10 * 60), None)
    if b10 is None:
        b10 = next((b for b in bars if b[0] >= 10 * 60), bars[-1])
    price10 = b10[4]
    if trigger is None:
        return {"variant": "half", "triggered": False, "triggerMinute": None, "triggerPrice": None,
                "price10": price10, "weights": [(price10, 1.0)]}
    return {"variant": "half", "triggered": True, "triggerMinute": trigger[0], "triggerPrice": trigger[1],
            "price10": price10, "weights": [(trigger[1], 0.5), (price10, 0.5)]}


def _detail_half2(bars, buy: float) -> dict:
    """两次全卖版 score==0 细节：触发列表（≤2）、10:00 价、按权重拆分的成交。"""
    triggers: list[tuple[int, float]] = []
    for minute, _o, _hi, _lo, cl in bars:
        if minute < 9 * 60 + 35:
            continue
        if minute > 10 * 60:
            break
        if cl > buy:
            triggers.append((minute, cl))
            if len(triggers) >= 2:
                break
    b10 = next((b for b in bars if b[0] == 10 * 60), None)
    if b10 is None:
        b10 = next((b for b in bars if b[0] >= 10 * 60), bars[-1])
    price10 = b10[4]
    if not triggers:
        weights = [(price10, 1.0)]
    elif len(triggers) == 1:
        weights = [(triggers[0][1], 0.5), (price10, 0.5)]
    else:
        weights = [(triggers[0][1], 0.5), (triggers[1][1], 0.5)]
    return {"variant": "half2", "triggerCount": len(triggers), "triggers": triggers,
            "price10": price10, "weights": weights}


def replay(engine, sell_mode: str, months: int = 12) -> dict:
    """按引擎 S6 口径逐日回放（取首行），返回逐笔交易与资金曲线。"""
    daily = engine._load_strategy(ROOT, STRATEGY)
    idx = engine._load_index_data(ROOT, "s6", "s6")
    dates = _window(engine, months)
    capital = engine.INIT_CAPITAL
    trades: list[dict] = []
    curve: list[tuple[str, float]] = []
    for date in dates:
        rows = daily.get(date) or []
        day_net = 0.0
        if rows:
            row = rows[0]
            code, name = row[0], (row[1] if len(row) > 1 else "")
            buy = engine._raw_buy_price(code, date)
            bars = (engine._lc5_days(code) or {}).get(date)
            score = idx["env_score"].get(date)
            width10 = idx["width10"].get(date)
            env_good = bool(idx["env_good"].get(date))
            if buy and bars:
                sp = None
                reason = ""
                if score is None:
                    sp, reason = engine._fallback_sell(buy, bars), "fallback"
                elif sell_mode == "s6_half":
                    sp, reason = engine._bplus_half_sell(bars, buy, env_good, width10, code, 2, "s6", score)
                elif sell_mode == "s6_half2":
                    sp, reason = engine._bplus_half2_sell(bars, buy, env_good, width10, code, 2, "s6", score)
                else:
                    sp, reason = engine._bplus_sell(bars, buy, env_good, width10, code, 2, "s6", score)
                if sp is not None:
                    ret = sp / buy - 1.0
                    day_net = ret
                    trade = {"date": date, "code": code, "name": name, "buy": buy, "sell": sp,
                             "ret": ret, "reason": reason, "score": score, "width10": width10}
                    if sell_mode == "s6_half" and score == 0:
                        trade.update(_detail_half(bars, buy))
                    if sell_mode == "s6_half2" and score == 0:
                        trade.update(_detail_half2(bars, buy))
                    trades.append(trade)
        capital *= (1 + day_net)
        curve.append((date, capital))
    return {"trades": trades, "curve": curve, "dates": dates}


# ---------------------------------------------------------------- 统计
def summarize(trades: list[dict], curve: list[tuple[str, float]], init: float) -> dict:
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    total = curve[-1][1] / init - 1.0 if curve else 0.0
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


def monthly_table(trades: list[dict], curve: list[tuple[str, float]], init: float) -> list[dict]:
    """每月：笔数/胜率/平均收益/当月复利/累计（按回测日序列复利）。"""
    caps: dict[str, float] = {}
    for d, cap in curve:
        caps[d[:6]] = cap
    rows = []
    prev = init
    running = 1.0
    for ym in sorted(caps):
        cap = caps[ym]
        month_ret = cap / prev - 1.0
        running *= (1 + month_ret)
        ts = [t for t in trades if t["date"][:6] == ym]
        rets = [t["ret"] for t in ts]
        rows.append({"month": ym, "count": len(ts),
                     "winRate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1) if rets else 0.0,
                     "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
                     "monthRet": round(month_ret * 100, 2),
                     "cumRet": round((running - 1) * 100, 2)})
        prev = cap
    return rows


def _avg(ts: list[dict]) -> float:
    return round(sum(t["ret"] for t in ts) / len(ts) * 100, 2) if ts else 0.0


# ---------------------------------------------------------------- 样例
def _samples_by_kind(trades: list[dict], mode: str, n: int = 5) -> list[dict]:
    """样例仅从 score==0 交易中选（两变体只改该分支）。"""
    pool = [t for t in trades if t["score"] == 0]
    if mode == "s6_half":
        trig = [t for t in pool if t.get("triggered")]
        untrig = [t for t in pool if t.get("triggered") is False]
        out = trig[-min(3, len(trig)):] + untrig[-min(2, len(untrig)):]
    else:
        groups = {0: [], 1: [], 2: []}
        for t in pool:
            groups[min(2, t.get("triggerCount", 0))].append(t)
        out = []
        for k in (0, 1, 2):
            out.extend(groups[k][-1:])
    if len(out) < n:
        out.extend([t for t in pool if t not in out])
    return out[:n]


def _fmt_half(t: dict) -> str:
    if t["score"] != 0:
        return (f"{t['date']} {t['code']} {t['name']} | 买入 {t['buy']:.2f} | score={t['score']} "
                f"（非 score==0，与 S6 相同）| 卖出 {t['sell']:.2f} | 收益 {t['ret'] * 100:+.2f}%")
    if t["triggered"]:
        return (f"{t['date']} {t['code']} {t['name']} | 买入 {t['buy']:.2f} | 触发 {_btime(t['triggerMinute'])} "
                f"价 {t['triggerPrice']:.2f}（50%）+ 10:00 价 {t['price10']:.2f}（50%）| "
                f"总收益 {t['ret'] * 100:+.2f}%")
    return (f"{t['date']} {t['code']} {t['name']} | 买入 {t['buy']:.2f} | 9:30–10:00 未触发 | "
            f"10:00 全仓价 {t['price10']:.2f} | 收益 {t['ret'] * 100:+.2f}%")


def _fmt_half2(t: dict) -> str:
    if t["score"] != 0:
        return (f"{t['date']} {t['code']} {t['name']} | 买入 {t['buy']:.2f} | score={t['score']} "
                f"（非 score==0，与 S6 相同）| 卖出 {t['sell']:.2f} | 收益 {t['ret'] * 100:+.2f}%")
    trigs = t.get("triggers") or []
    parts = []
    for (minute, price), (w_price, w) in zip(trigs, t["weights"]):
        parts.append(f"{_btime(minute)}@{price:.2f}({w * 100:.0f}%)")
    if not trigs:
        parts.append(f"10:00@{t['price10']:.2f}(100%)")
    elif len(trigs) == 1:
        parts.append(f"10:00@{t['price10']:.2f}(50%)")
    return (f"{t['date']} {t['code']} {t['name']} | 买入 {t['buy']:.2f} | 触发 {len(trigs)} 次："
            f"{' + '.join(parts)} | 总收益 {t['ret'] * 100:+.2f}%")


# ---------------------------------------------------------------- 报告
def build(months: int = 12, samples_n: int = 5, write: bool = True) -> dict:
    engine = _engine()
    replays: dict[str, dict] = {}
    engine_metrics: dict[str, dict] = {}
    for mode, _label in MODES:
        log(f"[回测] {STRATEGY} sell_mode={mode} ...")
        try:
            res = engine.run_bplus(ROOT, STRATEGY, months=months, refresh=True,
                                   sell_mode=mode, env_mode="s6", width_mode="s6")
            engine_metrics[mode] = res.get("metrics", {})
        except Exception as exc:
            engine_metrics[mode] = {"error": f"{type(exc).__name__}: {exc}"}
        replays[mode] = replay(engine, mode, months=months)

    summaries = {}
    month_tables = {}
    for mode, _label in MODES:
        summaries[mode] = summarize(replays[mode]["trades"], replays[mode]["curve"], engine.INIT_CAPITAL)
        month_tables[mode] = monthly_table(replays[mode]["trades"], replays[mode]["curve"], engine.INIT_CAPITAL)

    base_zero = [t for t in replays["bplus"]["trades"] if t["score"] == 0]
    half_zero = [t for t in replays["s6_half"]["trades"] if t["score"] == 0]
    half2_zero = [t for t in replays["s6_half2"]["trades"] if t["score"] == 0]
    half_trig = [t for t in half_zero if t.get("triggered")]
    half2_groups = {0: [], 1: [], 2: []}
    for t in half2_zero:
        half2_groups[min(2, t.get("triggerCount", 0))].append(t)

    half_stats = {
        "zeroCount": len(half_zero), "triggeredCount": len(half_trig),
        "triggerRatio": round(len(half_trig) / len(half_zero) * 100, 1) if half_zero else 0.0,
        "triggeredAvg": _avg(half_trig), "untriggeredAvg": _avg([t for t in half_zero if not t.get("triggered")]),
        "zeroAvgVariant": _avg(half_zero), "zeroAvgS6": _avg(base_zero), "zeroCountS6": len(base_zero),
    }
    half2_stats = {
        "zeroCount": len(half2_zero), "zeroAvgS6": _avg(base_zero), "zeroCountS6": len(base_zero),
        "groups": {k: {"count": len(v), "avgRet": _avg(v)} for k, v in half2_groups.items()},
    }

    # ---- 控制台 ----
    dates = replays["bplus"]["dates"]
    log("")
    log(f"=== {STRATEGY} 三档对比（{months} 个月，{dates[0] if dates else '-'} ~ {dates[-1] if dates else '-'}）===")
    log(f"{'策略':<14}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
    for mode, label in MODES:
        s = summaries[mode]
        log(f"{label:<14}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
            f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}")
    for mode, label in MODES:
        m = engine_metrics.get(mode) or {}
        if m:
            log(f"  （引擎校验 {mode}: totalReturn={m.get('totalReturn')} count={m.get('count')} "
                f"win={m.get('win')} drawdown={m.get('drawdown')}）")
    log("")
    log("=== 每月复利对比（%） ===")
    log(f"{'月份':<8}{'S6笔数':>7}{'S6复利':>9}{'半仓复利':>9}{'两次复利':>9}{'S6累计':>10}{'半仓累计':>10}{'两次累计':>10}")
    base_map = {r["month"]: r for r in month_tables["bplus"]}
    half_map = {r["month"]: r for r in month_tables["s6_half"]}
    half2_map = {r["month"]: r for r in month_tables["s6_half2"]}
    for ym in sorted(set(base_map) | set(half_map) | set(half2_map)):
        b = base_map.get(ym) or {"count": 0, "monthRet": 0.0, "cumRet": 0.0}
        h = half_map.get(ym) or {"monthRet": 0.0, "cumRet": 0.0}
        h2 = half2_map.get(ym) or {"monthRet": 0.0, "cumRet": 0.0}
        log(f"{ym:<8}{b['count']:>7}{b['monthRet']:>9}{h['monthRet']:>9}{h2['monthRet']:>9}"
            f"{b['cumRet']:>10}{h['cumRet']:>10}{h2['cumRet']:>10}")
    log("")
    log("=== 半仓版 score==0 ===")
    log(f"交易 {half_stats['zeroCount']} 笔（S6 {half_stats['zeroCountS6']} 笔）；触发半仓 "
        f"{half_stats['triggeredCount']} 笔（{half_stats['triggerRatio']}%）；触发平均 "
        f"{half_stats['triggeredAvg']}% vs 未触发 {half_stats['untriggeredAvg']}%；"
        f"变体 score==0 平均 {half_stats['zeroAvgVariant']}%（S6 {half_stats['zeroAvgS6']}%）")
    log("=== 两次全卖版 score==0 触发次数分布 ===")
    for k, label in ((0, "0 次（10:00 全仓）"), (1, "1 次（50%+10:00 卖 50%）"), (2, "2+ 次（50%+50% 清仓）")):
        g = half2_stats["groups"][k]
        log(f"  {label}: {g['count']} 笔，平均 {g['avgRet']}%")
    log(f"  变体 score==0 平均 {_avg(half2_zero)}%（S6 {half2_stats['zeroAvgS6']}%）")

    half_samples = _samples_by_kind(replays["s6_half"]["trades"], "s6_half", samples_n)
    half2_samples = _samples_by_kind(replays["s6_half2"]["trades"], "s6_half2", samples_n)
    log("")
    log("=== 半仓版样例 ===")
    for t in half_samples:
        log("  " + _fmt_half(t))
    log("=== 两次全卖版样例 ===")
    for t in half2_samples:
        log("  " + _fmt_half2(t))

    # ---- markdown ----
    md = ["# S6 弱势(score==0)卖出变体对比：半仓版 / 两次全卖版", ""]
    md.append(f"- 生成时间：{dt.datetime.now().isoformat(timespec='seconds')}")
    md.append(f"- 标的：`AIData/STRATEGY/{STRATEGY}`（TPO_M5+）；回测 {months} 个月；"
              f"数据 {dates[0] if dates else '-'} ~ {dates[-1] if dates else '-'}")
    md.append("- 基准（S6）：涨停价优先 → -5% 止损 → score≥2 持 14:55；score==1 看 10:00 宽度"
              "（沪深300+创业板指都红→14:55，否则 10:00）；score==0 → 10:00 卖。")
    md.append("- 半仓版（`s6_half`）：9:30~10:00 每根 5m 收盘 >买入价 → 该根收盘卖一半，另一半 10:00 卖；"
              "全程未触发 → 10:00 全仓卖。")
    md.append("- 两次全卖版（`s6_half2`）：从 9:35 起每根 5m 收盘 >买入价触发卖出，"
              "第 1 次卖 50%、第 2 次卖剩余 50%（清仓）；10:00 仍有剩余则全部卖出。")
    md.append("- 两变体均仅改 score==0 分支；涨停/-5% 止损仍全仓优先；默认 S6/一条龙/UI 不受影响。")

    md += ["", "## 总对比", "",
           "| 策略 | 累计 | 笔数 | 胜率 | 平均收益 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 最大回撤 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for mode, label in MODES:
        s = summaries[mode]
        md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['avgWin']}% | {s['avgLoss']}% | {s['plRatio']} | {s['profitFactor']} | {s['drawdown']}% |")

    # 半仓版节
    md += ["", "## 一、半仓版（s6_half：首次触发卖 50%，剩余 50% 于 10:00 卖）", "",
           "### 汇总 vs S6", "",
           "| 策略 | 累计 | 笔数 | 胜率 | 平均收益 | 盈亏比 | 盈利因子 | 最大回撤 |",
           "|---|---|---|---|---|---|---|---|"]
    for mode in ("bplus", "s6_half"):
        s = summaries[mode]
        label = "现行 S6" if mode == "bplus" else "半仓版"
        md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['plRatio']} | {s['profitFactor']} | {s['drawdown']}% |")
    md += ["", "### 每月盈亏对比（半仓版）", "",
           "| 月份 | S6 笔数 | S6 平均 | S6 当月复利 | S6 累计 | 半仓 笔数 | 半仓 平均 | 半仓 当月复利 | 半仓 累计 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for ym in sorted(set(base_map) | set(half_map)):
        b = base_map.get(ym) or {"count": 0, "avgRet": 0.0, "monthRet": 0.0, "cumRet": 0.0}
        h = half_map.get(ym) or {"count": 0, "avgRet": 0.0, "monthRet": 0.0, "cumRet": 0.0}
        md.append(f"| {ym} | {b['count']} | {b['avgRet']}% | {b['monthRet']}% | {b['cumRet']}% | "
                  f"{h['count']} | {h['avgRet']}% | {h['monthRet']}% | {h['cumRet']}% |")
    md += ["", "### 半仓触发统计", "",
           f"- 变体 score==0 交易：{half_stats['zeroCount']} 笔（S6 同条件 {half_stats['zeroCountS6']} 笔）",
           f"- 触发半仓：**{half_stats['triggeredCount']} 笔（{half_stats['triggerRatio']}%）**",
           f"- 平均收益：触发 **{half_stats['triggeredAvg']}%** vs 未触发 **{half_stats['untriggeredAvg']}%**",
           f"- 对照：变体 score==0 平均 {half_stats['zeroAvgVariant']}%，S6 score==0 平均 {half_stats['zeroAvgS6']}%",
           "", "### 半仓版样例（5 笔）", "",
           "| 日期 | 代码 | 名称 | 买入价 | 触发 | 触发价 | 10:00 价 | 收益 |", "|---|---|---|---|---|---|---|---|"]
    for t in half_samples:
        if t["score"] != 0:
            md.append(f"| {t['date']} | {t['code']} | {t['name']} | {t['buy']:.2f} | 非 score==0 | - | - | "
                      f"{t['ret'] * 100:+.2f}% |")
        else:
            trig = _btime(t.get("triggerMinute")) if t.get("triggered") else "未触发"
            trig_price = f"{t['triggerPrice']:.2f}" if t.get("triggered") else "-"
            md.append(f"| {t['date']} | {t['code']} | {t['name']} | {t['buy']:.2f} | {trig} | {trig_price} | "
                      f"{t['price10']:.2f} | {t['ret'] * 100:+.2f}% |")

    # 两次全卖版节
    md += ["", "## 二、两次全卖版（s6_half2：每次触发卖剩余 50%，两次清仓；10:00 兜底）", "",
           "### 汇总 vs S6", "",
           "| 策略 | 累计 | 笔数 | 胜率 | 平均收益 | 盈亏比 | 盈利因子 | 最大回撤 |",
           "|---|---|---|---|---|---|---|---|"]
    for mode in ("bplus", "s6_half2"):
        s = summaries[mode]
        label = "现行 S6" if mode == "bplus" else "两次全卖版"
        md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['plRatio']} | {s['profitFactor']} | {s['drawdown']}% |")
    md += ["", "### 每月盈亏对比（两次全卖版）", "",
           "| 月份 | S6 笔数 | S6 平均 | S6 当月复利 | S6 累计 | 两次 笔数 | 两次 平均 | 两次 当月复利 | 两次 累计 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for ym in sorted(set(base_map) | set(half2_map)):
        b = base_map.get(ym) or {"count": 0, "avgRet": 0.0, "monthRet": 0.0, "cumRet": 0.0}
        h = half2_map.get(ym) or {"count": 0, "avgRet": 0.0, "monthRet": 0.0, "cumRet": 0.0}
        md.append(f"| {ym} | {b['count']} | {b['avgRet']}% | {b['monthRet']}% | {b['cumRet']}% | "
                  f"{h['count']} | {h['avgRet']}% | {h['monthRet']}% | {h['cumRet']}% |")
    md += ["", "### 触发次数分布（score==0）", ""]
    md.append(f"- 变体 score==0 交易：{half2_stats['zeroCount']} 笔（S6 同条件 {half2_stats['zeroCountS6']} 笔）")
    for k, label in ((0, "0 次触发（10:00 全仓卖）"), (1, "1 次触发（50% 触发价 + 50% 10:00 价）"),
                     (2, "2+ 次触发（50% + 50% 清仓）")):
        g = half2_stats["groups"][k]
        md.append(f"- {label}：**{g['count']} 笔**，平均收益 **{g['avgRet']}%**")
    md.append(f"- 对照：变体 score==0 平均 {_avg(half2_zero)}%，S6 score==0 平均 {half2_stats['zeroAvgS6']}%")
    md += ["", "### 两次全卖版样例（5 笔）", "",
           "| 日期 | 代码 | 名称 | 买入价 | 触发次数 | 成交明细 | 收益 |", "|---|---|---|---|---|---|---|"]
    for t in half2_samples:
        if t["score"] != 0:
            md.append(f"| {t['date']} | {t['code']} | {t['name']} | {t['buy']:.2f} | 非 score==0 | "
                      f"卖出 {t['sell']:.2f} | {t['ret'] * 100:+.2f}% |")
        else:
            trigs = t.get("triggers") or []
            parts = [f"{_btime(m)}@{p:.2f}(50%)" for m, p in trigs]
            if len(trigs) == 0:
                parts = [f"10:00@{t['price10']:.2f}(100%)"]
            elif len(trigs) == 1:
                parts.append(f"10:00@{t['price10']:.2f}(50%)")
            md.append(f"| {t['date']} | {t['code']} | {t['name']} | {t['buy']:.2f} | {len(trigs)} | "
                      f"{' + '.join(parts)} | {t['ret'] * 100:+.2f}% |")
    md += ["", "## 说明", "",
           "- 两变体均为 `bplus_engine` 临时 sell_mode（`s6_half` / `s6_half2`），默认仍为 `bplus`，"
           "不影响一条龙/UI；独立缓存文件（…_s6_half_s6_s6.json / …_s6_half2_s6_s6.json）。",
           "- 成交价按 5m 收盘近似（无滑点/手续费）；两次全卖版权重：第1次 50%、第2次剩余 50%（清仓）、"
           "10:00 兜底卖剩余。",
           "- 涨停价/-5% 止损触发时仍全仓卖出，半仓逻辑只作用于 score==0 且未触发涨停/止损的交易。"]
    if write:
        os.makedirs(REPORT_DIR, exist_ok=True)
        try:
            with open(REPORT_PATH, "w", encoding="utf-8") as fh:
                fh.write("\n".join(md))
            log(f"[报告] 已写入 {REPORT_PATH}")
        except OSError as exc:
            log(f"[报告] 写入失败：{exc}")
    return {"summaries": summaries, "monthTables": month_tables, "half": half_stats,
            "half2": half2_stats, "engineMetrics": engine_metrics, "report": REPORT_PATH,
            "samples": {"half": half_samples, "half2": half2_samples}}


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="S6 弱势半仓/两次全卖变体统计")
    parser.add_argument("--months", type=int, default=12)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--no-report", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = build(months=args.months, samples_n=args.samples, write=not args.no_report)
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    print("S6_HALFSELL_JSON " + json.dumps(
        {"ok": True, "summaries": result["summaries"], "half": result["half"],
         "half2": result["half2"], "report": result["report"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
