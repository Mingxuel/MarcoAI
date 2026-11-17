#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""单次网页导出任务（供 tools/export_retry.py 在子进程中调用，也可手动调试）。

任务类型：
    top   <YYYYMMDD>   涨停表导出 + 归档到 AIData/TOP_ORIGIN（复用 daily_update.export_top_once）
    sz100              SZ100 股票池导出 + 后处理 → AIData/INFO/SZ100.xlsx
    ok                 立即成功（连通性/包装器自测）
    sleep              长时间睡眠（超时/强杀自测）

用法（手动）：
    python tools/export_job.py top 2026-11-12
    python tools/export_job.py sz100
    python tools/export_job.py ok

环境变量（仅测试用）：
    EXPORT_JOB_FORCE_FAIL=1   任何任务立即抛错，用于验证「重试 2 次后跳过」

输出：最后一行 `EXPORT_JSON {...}`（供父进程/人工解析）。
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import sys
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)


def _load(name: str):
    """按路径加载 tools/<name>.py（避免 tools 不是包的问题）。"""
    path = os.path.join(TOOLS, name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _login_flow(timeout_s: int = 300) -> dict:
    """打开导出用 Edge 并等待用户手动登录一次（登录态保存到 .edge-profile，之后导出可复用）。"""
    tool = _load("tdx_sz100_export")
    te = tool._export_tool()
    te._ensure_playwright()
    from playwright.sync_api import sync_playwright
    ok, note = tool.ensure_browser()
    if not ok:
        return {"ok": False, "kind": "login", "error": f"浏览器未就绪：{note}"}
    print(f"[登录] {note}；请在打开的 Edge 窗口点「登录/注册」完成登录（最长等待 {timeout_s} 秒）...")
    page = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(tool.CDP_URL)
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(tool.query_url(), wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            import export_common
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                logged, _info = export_common.login_state(page)
                if logged:
                    print("[登录] 已检测到登录态，登录成功")
                    return {"ok": True, "kind": "login", "note": "已登录"}
                time.sleep(2)
            return {"ok": False, "kind": "login", "error": f"{timeout_s} 秒内未检测到登录"}
    finally:
        try:
            tool.close_browser()
        except Exception:
            pass


def run_job(kind: str, date_str: str | None = None) -> dict:
    """执行一次导出任务；成功/失败都返回 dict（含 ok）。"""
    if os.environ.get("EXPORT_JOB_FORCE_FAIL") == "1":
        raise RuntimeError("模拟失败：EXPORT_JOB_FORCE_FAIL=1")
    kind = (kind or "").strip().lower()
    if kind == "ok":
        return {"ok": True, "kind": "ok", "note": "noop success", "elapsed": 0}
    if kind == "sleep":
        time.sleep(600)
        return {"ok": True, "kind": "sleep"}
    if kind == "login":
        return _login_flow()
    if kind == "top":
        day = dt.date.fromisoformat(date_str) if date_str else dt.date.today()
        du = _load("daily_update")
        result = du.export_top_once(day)
        result = dict(result or {})
        result["kind"] = "top"
        return result
    if kind == "sz100":
        tool = _load("tdx_sz100_export")
        result = tool.run_export()
        result = dict(result or {})
        result["kind"] = "sz100"
        return result
    raise ValueError(f"未知导出任务类型：{kind}")


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("用法：python tools/export_job.py <top DATE | sz100 | ok | sleep>")
        return 1
    kind = args[0]
    date_str = args[1] if len(args) > 1 else None
    try:
        result = run_job(kind, date_str)
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        print("EXPORT_JSON " + json.dumps({"ok": False, "kind": kind,
                                           "error": f"{type(exc).__name__}: {exc}"},
                                          ensure_ascii=False))
        return 3
    print("EXPORT_JSON " + json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 4


if __name__ == "__main__":
    sys.exit(main())
