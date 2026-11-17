#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""由日线聚合生成周线 / 月线数据（AIData/1W、AIData/1MONTH；指数 → INDEX_1W、INDEX_1MONTH）。

背景
----
通达信本地 vipdoc 只有 lday（日线）/fzline（5m）/minline（1m），**没有周线/月线文件**
（客户端里的周/月线是由日线合成的）。因此这里由本地日线自行聚合。

口径（用户确认）
----------------
  · 周线：周一~周五为一周（Python `date.isocalendar()` 的 ISO 年 + 周号）；即使某周只
    有 1 个交易日，也输出 1 条；
  · 月线：自然月（YYYYMM），当月有交易就输出 1 条；
  · 日期 = 该周/月**最后一个交易日**；
  · open = 首日 open，high = 区间最高，low = 区间最低，close = 末日 close，
    volume/amount = 区间合计；
  · 输出格式与 `AIData/1D/<code>` 的 25 列完全对齐；不重要的衍生列按以下规则重算
    （详见本文件头与 AIData/1W/README.md）：
        pre_close = 上一周期 close，首周期为 0.00
        is_top    = 区间内任一交易日涨停 → 1（该周/月有涨停）
        is_toped  = 区间内任一日触及涨停 → 1
        ratio     = (close / pre_close − 1) × 100，保留 4 位
        is_up/is_down/is_red/is_green = 按周期 OHLC/ratio 重算
        is_volume_up/is_volume_down   = 本期 volume 对比上期 volume
        ma5/10/20/30/60/120           = 周期收盘的 N 期均线（满 N 期才算，否则 0.00）
        lian_ban  = 末日涨停则沿用末日连板数，否则 0
        is_bottom = 末日是否跌停
    编码/换行与 1D 相同（文本模式写 "\n"，Windows 下即 CRLF；内容为纯 ASCII 数字）。

数据源
------
  · 个股：`AIData/1D/<code>`（与看板显示日线同源，2535 只左右）
  · 指数：`AIData/INDEX/<code>`（指数加工日线，25 列同构；来自 INDEX_ORIGIN 加工）
    输出到 `AIData/INDEX_1W`、`AIData/INDEX_1MONTH`

用法
----
    python tools/build_periods.py                 # 全量重建 周线+月线（个股+指数）
    python tools/build_periods.py --period w      # 只生成周线
    python tools/build_periods.py --period mo     # 只生成月线
    python tools/build_periods.py --from 20261101 --to 20261113   # 调试/抽样：只写区间内周期行
    python tools/build_periods.py --dry-run       # 只打印计划与样例，不写文件
    python tools/build_periods.py --verbose       # 打印样例与耗时

退出码：0 成功；2 输入目录不存在；3 写入失败。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from decimal import Decimal, ROUND_HALF_UP

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIDATA = os.path.join(ROOT, "AIData")
DIR_1D = os.path.join(AIDATA, "1D")
DIR_INDEX = os.path.join(AIDATA, "INDEX")
OUT_DIRS = {
    ("stock", "w"): os.path.join(AIDATA, "1W"),
    ("stock", "mo"): os.path.join(AIDATA, "1MONTH"),
    ("index", "w"): os.path.join(AIDATA, "INDEX_1W"),
    ("index", "mo"): os.path.join(AIDATA, "INDEX_1MONTH"),
}

MA_PERIODS = (5, 10, 20, 30, 60, 120)
PERIOD_LABEL = {"w": "周线", "mo": "月线"}

README_TEXT = """# {title}

由 `{src}` 聚合生成（tools/build_periods.py），列结构与 `AIData/1D/<code>` 完全一致（25 列）。

- 周线：ISO 周（周一~周五）；只有 1 个交易日的周也输出 1 条；
- 月线：自然月；当月有交易就输出 1 条；
- 日期 = 该周/月最后一个交易日；
- open=首日开盘、high=区间最高、low=区间最低、close=末日收盘、volume/amount=区间合计；
- 衍生列口径：
  * pre_close=上一周期收盘，首周期 0.00；
  * is_top=区间内任一交易日涨停；is_toped=任一日触及涨停；
  * ratio=(close/pre_close-1)*100（4 位小数）；is_up/is_down/is_red/is_green 按周期 OHLC 重算；
  * is_volume_up/down=本期成交量对比上期；
  * ma5/10/20/30/60/120=周期收盘的 N 期均线（满 N 期才算，否则 0.00）；
  * lian_ban=末日涨停则沿用末日连板数，否则 0；is_bottom=末日是否跌停。
- 编码/换行与 1D 相同（文本模式 CRLF，纯 ASCII）。

> 这些衍生列只用于展示/辅助统计；策略与回测仍以 `AIData/1D` 为准。
"""


def log(text: str) -> None:
    print(text, flush=True)


# ---------------------------------------------------------------- 数值格式（与 1D 对齐）
def _round_price(value: float) -> float:
    """价格四舍五入到分（两步：3 位 → 2 位，ROUND_HALF_UP），与 SZ2001D._ROUND_PRICE 一致。"""
    d = Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(d)


def _fmt_num(value: float) -> str:
    """价格/量额的最简字符串表示（与 1D_ORIGIN 写入的 pandas 值 str() 风格一致）。"""
    v = float(value)
    if v == int(v) and abs(v) < 1e15:
        return str(int(v)) + ".0"
    return str(v)


def _fmt_amount(value: float) -> str:
    """成交额：先按 2 位小数四舍五入再转字符串（避免浮点求和尾差）。"""
    return _fmt_num(_round_price(value))


# ---------------------------------------------------------------- 日线读取
def _read_daily(path: str) -> list[dict]:
    """读 1D/INDEX 25 列日线 → [{date, open, high, low, close, volume, amount,
    pre_close, is_top, is_toped, lian_ban, is_bottom}, ...]（升序）。"""
    out: list[dict] = []
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            parts = line.strip().split("|")
            if len(parts) < 25:
                continue
            try:
                out.append({
                    "date": parts[0],
                    "open": float(parts[1]),
                    "high": float(parts[2]),
                    "low": float(parts[3]),
                    "close": float(parts[4]),
                    "volume": float(parts[5]),
                    "amount": float(parts[6]),
                    "is_top": int(float(parts[8])),
                    "is_toped": int(float(parts[9])),
                    "lian_ban": int(float(parts[23])),
                    "is_bottom": int(float(parts[24])),
                })
            except (ValueError, IndexError):
                continue
    return out


def _week_key(date_str: str) -> tuple[int, int]:
    d = dt.date(int(date_str[:4]), int(date_str[4:6]), int(date_str[6:8]))
    iso = d.isocalendar()
    return (iso[0], iso[1])


def _month_key(date_str: str) -> tuple[int, int]:
    return (int(date_str[:4]), int(date_str[4:6]))


def _group(daily: list[dict], period: str) -> list[list[dict]]:
    groups: list[list[dict]] = []
    cur_key = None
    for row in daily:
        key = _week_key(row["date"]) if period == "w" else _month_key(row["date"])
        if key != cur_key:
            groups.append([])
            cur_key = key
        groups[-1].append(row)
    return groups


def _aggregate(groups: list[list[dict]]) -> list[dict]:
    """把日线分组聚合为周期记录（含衍生列）。"""
    rows: list[dict] = []
    prev_close = 0.0
    prev_volume = 0.0
    closes: list[float] = []
    for group in groups:
        first, last = group[0], group[-1]
        open_ = first["open"]
        close = last["close"]
        high = max(x["high"] for x in group)
        low = min(x["low"] for x in group)
        volume = sum(x["volume"] for x in group)
        amount = sum(x["amount"] for x in group)
        is_top = 1 if any(x["is_top"] == 1 for x in group) else 0
        is_toped = 1 if any(x["is_toped"] == 1 for x in group) else 0
        pre_close = _round_price(prev_close) if prev_close > 0 else 0.0
        ratio = round((close - pre_close) / pre_close * 100.0, 4) if pre_close > 0 else 0.0
        is_up = 1 if ratio > 0 else 0
        is_down = 1 if ratio < 0 else 0
        is_red = 1 if close > open_ else 0
        is_green = 1 if close < open_ else 0
        is_volume_up = 1 if (prev_volume > 0 and volume > prev_volume) else 0
        is_volume_down = 1 if (prev_volume > 0 and volume < prev_volume) else 0
        closes.append(close)
        ma_values: list[float] = []
        for n in MA_PERIODS:
            window = closes[-n:]
            if len(window) == n:
                ma_values.append(_round_price(sum(window) / n))
            else:
                ma_values.append(0.0)
        lian_ban = last["lian_ban"] if last["is_top"] == 1 else 0
        rows.append({
            "date": last["date"], "open": open_, "high": high, "low": low, "close": close,
            "volume": volume, "amount": amount, "pre_close": pre_close, "ratio": ratio,
            "is_top": is_top, "is_toped": is_toped, "is_up": is_up, "is_down": is_down,
            "is_red": is_red, "is_green": is_green,
            "is_volume_up": is_volume_up, "is_volume_down": is_volume_down,
            "ma": ma_values, "lian_ban": lian_ban, "is_bottom": last["is_bottom"],
        })
        prev_close = close
        prev_volume = volume
    return rows


def _format_row(row: dict) -> str:
    """按 1D 的 25 列格式输出一行。"""
    fields = [
        row["date"],
        _fmt_num(row["open"]), _fmt_num(row["high"]), _fmt_num(row["low"]), _fmt_num(row["close"]),
        _fmt_num(row["volume"]), _fmt_amount(row["amount"]),
        f"{row['pre_close']:.2f}",
        str(row["is_top"]), str(row["is_toped"]), f"{row['ratio']:.4f}",
        str(row["is_up"]), str(row["is_down"]), str(row["is_red"]), str(row["is_green"]),
        str(row["is_volume_up"]), str(row["is_volume_down"]),
        *[f"{v:.2f}" for v in row["ma"]],
        str(row["lian_ban"]), str(row["is_bottom"]),
    ]
    return "|".join(fields)


# ---------------------------------------------------------------- 目录/写入
def _clear_dir(path: str) -> int:
    removed = 0
    if not os.path.isdir(path):
        return 0
    for name in os.listdir(path):
        p = os.path.join(path, name)
        if os.path.isfile(p) and name != "README.md":
            try:
                os.remove(p)
                removed += 1
            except OSError:
                pass
    return removed


def _write_readme(directory: str, title: str, src: str) -> None:
    try:
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "README.md"), "w", encoding="utf-8") as fh:
            fh.write(README_TEXT.format(title=title, src=src))
    except OSError:
        pass


# ---------------------------------------------------------------- 主流程
def _collect_codes(folder: str) -> list[str]:
    if not os.path.isdir(folder):
        return []
    return sorted(n for n in os.listdir(folder)
                  if os.path.isfile(os.path.join(folder, n)) and len(n) >= 8 and "." in n)


def _need_periods(period: str) -> list[str]:
    return ["w", "mo"] if period == "all" else [period]


def build(period: str = "all", date_from: str | None = None, date_to: str | None = None,
          dry_run: bool = False, verbose: bool = False) -> dict:
    """执行聚合；返回统计。period = w | mo | all。"""
    periods = _need_periods(period)
    if not os.path.isdir(DIR_1D):
        raise RuntimeError(f"找不到日线目录：{DIR_1D}")
    if not os.path.isdir(DIR_INDEX):
        log(f"[警告] 找不到指数日线目录：{DIR_INDEX}（将跳过指数周/月线）")
    partial = bool(date_from or date_to)
    stats = {"periods": periods, "partial": partial, "dryRun": dry_run,
             "sources": {"stock": 0, "index": 0}, "files": 0, "rows": {}}
    started = time.time()

    plan = (("stock", DIR_1D), ("index", DIR_INDEX))
    for kind, src_dir in plan:
        codes = _collect_codes(src_dir)
        if not codes:
            continue
        stats["sources"][kind] = len(codes)
        if not dry_run:
            for p in periods:
                os.makedirs(OUT_DIRS[(kind, p)], exist_ok=True)
                if not partial:
                    _clear_dir(OUT_DIRS[(kind, p)])
            for p in periods:
                _write_readme(OUT_DIRS[(kind, p)],
                              f"{PERIOD_LABEL[p]}（{'个股' if kind == 'stock' else '指数'}）",
                              src_dir.replace(ROOT + os.sep, "").replace(os.sep, "/") + "/")
        log(f"[{'个股' if kind == 'stock' else '指数'}] 来源 {src_dir}：{len(codes)} 个代码")

        for code in codes:
            daily = _read_daily(os.path.join(src_dir, code))
            if not daily:
                continue
            for p in periods:
                rows = _aggregate(_group(daily, p))
                if date_from:
                    rows = [r for r in rows if r["date"] >= date_from]
                if date_to:
                    rows = [r for r in rows if r["date"] <= date_to]
                stats["rows"][f"{kind}_{p}"] = stats["rows"].get(f"{kind}_{p}", 0) + len(rows)
                if dry_run or not rows:
                    continue
                out_path = os.path.join(OUT_DIRS[(kind, p)], code)
                try:
                    lines_out = [_format_row(row) for row in rows]
                    if partial and os.path.exists(out_path):
                        # 增量模式：保留区间外的旧行，只替换区间内，按日期排序后整文件重写
                        kept = []
                        with open(out_path, "r", encoding="utf-8-sig", errors="replace") as fh:
                            for line in fh:
                                line = line.strip()
                                if not line or len(line) < 8:
                                    continue
                                day = line[:8]
                                if (date_from and day < date_from) or (date_to and day > date_to):
                                    kept.append(line)
                        merged = kept + lines_out
                        merged.sort(key=lambda x: x[:8])
                        lines_out = merged
                    with open(out_path, "w") as fh:  # 默认编码 + 文本模式（与 1D 相同，CRLF）
                        for line in lines_out:
                            fh.write(line + "\n")
                    stats["files"] += 1
                except OSError as exc:
                    raise RuntimeError(f"写入失败 {out_path}: {exc}") from exc
            if verbose and code in ("600547.SH", "000002.SZ", "000300.SH"):
                for p in periods:
                    rows = _aggregate(_group(daily, p))
                    if len(rows) >= 2:
                        log(f"  样例 {code} {PERIOD_LABEL[p]} 共 {len(rows)} 条，最后两条：")
                        for r in rows[-2:]:
                            log("    " + _format_row(r))

    stats["elapsed"] = round(time.time() - started, 1)
    return stats


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="由日线聚合生成周线/月线（AIData/1W、AIData/1MONTH）")
    parser.add_argument("--period", default="all", choices=["w", "mo", "all"], help="周线/月线/两者（默认 all）")
    parser.add_argument("--from", dest="date_from", default="", help="只输出该日期之后的周期行 YYYYMMDD（调试/抽样）")
    parser.add_argument("--to", dest="date_to", default="", help="只输出该日期之前的周期行 YYYYMMDD（调试/抽样）")
    parser.add_argument("--dry-run", action="store_true", help="只统计/打印，不写文件")
    parser.add_argument("--verbose", action="store_true", help="打印样例与来源详情")
    args = parser.parse_args(argv)

    date_from = args.date_from.strip() or None
    date_to = args.date_to.strip() or None
    for v in (date_from, date_to):
        if v and (len(v) != 8 or not v.isdigit()):
            print(f"[错误] 日期需为 YYYYMMDD：{v}")
            return 1
    try:
        stats = build(period=args.period, date_from=date_from, date_to=date_to,
                      dry_run=args.dry_run, verbose=args.verbose)
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3

    plabel = "周线+月线" if args.period == "all" else PERIOD_LABEL[args.period]
    log(f"[汇总] {plabel}{'（dry-run，未写文件）' if args.dry_run else ''}："
        f"个股 {stats['sources']['stock']} 只、指数 {stats['sources']['index']} 个，"
        f"写文件 {stats['files']} 个，行数 {stats['rows']}，耗时 {stats['elapsed']}s")
    for key, out in OUT_DIRS.items():
        if key[1] in stats["periods"]:
            log(f"  → {out}")
    print("PERIODS_JSON " + json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
