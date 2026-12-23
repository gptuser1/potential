#!/usr/bin/env python3
"""桌面启动器的内核入口。

启动器（Go）负责解压自带解释器、选端口、守护进程；这里只做三件事：
读能力声明、初始化内核、把实际端口写到 stdout 让启动器接住。

    runtime/python/bin/python3 -E -s launcher.py \
        --port 31000 --data ~/.local/share/potential \
        --caps caps.json --token <随机>

-E -s 由启动器传入，作用是彻底不读用户环境的 PYTHON* 与用户级 site-packages，
避免桌面自带的解释器和系统里装过的包串味。
"""

import argparse
import json
import shutil
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bootstrap  # noqa: E402


def _read_caps(path: str):
    """读启动器声明的能力；坏文件不阻断启动，退回宿主默认。"""
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"caps 文件不存在：{path}", file=sys.stderr)
        return None
    except ValueError as e:
        print(f"caps 不是合法 JSON：{e}", file=sys.stderr)
        return None
    return data if isinstance(data, dict) else None


def _manifest_version(d: Path) -> str:
    try:
        mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        return str(mf.get("version") or "")
    except Exception:
        return ""


def _compare_version(a: str, b: str) -> int:
    def parts(s: str):
        s = s.split("-")[0].split("+")[0]
        return [int(x) if x.isdigit() else 0 for x in s.split(".")]

    pa, pb = parts(a), parts(b)
    for i in range(max(len(pa), len(pb))):
        x = pa[i] if i < len(pa) else 0
        y = pb[i] if i < len(pb) else 0
        if x != y:
            return 1 if x > y else -1
    return 0


def seed_builtin(src: Path, plugins: Path) -> int:
    """把随包携带的内核级扩展放进 plugins/，规则与 Android 的 seedBuiltins 一致。

    目标不存在：复制并写 .builtin 标记（内核据此免授权确认）。
    目标已存在：只有本地版本更低才覆盖，避免把用户从仓库更新过的版本回退。
    """
    if not src.is_dir():
        return 0
    seeded = 0
    for d in sorted(src.iterdir()):
        if not d.is_dir():
            continue
        dest = plugins / d.name
        asset_ver = _manifest_version(d)
        if dest.exists():
            local_ver = _manifest_version(dest)
            if asset_ver and local_ver and _compare_version(local_ver, asset_ver) >= 0:
                continue
            shutil.rmtree(dest, ignore_errors=True)
        try:
            shutil.copytree(d, dest, ignore=shutil.ignore_patterns("__pycache__"))
            (dest / ".builtin").write_text(asset_ver, encoding="utf-8")
            seeded += 1
        except Exception as e:
            print(f"内置扩展 {d.name} 写入失败：{e}", file=sys.stderr)
            shutil.rmtree(dest, ignore_errors=True)
    return seeded


def main() -> int:
    ap = argparse.ArgumentParser(description="Potential 桌面启动器的内核入口")
    ap.add_argument("--port", type=int, default=31000)
    ap.add_argument("--data", required=True)
    ap.add_argument("--plugins")
    ap.add_argument("--builtin", help="随包携带的内核级扩展目录")
    ap.add_argument("--caps")
    ap.add_argument("--token", default="")
    ap.add_argument("--version", default="desktop")
    args = ap.parse_args()

    data = Path(args.data).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)
    plugins = Path(args.plugins).expanduser() if args.plugins else data / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)

    if args.builtin:
        n = seed_builtin(Path(args.builtin).expanduser(), plugins)
        if n:
            print(f"已放入 {n} 个内置扩展", file=sys.stderr)

    bootstrap.set_token(args.token)
    try:
        port = bootstrap.start(
            str(plugins), str(data), args.port, 10,
            version_name=args.version, caps=_read_caps(args.caps),
        )
    except RuntimeError as e:
        print(f"内核启动失败：{e}（端口可能被占用）", file=sys.stderr)
        return 1
    except Exception:
        import traceback

        traceback.print_exc()
        return 1

    # 这两行是启动器的就绪信号，格式固定，不要改。
    print(f"port={port}", flush=True)
    print(f"data={data}", flush=True)

    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
