#!/usr/bin/env python3
"""在电脑上跑内核，不编译 APK。

    python3 tools/dev_server.py
    python3 tools/dev_server.py --port 31001 --plugins ./plugins --data ./data

不带参数时用临时目录启动（内置扩展若存在会先复制过去），退出即丢弃。
浏览器打开打印出来的地址即可看到桌面、扩展页和所有内核 API。

用 Python 3.10 最稳（与 APK 内解释器同 minor 版本）。3.11 通常也能跑，
但扩展代码里出现的语法差异只有 3.10 才能提前暴露。
"""

import argparse
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "src" / "main" / "python"))

import bootstrap  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="在电脑上运行 Potential 内核")
    ap.add_argument("--port", type=int, default=31000, help="监听端口，默认 31000")
    ap.add_argument("--plugins", help="扩展目录；缺省用内置扩展的临时副本")
    ap.add_argument("--data", help="数据目录；缺省为临时目录")
    args = ap.parse_args()

    tmp = None
    if args.plugins:
        plugins = Path(args.plugins).expanduser().resolve()
        if not plugins.is_dir():
            print(f"扩展目录不存在：{plugins}", file=sys.stderr)
            return 2
    else:
        tmp = Path(tempfile.mkdtemp(prefix="potential-"))
        plugins = tmp / "plugins"
        builtin = ROOT / "app" / "src" / "main" / "assets" / "builtin"
        if builtin.is_dir():
            shutil.copytree(builtin, plugins)
        else:
            plugins.mkdir(parents=True)

    if args.data:
        data = Path(args.data).expanduser().resolve()
    elif tmp is not None:
        data = tmp / "data"
    else:
        data = Path(tempfile.mkdtemp(prefix="potential-data-"))

    try:
        port = bootstrap.start(str(plugins), str(data), args.port, 1)
    except RuntimeError as e:
        print(f"启动失败：{e}（换一个 --port 试试）", file=sys.stderr)
        return 1

    print(
        "\n  Potential 内核已启动\n"
        f"  地址    http://127.0.0.1:{port}/\n"
        f"  plugins {plugins}\n"
        f"  data    {data}\n"
        "  Ctrl+C 退出\n",
        flush=True,
    )

    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("已退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
