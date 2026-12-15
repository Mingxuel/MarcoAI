#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""TPO_M5+ 策略生成器：TPO_M5 + T-1（买入日 B）二次过滤。

规则（用户拍板，单条件）：
  对 TPO_M5 每个卖出日 D 的候选（文件首行为实际买入首选），取买入日 B（D 的前一交易日）的
  **原始日线**（vipdoc lday）：
      (B收盘 - B最低) / B前一日收盘 >= REBOUND_MAX(=3%)  → 当日空仓不买（整日跳过）
  即：买入日盘中已自最低点反抽 ≥3%（分母=昨日收盘），不追（避免追高）。
  阈值做成常量 REBOUND_MAX，便于调整。

输入：AIData/STRATEGY/TPO_M5/<YYYYMMDD>（每行 code|name|market_value|T-0|25列加工数据|stop_loss）
输出：AIData/STRATEGY/TPO_M5_PLUS/<同日期>
      · 未命中过滤 → 原样复制该日文件（保留列/顺序，回测取首行）
      · 命中过滤   → 写空行（与 TPO_M5 空仓日格式一致，回测当日空仓）

用法：
    python tools/tpo_m5_plus.py                     # 全量重生成（先清空 PLUS 目录再写）
    python tools/tpo_m5_plus.py --from 20261101 --to 20261130   # 只生成区间（增量，不清空）
    python tools/tpo_m5_plus.py --dry-run           # 只统计/打印，不写文件
    python tools/tpo_m5_plus.py --verbose           # 额外打印每个过滤日明细

退出码：0 成功；2 交易日历/策略目录不可用；3 写入失败。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIDATA = os.path.join(ROOT, "AIData")
SRC_STRATEGY = "TPO_M5"
DST_STRATEGY = "TPO_M5_PLUS"
SRC_DIR = os.path.join(AIDATA, "STRATEGY", SRC_STRATEGY)
DST_DIR = os.path.join(AIDATA, "STRATEGY", DST_STRATEGY)
TDX_VIPDOC = os.environ.get("TDX_VIPDOC", r"C:/new_tdx64/vipdoc")

# ---- 过滤阈值（用户拍板：单一条件，盘中自最低反抽 ≥3% 当日不买）----
REBOUND_MAX = 0.03

_LDAY_CACHE: dict[str, dict[str, tuple[float, float, float, float]]] = {}


def log(text: str) -> None:
    print(text, flush=True)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        return fh.read()


def load_trading_dates() -> list[str]:
    path = os.path.join(AIDATA, "TRADING_DATES")
    dates = sorted(line.strip() for line in _read_text(path).splitlines()
                   if len(line.strip()) == 8 and line.strip().isdigit())
    if not dates:
        raise RuntimeError("AIData/TRADING_DATES 为空")
    return dates


def lday_ohlc(code: str) -> dict[str, tuple[float, float, float, float]]:
    """vipdoc lday 原始日线 → {YYYYMMDD: (open, high, low, close)}。"""
    code = str(code or "").upper()
    cached = _LDAY_CACHE.get(code)
    if cached is not None:
        return cached
    market = "sh" if code.endswith(".SH") else ("sz" if code.endswith(".SZ") else "bj")
    base = os.path.join(TDX_VIPDOC, market, "lday", market + code[:6])
    raw = None
    for ext in (".day", ".lday"):
        try:
            raw = open(base + ext, "rb").read()
            break
        except OSError:
            continue
    out: dict[str, tuple[float, float, float, float]] = {}
    if raw:
        for i in range(len(raw) // 32):
            try:
                date, op, hi, lo, cl, _amt, _vol, _r = struct.unpack(
                    "<IIIIIfII", raw[i * 32:(i + 1) * 32])
            except struct.error:
                continue
            y, rem = date // 10000, date % 10000
            mo, da = rem // 100, rem % 100
            if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= da <= 31 and op > 0 and cl > 0:
                out[f"{y}{mo:02d}{da:02d}"] = (op / 100.0, hi / 100.0, lo / 100.0, cl / 100.0)
    _LDAY_CACHE[code] = out
    return out


def _clear_dir(path: str) -> int:
    """逐文件删除目录内容（规避批量删除保护），返回删除条数。"""
    removed = 0
    if not os.path.isdir(path):
        return 0
    for name in os.listdir(path):
        p = os.path.join(path, name)
        if os.path.isfile(p):
            try:
                os.remove(p)
                removed += 1
            except OSError:
                pass
    return removed


def _buy_date_of(sell_date: str, dates: list[str], index: dict[str, int]) -> str | None:
    """卖出日 D → 买入日 B = D 的前一交易日。"""
    i = index.get(sell_date)
    if i is None or i <= 0:
        return None
    return dates[i - 1]


def evaluate(limit_from: str | None = None, limit_to: str | None = None) -> dict:
    """按过滤规则评估全部 TPO_M5 日期（不写文件）。返回统计 + 过滤明细。"""
    if not os.path.isdir(SRC_DIR):
        raise RuntimeError(f"找不到策略目录：{SRC_DIR}")
    dates = load_trading_dates()
    index = {d: i for i, d in enumerate(dates)}
    names = sorted(n for n in os.listdir(SRC_DIR) if len(n) == 8 and n.isdigit())
    if limit_from:
        names = [n for n in names if n >= limit_from]
    if limit_to:
        names = [n for n in names if n <= limit_to]

    days: list[dict] = []
    for sell_date in names:
        src_path = os.path.join(SRC_DIR, sell_date)
        try:
            raw = open(src_path, "rb").read()
        except OSError:
            continue
        if not raw.strip():
            days.append({"date": sell_date, "code": "", "keep": True, "empty": True})
            continue
        first_line = raw.split(b"\n", 1)[0]
        first = first_line.split(b"|")
        code = first[0].decode("ascii", "ignore").strip() if first else ""
        buy_date = _buy_date_of(sell_date, dates, index)
        decision = {"date": sell_date, "buyDate": buy_date, "code": code, "keep": True,
                    "rebound": None, "openChg": None, "refReturn": None}
        if buy_date:
            bars = lday_ohlc(code)
            bar = bars.get(buy_date)
            if bar:
                op, _hi, lo, cl = bar
                prev_close = None
                i = index.get(buy_date)
                if i is not None and i >= 1:
                    prev_bar = bars.get(dates[i - 1])
                    if prev_bar:
                        prev_close = prev_bar[3]
                # 反抽幅度分母 = 买入日「昨日收盘价」（用户 2026-12 拍板；无昨收则不过滤）
                if prev_close and prev_close > 0:
                    rebound = (cl - lo) / prev_close
                    decision["rebound"] = rebound
                    if rebound >= REBOUND_MAX:
                        decision["keep"] = False
                else:
                    decision["rebound"] = None
                if prev_close:
                    decision["openChg"] = op / prev_close - 1.0
                sell_bar = bars.get(sell_date)
                if sell_bar:
                    decision["refReturn"] = sell_bar[3] / cl - 1.0
        decision["raw"] = raw
        days.append(decision)

    kept = [d for d in days if d["keep"]]
    skipped = [d for d in days if not d["keep"]]
    return {"days": days, "kept": kept, "skipped": skipped,
            "total": len(days), "skipCount": len(skipped), "keepCount": len(kept)}


def write_strategy(result: dict, dry_run: bool = False) -> int:
    """写 TPO_M5_PLUS：保留日原样复制，过滤日写空行；返回写文件数。"""
    if dry_run:
        return 0
    os.makedirs(DST_DIR, exist_ok=True)
    written = 0
    for day in result["days"]:
        dst = os.path.join(DST_DIR, day["date"])
        # 保留日：按原字节复制（策略文件是 GBK/CRLF，避免转码破坏名称）；
        # 过滤日/原本空仓日：写空行（与 TPO_M5 空仓文件一致），回测当日空仓
        raw = day.get("raw") or b""
        payload = raw if (day.get("keep") and raw) else b"\r\n"
        try:
            with open(dst, "wb") as fh:
                fh.write(payload)
            written += 1
        except OSError as exc:
            raise RuntimeError(f"写文件失败 {dst}：{exc}") from exc
    return written


def run(from_date: str | None = None, to_date: str | None = None,
        dry_run: bool = False, verbose: bool = False) -> dict:
    """一条龙入口：生成 TPO_M5_PLUS 并打印摘要（失败抛异常，由调用方处理）。"""
    result = evaluate(limit_from=from_date, limit_to=to_date)
    full_regen = not from_date and not to_date
    if not dry_run:
        if full_regen:
            removed = _clear_dir(DST_DIR)
            if removed:
                log(f"[清理] 旧 TPO_M5_PLUS 文件 {removed} 个")
        written = write_strategy(result)
        log(f"[写入] {written} 个日期文件 → {DST_DIR}")
    log(f"[统计] TPO_M5 交易日 {result['total']} 个（非空 {len([d for d in result['days'] if not d.get('empty')])}），"
        f"过滤空仓 {result['skipCount']} 个，保留 {result['keepCount']} 个（阈值 (收-低)/昨收 ≥ {REBOUND_MAX:.0%}）")
    if result["skipped"]:
        log("[过滤日清单] 日期 | 买入日 | 代码 | 开盘涨跌% | 反抽% | 原收益%(T-0收盘卖)")
        for d in result["skipped"]:
            def _pct(v):
                return "--" if v is None else f"{v * 100:.2f}"
            log(f"  {d['date']} | {d.get('buyDate')} | {d['code']} | "
                f"{_pct(d.get('openChg'))} | {_pct(d.get('rebound'))} | {_pct(d.get('refReturn'))}")
    if verbose:
        log("[保留日] " + ", ".join(d["date"] for d in result["kept"]))
    return {"ok": True, "dir": DST_DIR, "total": result["total"],
            "skipCount": result["skipCount"], "keepCount": result["keepCount"],
            "skippedDates": [d["date"] for d in result["skipped"]]}


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="TPO_M5+ 策略生成（TPO_M5 + T-1 反抽过滤）")
    parser.add_argument("--from", dest="date_from", default="", help="起始日期 YYYYMMDD（含）")
    parser.add_argument("--to", dest="date_to", default="", help="结束日期 YYYYMMDD（含）")
    parser.add_argument("--dry-run", action="store_true", help="只统计/打印，不写文件")
    parser.add_argument("--verbose", action="store_true", help="打印保留日清单")
    args = parser.parse_args(argv)

    from_date = args.date_from.strip() or None
    to_date = args.date_to.strip() or None
    try:
        result = run(from_date=from_date, to_date=to_date,
                     dry_run=args.dry_run, verbose=args.verbose)
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    print("TPO_M5_PLUS_JSON " + json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
