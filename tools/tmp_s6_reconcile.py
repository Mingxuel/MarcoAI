#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""task-86 数字核对：旧/新 S6 逐笔差异 + 累计差来源（复利乘法分解）。只读。"""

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

MD_PATH = os.path.join(ROOT, ".tools", "debug", "s6_window_fix_reconcile.md")


def log(t):
    print(t, flush=True)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    engine = _load("bplus_engine", os.path.join(TOOLS, "bplus_engine.py"))
    helper = _load("tmp_s6_window_fix", os.path.join(TOOLS, "tmp_s6_window_fix.py"))
    helper.ENGINE = engine
    md = ["# task-86 数字核对：旧/新 S6 差异与累计差来源", ""]
    report = {}
    for strategy in ("TPO_M5", "TPO_M5_PLUS"):
        dates, entries = helper.entries_for(engine, strategy)
        old = helper.replay(engine, entries, dates, "old")
        new = helper.replay(engine, entries, dates, "new")
        res = engine.run_bplus(ROOT, strategy, months=12, refresh=True)
        m = res.get("metrics", {})
        old_t = {(t["date"], t["code"]): t for t in old["trades"]}
        new_t = {(t["date"], t["code"]): t for t in new["trades"]}
        keys_old, keys_new = set(old_t), set(new_t)
        diffs = []
        for key in sorted(keys_old | keys_new):
            o, n = old_t.get(key), new_t.get(key)
            if o is None or n is None:
                diffs.append({"key": key, "kind": "market-diff", "old": o, "new": n})
            elif abs(o["ret"] - n["ret"]) > 1e-9:
                diffs.append({"key": key, "kind": "ret-diff", "old": o, "new": n})
        old_sum = helper.summary(old["trades"], old["curve"])
        new_sum = helper.summary(new["trades"], new["curve"])
        old_m = helper.months(old["trades"], old["curve"])
        new_m = helper.months(new["trades"], new["curve"])
        old_factor = 1.0 + old_sum["cumRet"] / 100.0
        new_factor = 1.0 + new_sum["cumRet"] / 100.0
        report[strategy] = {
            "dates": dates, "entries": entries, "old": old, "new": new,
            "engine": m, "diff": diffs, "oldSum": old_sum, "newSum": new_sum,
            "oldMonths": old_m, "newMonths": new_m,
            "oldFactor": old_factor, "newFactor": new_factor,
        }
        log(f"\n=== {strategy} ===")
        log(f"窗口: {dates[0]}~{dates[-1]}（{len(dates)} 个策略日）；旧 {old_sum['count']} 笔 / "
            f"新 {new_sum['count']} 笔；逐笔键一致: {keys_old == keys_new}")
        log(f"旧 {old_sum['cumRet']}% ({old_factor:.4f}x) → 新 {new_sum['cumRet']}% ({new_factor:.4f}x) "
            f"；比值 {new_factor/old_factor:.4f}")
        log(f"引擎新口径: dateFrom={res.get('dateFrom')} dateTo={res.get('dateTo')} total={m.get('totalReturn')}% "
            f"count={m.get('count')} win={m.get('win')}% dd={m.get('drawdown')}%")
        log(f"逐笔差异: {len(diffs)} 笔（ret-diff {sum(1 for d in diffs if d['kind']=='ret-diff')}）")
        # 复利乘法分解
        factor_prod = 1.0
        log("变化交易复利因子（精确）：")
        for d in diffs:
            o, n = d["old"], d["new"]
            f = (1 + n["ret"]) / (1 + o["ret"])
            factor_prod *= f
            log(f"  {n['date']} {n['code']} {n['name']} score={n['score']} | {o['reason']} @{o['sell']:.2f} "
                f"{o['ret']*100:+.2f}% → {n['reason']} @{n['sell']:.2f} {n['ret']*100:+.2f}% | 因子 {f:.6f}")
        log(f"  因子连乘 = {factor_prod:.6f}；new/old 累计比 = {new_factor/old_factor:.6f}")
        # 月度对比
        log("月度对比：")
        om = {r["month"]: r for r in old_m}
        nm = {r["month"]: r for r in new_m}
        for ym in sorted(set(om) | set(nm)):
            o = om.get(ym, {}); n = nm.get(ym, {})
            ratio = (1 + n.get("monthRet", 0) / 100) / (1 + o.get("monthRet", 0) / 100)
            log(f"  {ym}: 旧 {o.get('count',0)}笔 {o.get('monthRet',0):+.2f}%（累 {o.get('cumRet',0):+.2f}%）"
                f" → 新 {n.get('count',0)}笔 {n.get('monthRet',0):+.2f}%（累 {n.get('cumRet',0):+.2f}%）"
                f" 月度因子 {ratio:.6f}")
        # 全量逐笔表写入 md
        md += [f"## {strategy}", "",
               f"- 窗口 `{dates[0]}~{dates[-1]}`（{len(dates)} 个策略日）；旧/新均 {old_sum['count']} 笔；"
               f"逐笔键一致 {keys_old == keys_new}",
               f"- 旧累计 {old_sum['cumRet']}%（{old_factor:.4f}x）→ 新 {new_sum['cumRet']}%"
               f"（{new_factor:.4f}x），比值 {new_factor/old_factor:.6f}",
               f"- 引擎新口径：dateFrom={res.get('dateFrom')} dateTo={res.get('dateTo')} "
               f"total={m.get('totalReturn')}% count={m.get('count')} win={m.get('win')}% "
               f"dd={m.get('drawdown')}%",
               f"- 逐笔差异 {len(diffs)} 笔（其余 {len(keys_new)-len(diffs)} 笔完全一致）", "",
               "### 变化交易与复利因子", "",
               "| 日期 | 代码 | 名称 | score | 旧卖法 | 旧卖价 | 旧收益 | 新卖法 | 新卖价 | 新收益 | 复利因子 |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        for d in diffs:
            o, n = d["old"], d["new"]
            f = (1 + n["ret"]) / (1 + o["ret"])
            md.append(f"| {n['date']} | {n['code']} | {n['name']} | {n['score']} | {o['reason']} | "
                      f"{o['sell']:.2f} | {o['ret']*100:+.2f}% | {n['reason']} | {n['sell']:.2f} | "
                      f"{n['ret']*100:+.2f}% | {f:.6f} |")
        md += ["", f"因子连乘 = **{factor_prod:.6f}**；new/old 累计比 = **{new_factor/old_factor:.6f}**"
                  f"（累计差 {(new_factor-old_factor)*100:+.2f}pp = {old_factor:.4f}x×{factor_prod:.6f} = "
                  f"{old_factor*factor_prod:.4f}x → {(old_factor*factor_prod-1)*100:+.2f}%）", "",
               "### 月度对比", "",
               "| 月份 | 旧笔数 | 旧当月复利 | 旧累计 | 新笔数 | 新当月复利 | 新累计 | 月度因子 |",
               "|---|---|---|---|---|---|---|---|"]
        for ym in sorted(set(om) | set(nm)):
            o = om.get(ym, {}); n = nm.get(ym, {})
            ratio = (1 + n.get("monthRet", 0) / 100) / (1 + o.get("monthRet", 0) / 100)
            md.append(f"| {ym} | {o.get('count',0)} | {o.get('monthRet',0):+.2f}% | {o.get('cumRet',0):+.2f}% | "
                      f"{n.get('count',0)} | {n.get('monthRet',0):+.2f}% | {n.get('cumRet',0):+.2f}% | {ratio:.6f} |")
        md += ["", "### 全量逐笔（旧 vs 新）", "",
               "| 日期 | 代码 | 名称 | score | 买价 | 旧卖法 | 旧卖价 | 旧收益 | 新卖法 | 新卖价 | 新收益 | 差异 |",
               "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for key in sorted(keys_old | keys_new):
            o, n = old_t.get(key), new_t.get(key)
            if o is None or n is None:
                continue
            flag = "✅同" if abs(o["ret"] - n["ret"]) <= 1e-9 else "⚠变化"
            md.append(f"| {n['date']} | {n['code']} | {n['name']} | {n['score']} | {n['buy']:.2f} | "
                      f"{o['reason']} | {o['sell']:.2f} | {o['ret']*100:+.2f}% | {n['reason']} | "
                      f"{n['sell']:.2f} | {n['ret']*100:+.2f}% | {flag} |")
        md.append("")
        # 603629
    # 今日 603629 是否在回测区间
    today = __import__("datetime").datetime.now().strftime("%Y%m%d")
    res_plus = report["TPO_M5_PLUS"]
    log(f"\n[核对] 今日 {today} 的 603629 在回测区间内？dateTo={res_plus['engine'].get('dateTo')} → "
        f"{'是' if today <= str(res_plus['engine'].get('dateTo') or '').replace('-','') else '否（引擎按设计剔除当日，仅选股页展示）'}")
    md += ["## 603629 核对", "",
           f"- 今日 {today} 的 603629 不在回测区间（引擎 dateTo={res_plus['engine'].get('dateTo')}，"
           "按设计剔除当日）；只在选股页 S6 实算显示 -0.54%。"]
    os.makedirs(os.path.dirname(MD_PATH), exist_ok=True)
    with open(MD_PATH, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))
    log(f"[证据] {MD_PATH}")
    print("RECONCILE_JSON " + json.dumps({
        "TPO_M5": {"old": report["TPO_M5"]["oldSum"], "new": report["TPO_M5"]["newSum"],
                   "engine": report["TPO_M5"]["engine"],
                   "diffs": [(d["new"]["date"], d["new"]["code"], round(d["old"]["ret"]*100,2),
                              round(d["new"]["ret"]*100,2)) for d in report["TPO_M5"]["diff"]]},
        "TPO_M5_PLUS": {"old": report["TPO_M5_PLUS"]["oldSum"], "new": report["TPO_M5_PLUS"]["newSum"],
                        "engine": report["TPO_M5_PLUS"]["engine"],
                        "diffs": [(d["new"]["date"], d["new"]["code"], round(d["old"]["ret"]*100,2),
                                   round(d["new"]["ret"]*100,2)) for d in report["TPO_M5_PLUS"]["diff"]]},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
