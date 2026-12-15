"""嵌入式宿主：解释器被打进宿主进程（Android + Chaquopy，将来 iOS 同类）。

Android 的真实差异不在「操作系统叫 Android」，而在这四件事：
解释器由宿主提供、文件经 SAF 授权访问、通知走系统服务、没有可 fork 的子进程。
这四件正好是「嵌入式」这个类别的定义。

Kotlin 侧只保留原子宿主动作（HostBridge）：选文件 / 选目录 / 分享 / 打开外链 /
剪贴板 / 保存下载 / 重启 / 清缓存。选择器结果经 shell.hostbridge.on_result 带回；
Java 相关的 import 全部留在这个文件里，内核其他部分看不到 java 模块。
"""

import json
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
        self._HostBridge = jclass("com.potential.shell.HostBridge")
        self._ok = True

    def capabilities(self) -> dict:
        return {
            "notify": True,
            "cancel_notify": True,
            "pick_document": True,
            "request_mount": True,
            "share_file": True,
            "open_external": True,
            "clipboard": True,
            "save_download": True,
            "restart_kernel": True,
            "clear_web_cache": True,
            "mount": True,
            "pkgs": True,
        }

    @staticmethod
    def _hb():
        # 延迟导入：hostbridge 依赖 platform，避免包初始化期循环
        from .. import hostbridge

        return hostbridge

    def _json_call(self, fn, *args) -> dict:
        try:
            raw = fn(*args)
            return json.loads(str(raw))
        except Exception as e:
            traceback.print_exc()
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def _wait_request(self, kind: str, starter, *args) -> dict:
        hb = self._hb()
        rid = hb.begin(kind)
        try:
            starter(rid, *args)
        except Exception as e:
            hb.drop(rid)
            traceback.print_exc()
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        return hb.wait(rid)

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

    def cancel_notify(self, ext_id: str, tag: str = "") -> None:
        if not self._ok:
            return
        try:
            self._Notifier.cancel(ext_id, tag or "")
        except Exception:
            traceback.print_exc()

    def pick_document(self, mime: str = "*/*") -> dict:
        return self._wait_request(
            "pick_document",
            lambda rid, m: self._HostBridge.pickDocument(rid, m),
            str(mime or "*/*"),
        )

    def request_mount(self) -> dict:
        return self._wait_request(
            "request_mount",
            lambda rid: self._HostBridge.requestMount(rid),
        )

    def share_file(self, path: str, mime: str = "", title: str = "") -> dict:
        return self._json_call(
            self._HostBridge.shareFile, str(path), str(mime or ""), str(title or "")
        )

    def open_external(self, url: str) -> bool:
        try:
            return bool(self._HostBridge.openExternal(str(url)))
        except Exception:
            traceback.print_exc()
            return False

    def clipboard(self, action: str = "read", text: str = "") -> dict:
        return self._json_call(self._HostBridge.clipboard, str(action), str(text or ""))

    def save_download(self, path: str, name: str = "", mime: str = "") -> dict:
        return self._json_call(
            self._HostBridge.saveDownload, str(path), str(name or ""), str(mime or "")
        )

    def restart_kernel(self) -> bool:
        try:
            return bool(self._HostBridge.restartKernel())
        except Exception:
            traceback.print_exc()
            return False

    def clear_web_cache(self) -> bool:
        try:
            return bool(self._HostBridge.clearWebCache())
        except Exception:
            traceback.print_exc()
            return False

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
