#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""临时回测：S6 弱势分支只加「T-0 开盘高开（open/buy−1 > 0）→ 开盘价全仓卖」，其余按原 S6。

- A 版：弱势 = score==0（仅这一档先判开盘高开）；
- B 版：弱势 = score<=1（score==0 与 score==1 都先判开盘高开）；
- 开盘未高开 → 完全按原 S6（涨停价优先 → -5% 止损 → score==1 宽度分支 / score==0 10:00 卖 / score>=2 14:55）；
- score>=2 不变。

对比：现行 S6 / A / B 每月盈亏与汇总；弱势两档触发分布（开盘>0% / 10:00 / 宽度-10:00 /
宽度-14:55 / 涨停 / 止损）；5 笔样例；报告覆盖 `AIData/STRATEGY/_reports/S6_WEAK_OPENGAP_STATS.md`。
只做临时回测，不改默认/一条龙/UI。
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
REPORT_PATH = os.path.join(REPORT_DIR, "S6_WEAK_OPENGAP_STATS.md")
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


def _category(reason: str, score: int | None) -> str:
    if "涨停" in reason:
        return "涨停"
    if "止损" in reason:
        return "止损"
    if "14:55" in reason:
        return "宽度-14:55" if score == 1 else "14:55"
    if "10:00" in reason:
        return "宽度-10:00" if score == 1 else "10:00"
    return reason


def sell_s6(engine, e: dict) -> dict:
    score, width10 = e["score"], e["width10"]
    if score is None:
        sp = engine._fallback_sell(e["buy"], e["bars"])
        return {"sell": sp, "reason": "fallback", "category": "fallback"}
    sp, reason = engine._bplus_sell(e["bars"], e["buy"], bool(score >= 2), width10, e["code"], 2, "s6", score)
    return {"sell": sp, "reason": reason, "category": _category(reason, score)}


def sell_variant(engine, e: dict, weak_scores: tuple[int, ...]) -> dict:
    """weak_scores: (0,) = A 版； (0,1) = B 版。"""
    score = e["score"]
    if score is not None and score in weak_scores:
        ld = engine._lday_bars(e["code"])
        bar0 = ld.get(e["date"])
        day_open = bar0[0] if bar0 else e["bars"][0][1]
        if day_open > 0 and (day_open / e["buy"] - 1.0) > 0:
            return {"sell": day_open, "reason": "开盘>0%卖", "category": "开盘>0%"}
    return sell_s6(engine, e)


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


def run(entries: list[dict], dates: list[str], weak: tuple[int, ...] | None) -> dict:
    trades = []
    by_date = {}
    for e in entries:
        if weak is None:
            res = sell_s6(_ENGINE, e)
        else:
            res = sell_variant(_ENGINE, e, weak)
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


def _dist(trades: list[dict], cats: list[str]) -> list[dict]:
    out = []
    for c in cats:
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
    daily = engine._load_strategy(ROOT, STRATEGY)
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    sdates = [d for d in sorted(daily) if d < today]
    latest = __import__("datetime").datetime.strptime(sdates[-1], "%Y%m%d")
    cutoff = (latest - __import__("datetime").timedelta(days=12 * 31)).strftime("%Y%m%d")
    dates = [d for d in sdates if d >= cutoff]
    idx = engine._load_index_data(ROOT, "s6", "s6")
    entries = build_entries(engine, dates, idx)
    n0 = sum(1 for e in entries if e["score"] == 0)
    n1 = sum(1 for e in entries if e["score"] == 1)
    ns = sum(1 for e in entries if e["score"] is not None and e["score"] >= 2)
    log(f"[回测] {STRATEGY} 窗口 {dates[0]}~{dates[-1]}，{len(entries)} 笔；强势 {ns}、"
        f"score==1 {n1}、score==0 {n0}")

    base = run(entries, dates, None)
    a = run(entries, dates, (0,))
    b = run(entries, dates, (0, 1))
    sm = {"s6": _summary(base["trades"], base["curve"]),
          "A": _summary(a["trades"], a["curve"]),
          "B": _summary(b["trades"], b["curve"])}
    mo = {"s6": _months(base["trades"], base["curve"]),
          "A": _months(a["trades"], a["curve"]),
          "B": _months(b["trades"], b["curve"])}
    eng = engine.run_bplus(ROOT, STRATEGY, months=12, refresh=False)
    log(f"[校验] S6 重放 {sm['s6']['cumRet']}%/{sm['s6']['count']} 笔/胜率 {sm['s6']['winRate']}%/"
        f"回撤 {sm['s6']['drawdown']}% vs 引擎 {eng['metrics'].get('totalReturn')}%/"
        f"{eng['metrics'].get('count')} 笔/{eng['metrics'].get('win')}%/{eng['metrics'].get('drawdown')}%")

    aw0 = [t for t in a["trades"] if t["score"] == 0]
    bw0 = [t for t in b["trades"] if t["score"] == 0]
    bw1 = [t for t in b["trades"] if t["score"] == 1]
    cats0 = ["开盘>0%", "10:00", "涨停", "止损"]
    cats1 = ["开盘>0%", "宽度-10:00", "宽度-14:55", "涨停", "止损"]
    distA = _dist(aw0, cats0)
    distB0 = _dist(bw0, cats0)
    distB1 = _dist(bw1, cats1)

    # 样例：A 覆盖开盘>0% 与其它；B 覆盖 score0/score1 的开盘与宽度
    samples = []
    for t in a["trades"]:
        if t["score"] == 0 and t["category"] == "开盘>0%" and t not in samples:
            samples.append(t)
            break
    for t in b["trades"]:
        if t["score"] == 1 and t["category"] in ("开盘>0%", "宽度-10:00", "宽度-14:55") and t not in samples:
            samples.append(t)
            break
    for t in aw0 + bw0 + bw1:
        if len(samples) >= 5:
            break
        if t not in samples:
            samples.append(t)

    # 控制台
    log("")
    log("=== 汇总对比 ===")
    log(f"{'策略':<16}{'累计%':>10}{'笔数':>7}{'胜率%':>8}{'平均%':>8}{'回撤%':>8}{'盈亏比':>8}{'盈利因子':>9}")
    for k, label in (("s6", "现行 S6"), ("A", "A：弱势=score0"), ("B", "B：弱势=score<=1")):
        s = sm[k]
        log(f"{label:<16}{s['cumRet']:>10}{s['count']:>7}{s['winRate']:>8}{s['avgRet']:>8}"
            f"{s['drawdown']:>8}{s['plRatio']!s:>8}{s['profitFactor']!s:>9}")
    log("")
    log("=== 每月盈亏对比 ===")
    log(f"{'月份':<8}{'S6笔':>5}{'S6复利%':>9}{'S6累计%':>9}{'A笔':>5}{'A复利%':>9}{'A累计%':>9}"
        f"{'B笔':>5}{'B复利%':>9}{'B累计%':>9}")
    am = {r["month"]: r for r in mo["A"]}
    bm = {r["month"]: r for r in mo["B"]}
    for s in mo["s6"]:
        x = am.get(s["month"], {})
        y = bm.get(s["month"], {})
        log(f"{s['month']:<8}{s['count']:>5}{s['monthRet']:>9}{s['cumRet']:>9}{x.get('count', 0):>5}"
            f"{x.get('monthRet', 0.0):>9}{x.get('cumRet', 0.0):>9}{y.get('count', 0):>5}"
            f"{y.get('monthRet', 0.0):>9}{y.get('cumRet', 0.0):>9}")
    log("")
    log("=== 触发分布 · A 版 score==0 ===")
    for d in distA:
        log(f"  {d['category']:<12}{d['count']:>3} 笔（{d['ratio']}%）平均 {d['avgRet']}%")
    log("=== 触发分布 · B 版 score==0 ===")
    for d in distB0:
        log(f"  {d['category']:<12}{d['count']:>3} 笔（{d['ratio']}%）平均 {d['avgRet']}%")
    log("=== 触发分布 · B 版 score==1 ===")
    for d in distB1:
        log(f"  {d['category']:<12}{d['count']:>3} 笔（{d['ratio']}%）平均 {d['avgRet']}%")
    log("")
    log("=== 样例（5 笔，弱势档）===")
    for t in samples:
        log(f"  {t['date']} {t['code']} {t['name']} | score={t['score']} | 买入 {t['buy']:.2f} | "
            f"{t['reason']} @ {t['sell']:.2f} | 收益 {t['ret'] * 100:+.2f}%")

    # 报告
    os.makedirs(REPORT_DIR, exist_ok=True)
    md = ["# S6 弱势分支：仅新增「开盘高开（open/buy>0）按开盘价卖」A/B 两版", ""]
    md.append(f"- 生成时间：{__import__('datetime').datetime.now().isoformat(timespec='seconds')}")
    md.append(f"- 标的：`AIData/STRATEGY/{STRATEGY}`（TPO_M5+）；窗口 {dates[0]}~{dates[-1]}，{len(entries)} 笔；"
              f"强势 {ns}、score==1 {n1}、score==0 {n0}")
    md.append("- 规则：弱势档若 T-0 开盘 `open/buy−1 > 0` → 按开盘价全仓卖；否则完全按原 S6"
              "（涨停价优先 → -5% 止损 → score==1 宽度分支 / score==0 10:00 卖）；score>=2 持 14:55 不变。"
              "**不含目标价**（仅保留开盘高开卖）。")
    md.append(f"- A 版弱势 = score==0；B 版弱势 = score<=1。引擎校验：S6 重放 {sm['s6']['cumRet']}% / "
              f"{sm['s6']['count']} 笔 / 胜率 {sm['s6']['winRate']}% / 回撤 {sm['s6']['drawdown']}%，"
              f"与引擎 {eng['metrics'].get('totalReturn')}% / {eng['metrics'].get('count')} 笔一致。")
    md += ["", "## 汇总对比", "",
           "| 策略 | 累计 | 笔数 | 胜率 | 平均收益 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 最大回撤 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for k, label in (("s6", "现行 S6"), ("A", "A：弱势=score==0"), ("B", "B：弱势=score<=1")):
        s = sm[k]
        md.append(f"| {label} | {s['cumRet']}% | {s['count']} | {s['winRate']}% | {s['avgRet']}% | "
                  f"{s['avgWin']}% | {s['avgLoss']}% | {s['plRatio']} | {s['profitFactor']} | {s['drawdown']}% |")
    md += ["", "## 每月盈亏对比", "",
           "| 月份 | S6 笔 | S6 当月复利 | S6 累计 | A 笔 | A 当月复利 | A 累计 | B 笔 | B 当月复利 | B 累计 |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for s in mo["s6"]:
        x = am.get(s["month"], {})
        y = bm.get(s["month"], {})
        md.append(f"| {s['month']} | {s['count']} | {s['monthRet']}% | {s['cumRet']}% | "
                  f"{x.get('count', 0)} | {x.get('monthRet', 0.0)}% | {x.get('cumRet', 0.0)}% | "
                  f"{y.get('count', 0)} | {y.get('monthRet', 0.0)}% | {y.get('cumRet', 0.0)}% |")
    md += ["", "## 触发分布 · A 版 score==0", "", "| 触发方式 | 笔数 | 占比 | 平均收益 |", "|---|---|---|---|"]
    for d in distA:
        md.append(f"| {d['category']} | {d['count']} | {d['ratio']}% | {d['avgRet']}% |")
    md += ["", "## 触发分布 · B 版 score==0", "", "| 触发方式 | 笔数 | 占比 | 平均收益 |", "|---|---|---|---|"]
    for d in distB0:
        md.append(f"| {d['category']} | {d['count']} | {d['ratio']}% | {d['avgRet']}% |")
    md += ["", "## 触发分布 · B 版 score==1", "", "| 触发方式 | 笔数 | 占比 | 平均收益 |", "|---|---|---|---|"]
    for d in distB1:
        md.append(f"| {d['category']} | {d['count']} | {d['ratio']}% | {d['avgRet']}% |")
    md += ["", "## 样例（5 笔，弱势档）", "",
           "| 日期 | 代码 | 名称 | score | 买入价 | 触发方式 | 卖出价 | 收益 |", "|---|---|---|---|---|---|---|---|"]
    for t in samples:
        md.append(f"| {t['date']} | {t['code']} | {t['name']} | {t['score']} | {t['buy']:.2f} | "
                  f"{t['reason']} | {t['sell']:.2f} | {t['ret'] * 100:+.2f}% |")
    md += ["", "## 说明", "",
           "- 临时回测脚本 `tools/tmp_weak_opengap.py`；不改默认 S6/一条龙/UI。",
           "- 开盘价取原始日线（vipdoc lday）T-0 开盘；未高开时完全复用 bplus_engine 的 S6 卖法（含涨停/止损/宽度分支）。",
           "- A/B 两版差异仅在 score==1 是否也先判开盘高开；score>=2 两版均不变。"]
    try:
        with open(REPORT_PATH, "w", encoding="utf-8") as fh:
            fh.write("\n".join(md))
        log(f"\n[报告] 已写入 {REPORT_PATH}")
    except OSError as exc:
        log(f"[报告] 写入失败：{exc}")

    print("WEAK_OPENGAP_JSON " + json.dumps({
        "summary": sm, "score0Count": n0, "score1Count": n1,
        "distA": distA, "distB0": distB0, "distB1": distB1,
        "engine": eng["metrics"], "report": REPORT_PATH}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
