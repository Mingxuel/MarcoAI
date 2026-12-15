#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""每日盘后更新总控（供「每日更新大师」小美在交易日 15:50 后执行）。

顺序：
  0. 交易日校验（非交易日直接跳过）
  1. 网页导出当日涨停股 xlsx → AIData/TOP_ORIGIN（内容相同则跳过；不同则先备份 .bak 再覆盖）
  2. 通达信本地数据：默认【跳过检测】（数据由用户手动「盘后数据下载」）；
     需要自动检测/尝试刷新时加 --with-tdx（校验 1d/5m 是否到当日，不新鲜则 NEEDS_MANUAL）。
  3. 指数/宽基 5m 全量导出 → AIData/INDEX_5M（回测用；失败只告警）。
  4. 一条龙更新（复用 Run.py 的现有逻辑）：UPDATE_ALL(最近12个月涨停股口径)。
     同花顺板块默认【自动更新】（--no-ths 可跳过）；Gitee 默认不上传（--with-git）。
  5. 由日线聚合生成周线/月线 → AIData/1W、1MONTH（个股）与 INDEX_1W、INDEX_1MONTH（指数）。
  6. 生成 TPO_M5+ 策略数据 → AIData/STRATEGY/TPO_M5_PLUS（TPO_M5 + T-1 (收-低)/昨收≥3% 过滤；失败不阻断）。
  7. 生成下一交易日名单（默认策略 TPO_M5+）→ AIData/NEXT_DAY/strategy.json；另出 TPO_M5 对照 strategy_tpom5.json。
  8. 重启新 UI 服务（dashboard_server，8765）。

用法：
    python tools/daily_update.py --dry-run           # 只体检，不动数据
    python tools/daily_update.py                     # 正式执行（同花顺自动、Gitee 跳过）
    python tools/daily_update.py --with-tdx          # 顺便自动检测/刷新通达信本地数据
    python tools/daily_update.py --no-ths            # 不同花顺
    python tools/daily_update.py --with-git          # 需要时上传 Gitee

结果：控制台摘要 + logs/daily_update_<时间>.json（机器可读）+ 同名 .log（全过程输出）。
退出码：0 成功/非交易日跳过；2 通达信数据未就绪需人工；3 网页导出失败；4 一条龙失败。
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import functools
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIDATA = os.path.join(ROOT, "AIData")
TOP_ORIGIN = os.path.join(AIDATA, "TOP_ORIGIN")
LOGS = os.path.join(ROOT, "logs")
DOWNLOADS = os.path.join(os.path.expanduser("~"), "Downloads")

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = os.path.join(ROOT, ".edge-profile")
CDP_URL = "http://127.0.0.1:9333"
CDP_WAIT = 25

TDX_PLUGIN = os.environ.get("TDX_PLUGIN_PATH", r"C:\new_tdx64\PYPlugins\user")
TDX_VIPDOC = os.path.join(os.path.dirname(os.path.dirname(TDX_PLUGIN)), "vipdoc")
TDX_SAMPLES = ("600000.SH", "000001.SZ")

TOOLS = os.path.join(ROOT, "tools")
_log_file = None


def log(text: str) -> None:
    print(text, flush=True)
    if _log_file:
        try:
            _log_file.write(text + "\n")
            _log_file.flush()
        except Exception:
            pass


def _load_tool(name: str):
    path = os.path.join(TOOLS, name + ".py")
    spec = importlib.util.spec_from_file_location(f"_tool_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _load_regular_tool(name: str):
    """以标准模块名导入 tools/<name>.py（供 multiprocessing 子进程 spawn 反序列化函数）。"""
    import importlib
    if TOOLS not in sys.path:
        sys.path.insert(0, TOOLS)
    return importlib.import_module(name)


def _xlsx_name(day: dt.date) -> str:
    return f"主板，{day.year}年{day.month}月{day.day:02d}日涨停所有股.xlsx"


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------- 步骤 0：交易日 ----------------
def _trading_day_via_tq(key: str) -> bool | None:
    """本地交易日历文件可能只更新到上一次运行；用常驻的通达信日历现场确认。"""
    try:
        sys.path.insert(0, TDX_PLUGIN)
        from tqcenter import tq

        tq.initialize(os.path.abspath(__file__))
        dates = tq.get_trading_dates(market="SH", start_time=key, end_time=key, count=-1)
        try:
            tq.close()
        except Exception:
            pass
        values = dates.values() if isinstance(dates, dict) else dates
        normalized = set()
        for item in values or []:
            text = str(item).replace("-", "").strip()
            if len(text) >= 8:
                normalized.add(text[:8])
        if key in normalized:
            return True
        if normalized:
            return False
        return None
    except Exception:
        return None


def check_trading_day(day: dt.date) -> tuple[bool | None, str]:
    path = os.path.join(AIDATA, "TRADING_DATES")
    if not os.path.exists(path):
        return False, "AIData/TRADING_DATES 不存在"
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        dates = {line.strip() for line in fh if line.strip()}
    key = day.strftime("%Y%m%d")
    latest = max(dates) if dates else "?"
    if key in dates:
        return True, f"{key} 在交易日历中"

    api = _trading_day_via_tq(key)
    if api is True:
        return True, f"{key} 经通达信日历确认是交易日（本地文件未含）"
    if api is False:
        return False, f"{key} 经通达信日历确认非交易日"
    if day.weekday() >= 5:
        return False, f"{key} 是周末"
    return None, f"{key} 不在本地交易日历（最新 {latest}），通达信日历暂未返回；先试导出以确认是否交易日"


# ---------------- 步骤 1：网页导出 + 归档 ----------------
def _cdp_alive() -> bool:
    try:
        with urllib.request.urlopen(CDP_URL + "/json/version", timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_browser(day: dt.date) -> tuple[bool, str]:
    if _cdp_alive():
        return True, "调试端口已在线"
    if not os.path.exists(EDGE):
        return False, f"找不到 Edge：{EDGE}"
    # 关掉下载确认/拦截（需在 Edge 未运行时写 profile）
    try:
        _load_tool("export_common").prepare_edge_profile_prefs()
    except Exception:
        pass
    msg = _xlsx_name(day).replace(".xlsx", "")
    url = f"https://wenda.tdx.com.cn/site/wenda/stock_index.html?message={urllib.parse.quote(msg)}"
    download_args = []
    try:
        download_args = _load_tool("export_common").EDGE_DOWNLOAD_FEATURE_ARGS
    except Exception:
        pass
    subprocess.Popen([
        EDGE,
        "--remote-debugging-port=9333",
        "--remote-allow-origins=*",
        f"--user-data-dir={EDGE_PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        *download_args,
        url,
    ])
    deadline = time.time() + CDP_WAIT
    while time.time() < deadline:
        if _cdp_alive():
            return True, "已启动普通模式 Edge"
        time.sleep(1)
    return False, "Edge 调试端口未就绪"


def close_browser() -> str:
    """关闭网页导出用的专用 Edge（只杀 --user-data-dir=.edge-profile 的进程，不动用户日常 Edge）。"""
    try:
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" -ErrorAction SilentlyContinue | "
            "Where-Object { $_.CommandLine -like '*\\.edge-profile*' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       capture_output=True, text=True, timeout=60)
        time.sleep(1)
        return "导出用浏览器已关闭"
    except Exception as exc:
        return f"关闭浏览器失败：{type(exc).__name__}"


def verify_download(source: str, day: dt.date) -> tuple[bool, str]:
    """按固定文件名 + 工作表名日期双重确认下载的是目标日期的数据。"""
    expected = _xlsx_name(day)
    actual = os.path.basename(source)
    if actual != expected:
        return False, f"文件名不符：{actual}（期望 {expected}）"
    try:
        from openpyxl import load_workbook

        wb = load_workbook(source)
        sheet = wb.sheetnames[0] if wb.sheetnames else ""
        wb.close()
    except Exception as exc:
        return False, f"打开 xlsx 失败：{type(exc).__name__}: {exc}"
    key = day.strftime("%Y%m%d")
    if key not in sheet:
        return False, f"工作表名不含日期 {key}：{sheet}"
    return True, f"文件名与工作表日期校验通过（{sheet}）"


def export_top_once(day: dt.date) -> dict:
    """【单次尝试】网页导出涨停表 → 校验 → 归档 AIData/TOP_ORIGIN；失败返回 ok=False。

    不含超时/重试（由 step_export / export_retry 包装）；供 export_job 子进程调用。
    """
    name = _xlsx_name(day)
    source = os.path.join(DOWNLOADS, name)
    target = os.path.join(TOP_ORIGIN, name)
    os.makedirs(TOP_ORIGIN, exist_ok=True)

    ok, note = ensure_browser(day)
    if not ok:
        return {"ok": False, "error": note}
    log(f"[1/8] 浏览器：{note}")

    login_wait = int(os.environ.get("EXPORT_LOGIN_WAIT", "300"))
    tool = _load_tool("tdx_top_export")
    try:
        code = tool._export(day, DOWNLOADS, login_wait=login_wait, timeout=20, headless=False, attach=True)
    finally:
        close_note = close_browser()
        log(f"[1/8] {close_note}")

    if code != 0:
        return {"ok": False, "error": f"导出脚本退出码 {code}（2=需登录，4=无下载）", "browser": close_note}
    if not os.path.exists(source):
        return {"ok": False, "error": "下载文件未找到（未触发下载或落盘位置异常）", "browser": close_note}

    verify_ok, verify_note = verify_download(source, day)
    log(f"[1/8] {verify_note}")
    if not verify_ok:
        return {"ok": False, "error": verify_note, "browser": close_note}

    if os.path.exists(target):
        if _sha256(source) == _sha256(target):
            os.remove(source)
            return {"ok": True, "note": "TOP_ORIGIN 已存在同内容文件，跳过",
                    "path": target, "browser": close_note, "verify": verify_note}
        backup = target + ".bak"
        shutil.copy2(target, backup)
        log(f"[1/8] 已备份旧文件 → {os.path.basename(backup)}")
        os.remove(target)
    shutil.move(source, target)
    return {"ok": True, "path": target, "sha256": _sha256(target),
            "browser": close_note, "verify": verify_note}


def step_export(day: dt.date, dry_run: bool) -> dict:
    """步骤 1：网页导出涨停表 → AIData/TOP_ORIGIN。

    未登录时等待手动登录（≤300s，单独计时）；导出动作 10 秒超时；失败自动重试 1 次（共 2 次）；
    两次失败 → 跳过并警告（不阻断后续）。
    """
    name = _xlsx_name(day)
    source = os.path.join(DOWNLOADS, name)
    target = os.path.join(TOP_ORIGIN, name)
    os.makedirs(TOP_ORIGIN, exist_ok=True)

    if dry_run:
        exists = os.path.exists(source)
        return {"step": "export", "ok": True, "dry_run": True,
                "note": f"将导出 {name}；Downloads 现有={'是' if exists else '否'}；"
                        f"TOP_ORIGIN 现有={'是' if os.path.exists(target) else '否'}；"
                        f"未登录时等待手动登录（≤300s，单独计时）；导出动作 10s 超时；"
                        f"失败重试 1 次，两次失败则跳过"}

    retry = _load_tool("export_retry")
    job = _load_regular_tool("export_job")
    login_wait = int(os.environ.get("EXPORT_LOGIN_WAIT", "300"))
    func = functools.partial(job.run_job, "top", day.isoformat())
    # 超时口径：登录等待单独计时，导出动作 10s + 余量；未登录时最多等 login_wait 再走动作
    wrapped = retry.run_with_timeout_retry(func, timeout=login_wait + 45, retries=2, label="涨停表导出")
    attempts = wrapped.get("attempts") or []
    for a in attempts:
        state = "成功" if a.get("ok") else "失败"
        extra = "" if a.get("ok") else f"：{a.get('error')}"
        log(f"[1/8] 涨停表导出 第{a.get('n')}次 {state}（{a.get('elapsed')}s）{extra}")
    if not wrapped.get("ok"):
        log("[警告] ⚠ 涨停表网页导出失败，已跳过（其他步骤继续）")
        return {"step": "export", "ok": False, "skipped": True,
                "error": wrapped.get("error"), "attempts": attempts}
    result = dict(wrapped.get("result") or {})
    result.pop("kind", None)
    result["step"] = "export"
    result["attempts"] = attempts
    return result


# ---------------- 步骤 2：通达信本地数据 ----------------
def _tdx_last_date(code: str, period: str) -> str | None:
    tool = _load_tool("tdx_refresh")
    path = tool._local_file(code, period)
    last = tool._last_date(path, period)
    return None if last in (None, "无文件", "解析失败") else last


def tdx_is_fresh(day: dt.date) -> tuple[bool, list[str]]:
    want_day = day.strftime("%Y-%m-%d")
    problems: list[str] = []
    for code in TDX_SAMPLES:
        for period in ("1d", "5m"):
            last = _tdx_last_date(code, period)
            if last is None:
                problems.append(f"{code} {period}: 无本地数据")
                continue
            normalized = last
            if period == "1d" and len(last) == 8 and last.isdigit():
                normalized = f"{last[:4]}-{last[4:6]}-{last[6:]}"
            if normalized[:10] != want_day:
                problems.append(f"{code} {period}: 本地最新 {last}，未到 {want_day}")
    return not problems, problems


def step_tdx(day: dt.date, skip: bool, dry_run: bool) -> dict:
    fresh, problems = tdx_is_fresh(day)
    if dry_run:
        if skip:
            return {"step": "tdx", "ok": True, "dry_run": True, "skipped": True,
                    "fresh": fresh, "problems": problems,
                    "note": "默认跳过自动刷新（仍校验是否当日最新：不新鲜会提示手动盘后下载）"}
        return {"step": "tdx", "ok": True, "dry_run": True, "fresh": fresh, "problems": problems}
    if skip:
        if not fresh:
            log("[2/8] 通达信本地数据不是当日最新：请先手动执行「盘后数据下载」")
            return {"step": "tdx", "ok": False, "needs_manual": True, "problems": problems,
                    "error": "通达信本地数据未到当日，请手动执行：选项 → 盘后数据下载（勾选日线+5分钟），然后重跑"}
        log("[2/8] 通达信数据已就绪（用户手动下载），跳过自动刷新")
        return {"step": "tdx", "ok": True, "skipped": True, "fresh": True}
    if fresh:
        return {"step": "tdx", "ok": True, "note": "本地数据已是当日最新"}

    # 先尝试官方代码接口（实测可能无效，仍保留尝试并如实校验）
    log("[2/8] 本地数据未就绪，尝试 tqcenter.refresh_kline ...")
    try:
        subprocess.run(
            [sys.executable, os.path.join(TOOLS, "tdx_refresh.py"),
             "--codes", ",".join(TDX_SAMPLES), "--periods", "1d,5m"],
            cwd=ROOT, timeout=300, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    except Exception as exc:
        log(f"[2/8] refresh_kline 调用异常：{type(exc).__name__}: {exc}")

    fresh, problems = tdx_is_fresh(day)
    if fresh:
        return {"step": "tdx", "ok": True, "note": "refresh_kline 后本地数据已就绪"}
    return {
        "step": "tdx", "ok": False, "needs_manual": True,
        "error": "通达信本地数据仍不是当日最新，请手动执行：选项 → 盘后数据下载（勾选日线+5分钟）",
        "problems": problems,
    }


# ---------------- 步骤 3：指数/宽基 5m 全量 ----------------
def step_index_5m(dry_run: bool) -> dict:
    """把指数/宽基/相关 ETF 的 5m 全量从通达信本地导出到 AIData/INDEX_5M（回测用）。"""
    if dry_run:
        return {"step": "index_5m", "ok": True, "dry_run": True,
                "note": "将把 AIData/INDEX_5M_CODES 里的指数/宽基/ETF 5m 全量导出（当前 17 个）"}
    log("[3/8] 导出指数/宽基 5m 全量 → AIData/INDEX_5M ...")
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(TOOLS, "export_index_5m.py")],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        )
    except Exception as exc:
        return {"step": "index_5m", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    tail = (proc.stdout or "").strip().splitlines()[-1:] or [""]
    if proc.returncode != 0:
        return {"step": "index_5m", "ok": False, "error": (proc.stderr or proc.stdout or "")[-500:]}
    log(f"[3/8] {tail[0]}")
    return {"step": "index_5m", "ok": True, "note": tail[0]}


# ---------------- 步骤 4：一条龙 ----------------
def step_pipeline(day: dt.date, months: int, with_ths: bool, with_git: bool, dry_run: bool) -> dict:
    if dry_run:
        try:
            sys.path.insert(0, ROOT)
            import Run as R  # noqa: F401
            scope = R._top_codes_in_period(months)
            result = {"step": "pipeline", "ok": True, "dry_run": True,
                      "note": f"将更新：scope 股票 {len(scope)} 只，5M 最近 {R._RECENT_DAYS_5M} 个交易日；"
                              f"同花顺={'开' if with_ths else '关'}，Gitee={'开' if with_git else '关'}"}
            return result
        except Exception as exc:
            return {"step": "pipeline", "ok": False, "dry_run": True, "error": f"{type(exc).__name__}: {exc}"}

    log(f"[4/8] 一条龙更新开始（scope=近{months}个月涨停股，含 5M 窗口下载）...")
    started = time.time()
    sys.path.insert(0, ROOT)
    import Run as R

    scope = sorted(R._top_codes_in_period(months))
    log(f"[4/8] 圈定股票 {len(scope)} 只")
    R._do_update(scope_codes=scope, recent_days_5m=R._RECENT_DAYS_5M)
    log(f"[4/8] 数据更新完成（{time.time() - started:.0f}s）")

    if with_ths:
        try:
            res = R.CMD_UPDATE_THS("TPO_M5")
            log(f"[4/8] 同花顺板块：{res}")
        except Exception as exc:
            log(f"[4/8] 同花顺板块失败（不阻断）：{type(exc).__name__}: {exc}")
    else:
        log("[4/8] 同花顺已跳过（--no-ths）")

    if with_git:
        try:
            R._git_push("origin", commit_msg="chore: 每日自动更新 " + dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            log("[4/8] 已上传 Gitee")
        except Exception as exc:
            log(f"[4/8] Gitee 上传失败（不阻断）：{type(exc).__name__}: {exc}")
    else:
        log("[4/8] Gitee 已暂时屏蔽（仓库约 1.9GB 超出配额；需要上传时加 --with-git）")

    return {"step": "pipeline", "ok": True, "duration_s": round(time.time() - started, 1)}


# ---------------- 步骤 5：生成周线/月线（日线聚合） ----------------
def step_build_periods(dry_run: bool) -> dict:
    """由 AIData/1D、AIData/INDEX 聚合生成周线/月线（子进程 tools/build_periods.py；失败不阻断）。"""
    if dry_run:
        note = "将由日线聚合周线/月线：AIData/1W、1MONTH（个股）+ INDEX_1W、INDEX_1MONTH（指数）"
        log("[5/8] " + note)
        return {"step": "periods", "ok": True, "dry_run": True, "note": note}
    log("[5/8] 生成周线/月线（日线聚合）...")
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(TOOLS, "build_periods.py")],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
        )
    except Exception as exc:
        return {"step": "periods", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    payload: dict | None = None
    for line in reversed((proc.stdout or "").strip().splitlines()):
        if line.startswith("PERIODS_JSON "):
            try:
                payload = json.loads(line[len("PERIODS_JSON "):])
            except json.JSONDecodeError:
                payload = None
            break
    if proc.returncode != 0 or not payload:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-500:]
        return {"step": "periods", "ok": False, "error": f"生成器退出码 {proc.returncode}：{detail}"}
    log(f"[5/8] 完成：写文件 {payload.get('files')} 个，行数 {payload.get('rows')}")
    return {"step": "periods", "ok": True, "files": payload.get("files"),
            "rows": payload.get("rows"), "elapsed": payload.get("elapsed")}


# ---------------- 步骤 6：生成 TPO_M5+（T-1 反抽过滤） ----------------
def step_strategy_plus(dry_run: bool) -> dict:
    """在 UPDATE_STRATEGY_TPO_M5 之后生成 TPO_M5+ 策略数据（TPO_M5 + T-1 反抽过滤）。

    规则：买入日 B 原始日线 (收盘-最低)/昨日收盘 >= 3% → 当日空仓；输出 AIData/STRATEGY/TPO_M5_PLUS。
    子进程调用 tools/tpo_m5_plus.py；失败不阻断主流程，只在 summary 里标记。
    """
    if dry_run:
        note = "将生成 TPO_M5+ 策略数据（TPO_M5 + T-1 (收-低)/昨收≥3% 过滤）→ AIData/STRATEGY/TPO_M5_PLUS"
        log("[6/8] " + note)
        return {"step": "strategy_plus", "ok": True, "dry_run": True, "note": note}
    log("[6/8] 生成 TPO_M5+ 策略数据（T-1 反抽过滤）...")
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(TOOLS, "tpo_m5_plus.py")],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        )
    except Exception as exc:
        return {"step": "strategy_plus", "ok": False, "error": f"{type(exc).__name__}: {exc}"}

    payload: dict | None = None
    for line in reversed((proc.stdout or "").strip().splitlines()):
        if line.startswith("TPO_M5_PLUS_JSON "):
            try:
                payload = json.loads(line[len("TPO_M5_PLUS_JSON "):])
            except json.JSONDecodeError:
                payload = None
            break
    if proc.returncode != 0 or not payload or not payload.get("ok"):
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-500:]
        return {"step": "strategy_plus", "ok": False,
                "error": f"生成器退出码 {proc.returncode}：{detail}"}
    log(f"[6/8] 已生成：{payload.get('total')} 个交易日（过滤空仓 {payload.get('skipCount')} 天，"
        f"保留 {payload.get('keepCount')} 天）→ AIData/STRATEGY/TPO_M5_PLUS")
    return {"step": "strategy_plus", "ok": True,
            "total": payload.get("total"), "skipCount": payload.get("skipCount"),
            "keepCount": payload.get("keepCount"), "dir": payload.get("dir")}


# ---------------- 步骤 7：下一交易日名单（默认 TPO_M5+；另出 TPO_M5 对照） ----------------
def step_next_day(day: dt.date, dry_run: bool) -> dict:
    """生成下一交易日名单（默认策略 TPO_M5+）：主名单 strategy.json，另出 TPO_M5 对照 strategy_tpom5.json。

    子进程调用 tools/next_day_strategy.py；失败不阻断主流程，只在 summary 里标记。
    """
    next_dir = os.path.join(AIDATA, "NEXT_DAY")
    main_out = os.path.join(next_dir, "strategy.json")
    ref_out = os.path.join(next_dir, "strategy_tpom5.json")
    buy = day.strftime("%Y%m%d")
    jobs = (
        ("TPO_M5+", ["--buy-date", buy, "--strategy", "TPO_M5_PLUS", "--out", main_out]),
        ("TPO_M5", ["--buy-date", buy, "--strategy", "TPO_M5", "--out", ref_out]),
    )
    if dry_run:
        note = (f"将生成下一交易日名单（默认策略 TPO_M5+）：{main_out}（TPO_M5+，含 filter）"
                f" 与 {ref_out}（TPO_M5 对照）")
        log("[7/8] " + note)
        return {"step": "next_day", "ok": True, "dry_run": True, "note": note}

    log("[7/8] 生成下一交易日名单（默认策略：TPO_M5+；另出 TPO_M5 对照）...")
    results: dict = {}
    errors: list[str] = []
    for label, extra in jobs:
        try:
            proc = subprocess.run(
                [sys.executable, os.path.join(TOOLS, "next_day_strategy.py")] + extra,
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
            )
        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            continue
        payload: dict | None = None
        for line in reversed((proc.stdout or "").strip().splitlines()):
            if line.startswith("NEXT_DAY_JSON "):
                try:
                    payload = json.loads(line[len("NEXT_DAY_JSON "):])
                except json.JSONDecodeError:
                    payload = None
                break
        if proc.returncode != 0 or not payload or not payload.get("ok"):
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            errors.append(f"{label} 退出码 {proc.returncode}: {detail}")
            continue
        pick = payload.get("firstPick") or {}
        log(f"[7/8] {label}：forTradeDate={payload.get('forTradeDate')}，"
            f"首选={pick.get('code', '空仓')} {pick.get('name', '')}，"
            f"buyList={payload.get('buyListCount')} 只")
        results[label] = payload

    if errors:
        return {"step": "next_day", "ok": False, "error": "；".join(errors), "results": results}
    main_payload = results.get("TPO_M5+", {})
    ref_payload = results.get("TPO_M5", {})
    return {"step": "next_day", "ok": True,
            "strategy": "TPO_M5_PLUS",
            "forTradeDate": main_payload.get("forTradeDate"),
            "firstPick": main_payload.get("firstPick"),
            "buyListCount": main_payload.get("buyListCount"),
            "candidatesCount": main_payload.get("candidatesCount"),
            "env": main_payload.get("env"),
            "filter": main_payload.get("filter"),
            "out": main_payload.get("out"),
            "compare_tpom5": {"out": ref_payload.get("out"),
                              "forTradeDate": ref_payload.get("forTradeDate"),
                              "firstPick": ref_payload.get("firstPick"),
                              "buyListCount": ref_payload.get("buyListCount")}}


# ---------------- 步骤 8：重启新 UI 服务 ----------------
def step_restart_dashboard(dry_run: bool) -> dict:
    """数据更新完成后重启新 UI 服务（dashboard_server）；复用 tools/ui_server.py 的 restart_dashboard。

    返回 {"step": "restart_ui", "ok": bool, "pid": int|None, ...}（失败不阻断主流程）。
    """
    if dry_run:
        return {"step": "restart_ui", "ok": True, "dry_run": True,
                "note": "将重启新 UI 服务（http://127.0.0.1:8765）"}
    log("[8/8] 重启新 UI 服务（dashboard_server）...")
    tool = _load_tool("ui_server")
    result = tool.restart_dashboard(port=8765)
    old = result.get("oldPids") or []
    if old:
        log(f"[8/8] 已停止旧服务进程 {old}")
    if result.get("ok"):
        log(f"[8/8] 新 UI 服务已就绪（PID {result.get('pid')}）")
        return {"step": "restart_ui", "ok": True, "pid": result.get("pid"),
                "note": "新 UI 服务已重启并就绪"}
    return {"step": "restart_ui", "ok": False, "pid": result.get("pid"),
            "error": result.get("error", "重启失败")}


# ---------------- 主流程 ----------------
def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="每日盘后更新总控")
    parser.add_argument("--date", default=dt.date.today().isoformat(), help="交易日 YYYY-MM-DD，默认今天")
    parser.add_argument("--dry-run", action="store_true", help="只体检，不动数据")
    parser.add_argument("--skip-tdx", action="store_true", help="（已废弃：默认就跳过通达信检测）")
    parser.add_argument("--skip-export", action="store_true", help="跳过网页导出归档")
    parser.add_argument("--skip-pipeline", action="store_true", help="跳过一条龙更新")
    parser.add_argument("--months", type=int, default=12, help="一条龙周期（月），默认 12")
    parser.add_argument("--with-tdx", action="store_true",
                        help="自动检测/尝试刷新通达信本地数据（默认跳过：数据由用户手动盘后下载）")
    parser.add_argument("--no-ths", action="store_true", help="不自动更新同花顺（默认自动更新）")
    parser.add_argument("--with-ths", action="store_true", help="（已废弃：默认就自动更新同花顺）")
    parser.add_argument("--with-git", action="store_true",
                        help="上传 Gitee（默认关闭：仓库约 1.9GB 超出配额，暂时屏蔽）")
    parser.add_argument("--no-git", action="store_true", help="（已废弃：默认就不上传 Gitee）")
    args = parser.parse_args(argv)

    try:
        day = dt.date.fromisoformat(args.date)
    except ValueError:
        print(f"[错误] 日期格式应为 YYYY-MM-DD：{args.date}")
        return 1

    os.makedirs(LOGS, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    global _log_file
    _log_file = open(os.path.join(LOGS, f"daily_update_{stamp}.log"), "w", encoding="utf-8")

    summary: dict = {"date": day.isoformat(), "dry_run": args.dry_run,
                     "started": dt.datetime.now().isoformat(timespec="seconds"), "steps": []}
    try:
        trading, note = check_trading_day(day)
        log(f"[0/8] 交易日校验：{note}")
        if trading is False:
            summary["skipped"] = "非交易日"
            summary["ok"] = True
        else:
            if trading is None:
                summary["trading_day_unverified"] = True
            if not args.skip_export:
                export = step_export(day, args.dry_run)
                summary["steps"].append(export)
                if not export.get("ok"):
                    if trading is None:
                        summary["skipped"] = "疑似非交易日（导出无数据表）"
                        summary["ok"] = True
                        return 0
                    raise RuntimeError("网页导出失败：" + str(export.get("error")))
            else:
                summary["steps"].append({"step": "export", "skipped": True})

            tdx = step_tdx(day, not args.with_tdx, args.dry_run)
            summary["steps"].append(tdx)
            if not tdx.get("ok"):
                summary["ok"] = False
                summary["exit_code"] = 2
                return 2

            # 指数/宽基 5m 全量导出（回测用；失败只告警，不阻断主流程）
            idx5 = step_index_5m(args.dry_run)
            summary["steps"].append(idx5)
            if not idx5.get("ok"):
                log("[警告] 指数 5m 全量导出失败（不阻断）：" + str(idx5.get("error")))

            if not args.skip_pipeline:
                pipe = step_pipeline(day, args.months, not args.no_ths, args.with_git, args.dry_run)
                summary["steps"].append(pipe)
                if not pipe.get("ok"):
                    raise RuntimeError("一条龙失败：" + str(pipe.get("error")))
            else:
                summary["steps"].append({"step": "pipeline", "skipped": True})

            # 步骤 5：生成周线/月线（日线聚合；失败不阻断）
            periods = step_build_periods(args.dry_run)
            summary["steps"].append(periods)
            if not periods.get("ok"):
                summary.setdefault("warnings", []).append(
                    "周线/月线生成失败：" + str(periods.get("error")))

            # 步骤 6：生成 TPO_M5+（T-1 反抽过滤；失败不阻断）
            plus = step_strategy_plus(args.dry_run)
            summary["steps"].append(plus)
            if not plus.get("ok"):
                summary.setdefault("warnings", []).append(
                    "TPO_M5+ 生成失败：" + str(plus.get("error")))

            # 步骤 7：生成下一交易日名单（默认策略 TPO_M5+；另出 TPO_M5 对照；失败不阻断）
            next_day = step_next_day(day, args.dry_run)
            summary["steps"].append(next_day)
            if not next_day.get("ok"):
                summary.setdefault("warnings", []).append(
                    "下一交易日策略生成失败：" + str(next_day.get("error")))

            # 步骤 8：重启新 UI 服务，避免页面读取启动时的旧缓存
            ui = step_restart_dashboard(args.dry_run)
            summary["steps"].append(ui)
            if not ui.get("ok"):
                summary.setdefault("warnings", []).append(
                    "新 UI 服务重启失败：" + str(ui.get("error")))

            summary["ok"] = True
        return 0
    except Exception as exc:
        summary["ok"] = False
        summary["exit_code"] = 3
        summary["error"] = f"{type(exc).__name__}: {exc}"
        log(f"[失败] {summary['error']}")
        return 3
    finally:
        summary["finished"] = dt.datetime.now().isoformat(timespec="seconds")
        result_path = os.path.join(LOGS, f"daily_update_{stamp}.json")
        with open(result_path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, ensure_ascii=False, indent=2)
        log("SUMMARY_JSON " + json.dumps(summary, ensure_ascii=False))
        if _log_file:
            _log_file.close()


if __name__ == "__main__":
    sys.exit(main())
