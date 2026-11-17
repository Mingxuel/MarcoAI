#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""网页导出公共工具：下载行为接管、登录检测、layer 补丁、失败诊断。

背景（本次 bug 根因）：
  1) 通达信问小达页面依赖 `../tdx_libs/layer/layer.js`，该资源现在返回 404 → 页面里
     `typeof layer === "undefined"`；点击「导数据」时站点 JS 先调用 `checkLogin()/layer.*`
     抛 `layer is not defined`，**导出流程直接中断，没有任何下载请求**。
  2) 未登录时页面显示「登录/注册」，`checkLogin()` 会走登录弹窗（同样依赖 layer），也不会导出。
  3) Playwright 通过 connect_over_cdp 接管普通 Edge 时不会自动接管下载，需要
     `Browser/Page.setDownloadBehavior` 明确允许并把目录指到我们的临时目录；
     否则 download 事件不触发、文件可能落到默认 Downloads 或被丢弃。
  4) 旧实现只"盲等"下载事件/文件（120~150s），没有登录/JS 错误检测、没有重试、没有整体超时。

本模块提供上述能力的共用实现，供 tdx_top_export / tdx_sz100_export 使用。
"""

from __future__ import annotations

import json
import os
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(ROOT, ".edge-profile")
FAIL_DIR = os.path.join(ROOT, ".tools", "download_fail")


def log(text: str) -> None:
    print(text, flush=True)


# 启动 Edge 时禁用下载气泡/盾牌拦截（普通 xlsx 下载不被"已阻止下载"拦下）
EDGE_DOWNLOAD_FEATURE_ARGS = [
    "--disable-features=DownloadBubble,DownloadBubbleV2",
    "--disable-popup-blocking",
]


def prepare_edge_profile_prefs() -> str:
    """写入避免下载弹确认/拦截的 Preferences（必须在 Edge 未运行时调用）。"""
    prefs = os.path.join(PROFILE_DIR, "Default", "Preferences")
    try:
        data = {}
        if os.path.exists(prefs):
            with open(prefs, "r", encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
        download = data.setdefault("download", {})
        download["prompt_for_download"] = False
        download["directory_upgrade"] = True
        data.setdefault("savefile", {})["dangerous_download_download_state"] = 1
        data.setdefault("profile", {}).setdefault("default_content_setting_values", {})["automatic_downloads"] = 1
        os.makedirs(os.path.dirname(prefs), exist_ok=True)
        tmp = prefs + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, prefs)
        return "已设置 Edge 下载偏好（不弹确认/不拦截）"
    except Exception as exc:
        return f"设置 Edge 下载偏好失败：{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------- 下载目录/接管
def profile_download_dir() -> str | None:
    """读取 .edge-profile 里配置的下载目录（若有）。"""
    prefs = os.path.join(PROFILE_DIR, "Default", "Preferences")
    try:
        with open(prefs, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
        d = (data.get("download") or {}).get("default_directory")
        if isinstance(d, str) and d.strip():
            return os.path.normpath(os.path.expandvars(os.path.expanduser(d.strip())))
    except (OSError, ValueError):
        pass
    return None


def default_download_dirs(out_dir: str) -> list[str]:
    """可能落盘的目录：本次临时目录、Edge 配置目录、用户 Downloads。"""
    dirs = [out_dir, os.path.expanduser("~/Downloads")]
    prefs = profile_download_dir()
    if prefs:
        dirs.append(prefs)
    seen: list[str] = []
    for d in dirs:
        if d and os.path.isdir(d) and d not in seen:
            seen.append(d)
    return seen


def set_download_behavior(browser, page, out_dir: str) -> str:
    """通过 CDP 允许下载并把下载目录指到 out_dir；返回是否成功说明。"""
    os.makedirs(out_dir, exist_ok=True)
    # 1) 浏览器级（Playwright 新版支持 new_browser_cdp_session）
    try:
        session = browser.new_browser_cdp_session()
        session.send("Browser.setDownloadBehavior", {
            "behavior": "allow", "downloadPath": out_dir, "eventsEnabled": True})
        return "Browser.setDownloadBehavior OK"
    except Exception as exc:
        first = f"{type(exc).__name__}: {exc}"
    # 2) 页面级兜底（旧版 Chromium）
    try:
        session = page.context.new_cdp_session(page)
        session.send("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": out_dir})
        return f"Page.setDownloadBehavior OK（browser 级失败：{first}）"
    except Exception as exc:
        return f"设置下载行为失败：{first} / {type(exc).__name__}: {exc}"


# ---------------------------------------------------------------- layer 补丁
_LAYER_SHIM_JS = r"""
() => {
  if (typeof window.layer === 'object' && window.layer) return 'already';
  const noop = function () { return { close: function () {} }; };
  const i = 0;
  window.layer = {
    v: '3.5.0-shim',
    index: i,
    msg: function () { return i; },
    open: function () { return { close: function () {} }; },
    load: function () { return { close: function () {} }; },
    close: function () { return false; },
    closeAll: function () { return false; },
    alert: function () { return i; },
    confirm: function (opts, yes) { try { if (typeof yes === 'function') yes(i); } catch (e) {} return i; },
    prompt: function () { return i; },
    tips: function () { return i; },
    iframe: function () { return { close: function () {} }; },
    title: function () {},
    photos: function () { return { close: function () {} }; },
    getChildFrame: function () { return null; }
  };
  window.$ && window.$.layer && (window.$.layer = window.layer);
  return 'injected';
}
"""


def inject_layer_shim(page) -> str:
    """页面 layer.js 404 时注入最小 shim，避免导出流程因 `layer is not defined` 中断。"""
    try:
        return page.evaluate(_LAYER_SHIM_JS)
    except Exception as exc:
        return f"inject 失败：{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------- 登录检测
_LOGIN_JS = r"""
() => {
  const body = (document.body && document.body.innerText) || '';
  const tdxid = localStorage.getItem('TDXID') || '';
  const zh = localStorage.getItem('ZH') || '';
  const ifLogin = localStorage.getItem('ifLogin') || '';
  const hasLoginBtn = body.includes('登录/注册') || body.includes('登录 / 注册');
  return {tdxid: tdxid, zh: zh, ifLogin: ifLogin, hasLoginBtn: hasLoginBtn,
          title: document.title || '', url: location.href};
}
"""


def login_state(page) -> tuple[bool, dict]:
    """返回 (是否已登录, 明细)。判定：localStorage 有 TDXID/ZH 视为已登录；
    都没有且页面出现「登录/注册」→ 未登录。"""
    try:
        info = page.evaluate(_LOGIN_JS) or {}
    except Exception as exc:
        return False, {"error": f"{type(exc).__name__}: {exc}"}
    logged = bool(info.get("tdxid") or info.get("zh"))
    return logged, info


# ---------------------------------------------------------------- 诊断采集
def install_diagnostics(page) -> dict:
    """挂载 console / pageerror / 4xx 响应采集，返回可读明细容器。"""
    diag: dict = {"console": [], "pageerrors": [], "badResponses": [], "newPages": []}

    def on_console(msg) -> None:
        try:
            diag["console"].append({"type": msg.type, "text": (msg.text or "")[:300]})
        except Exception:
            pass

    def on_error(err) -> None:
        diag["pageerrors"].append(str(err)[:300])

    def on_response(resp) -> None:
        try:
            if resp.status >= 400:
                diag["badResponses"].append({"status": resp.status,
                                             "type": resp.request.resource_type,
                                             "url": (resp.url or "")[:200]})
        except Exception:
            pass

    def on_page(pg) -> None:
        try:
            diag["newPages"].append((pg.url or "")[:200])
        except Exception:
            pass

    try:
        page.on("console", on_console)
        page.on("pageerror", on_error)
        page.on("response", on_response)
        page.context.on("page", on_page)
    except Exception:
        pass
    return diag


def capture_diagnostics(page, tag: str, out_dir: str, diag: dict | None = None) -> dict:
    """失败时保存截图 / HTML / 当前 URL / console / JS 错误 / 4xx 到 .tools/download_fail。"""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    d = os.path.join(FAIL_DIR, f"{tag}_{stamp}")
    os.makedirs(d, exist_ok=True)
    info: dict = {"tag": tag, "time": stamp, "dir": d}
    try:
        info["url"] = page.url
    except Exception:
        info["url"] = ""
    try:
        shot = os.path.join(d, "screenshot.png")
        page.screenshot(path=shot, timeout=10000)
        info["screenshot"] = shot
    except Exception as exc:
        info["screenshotError"] = f"{type(exc).__name__}: {exc}"
    try:
        html = os.path.join(d, "page.html")
        with open(html, "w", encoding="utf-8", errors="replace") as fh:
            fh.write(page.content())
        info["html"] = html
    except Exception as exc:
        info["htmlError"] = f"{type(exc).__name__}: {exc}"
    try:
        info["dirs"] = []
        for dd in default_download_dirs(out_dir):
            try:
                names = sorted(os.listdir(dd))[-20:]
            except OSError:
                names = []
            info["dirs"].append({"dir": dd, "recent": names})
    except Exception:
        pass
    if diag:
        info["console"] = diag.get("console", [])[-30:]
        info["pageerrors"] = diag.get("pageerrors", [])[-10:]
        info["badResponses"] = diag.get("badResponses", [])[-10:]
        info["newPages"] = diag.get("newPages", [])[-10:]
    try:
        with open(os.path.join(d, "diag.json"), "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    log(f"[诊断] 失败现场已保存：{d}")
    return info


# ---------------------------------------------------------------- 等待下载
def _new_files(dirs: list[str], since: float) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    for d in dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            p = os.path.join(d, name)
            try:
                mtime = os.path.getmtime(p)
            except OSError:
                continue
            if mtime >= since - 2 and os.path.isfile(p):
                out.append((mtime, p))
    return sorted(out, reverse=True)


def save_one_download(d, out_dir: str) -> str | None:
    """把单个 Playwright Download 落盘：唯一临时文件名 → save_as → rename；异常/失败原因全部打印。"""
    fname = getattr(d, "suggested_filename", "") or f"download_{int(time.time())}.xlsx"
    tmp = os.path.join(out_dir, f".dl_{int(time.time() * 1000)}_{fname[:40]}")
    log(f"[下载] download 事件：{fname}")
    saved = False
    try:
        d.save_as(tmp)
        saved = os.path.exists(tmp) and os.path.getsize(tmp) > 0
        if saved:
            log(f"[下载] save_as 成功：{tmp}（{os.path.getsize(tmp)} 字节）")
        else:
            log("[下载] save_as 返回但文件不存在/为空")
    except Exception as exc:
        log(f"[下载] save_as 异常：{type(exc).__name__}: {exc}")
    if not saved:
        try:
            p = d.path()
            log(f"[下载] download.path() = {p}")
            if p and os.path.exists(p) and os.path.getsize(p) > 0:
                import shutil
                shutil.copy2(p, tmp)
                saved = True
                log(f"[下载] 已从浏览器下载缓存复制：{tmp}（{os.path.getsize(tmp)} 字节）")
        except Exception as exc:
            log(f"[下载] download.path() 不可用：{type(exc).__name__}: {exc}")
    try:
        fail = d.failure()
        log(f"[下载] download.failure() = {fail}")
    except Exception as exc:
        log(f"[下载] download.failure() 读取失败：{type(exc).__name__}: {exc}")
    if not saved:
        return None
    final = os.path.join(out_dir, fname)
    try:
        os.replace(tmp, final)
    except OSError:
        final = tmp
    log(f"[下载] 保存成功：{final}（{os.path.getsize(final)} 字节）")
    return final


def wait_for_download(downloads: list, out_dir: str, since: float,
                      timeout_s: float = 10.0) -> str | None:
    """等待下载完成：优先 Playwright download 事件（save_as），兜底扫描下载目录。

    · .crdownload 未完成时继续等；
    · 只在 out_dir / Edge 配置目录 / 用户 Downloads 里找本次新产生的 xlsx/xls。
    """
    dirs = default_download_dirs(out_dir)
    deadline = time.time() + timeout_s
    tried_files: set[str] = set()
    handled_downloads: set[int] = set()
    while time.time() < deadline:
        # 1) Playwright download 事件（唯一临时文件 + save_as，失败/原因全部打印）
        for d in downloads:
            if id(d) in handled_downloads:
                continue
            handled_downloads.add(id(d))
            path = save_one_download(d, out_dir)
            if path:
                return path
        # 2) 目录扫描兜底（处理 .crdownload → 正式文件）
        files = _new_files(dirs, since)
        for _mt, p in files:
            if p not in tried_files and p.lower().endswith((".xlsx", ".xls")):
                tried_files.add(p)
                if os.path.getsize(p) > 0:
                    log(f"[下载] 目录扫描发现：{p}（{os.path.getsize(p)} 字节）")
                    return p
        if any(p.lower().endswith(".crdownload") for _m, p in files):
            log("[下载] 检测到 .crdownload 未完成，继续等待 ...")
        if not downloads:
            log(f"[下载] 等待 download 事件中（剩余 {max(0, deadline - time.time()):.0f}s）")
        time.sleep(0.5)
    # 超时后再仔细检查一遍（有些下载在超时边缘才完成）
    for d in downloads:
        try:
            fail = d.failure()
            log(f"[下载] 超时检查：{getattr(d, 'suggested_filename', '?')} failure()={fail}")
        except Exception:
            pass
    files = _new_files(dirs, since)
    for _mt, p in files:
        if p.lower().endswith((".xlsx", ".xls")) and os.path.getsize(p) > 0:
            log(f"[下载] 超时检查目录发现：{p}（{os.path.getsize(p)} 字节）")
            return p
    return None
