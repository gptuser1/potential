"""宿主抽象：内核与运行环境之间唯一的缝。

内核不做任何平台判断，只做两件事：
  1. 读 `capabilities()` 决定「这个功能要不要暴露」；
  2. 需要系统动作时调与能力键同名的 snake_case 方法。

两个实现按「解释器从哪来」划分，而不是按操作系统命名：
  SystemHost    解释器由系统提供：桌面、无头服务器、CI、沙箱
  EmbeddedHost  解释器被嵌进宿主进程：Android(Chaquopy)，将来 iOS 同类

能力为 False 时，内核隐藏入口或退化为安全默认，而不是抛「不支持」。
"""


class Host:
    """宿主能力契约。默认值一律是保守的：不做事，也不报错。"""

    name = "host"

    def capabilities(self) -> dict:
        """宿主能力表。内核与页面共用同一份，false 表示不暴露该功能。

        键与 Host 方法同名（snake_case）；Kotlin 桥的原子能力与之一一对应。
        """
        return {
            "notify": False,           # 能否发系统通知
            "cancel_notify": False,    # 能否撤回通知
            "pick_document": False,    # 能否选一个文档，返回引用 + 元数据
            "request_mount": False,    # 能否做 SAF 目录授权，返回 tree uri
            "share_file": False,       # 能否把应用内文件交给系统分享
            "open_external": False,    # 能否打开浏览器 / 外部应用
            "clipboard": False,        # 能否读写剪贴板
            "save_download": False,    # 能否保存到公共下载目录
            "restart_kernel": False,   # 能否重启内核进程
            "clear_web_cache": False,  # 有没有 WebView 缓存可清
            "mount": False,            # 内核挂载卷功能是否可用
            "pkgs": False,             # 能否在运行时安装 Python 包
        }

    @staticmethod
    def _unsupported(cap: str) -> dict:
        return {"ok": False, "error": f"当前宿主不支持 {cap}"}

    # ---- 原子宿主动作 ----

    def notify(self, ext_id: str, title: str, body: str, tag: str = "") -> bool:
        """发通知。返回值表示是否真的发出去了，扩展可据此降级。"""
        return False

    def cancel_notify(self, ext_id: str, tag: str = "") -> None:
        """撤掉某个扩展发出的通知。"""

    def cancel(self, ext_id: str, tag: str = "") -> None:
        """旧名兼容：等价于 cancel_notify。"""
        self.cancel_notify(ext_id, tag)

    def pick_document(self, mime: str = "*/*") -> dict:
        """选一个文档。返回 {ok, uri, name, size, mime, path}（或 ok=false）。"""
        return self._unsupported("pick_document")

    def request_mount(self) -> dict:
        """请求 SAF 目录授权。返回 {ok, uri, name}（或 ok=false）。"""
        return self._unsupported("request_mount")

    def share_file(self, path: str, mime: str = "", title: str = "") -> dict:
        """把应用内文件交给系统分享面板。"""
        return self._unsupported("share_file")

    def open_external(self, url: str) -> bool:
        """打开 http/https 链接或外部应用协议。"""
        return False

    def clipboard(self, action: str = "read", text: str = "") -> dict:
        """读写剪贴板；action 为 read / write。"""
        return self._unsupported("clipboard")

    def save_download(self, path: str, name: str = "", mime: str = "") -> dict:
        """保存应用内文件到公共下载目录。"""
        return self._unsupported("save_download")

    def restart_kernel(self) -> bool:
        """重启解释器进程（宿主支持时由外壳完成）。"""
        return False

    def clear_web_cache(self) -> bool:
        """清理 WebView 缓存（宿主支持时由外壳完成）。"""
        return False

    # ---- 设备与挂载 ----

    def device(self) -> dict:
        """设备信息。给扩展做适配用，不含任何隐私数据。"""
        return {}

    def mount_io(self):
        """挂载卷后端。返回 None 表示宿主没有卷能力，卷会退化成空根。"""
        return None

    def package_env(self) -> dict:
        """运行时包环境。只在 capabilities()["pkgs"] 为真时有意义。

        kind            system | embedded
        api             Android API level；非 Android 为 0
        abi             目标 ABI
        wheel_platform  pip 的 --platform 值；None 表示用本机 tag
        """
        return {"kind": "system", "api": 0, "abi": "", "wheel_platform": None}

    def __repr__(self):
        return f"<Host {self.name}>"
