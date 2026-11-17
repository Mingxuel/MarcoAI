#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""网页导出的「子进程 + 超时强杀 + 重试」包装器。

run_with_timeout_retry(func, timeout=30, retries=2, cleanup=None, label="网页导出")
  · func：可调用对象（module 顶层函数或 functools.partial），返回 dict 且含 ok 字段；
  · 每次尝试在独立子进程（tools/export_worker.py）中执行，超过 timeout 秒 → 杀进程树；
  · 失败（超时 / 异常 / ok=False / 文件校验失败）自动重试，最多 retries 次尝试；
  · 全部失败 → 返回 {"ok": False, "skipped": True, ...}，调用方打印警告并继续；
  · 每次尝试结束都调用 cleanup()（默认 kill_browser_leftovers）保证关闭导出用 Edge；
  · 返回 {"ok", "skipped", "attempts":[{n, ok, timedOut, elapsed, error, log, logTail}], "result"}。

关于超时口径（用户明确）：
  · 「导出动作」的 30 秒限制在导出工具内部执行（点击导出 → 等下载 ≤ 20s，动作段 ≤30s）；
  · 「等待用户登录」单独计时（默认 300s，EXP... 见 EXPORT_LOGIN_WAIT），不计入 30s；
  · 因此调用方通常传 timeout = 登录等待 + 30 + 余量（见 daily_update / Run.py）。

设计原因：网页导出依赖 Playwright 与外部站点，任何一步（登录、资源 404、下载、校验）
都可能卡住；用子进程隔离才能可靠地按超时杀掉并从干净状态重试，主流程不会被挂死。
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
TMP_DIR = os.path.join(ROOT, ".tools", "tmp")
WORKER = os.path.join(TOOLS, "export_worker.py")


def log(text: str) -> None:
    print(text, flush=True)


# ---------------------------------------------------------------- 进程/浏览器清理
def _ps_count(command: str) -> int:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=30).stdout.strip()
        return int(out.splitlines()[-1]) if out else 0
    except Exception:
        return 0


_EDGE_PROCS = ("Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
               "Where-Object { $_.CommandLine -like '*\\.edge-profile*' }")


def count_browser_leftovers() -> int:
    return _ps_count(f"({_EDGE_PROCS} | Measure-Object).Count")


def kill_browser_leftovers() -> int:
    """杀掉导出专用 .edge-profile Edge（不影响用户日常 Edge），返回残留数（应为 0）。"""
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"{_EDGE_PROCS} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"],
            capture_output=True, timeout=30)
    except Exception:
        pass
    time.sleep(0.5)
    return count_browser_leftovers()


def kill_process_tree(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30)
    except Exception:
        try:
            os.kill(pid, 9)
        except Exception:
            pass


def _tail(path: str, n: int = 900) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()[-n:]
    except OSError:
        return ""


# ---------------------------------------------------------------- 子进程规格
def _func_spec(func) -> dict:
    """把可调用对象拆成可 JSON 传递的 (module, name, args, kwargs)。"""
    if isinstance(func, functools.partial):
        target = func.func
        args = list(func.args)
        kwargs = dict(func.keywords or {})
    else:
        target = func
        args = []
        kwargs = {}
    module = getattr(target, "__module__", None)
    name = getattr(target, "__name__", None)
    if not module or not name:
        raise TypeError(f"无法序列化导出函数：{func!r}")
    spec = {"module": module, "name": name, "args": args, "kwargs": kwargs}
    json.dumps(spec, ensure_ascii=False)  # 提前校验可序列化
    return spec


def _parse_result(output: str) -> dict | None:
    for line in reversed((output or "").splitlines()):
        line = line.strip()
        if line.startswith("EXPORT_JSON "):
            try:
                return json.loads(line[len("EXPORT_JSON "):])
            except json.JSONDecodeError:
                return None
    return None


# ---------------------------------------------------------------- 主入口
def run_with_timeout_retry(func, timeout: float = 30, retries: int = 2,
                           cleanup=None, label: str = "网页导出") -> dict:
    """在子进程中带超时执行 func，失败自动重试；返回尝试清单与最终结果。"""
    cleanup = cleanup or kill_browser_leftovers
    spec_json = json.dumps(_func_spec(func), ensure_ascii=False)
    attempts: list[dict] = []
    last_result = None
    total = max(1, int(retries))
    for n in range(1, total + 1):
        t0 = time.time()
        os.makedirs(TMP_DIR, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(TMP_DIR, f"export_{label}_{stamp}_{n}.log")
        timed_out = False
        result = None
        output = ""
        rc = None
        try:
            env = os.environ.copy()
            env.setdefault("PYTHONIOENCODING", "utf-8")
            proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", WORKER, spec_json],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
            )
            try:
                raw, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                log(f"[{label}] 第 {n} 次尝试超时（{timeout}s），终止子进程 {proc.pid} ...")
                kill_process_tree(proc.pid)
                try:
                    raw, _ = proc.communicate(timeout=10)
                except Exception:
                    raw = b""
            output = (raw or b"").decode("utf-8", "replace")
            rc = proc.returncode
            result = _parse_result(output)
            try:
                with open(log_path, "w", encoding="utf-8", errors="replace") as fh:
                    fh.write(output)
            except OSError:
                pass
        except Exception as exc:  # 启动失败等
            output = f"{type(exc).__name__}: {exc}"
            result = {"ok": False, "error": output}

        leftovers = cleanup()
        elapsed = round(time.time() - t0, 2)
        ok = (not timed_out) and bool(result and result.get("ok"))
        error = None
        if timed_out:
            error = f"超时 {timeout}s（已杀子进程）"
        elif result is None:
            error = f"子进程无有效返回（退出码 {rc}）"
        elif not ok:
            raw_error = str((result or {}).get("error") or "ok=False").strip()
            lines = [ln for ln in raw_error.splitlines() if ln.strip()]
            error = " | ".join(lines[-3:]) if lines else "ok=False"
        attempt = {"n": n, "ok": ok, "timedOut": timed_out, "elapsed": elapsed,
                   "error": error, "log": log_path, "logTail": _tail(log_path),
                   "browserLeftovers": leftovers, "returncode": rc}
        attempts.append(attempt)
        last_result = result
        if ok:
            log(f"[{label}] 第 {n} 次尝试成功（{elapsed}s）")
            return {"ok": True, "skipped": False, "attempts": attempts,
                    "result": result, "label": label}
        log(f"[{label}] 第 {n} 次尝试失败（{elapsed}s）：{error}")
        for line in attempt["logTail"].splitlines()[-8:]:
            log(f"[{label}]   | {line}")

    summary = "；".join(f"第{a['n']}次：{a['error']}" for a in attempts)
    log(f"[{label}] ⚠ 连续 {total} 次失败，已跳过（{summary}）")
    return {"ok": False, "skipped": True, "attempts": attempts,
            "result": last_result, "label": label, "error": summary}
