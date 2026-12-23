"""系统宿主：解释器由系统提供，适用于桌面、无头服务器、CI 与沙箱。

不做成「什么都不做」的空实现，是为了让测试能看见副作用：通知一律记进
`sent` 并打到 stderr，即使当前环境没有 GUI。

无头服务器不是另一个类，只是同一份实现里 `notify` 能力为 False：
能力由运行时探测决定，不由「跑在哪个系统」写死。
"""

import sys
import time

from .base import Host


def _has_gui() -> bool:
    """只影响一个布尔值：能不能弹通知。不据此区分平台实现。"""
    if sys.platform in ("win32", "darwin"):
        return True
    if sys.platform.startswith("linux"):
        import os

        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return False


class SystemHost(Host):

    name = "system"

    def __init__(self, root: str = ".", caps=None):
        self.root = str(root)
        self.sent = []
        self._gui = _has_gui()
        # 启动器声明的覆盖：只认能力表里已有的键，值统一成 bool。
        self._caps = None
        if isinstance(caps, dict):
            base = self._default_caps()
            for key, value in caps.items():
                if key in base:
                    base[key] = bool(value)
            self._caps = base

    def _default_caps(self) -> dict:
        return {
            "notify": self._gui,
            "cancel_notify": self._gui,
            "pick_document": False,
            "request_mount": False,
            "share_file": False,
            "open_external": False,
            "clipboard": False,
            "save_download": False,
            "restart_kernel": False,
            "clear_web_cache": False,
            "mount": True,
            "pkgs": False,
        }

    def capabilities(self) -> dict:
        return dict(self._caps or self._default_caps())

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
        # 没 GUI 时仍然打日志：开发时看得见，扩展按返回值决定是否降级。
        print(f"[notify:{ext_id}] {title} — {body}", file=sys.stderr)
        return self._gui

    def cancel_notify(self, ext_id: str, tag: str = "") -> None:
        self.sent = [s for s in self.sent if s["ext"] != ext_id]

    def device(self) -> dict:
        import platform as _p

        return {
            "model": _p.node(),
            "brand": "system",
            "sdk": 0,
            "platform": _p.platform(),
        }

    def mount_io(self):
        """本地目录直接当卷用，不需要授权树。"""
        from ..mountio import LocalDirIO

        return LocalDirIO(self.root)

    def package_env(self) -> dict:
        """系统解释器：pip 用本机 tag，没有 Android wheel 概念。"""
        import platform as _p

        return {
            "kind": "system",
            "api": 0,
            "abi": _p.machine(),
            "wheel_platform": None,
        }
