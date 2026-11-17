#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""网页导出子进程执行器（由 tools/export_retry.py 调用）。

用法（内部）：
    python tools/export_worker.py '<json spec>'
其中 spec = {"module": "export_job", "name": "run_job", "args": ["sz100"], "kwargs": {}}

行为：导入 module → 调用 name(*args, **kwargs) → 把结果 dumps 成最后一行
     `EXPORT_JSON {...}`；任务自身日志直接输出到 stdout（父进程会写入日志文件）。
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import traceback

TOOLS = os.path.dirname(os.path.abspath(__file__))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(sys.argv) < 2:
        print("EXPORT_JSON " + json.dumps({"ok": False, "error": "missing spec"}))
        return 2
    try:
        spec = json.loads(sys.argv[1])
    except json.JSONDecodeError as exc:
        print("EXPORT_JSON " + json.dumps({"ok": False, "error": f"bad spec: {exc}"}))
        return 2
    try:
        module = importlib.import_module(spec["module"])
        fn = getattr(module, spec["name"])
        result = fn(*spec.get("args", []), **spec.get("kwargs", {}))
        if not isinstance(result, dict):
            result = {"ok": bool(result), "value": result}
    except BaseException:
        result = {"ok": False, "error": traceback.format_exc(limit=10)}
    try:
        print("EXPORT_JSON " + json.dumps(result, ensure_ascii=False))
    except (TypeError, ValueError):
        print("EXPORT_JSON " + json.dumps({"ok": False, "error": "result not JSON serializable"}))
    return 0 if result.get("ok") else 4


if __name__ == "__main__":
    sys.exit(main())
