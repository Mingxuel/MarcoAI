#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""周线 MA5 条件策略统计（统计工具，不接入一条龙/UI）。

## 数据
- 周线：`AIData/1W/<code>`（已由日线聚合；ISO 周，date=该周最后一个交易日）；
- 流通股本：`AIData/INFO/SZ100.xlsx`（主板非 ST 股票池，两行表头、数据从第 3 行开始；
  股票代码为 6 位数字，按 6 开头补 .SH、其余补 .SZ 与本数据对齐）；
  无流通股本数据的股票跳过，并在报告中给出覆盖率。

## 信号（周 W0）
1) 周涨跌幅 ≤ +3%：C0 / C_prev − 1 ≤ 0.03（含负值，不设下限）；
2) 放量：VOL0 > VOL_prev（相对上一周）；
3) 收盘价 ≥ 预测 MA5：predMA5 = (2×C0 + C_prev1 + C_prev2 + C_prev3) / 5
   （与 TPO_M5 生成器的预测 MA5 公式一致：假设下一周平盘时 MA5 的推算值；
     C0=W0 收盘，C_prev1..3 = W-1/W-2/W-3 周收盘）；
4) 流通市值 < 200 亿：C0 × 流通股本 < 2e10（市值按买入时价格 C0 计算）；
5) 需有前 3 周历史（合计 4 个收盘）且下一周 W1 有交易数据。

## 交易
- 买入：W0 收盘价（=买入价）；卖出：W1 收盘价；单笔收益 = W1close / W0close − 1；
- 等权。

## 输出
- 汇总：笔数 / 胜率 / 平均收益 / 平均盈利 / 平均亏损 / 盈亏比 / 盈利因子 /
        累计等权复利 / 最大回撤 / 周胜率；
- 分布：按年份、按月份；
- 5 笔样例（代码/买入周/卖出周/周涨跌幅/量比/预测MA5/买入价/卖出价/收益/市值）；
- 报告：`AIData/STRATEGY/_reports/WEEKLY_MA5_STATS.md`。

## 统计口径说明
- 逐笔统计（每笔等权）；盈亏比 = 平均盈利 / |平均亏损|；盈利因子 = 盈利总和 / |亏损总和|；
- 累计等权复利：按**卖出周**分组，每周取当周卖出标的的等权平均收益，逐周复利
  （等权近似；同一周内多笔视为一个组合收益）；最大回撤基于该周频净值曲线；
- 报告中的样例均二次复核（按周线原始数据重算信号条件）。

## v2 模式（--exit，用户最新口径）
- W1：周涨跌幅 ≤ +3%、放量(VOL1>VOL0)、C1 ≥ 预测MA5=(2C1+C0+C-1+C-2)/5；
- W2：缩量(VOL2<VOL1)、周涨幅 > +3%、C2 > 预测MA5=(2C2+C1+C0+C-1)/5、C2×流通股本 < 200 亿；
- W2 收盘买入、W3（下一周）收盘卖出；单笔收益 = C3/C2 − 1；报告 WEEKLY_MA5_EXIT_STATS.md。

## 用法
    python tools/weekly_stats.py
    python tools/weekly_stats.py --exit           # v2：W1→W2 双周确认，W2 买/W3 卖
    python tools/weekly_stats.py --max-ret 0.03 --max-mv 2e10 --samples 5
    python tools/weekly_stats.py --no-report     # 只打印，不写报告
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIDATA = os.path.join(ROOT, "AIData")
DIR_1W = os.path.join(AIDATA, "1W")
SZ100 = os.path.join(AIDATA, "INFO", "SZ100.xlsx")
REPORT_DIR = os.path.join(AIDATA, "STRATEGY", "_reports")
REPORT_PATH = os.path.join(REPORT_DIR, "WEEKLY_MA5_STATS.md")

MAX_RET = 0.03            # 周涨跌幅上限（含边界）
MAX_MV = 2e10             # 流通市值 < 200 亿
PRED_LOOKBACK = 3         # 预测 MA5 需要前 3 周收盘


def log(text: str) -> None:
    print(text, flush=True)


# ---------------------------------------------------------------- 流通股本
def load_float_shares() -> dict[str, tuple[str, int]]:
    """读 AIData/INFO/SZ100.xlsx → {代码(带后缀): (名称, 流通股本)}。"""
    from openpyxl import load_workbook

    wb = load_workbook(SZ100, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not rows:
        raise RuntimeError(f"{SZ100} 为空")
    header_idx = None
    for i in range(min(3, len(rows))):
        cells = [str(c) for c in (rows[i] or []) if c is not None]
        if any("股票代码" in c for c in cells):
            header_idx = i
            break
    if header_idx is None:
        raise RuntimeError(f"{SZ100} 前 3 行找不到「股票代码」表头")
    header = [str(c or "") for c in rows[header_idx]]

    def col(*keys: str) -> int | None:
        for key in keys:
            for idx, name in enumerate(header):
                if key in name:
                    return idx
        return None

    c_code = col("股票代码")
    c_name = col("股票简称", "股票名称", "名称")
    c_float = col("流通股本")
    if c_code is None or c_float is None:
        raise RuntimeError(f"{SZ100} 表头缺少股票代码/流通股本：{header}")
    out: dict[str, tuple[str, int]] = {}
    for row in rows[header_idx + 1:]:
        if not row or c_code >= len(row) or row[c_code] is None:
            continue
        raw_code = str(row[c_code]).strip()
        if not (len(raw_code) == 6 and raw_code.isdigit()):
            continue
        code = f"{raw_code}.SH" if raw_code.startswith("6") else f"{raw_code}.SZ"
        name = str(row[c_name]).strip() if (c_name is not None and c_name < len(row) and row[c_name] is not None) else ""
        try:
            float_share = int(float(row[c_float]))
        except (TypeError, ValueError, IndexError):
            continue
        if float_share > 0:
            out[code] = (name, float_share)
    return out


# ---------------------------------------------------------------- 周线读取
def load_weeks(code: str) -> list[dict]:
    """读 AIData/1W/<code> → [{date, close, volume}, ...]（升序）。"""
    path = os.path.join(DIR_1W, code)
    out: list[dict] = []
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            parts = line.strip().split("|")
            if len(parts) < 6:
                continue
            try:
                out.append({"date": parts[0], "close": float(parts[4]), "volume": float(parts[5])})
            except ValueError:
                continue
    return out


# ---------------------------------------------------------------- 信号/交易
def build_trades(max_ret: float = MAX_RET, max_mv: float = MAX_MV) -> dict:
    if not os.path.isdir(DIR_1W):
        raise RuntimeError(f"找不到周线目录：{DIR_1W}")
    floats = load_float_shares()
    import re
    code_re = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
    codes = sorted(n for n in os.listdir(DIR_1W)
                   if code_re.match(n) and os.path.isfile(os.path.join(DIR_1W, n)))
    missing_float = [c for c in codes if c not in floats]
    matched = [c for c in codes if c in floats]
    trades: list[dict] = []
    insufficient = 0
    for code in matched:
        name, float_share = floats[code]
        weeks = load_weeks(code)
        if len(weeks) < PRED_LOOKBACK + 2:
            insufficient += 1
            continue
        for i in range(PRED_LOOKBACK, len(weeks) - 1):
            w0, w1, w2, w3 = weeks[i - 1], weeks[i - 2], weeks[i - 3], weeks[i - 4]
            c0 = weeks[i]["close"]
            v0 = weeks[i]["volume"]
            if c0 <= 0 or w0["close"] <= 0 or w1["close"] <= 0 or w2["close"] <= 0 or w3["close"] <= 0:
                continue
            ret_week = c0 / w0["close"] - 1.0
            if ret_week > max_ret:
                continue
            if not (v0 > w0["volume"]):
                continue
            pred_ma5 = (2.0 * c0 + w0["close"] + w1["close"] + w2["close"]) / 5.0
            if c0 < pred_ma5:
                continue
            market_value = c0 * float(float_share)
            if not (market_value < max_mv):
                continue
            buy = c0
            sell = weeks[i + 1]["close"]
            if sell <= 0:
                continue
            trades.append({
                "code": code, "name": name, "buyDate": weeks[i]["date"], "sellDate": weeks[i + 1]["date"],
                "buy": buy, "sell": sell, "ret": sell / buy - 1.0,
                "weekRet": ret_week, "volRatio": v0 / w0["volume"] if w0["volume"] > 0 else None,
                "predMa5": pred_ma5, "marketValue": market_value,
            })
    trades.sort(key=lambda t: t["buyDate"])
    coverage = {
        "weekFiles": len(codes),
        "matched": len(matched),
        "withFloatRatio": round(len(matched) / len(codes) * 100, 1) if codes else 0.0,
        "missingFloat": missing_float,
        "insufficientWeeks": insufficient,
    }
    return {"trades": trades, "coverage": coverage}


# ---------------------------------------------------------------- 统计
def _weekly_equity(trades: list[dict]) -> dict:
    """按卖出周等权复利 → 周频净值曲线、累计、最大回撤、周胜率。"""
    by_week: dict[str, list[float]] = {}
    for t in trades:
        by_week.setdefault(t["sellDate"], []).append(t["ret"])
    dates = sorted(by_week)
    equity = 1.0
    curve: list[tuple[str, float]] = []
    week_rets: list[float] = []
    for d in dates:
        rets = by_week[d]
        week_ret = sum(rets) / len(rets)
        equity *= (1 + week_ret)
        week_rets.append(week_ret)
        curve.append((d, equity))
    peak = None
    mdd = 0.0
    for _d, cap in curve:
        if peak is None or cap > peak:
            peak = cap
        if peak:
            mdd = max(mdd, (peak - cap) / peak)
    return {"curve": curve, "weekRets": week_rets,
            "cumRet": round((equity - 1) * 100, 2),
            "drawdown": round(mdd * 100, 2),
            "weeks": len(dates),
            "weekWinRate": round(sum(1 for r in week_rets if r > 0) / len(week_rets) * 100, 1) if week_rets else 0.0}


def summarize(trades: list[dict]) -> dict:
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    eq = _weekly_equity(trades)
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    out = {
        "count": len(rets),
        "winRate": round(len(wins) / len(rets) * 100, 1) if rets else 0.0,
        "avgRet": round(sum(rets) / len(rets) * 100, 2) if rets else 0.0,
        "avgWin": round(avg_win * 100, 2),
        "avgLoss": round(avg_loss * 100, 2),
        "plRatio": round(avg_win / abs(avg_loss), 2) if (wins and losses and avg_loss != 0) else None,
        "profitFactor": round(sum(wins) / abs(sum(losses)), 2) if (wins and losses and sum(losses) != 0) else None,
        "cumRet": eq["cumRet"], "drawdown": eq["drawdown"],
        "weeks": eq["weeks"], "weekWinRate": eq["weekWinRate"],
    }
    return out


def _dist(trades: list[dict], key_len: int, label: str) -> list[dict]:
    """按卖出日期前 key_len 位（年=4/月=6）分组统计。"""
    groups: dict[str, list[dict]] = {}
    for t in trades:
        groups.setdefault(t["sellDate"][:key_len], []).append(t)
    rows = []
    running = 1.0
    for key in sorted(groups):
        ts = groups[key]
        rets = [t["ret"] for t in ts]
        # 与汇总一致：按卖出周等权均值逐周复利
        by_week: dict[str, list[float]] = {}
        for t in ts:
            by_week.setdefault(t["sellDate"], []).append(t["ret"])
        period_mult = 1.0
        for d in sorted(by_week):
            week_rets = by_week[d]
            period_mult *= (1 + sum(week_rets) / len(week_rets))
        running *= period_mult
        rows.append({"key": key, "label": label, "count": len(rets),
                     "winRate": round(sum(1 for r in rets if r > 0) / len(rets) * 100, 1),
                     "avgRet": round(sum(rets) / len(rets) * 100, 2),
                     "compound": round((period_mult - 1) * 100, 2),
                     "cum": round((running - 1) * 100, 2)})
    return rows


# ---------------------------------------------------------------- 样例/复核
def sample_rows(trades: list[dict], n: int = 5) -> list[dict]:
    if not trades:
        return []
    if len(trades) <= n:
        return list(trades)
    idxs = sorted({int(round(i * (len(trades) - 1) / (n - 1))) for i in range(n)})
    return [trades[i] for i in idxs]


def verify_sample(t: dict, max_ret: float = MAX_RET, max_mv: float = MAX_MV) -> tuple[bool, list[str]]:
    """按周线原始数据二次复核样例的信号条件与买卖价。"""
    weeks = load_weeks(t["code"])
    dates = [w["date"] for w in weeks]
    if t["buyDate"] not in dates:
        return False, ["买入周不在周线数据中"]
    i = dates.index(t["buyDate"])
    if i < PRED_LOOKBACK or i + 1 >= len(weeks):
        return False, ["周线历史/下一周不足"]
    w_prev, w1, w2, w3 = weeks[i - 1], weeks[i - 2], weeks[i - 3], weeks[i - 4]
    c0 = weeks[i]["close"]
    checks = []
    ok = True
    ret_week = c0 / w_prev["close"] - 1.0
    if ret_week > max_ret + 1e-12:
        ok = False
        checks.append("周涨跌幅超限")
    if not (weeks[i]["volume"] > w_prev["volume"]):
        ok = False
        checks.append("未放量")
    pred = (2.0 * c0 + w_prev["close"] + w1["close"] + w2["close"]) / 5.0
    if c0 < pred - 1e-9:
        ok = False
        checks.append("收盘低于预测MA5")
    if abs(t["buy"] - c0) > 1e-9:
        ok = False
        checks.append("买入价不符")
    if abs(t["sell"] - weeks[i + 1]["close"]) > 1e-9:
        ok = False
        checks.append("卖出价不符")
    if t["sellDate"] != weeks[i + 1]["date"]:
        ok = False
        checks.append("卖出周不符")
    return ok, checks


# ---------------------------------------------------------------- 报告
def write_report(result: dict, summary: dict, year_rows: list[dict], month_rows: list[dict],
                 samples: list[dict], max_ret: float, max_mv: float) -> str:
    coverage = result["coverage"]
    trades = result["trades"]
    os.makedirs(REPORT_DIR, exist_ok=True)
    md = ["# 周线 MA5 策略统计（WEEKLY_MA5_STATS）", ""]
    md.append(f"- 生成时间：{dt.datetime.now().isoformat(timespec='seconds')}")
    md.append(f"- 数据：`AIData/1W` 周线（ISO 周，date=该周最后交易日，共 {len(trades)} 笔信号）；"
              f"流通股本：`AIData/INFO/SZ100.xlsx`（主板非 ST 池）")
    md.append("- 信号（周 W0）：①周涨跌幅 C0/C_prev−1 ≤ +{:.0%}（含负值）；②VOL0 > VOL_prev；"
              "③C0 ≥ predMA5=(2×C0+C_prev1+C_prev2+C_prev3)/5；"
              "④C0×流通股本 < 200 亿；⑤需前 3 周与下一周数据。".format(max_ret))
    md.append("- 交易：W0 收盘买、W1 收盘卖；单笔收益 = W1close/W0close − 1；等权。")
    md.append("- 统计口径：盈亏比=平均盈利/|平均亏损|；盈利因子=盈利总和/|亏损总和|；"
              "累计等权复利=按**卖出周**等权均值逐周复利；最大回撤基于该周频净值。")
    md.append(f"- 覆盖率：1W 文件 {coverage['weekFiles']} 个，匹配到流通股本 {coverage['matched']} 个"
              f"（{coverage['withFloatRatio']}%）；缺流通股本跳过 {len(coverage['missingFloat'])} 个；"
              f"周线不足跳过 {coverage['insufficientWeeks']} 个。")
    md += ["", "## 汇总", "",
           "| 笔数 | 胜率 | 平均收益 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 累计等权复利 | 最大回撤 | 周胜率 |",
           "|---|---|---|---|---|---|---|---|---|---|",
           f"| {summary['count']} | {summary['winRate']}% | {summary['avgRet']}% | {summary['avgWin']}% | "
           f"{summary['avgLoss']}% | {summary['plRatio']} | {summary['profitFactor']} | "
           f"{summary['cumRet']}% | {summary['drawdown']}% | {summary['weekWinRate']}% |"]
    md += ["", "## 按年份分布（按卖出年）", "",
           "| 年份 | 笔数 | 胜率 | 平均收益 | 当年复利 | 累计 |", "|---|---|---|---|---|---|"]
    for row in year_rows:
        md.append(f"| {row['key']} | {row['count']} | {row['winRate']}% | {row['avgRet']}% | "
                  f"{row['compound']}% | {row['cum']}% |")
    md += ["", "## 按月份分布（按卖出月）", "",
           "| 月份 | 笔数 | 胜率 | 平均收益 | 当月复利 | 累计 |", "|---|---|---|---|---|---|"]
    for row in month_rows:
        md.append(f"| {row['key']} | {row['count']} | {row['winRate']}% | {row['avgRet']}% | "
                  f"{row['compound']}% | {row['cum']}% |")
    md += ["", "## 样例（5 笔）", "",
           "| 代码 | 名称 | 买入周 | 卖出周 | 周涨跌幅 | 量比 | 预测MA5 | 买入价 | 卖出价 | 收益 | 市值(亿) |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for t in samples:
        md.append(f"| {t['code']} | {t['name']} | {t['buyDate']} | {t['sellDate']} | "
                  f"{t['weekRet'] * 100:+.2f}% | {t['volRatio']:.2f} | {t['predMa5']:.2f} | "
                  f"{t['buy']:.2f} | {t['sell']:.2f} | {t['ret'] * 100:+.2f}% | {t['marketValue'] / 1e8:.1f} |")
    md += ["", "## 说明", "",
           "- 周线由日线聚合（`AIData/1W`，ISO 周）；买入/卖出价均为周线收盘（前复权口径）。",
           "- 缺流通股本的股票已跳过（多为非主板/不在 SZ100 池/新股）；覆盖率见上。",
           "- 样例均为随机均匀抽取并按周线原始数据二次复核。"]
    try:
        with open(REPORT_PATH, "w", encoding="utf-8") as fh:
            fh.write("\n".join(md))
        log(f"[报告] 已写入 {REPORT_PATH}")
    except OSError as exc:
        log(f"[报告] 写入失败：{exc}")
    return REPORT_PATH


def run(max_ret: float = MAX_RET, max_mv: float = MAX_MV, samples_n: int = 5,
        write: bool = True) -> dict:
    result = build_trades(max_ret=max_ret, max_mv=max_mv)
    trades = result["trades"]
    summary = summarize(trades)
    year_rows = _dist(trades, 4, "year")
    month_rows = _dist(trades, 6, "month")
    samples = sample_rows(trades, samples_n)
    verified = []
    for t in samples:
        ok, problems = verify_sample(t, max_ret=max_ret, max_mv=max_mv)
        verified.append({"trade": t, "ok": ok, "problems": problems})

    log(f"=== 周线 MA5 统计（{len(trades)} 笔）===")
    log(f"笔数 {summary['count']} | 胜率 {summary['winRate']}% | 平均收益 {summary['avgRet']}% | "
        f"平均盈利 {summary['avgWin']}% | 平均亏损 {summary['avgLoss']}% | "
        f"盈亏比 {summary['plRatio']} | 盈利因子 {summary['profitFactor']}")
    log(f"累计等权复利 {summary['cumRet']}% | 最大回撤 {summary['drawdown']}% | "
        f"周数 {summary['weeks']} | 周胜率 {summary['weekWinRate']}%")
    cov = result["coverage"]
    log(f"覆盖率：1W {cov['weekFiles']} / 匹配股本 {cov['matched']}（{cov['withFloatRatio']}%）/ "
        f"缺股本跳过 {len(cov['missingFloat'])} / 周线不足 {cov['insufficientWeeks']}")
    log("")
    log("年份分布：")
    for row in year_rows:
        log(f"  {row['key']}: {row['count']} 笔，胜率 {row['winRate']}%，平均 {row['avgRet']}%，"
            f"复利 {row['compound']}%，累计 {row['cum']}%")
    log("")
    log("样例（5 笔）：")
    for item in verified:
        t = item["trade"]
        log(f"  {t['code']} {t['name']} | 买 {t['buyDate']} @ {t['buy']:.2f} → 卖 {t['sellDate']} "
            f"@ {t['sell']:.2f} | 周涨跌 {t['weekRet'] * 100:+.2f}% | 量比 {t['volRatio']:.2f} | "
            f"预测MA5 {t['predMa5']:.2f} | 收益 {t['ret'] * 100:+.2f}% | 市值 {t['marketValue'] / 1e8:.1f} 亿 | "
            f"复核 {'✅' if item['ok'] else '❌ ' + '/'.join(item['problems'])}")
    report = write_report(result, summary, year_rows, month_rows, samples, max_ret, max_mv) if write else ""
    return {"summary": summary, "coverage": cov, "year": year_rows, "month": month_rows,
            "samples": samples, "verified": verified, "report": report,
            "tradeCount": len(trades)}


# ================================================================ v2：W1→W2 双周确认 + W3 卖出
# 信号（最新口径，用户澄清）：
#   W1：周涨跌幅 ≤ +3%、放量(VOL1>VOL0)、C1 ≥ 预测MA5=(2C1+C0+C-1+C-2)/5；
#   W2：缩量(VOL2<VOL1)、周涨幅 C2/C1−1 > +3%、C2 > 预测MA5=(2C2+C1+C0+C-1)/5、
#       流通市值 = C2×流通股本 < 200 亿（按买入价 C2 计）；
#   买入：W2 收盘（C2）；卖出：W3（下一周）收盘（C3）；单笔收益 = C3/C2 − 1。
# 即固定第二周末买入、第三周末卖出（不再「持有到卖出条件」）。
EXIT_MIN_WEEK_RET = 0.03
EXIT_REPORT_PATH = os.path.join(REPORT_DIR, "WEEKLY_MA5_EXIT_STATS.md")


def _subset_summary(trades: list[dict]) -> dict:
    """逐笔等权统计（含按卖出周等权复利的累计收益与回撤；单周持有，不存在资金重叠）。"""
    if not trades:
        return {"count": 0, "winRate": 0.0, "avgRet": 0.0, "avgWin": 0.0, "avgLoss": 0.0,
                "plRatio": None, "profitFactor": None, "cumRet": 0.0, "drawdown": 0.0}
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    eq = _weekly_equity(trades)
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    return {
        "count": len(rets),
        "winRate": round(len(wins) / len(rets) * 100, 1),
        "avgRet": round(sum(rets) / len(rets) * 100, 2),
        "avgWin": round(avg_win * 100, 2),
        "avgLoss": round(avg_loss * 100, 2),
        "plRatio": round(avg_win / abs(avg_loss), 2) if (wins and losses and avg_loss != 0) else None,
        "profitFactor": round(sum(wins) / abs(sum(losses)), 2) if (wins and losses and sum(losses) != 0) else None,
        "cumRet": eq["cumRet"], "drawdown": eq["drawdown"],
    }


def build_exit_trades(max_ret: float = MAX_RET, max_mv: float = MAX_MV) -> dict:
    """v2 信号：W1 确认 + W2 确认 → W2 收盘买、W3 收盘卖（固定持有一周）。"""
    import re
    code_re = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
    floats = load_float_shares()
    codes = sorted(n for n in os.listdir(DIR_1W)
                   if code_re.match(n) and os.path.isfile(os.path.join(DIR_1W, n)))
    missing_float = [c for c in codes if c not in floats]
    matched = [c for c in codes if c in floats]
    trades: list[dict] = []
    insufficient = 0
    for code in matched:
        name, float_share = floats[code]
        weeks = load_weeks(code)
        if len(weeks) < 8:
            insufficient += 1
            continue
        for i in range(7, len(weeks)):
            w3, w2, w1, w0 = weeks[i], weeks[i - 1], weeks[i - 2], weeks[i - 3]
            wm1, wm2 = weeks[i - 4], weeks[i - 5]
            c1, v1 = w1["close"], w1["volume"]
            c0, v0 = w0["close"], w0["volume"]
            if c0 <= 0 or c1 <= 0 or wm1["close"] <= 0 or wm2["close"] <= 0:
                continue
            # ---- W1：涨跌幅 ≤ +3%、放量、收盘 ≥ 预测MA5 ----
            ret1 = c1 / c0 - 1.0
            if ret1 > max_ret:
                continue
            if not (v1 > v0):
                continue
            pred1 = (2.0 * c1 + c0 + wm1["close"] + wm2["close"]) / 5.0
            if c1 < pred1:
                continue
            # ---- W2：缩量、周涨幅 > +3%、收盘 > 预测MA5（W2 口径）、市值 < 200 亿 ----
            c2, v2 = w2["close"], w2["volume"]
            if c2 <= 0:
                continue
            if not (v2 < v1):
                continue
            ret2 = c2 / c1 - 1.0
            if not (ret2 > EXIT_MIN_WEEK_RET):
                continue
            pred2 = (2.0 * c2 + c1 + c0 + wm1["close"]) / 5.0
            if not (c2 > pred2):
                continue
            market_value = c2 * float(float_share)
            if not (market_value < max_mv):
                continue
            # ---- W1/W2 的 MA5 都必须比上一周大（MA5=含当周的 5 周收盘均值；不足 5 周视为不满足） ----
            def _ma5(j: int) -> float:
                return sum(x["close"] for x in weeks[j - 4:j + 1]) / 5.0
            ma5_w0 = _ma5(i - 3)
            ma5_w1 = _ma5(i - 2)
            ma5_w2 = _ma5(i - 1)
            if not (ma5_w1 > ma5_w0 and ma5_w2 > ma5_w1):
                continue
            c3 = w3["close"]
            if c3 <= 0:
                continue
            trades.append({
                "code": code, "name": name,
                "buyDate": w2["date"], "sellDate": w3["date"],
                "buy": c2, "sell": c3, "ret": c3 / c2 - 1.0,
                "marketValue": market_value,
                "w1": {"date": w1["date"], "ret": ret1,
                       "volRatio": v1 / v0 if v0 > 0 else None, "predMa5": pred1},
                "w2": {"date": w2["date"], "ret": ret2,
                       "volRatio": v2 / v1 if v1 > 0 else None, "predMa5": pred2},
                "ma5": {"w0": round(ma5_w0, 2), "w1": round(ma5_w1, 2), "w2": round(ma5_w2, 2)},
            })
    trades.sort(key=lambda t: t["buyDate"])
    coverage = {
        "weekFiles": len(codes), "matched": len(matched),
        "withFloatRatio": round(len(matched) / len(codes) * 100, 1) if codes else 0.0,
        "missingFloat": missing_float, "insufficientWeeks": insufficient,
    }
    return {"trades": trades, "coverage": coverage}


def verify_exit_sample(t: dict, max_ret: float = MAX_RET, max_mv: float = MAX_MV) -> tuple[bool, list[str]]:
    """复核样例：W1/W2 条件、买卖价（W2/W3 收盘）、市值。"""
    weeks = load_weeks(t["code"])
    dates = [w["date"] for w in weeks]
    if t["buyDate"] not in dates or t["sellDate"] not in dates:
        return False, ["买卖周不在周线数据中"]
    i2 = dates.index(t["buyDate"])
    i3 = dates.index(t["sellDate"])
    if i2 < 5 or i3 != i2 + 1:
        return False, ["周序不符"]
    problems: list[str] = []
    w2 = weeks[i2]
    w1 = weeks[i2 - 1]
    w0 = weeks[i2 - 2]
    wm1 = weeks[i2 - 3]
    wm2 = weeks[i2 - 4]
    ret1 = w1["close"] / w0["close"] - 1.0
    pred1 = (2.0 * w1["close"] + w0["close"] + wm1["close"] + wm2["close"]) / 5.0
    if ret1 > max_ret + 1e-12:
        problems.append("W1 涨跌幅超限")
    if not (w1["volume"] > w0["volume"]):
        problems.append("W1 未放量")
    if w1["close"] < pred1 - 1e-9:
        problems.append("W1 收盘低于预测MA5")
    ret2 = w2["close"] / w1["close"] - 1.0
    pred2 = (2.0 * w2["close"] + w1["close"] + w0["close"] + wm1["close"]) / 5.0
    if not (w2["volume"] < w1["volume"]):
        problems.append("W2 未缩量")
    if not (ret2 > EXIT_MIN_WEEK_RET):
        problems.append("W2 周涨幅未超 3%")
    if not (w2["close"] > pred2):
        problems.append("W2 收盘低于预测MA5")
    if abs(t["buy"] - w2["close"]) > 1e-9:
        problems.append("买入价不符")
    if abs(t["sell"] - weeks[i3]["close"]) > 1e-9:
        problems.append("卖出价不符")
    if t["marketValue"] >= max_mv + 1e-6:
        problems.append("市值超 200 亿")
    # MA5(Wk)=含当周 5 周收盘均值；要求 W1>W0 且 W2>W1
    def _ma5(j: int) -> float:
        return sum(x["close"] for x in weeks[j - 4:j + 1]) / 5.0
    if i2 < 5:
        problems.append("MA5 历史不足")
    else:
        m0, m1, m2 = _ma5(i2 - 2), _ma5(i2 - 1), _ma5(i2)
        if not (m1 > m0 and m2 > m1):
            problems.append("MA5 未连续递增")
    return (not problems), problems


def _fmt_exit_sample(t: dict, verified: dict | None = None) -> str:
    checks = ""
    if verified is not None:
        checks = "复核 ✅" if verified.get("ok") else "复核 ❌ " + "/".join(verified.get("problems") or [])
    w1, w2 = t["w1"], t["w2"]
    ma = t.get("ma5") or {}
    ma_txt = (f"MA5 W0 {ma.get('w0')} < W1 {ma.get('w1')} < W2 {ma.get('w2')}"
              if ma else "MA5 n/a")
    return (f"{t['code']} {t['name']} | W1 {w1['date']}（周涨跌 {w1['ret'] * 100:+.2f}%、量比 {w1['volRatio']:.2f}、"
            f"预测MA5 {w1['predMa5']:.2f}） | W2 {w2['date']}（缩量 量比 {w2['volRatio']:.2f}、"
            f"周涨跌 {w2['ret'] * 100:+.2f}%、预测MA5 {w2['predMa5']:.2f}） | {ma_txt} | 买入 {t['buy']:.2f} → "
            f"卖出 {t['sell']:.2f}（{t['sellDate']}）| 收益 {t['ret'] * 100:+.2f}% | "
            f"市值 {t['marketValue'] / 1e8:.1f} 亿 | {checks}")


def write_exit_report(result: dict, summary: dict, year_rows: list[dict], month_rows: list[dict],
                      samples: list[dict], verified: list[dict], max_ret: float, max_mv: float) -> str:
    coverage = result["coverage"]
    trades = result["trades"]
    os.makedirs(REPORT_DIR, exist_ok=True)
    md = ["# 周线 MA5 策略统计 v2（W1→W2 双周确认，W2 买 / W3 卖）", ""]
    md.append(f"- 生成时间：{dt.datetime.now().isoformat(timespec='seconds')}")
    md.append(f"- 数据：`AIData/1W` 周线；流通股本：`AIData/INFO/SZ100.xlsx`（主板非 ST 池）；"
              f"共 {len(trades)} 笔交易")
    md.append("- 信号：**W1** 周涨跌幅 ≤ +3%（含负值）、放量(VOL1>VOL0)、C1 ≥ 预测MA5=(2C1+C0+C-1+C-2)/5；"
              "**W2** 缩量(VOL2<VOL1)、周涨幅 C2/C1−1 > +3%、C2 > 预测MA5=(2C2+C1+C0+C-1)/5、"
              "流通市值 C2×流通股本 < 200 亿。")
    md.append("- **MA5 条件：MA5(W1) > MA5(W0) 且 MA5(W2) > MA5(W1)**；"
              "MA5(Wk) = Wk 及前 4 周共 5 周收盘均值（含当周）；不足 5 周历史视为不满足。")
    md.append("- 交易：**W2 收盘买入（C2）→ W3（下一周）收盘卖出（C3）**；单笔收益 = C3/C2 − 1；固定持有一周。")
    md.append("- 统计口径：逐笔等权；盈亏比=平均盈利/|平均亏损|；盈利因子=盈利总和/|亏损总和|；"
              "累计等权复利=按卖出周等权均值逐周复利；最大回撤基于该周频净值。")
    md.append(f"- 覆盖率：1W 文件 {coverage['weekFiles']} 个，匹配股本 {coverage['matched']} 个"
              f"（{coverage['withFloatRatio']}%）；缺股本跳过 {len(coverage['missingFloat'])}；"
              f"周线不足 {coverage['insufficientWeeks']}。")
    md += ["", "## 汇总", "",
           "| 笔数 | 胜率 | 平均收益/笔 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 累计等权复利 | 最大回撤 | 周数 | 周胜率 | 周均值 |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|",
           f"| {summary['count']} | {summary['winRate']}% | {summary['avgRet']}% | {summary['avgWin']}% | "
           f"{summary['avgLoss']}% | {summary['plRatio']} | {summary['profitFactor']} | "
           f"{summary['cumRet']}% | {summary['drawdown']}% | {summary.get('weeks')} | "
           f"{summary.get('weekWinRate')}% | {summary.get('weekMeanAvg')}% |"]
    md += ["", "## 按年份分布（按卖出年）", "",
           "| 年份 | 笔数 | 胜率 | 平均收益 | 当年复利 | 累计 |", "|---|---|---|---|---|---|"]
    for row in year_rows:
        md.append(f"| {row['key']} | {row['count']} | {row['winRate']}% | {row['avgRet']}% | "
                  f"{row['compound']}% | {row['cum']}% |")
    md += ["", "## 按月份分布（按卖出月）", "",
           "| 月份 | 笔数 | 胜率 | 平均收益 | 当月复利 | 累计 |", "|---|---|---|---|---|---|"]
    for row in month_rows:
        if row["count"] == 0:
            continue
        md.append(f"| {row['key']} | {row['count']} | {row['winRate']}% | {row['avgRet']}% | "
                  f"{row['compound']}% | {row['cum']}% |")
    md += ["", "## 样例（5 笔）", "",
           "| 代码 | 名称 | W1 日期 | W1 周涨跌 | W1 量比 | W2 日期 | W2 量比(缩量) | W2 周涨跌 | W2 预测MA5 | "
           "MA5(W0/W1/W2) | 买入价(C2) | 卖出价(C3) | 收益 | 市值(亿) | 复核 |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for t, v in zip(samples, verified):
        w1, w2 = t["w1"], t["w2"]
        md.append(f"| {t['code']} | {t['name']} | {w1['date']} | {w1['ret'] * 100:+.2f}% | "
                  f"{w1['volRatio']:.2f} | {w2['date']} | {w2['volRatio']:.2f} | "
                  f"{w2['ret'] * 100:+.2f}% | {w2['predMa5']:.2f} | "
                  f"{(t.get('ma5') or {}).get('w0')}/{(t.get('ma5') or {}).get('w1')}/{(t.get('ma5') or {}).get('w2')} | "
                  f"{t['buy']:.2f} | {t['sell']:.2f} | "
                  f"{t['ret'] * 100:+.2f}% | {t['marketValue'] / 1e8:.1f} | {'✅' if v.get('ok') else '❌'} |")
    md += ["", "## 说明", "",
           "- 累计等权复利按「周频等权组合」计算：每周把资金等权分配到该周卖出的标的，逐周复利，"
           "因此与「逐笔平均收益」不同源——信号数很少的周（常为弱势/下跌周）亏损会被放大，造成复利损耗；"
           "两者均列出供参考。",
           "- W1 用于确认趋势（≤3% 不追高 + 放量 + 站上预测MA5）；W2 用于确认回调后的再次放量上攻"
           "（缩量整固后 >3% 且站上预测MA5），并在 W2 收盘买入、W3 收盘卖出。",
           "- 买入/卖出价均为周线收盘（前复权口径）；市值按买入价 C2 计算。",
           "- 样例按交易均匀抽取并按周线原始数据二次复核（含 W1/W2 全部条件与买卖价）。"]
    try:
        with open(EXIT_REPORT_PATH, "w", encoding="utf-8") as fh:
            fh.write("\n".join(md))
        log(f"[报告] 已写入 {EXIT_REPORT_PATH}")
    except OSError as exc:
        log(f"[报告] 写入失败：{exc}")
    return EXIT_REPORT_PATH


def run_exit(max_ret: float = MAX_RET, max_mv: float = MAX_MV, samples_n: int = 5,
             write: bool = True) -> dict:
    result = build_exit_trades(max_ret=max_ret, max_mv=max_mv)
    trades = result["trades"]
    summary = _subset_summary(trades)
    eq = _weekly_equity(trades)
    summary["weeks"] = eq["weeks"]
    summary["weekWinRate"] = eq["weekWinRate"]
    by_week: dict[str, list[float]] = {}
    for t in trades:
        by_week.setdefault(t["sellDate"], []).append(t["ret"])
    week_means = [sum(v) / len(v) for v in by_week.values()]
    if week_means:
        summary["weekMeanAvg"] = round(sum(week_means) / len(week_means) * 100, 2)
        worst = min(week_means)
        best = max(week_means)
        summary["worstWeek"] = {"date": next(d for d, v in by_week.items() if sum(v) / len(v) == worst),
                                "ret": round(worst * 100, 2),
                                "count": len(next(v for v in by_week.values() if sum(v) / len(v) == worst))}
        summary["bestWeek"] = {"date": next(d for d, v in by_week.items() if sum(v) / len(v) == best),
                               "ret": round(best * 100, 2),
                               "count": len(next(v for v in by_week.values() if sum(v) / len(v) == best))}
    year_rows = _dist(trades, 4, "year")
    month_rows = _dist(trades, 6, "month")
    samples = sample_rows(trades, samples_n)
    verified = []
    for t in samples:
        ok, problems = verify_exit_sample(t, max_ret=max_ret, max_mv=max_mv)
        verified.append({"ok": ok, "problems": problems})

    log(f"=== 周线 MA5 v2（W1→W2 双周确认，W2 买/W3 卖）：{len(trades)} 笔 ===")
    log(f"胜率 {summary['winRate']}% | 平均收益 {summary['avgRet']}% | 平均盈利 {summary['avgWin']}% | "
        f"平均亏损 {summary['avgLoss']}% | 盈亏比 {summary['plRatio']} | 盈利因子 {summary['profitFactor']}")
    log(f"累计等权复利（周频等权组合）{summary['cumRet']}% | 最大回撤 {summary['drawdown']}% | "
        f"周数 {summary.get('weeks')} | 周胜率 {summary.get('weekWinRate')}% | 周均值 {summary.get('weekMeanAvg')}%"
        + (f" | 最差周 {summary['worstWeek']['date']} {summary['worstWeek']['ret']}%（{summary['worstWeek']['count']}笔）"
           if summary.get('worstWeek') else ""))
    cov = result["coverage"]
    log(f"覆盖率：1W {cov['weekFiles']} / 匹配股本 {cov['matched']}（{cov['withFloatRatio']}%）/ "
        f"缺股本跳过 {len(cov['missingFloat'])} / 周线不足 {cov['insufficientWeeks']}")
    log("")
    log("年月分布（按卖出月，当月复利）：" + "；".join(
        f"{r['key']}: {r['count']}笔 {r['compound']:+.2f}%"
        for r in month_rows if r["count"] > 0))
    log("")
    log("样例（5 笔）：")
    for t, v in zip(samples, verified):
        log("  " + _fmt_exit_sample(t, v))
    report = write_exit_report(result, summary, year_rows, month_rows, samples, verified,
                               max_ret, max_mv) if write else ""
    return {"summary": summary, "coverage": cov, "year": year_rows, "month": month_rows,
            "samples": samples, "verified": verified, "report": report,
            "tradeCount": len(trades)}


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="周线 MA5 条件策略统计")
    parser.add_argument("--max-ret", type=float, default=MAX_RET, help="周涨跌幅上限（默认 0.03）")
    parser.add_argument("--max-mv", type=float, default=MAX_MV, help="流通市值上限（默认 2e10=200亿）")
    parser.add_argument("--samples", type=int, default=5, help="样例条数（默认 5）")
    parser.add_argument("--no-report", action="store_true", help="只打印，不写 markdown 报告")
    parser.add_argument("--exit", action="store_true",
                        help="v2 模式：买 + 逐周卖出条件（持有多周，首个满足周卖出）")
    args = parser.parse_args(argv)
    try:
        if args.exit:
            result = run_exit(max_ret=args.max_ret, max_mv=args.max_mv,
                              samples_n=args.samples, write=not args.no_report)
            tag = "WEEKLY_EXIT_STATS_JSON"
        else:
            result = run(max_ret=args.max_ret, max_mv=args.max_mv,
                         samples_n=args.samples, write=not args.no_report)
            tag = "WEEKLY_STATS_JSON"
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    print(tag + " " + json.dumps({
        "ok": True, "summary": result["summary"], "coverage": result["coverage"],
        "report": result["report"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
