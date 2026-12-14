"""Android 实现：通过 Chaquopy 的 java 模块调到宿主提供的 Notifier。

为什么通知不直接在 Python 里构造 Notification？
因为那需要 NotificationChannel、PendingIntent、smallIcon、权限处理四件事，
每件都要写 Java 对象并在 Python 里捏来捏去。放在 Kotlin 里三十行就完了，
Python 侧只留一个 show(extId, title, body, tag)。

同理 device 信息：从 android.os.Build 读，比让 Kotlin 传一遍再序列化省事。
"""

import traceback

from .base import Host


class AndroidPlatform(Host):

    name = "android"

    def __init__(self):
        from java import jclass

        self._Notifier = jclass("com.potential.shell.Notifier")
        self._Build = jclass("android.os.Build")
        self._VERSION = jclass("android.os.Build$VERSION")
        self._ok = True

    def notify(self, ext_id: str, title: str, body: str, tag: str = "") -> bool:
        if not self._ok:
            return False
        try:
            # Kotlin object + @JvmStatic → 可以直接当静态方法调
            return bool(self._Notifier.show(ext_id, title, body, tag or ""))
        except Exception:
            # 通知失败不该让扩展的 handler 崩掉，记一笔就够
            traceback.print_exc()
            return False

    def cancel(self, ext_id: str, tag: str = "") -> None:
        if not self._ok:
            return
        try:
            self._Notifier.cancel(ext_id, tag or "")
        except Exception:
            traceback.print_exc()

    def device(self) -> dict:
        try:
            return {
                "model": str(self._Build.MODEL),
                "brand": str(self._Build.BRAND),
                "manufacturer": str(self._Build.MANUFACTURER),
                "sdk": int(self._VERSION.SDK_INT),
                "release": str(self._VERSION.RELEASE),
            }
        except Exception:
            return {}

    def mount_io(self):
        """真机：每个卷操作经 Kotlin MountBridge 落到 SAF 授权树。"""
        from ..mountio import SafBridgeIO

        return SafBridgeIO()

    def package_env(self) -> dict:
        """只有真机才有 Android wheel：api 决定 wheel tag 的中间段。"""
        api = int(self.device().get("sdk") or 0)
        api = api if api >= 21 else 26
        return {
            "kind": "android",
            "api": api,
            "abi": "arm64-v8a",
            "wheel_platform": f"android_{api}_arm64_v8a",
        }

    def shell_caps(self) -> dict:
        """Kotlin 侧注册了完整的 Shell 桥，页面全开。"""
        return {
            "pickZip": True,
            "pickMount": True,
            "restartKernel": True,
            "clearWebCache": True,
            "openBrowser": True,
        }
