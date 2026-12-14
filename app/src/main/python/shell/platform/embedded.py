"""嵌入式宿主：解释器被打进宿主进程（Android + Chaquopy，将来 iOS 同类）。

Android 的真实差异不在「操作系统叫 Android」，而在这四件事：
解释器由宿主提供、文件经 SAF 授权访问、通知走系统服务、没有可 fork 的子进程。
这四件正好是「嵌入式」这个类别的定义。

通知为什么不直接在 Python 里构造 Notification：那需要 NotificationChannel、
PendingIntent、smallIcon、权限处理四件事，放在 Kotlin 里三十行就完了，
Python 侧只留一个 show(extId, title, body, tag)。

Java 相关的 import 全部留在这个文件里，内核其他部分看不到 java 模块。
"""

import traceback

from .base import Host


class EmbeddedHost(Host):

    name = "embedded"

    def __init__(self):
        from java import jclass

        self._Notifier = jclass("com.potential.shell.Notifier")
        self._Build = jclass("android.os.Build")
        self._VERSION = jclass("android.os.Build$VERSION")
        self._MountBridge = jclass("com.potential.shell.MountBridge")
        self._ok = True

    def capabilities(self) -> dict:
        return {
            "notify": True,
            "mount": True,
            "pkgs": True,
            "clearWebCache": True,
            "pickZip": True,
            "pickMount": True,
            "restartKernel": True,
            "openBrowser": True,
        }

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
        """文件访问经 Kotlin MountBridge 落到 SAF 授权树。

        桥对象在这里注入，`mountio` 不再自己 import java——那是内核里唯一的
        Android 直连，搬家后 mountio 可以在任何 CPython 上导入。
        """
        from ..mountio import SafBridgeIO

        return SafBridgeIO(bridge=self._MountBridge)

    def package_env(self) -> dict:
        """嵌入式运行时：wheel tag 由 API level 决定。"""
        api = int(self.device().get("sdk") or 0)
        api = api if api >= 21 else 26
        return {
            "kind": "embedded",
            "api": api,
            "abi": "arm64-v8a",
            "wheel_platform": f"android_{api}_arm64_v8a",
        }
