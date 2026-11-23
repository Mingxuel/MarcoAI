#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""临时回测（内存，不写任何 AIData/STRATEGY 目录）：
TPO_M5 去掉「预测MA5」条件 + 可选加 TPO_M5+ 同款 3% 反抽过滤。

选股（与 GENERATE_STRATEGY_TPO 一致，ma5_predict=False）：
  T-3 首板放量涨停(is_top=1, is_volume_up=1, lian_ban=1)
  T-2 放量上涨未涨停(is_up=1, is_volume_up=1, is_top=0)
  T-1 缩量(is_volume_down=1) + 涨跌幅≤3% + close>ma5
  市值 = T-2 收盘 × 流通股本 ∈ [200亿, 1300亿]（含边界）
  按市值倒序取第一只（ma5_predict=False 即不过滤预测MA5）
过滤：买入日 T-1 的**原始日线**（vipdoc lday）(close-low)/low ≥ 3% → 当日空仓（同 TPO_M5+）。
卖出：bplus_engine S6（sell_mode=bplus, env/width=s6）。
输出：每月收益、汇总指标，与 TPO_M5 / TPO_M5+ / 去预测不过滤 对比。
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
REPORT_MD = os.path.join(ROOT, ".tools", "debug", "nopred_ma5_backtest.md")
MARKET_MIN = 2e10
MARKET_MAX = 1.3e11
REBOUND_MAX = 0.03

from AICode.MarcoAPI.Update.SZ2001D import _PARSE_DATA_1D  # noqa: E402
from AICode.MarcoAPI.Update.StockCodes import STOCK_CODES_ALL  # noqa: E402


def log(t: str) -> None:
    print(t, flush=True)


def _engine():
    spec = importlib.util.spec_from_file_location("bplus_engine", os.path.join(TOOLS, "bplus_engine.py"))
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _trading_dates() -> list[str]:
    return sorted(line.strip() for line in open(os.path.join(AIDATA, "TRADING_DATES"), encoding="utf-8")
                  if len(line.strip()) == 8 and line.strip().isdigit())


def _load_1d(code: str) -> dict[str, object]:
    path = os.path.join(AIDATA, "1D", code)
    recs: dict[str, object] = {}
    if not os.path.exists(path):
        return recs
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            parts = line.strip().split("|")
            if len(parts) > 24:
                try:
                    recs[parts[0]] = _PARSE_DATA_1D(parts)
                except (TypeError, ValueError):
                    continue
    return recs


def _codes() -> list[tuple[str, str, float]]:
    out = []
    for line in STOCK_CODES_ALL():
        p = line.split("|")
        if len(p) < 3:
            continue
        try:
            fs = float(p[2])
        except (TypeError, ValueError):
            continue
        out.append((p[0].strip(), p[1].strip(), fs))
    return out


# ---------------------------------------------------------------- 选股（ma5_predict=False）
def build_picks(dates: list[str], win_dates: list[str]) -> dict[str, dict]:
    """返回 {T-0 日期: {"code","name","market"}}（每日市值最大的一只，无预测MA5/无过滤）。"""
    pos = {d: i for i, d in enumerate(dates)}
    picks: dict[str, dict] = {}
    stocks = _codes()
    for k, (code, name, fs) in enumerate(stocks, 1):
        if fs <= 0:
            continue
        recs = _load_1d(code)
        if not recs:
            continue
        for d in win_dates:
            i = pos[d]
            if i < 3:
                continue
            r1 = recs.get(dates[i - 1])
            r2 = recs.get(dates[i - 2])
            r3 = recs.get(dates[i - 3])
            if r1 is None or r2 is None or r3 is None:
                continue
            if r3.is_top != 1 or r3.is_volume_up != 1 or r3.lian_ban != 1:
                continue
            if r2.is_up != 1 or r2.is_volume_up != 1 or r2.is_top != 0:
                continue
            if r1.ratio > 3.0 or r1.is_volume_down != 1 or r1.close <= r1.ma5:
                continue
            mv = fs * r2.close
            if mv < MARKET_MIN or mv > MARKET_MAX:
                continue
            cur = picks.get(d)
            if cur is None or mv > cur["market"]:
                picks[d] = {"code": code, "name": name, "market": mv}
        if k % 800 == 0:
            log(f"[选股] 已处理 {k}/{len(stocks)} ...")
    return picks


# ---------------------------------------------------------------- S6 卖出
def sell_s6(engine, code: str, date: str) -> tuple[float, float, str] | None:
    """返回 (buy, sell, reason)。"""
    buy = engine._raw_buy_price(code, date)
    bars = (engine._lc5_days(code) or {}).get(date)
    if not buy or not bars:
        return None
    idx = _INDEX_CACHE
    score = idx["env_score"].get(date)
    width10 = idx["width10"].get(date)
    env_good = bool(idx["env_good"].get(date))
    if score is None:
        sp, reason = engine._fallback_sell(buy, bars), "fallback"
    else:
        sp, reason = engine._bplus_sell(bars, buy, env_good, width10, code, 2, "s6", score)
    if sp is None:
        return None
    return buy, sp, reason


_INDEX_CACHE = {}


def build_trades(engine, picks: dict[str, dict], with_filter: bool) -> list[dict]:
    trades = []
    for date in sorted(picks):
        p = picks[date]
        code = p["code"]
        if with_filter:
            buy_date = _BUY_DATE.get(date)
            bar = engine._lday_bars(code).get(buy_date) if buy_date else None
            if bar:
                _op, _hi, lo, cl = bar
                rebound = (cl - lo) / lo if lo > 0 else 0.0
                if rebound >= REBOUND_MAX:
                    continue
        got = sell_s6(engine, code, date)
        if got is None:
            continue
        buy, sp, reason = got
        trades.append({"date": date, "code": code, "name": p["name"], "buy": buy, "sell": sp,
                       "ret": sp / buy - 1.0, "reason": reason})
    return trades


# ---------------------------------------------------------------- 策略回放（对照）
def replay_strategy(engine, strategy: str, dates: list[str]) -> list[dict]:
    daily = engine._load_strategy(ROOT, strategy)
    trades = []
    for date in dates:
        rows = daily.get(date) or []
        if not rows:
            continue
        row = rows[0]
        got = sell_s6(engine, row[0], date)
        if got is None:
            continue
        buy, sp, reason = got
        trades.append({"date": date, "code": row[0], "name": row[1] if len(row) > 1 else "",
                       "buy": buy, "sell": sp, "ret": sp / buy - 1.0, "reason": reason})
    return trades


# ---------------------------------------------------------------- 统计
def curve_and_months(trades: list[dict], dates: list[str]) -> tuple[list[tuple[str, float]], list[dict]]:
    """资金曲线（全部窗口交易日，单票；无成交日平盘）+ 每月汇总。"""
    by_date = {t["date"]: t["ret"] for t in trades}
    capital = 1.0
    curve = []
    for d in dates:
        r = by_date.get(d)
        if r is not None:
            capital *= (1 + r)
        curve.append((d, capital))
    months = sorted({d[:6] for d in dates})
    month_rows = []
    prev = 1.0
    for ym in months:
        end = [c for d, c in curve if d[:6] == ym]
        if not end:
            continue
        cap = end[-1]
        mret = cap / prev - 1.0
        ts = [t for t in trades if t["date"][:6] == ym]
        rets = [t["ret"] for t in ts]
        month_rows.append({"month": ym, "count": len(ts),
                           "winRate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1) if rets else 0.0,
                           "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
                           "monthRet": round(mret * 100, 2),
                           "cumRet": round((cap - 1) * 100, 2)})
        prev = cap
    return curve, month_rows


def summarize(trades: list[dict], curve: list[tuple[str, float]]) -> dict:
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


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    global _INDEX_CACHE, _BUY_DATE
    engine = _engine()
    dates = _trading_dates()
    base = engine.run_bplus(ROOT, "TPO_M5", months=12, refresh=False)
    base2 = engine.run_bplus(ROOT, "TPO_M5_PLUS", months=12, refresh=False)
    date_from = str(base.get("dateFrom") or "").replace("-", "")
    date_to = str(base.get("dateTo") or "").replace("-", "")
    win_dates = [d for d in dates if date_from <= d <= date_to]
    log(f"[窗口] {date_from} ~ {date_to}（{len(win_dates)} 个交易日，与引擎 12 个月窗口一致）")
    _INDEX_CACHE = engine._load_index_data(ROOT, "s6", "s6")
    _BUY_DATE = {d: dates[dates.index(d) - 1] for d in win_dates if dates.index(d) > 0}

    log("[选股] 生成「去预测MA5」每日首选（市值最大）...")
    picks = build_picks(dates, win_dates)
    log(f"[选股] 有信号日 {len(picks)} 天（TPO_M5 含预测MA5：{base['metrics'].get('count')} 天）")

    variant_nofilter = build_trades(engine, picks, with_filter=False)
    variant_filter = build_trades(engine, picks, with_filter=True)
    tpo_m5 = replay_strategy(engine, "TPO_M5", win_dates)
    tpo_m5_plus = replay_strategy(engine, "TPO_M5_PLUS", win_dates)
    log(f"[回测] 去预测不过滤 {len(variant_nofilter)} 笔；去预测+3%过滤 {len(variant_filter)} 笔；"
        f"TPO_M5 {len(tpo_m5)} 笔；TPO_M5+ {len(tpo_m5_plus)} 笔")

    strategies = {
        "TPO_M5": tpo_m5,
        "TPO_M5+": tpo_m5_plus,
        "去预测不过滤": variant_nofilter,
        "去预测+3%过滤": variant_filter,
    }
    results = {}
    for name, trades in strategies.items():
        curve, months = curve_and_months(trades, win_dates)
        results[name] = {"trades": trades, "curve": curve, "months": months,
                         "summary": summarize(trades, curve)}
    # 引擎口径校验
    log("")
    log("（引擎校验：TPO_M5 total=%.1f%% count=%s；重放 total=%.2f%%）" % (
        base["metrics"].get("totalReturn", 0), base["metrics"].get("count"),
        results["TPO_M5"]["summary"]["cumRet"]))
    log("（引擎校验：TPO_M5+ total=%.1f%% count=%s；重放 total=%.2f%%）" % (
        base2["metrics"].get("totalReturn", 0), base2["metrics"].get("count"),
        results["TPO_M5+"]["summary"]["cumRet"]))

    # 每月收益（本变体）
    log("")
    log("=== 每月收益 · 本变体（TPO_M5 去预测MA5 + 3%反抽过滤）===")
    log(f"{'月份':<8}{'笔数':>6}{'胜率%':>8}{'平均收益%':>10}{'当月复利%':>11}{'累计%':>10}")
    for row in results["去预测+3%过滤"]["months"]:
        log(f"{row['month']:<8}{row['count']:>6}{row['winRate']:>8}{row['avgRet']:>10}"
            f"{row['monthRet']:>11}{row['cumRet']:>10}")

    # 汇总对比
    log("")
    log("=== 汇总对比（12 个月，同一窗口）===")
    log(f"{'策略':<18}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
    for name in ("TPO_M5", "TPO_M5+", "去预测不过滤", "去预测+3%过滤"):
        s = results[name]["summary"]
        log(f"{name:<18}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
            f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}")

    # 每月笔数 / 当月复利对比
    log("")
    log("=== 每月笔数 / 当月复利（%）对比 ===")
    log(f"{'月份':<8}{'M5笔':>6}{'M5复利':>9}{'M5+笔':>7}{'M5+复利':>10}{'去预笔':>8}{'去预复利':>10}{'本变笔':>8}{'本变复利':>10}")
    month_maps = {k: {r["month"]: r for r in v["months"]} for k, v in results.items()}
    all_months = sorted(set().union(*[set(m) for m in month_maps.values()]))
    for ym in all_months:
        a = month_maps["TPO_M5"].get(ym, {})
        b = month_maps["TPO_M5+"].get(ym, {})
        c = month_maps["去预测不过滤"].get(ym, {})
        e = month_maps["去预测+3%过滤"].get(ym, {})
        log(f"{ym:<8}{a.get('count', 0):>6}{a.get('monthRet', 0.0):>9}{b.get('count', 0):>7}"
            f"{b.get('monthRet', 0.0):>10}{c.get('count', 0):>8}{c.get('monthRet', 0.0):>10}"
            f"{e.get('count', 0):>8}{e.get('monthRet', 0.0):>10}")

    # 说明笔数差异
    log("")
    log("=== 笔数差异说明 ===")
    log(f"· TPO_M5（含预测MA5、无过滤）：{len(tpo_m5)} 笔（{base['metrics'].get('count')} 个策略日）")
    log(f"· 去预测MA5 不过滤：信号日 {len(picks)} 天 / 成交 {len(variant_nofilter)} 笔 → 去掉预测MA5 后候选日 "
        f"+{len(picks) - int(base['metrics'].get('count') or 0)} 天（同一日取市值最大一只）")
    skipped = len(picks) - len(variant_filter)
    log(f"· 去预测+3%过滤：{len(variant_filter)} 笔 → 过滤掉 {skipped} 个信号日"
        f"（买入日 T-1 原始日线 (收-低)/低 ≥ 3%，整日空仓）")
    log(f"· TPO_M5+（含预测MA5+过滤）：{len(tpo_m5_plus)} 笔，为对照")

    # 写 md 证据
    os.makedirs(os.path.dirname(REPORT_MD), exist_ok=True)
    md = ["# 临时回测：TPO_M5 去预测MA5 + 3%反抽过滤（内存，不写策略目录）", "",
          f"- 窗口：{date_from} ~ {date_to}（与引擎 12 个月窗口一致）",
          "- 卖出：bplus_engine S6（sell_mode=bplus，env/width=s6）", "",
          "## 每月收益 · 本变体", "",
          "| 月份 | 笔数 | 胜率 | 平均收益 | 当月复利 | 累计 |", "|---|---|---|---|---|---|"]
    for row in results["去预测+3%过滤"]["months"]:
        md.append(f"| {row['month']} | {row['count']} | {row['winRate']}% | {row['avgRet']}% | "
                  f"{row['monthRet']}% | {row['cumRet']}% |")
    md += ["", "## 汇总对比", "",
           "| 策略 | 累计 | 笔数 | 胜率 | 平均收益 | 最大回撤 | 盈亏比 | 盈利因子 |",
           "|---|---|---|---|---|---|---|---|"]
    for name in ("TPO_M5", "TPO_M5+", "去预测不过滤", "去预测+3%过滤"):
        s = results[name]["summary"]
        md.append(f"| {name} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['drawdown']}% | {s['plRatio']} | {s['profitFactor']} |")
    md += ["", "## 每月笔数/复利对比", "",
           "| 月份 | M5笔 | M5复利 | M5+笔 | M5+复利 | 去预笔 | 去预复利 | 本变笔 | 本变复利 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for ym in all_months:
        a = month_maps["TPO_M5"].get(ym, {})
        b = month_maps["TPO_M5+"].get(ym, {})
        c = month_maps["去预测不过滤"].get(ym, {})
        e = month_maps["去预测+3%过滤"].get(ym, {})
        md.append(f"| {ym} | {a.get('count', 0)} | {a.get('monthRet', 0.0)}% | {b.get('count', 0)} | "
                  f"{b.get('monthRet', 0.0)}% | {c.get('count', 0)} | {c.get('monthRet', 0.0)}% | "
                  f"{e.get('count', 0)} | {e.get('monthRet', 0.0)}% |")
    md += ["", "## 笔数差异", "",
           f"- TPO_M5（预测MA5、无过滤）：{len(tpo_m5)} 笔（{base['metrics'].get('count')} 个策略日）",
           f"- 去预测不过滤：信号日 {len(picks)} 天 / 成交 {len(variant_nofilter)} 笔",
           f"- 去预测+3%过滤：{len(variant_filter)} 笔（过滤 {skipped} 个信号日）",
           f"- TPO_M5+（预测MA5+过滤）：{len(tpo_m5_plus)} 笔"]
    with open(REPORT_MD, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))
    log("")
    log(f"[报告] 证据文件：{REPORT_MD}")
    print("NOPRED_JSON " + json.dumps(
        {name: results[name]["summary"] for name in results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
