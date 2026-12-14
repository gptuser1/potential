"""沙箱实现：把通知打到 stderr，并留一份在内存里给测试断言。

不做成「什么都不做」的空实现，是因为那样测不出「通知被调用了几次、
内容对不对」。测试需要看见副作用。
"""

import sys
import time

from .base import Host


class SandboxPlatform(Host):

    name = "sandbox"

    def __init__(self, root: str = "."):
        self.root = str(root)
        self.sent = []

    def notify(self, ext_id: str, title: str, body: str, tag: str = "") -> bool:
        self.sent.append(
            {
                "ext": ext_id,
                "title": title,
                "body": body,
                "tag": tag,
                "at": time.time(),
            }
        )
        print(f"[notify:{ext_id}] {title} — {body}", file=sys.stderr)
        return True

    def cancel(self, ext_id: str, tag: str = "") -> None:
        self.sent = [s for s in self.sent if s["ext"] != ext_id]

    def device(self) -> dict:
        import platform as _p

        return {
            "model": _p.node(),
            "brand": "sandbox",
            "sdk": 0,
            "platform": _p.platform(),
        }

    def mount_io(self):
        """沙箱：treeUri 当作本地目录，解锁在纯 CPython 里测完整条链路。"""
        from ..mountio import LocalDirIO

        return LocalDirIO(self.root)

    def package_env(self) -> dict:
        """桌面没有 Android wheel 概念：pip 用本机 tag，api 记 0。"""
        import platform as _p

        return {
            "kind": "desktop",
            "api": 0,
            "abi": _p.machine(),
            "wheel_platform": None,
        }

    def shell_caps(self) -> dict:
        """沙箱里没有原生壳，页面按能力清单隐藏这些按钮。"""
        return {
            "pickZip": False,
            "pickMount": False,
            "restartKernel": False,
            "clearWebCache": False,
            "openBrowser": False,
        }
