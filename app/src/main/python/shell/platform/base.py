"""宿主抽象：内核与运行环境之间唯一的缝。

内核不做任何平台判断，只做两件事：
  1. 读 `capabilities()` 决定「这个功能要不要暴露」；
  2. 需要系统动作时调 `notify` / `cancel` / `device` / `mount_io`。

两个实现按「解释器从哪来」划分，而不是按操作系统命名：
  SystemHost    解释器由系统提供：桌面、无头服务器、CI、沙箱
  EmbeddedHost  解释器被嵌进宿主进程：Android(Chaquopy)，将来 iOS 同类

能力为 False 时，内核隐藏入口或退化为安全默认，而不是抛「不支持」。
"""


class Host:
    """宿主能力契约。默认值一律是保守的：不做事，也不报错。"""

    name = "host"

    def capabilities(self) -> dict:
        """宿主能力表。内核与页面共用同一份，false 表示不暴露该功能。"""
        return {
            "notify": False,        # 能否真的发系统通知
            "mount": False,         # 能否挂载用户目录
            "pkgs": False,          # 能否在运行时安装 Python 包
            "clearWebCache": False, # 有没有 WebView 缓存可清
            "pickZip": False,       # 能否导入 zip
            "pickMount": False,     # 能否选目录挂载
            "restartKernel": False, # 能否重启内核进程
            "openBrowser": False,   # 能否唤起外部浏览器
        }

    # ---- 系统动作 ----

    def notify(self, ext_id: str, title: str, body: str, tag: str = "") -> bool:
        """发通知。返回值表示是否真的发出去了，扩展可据此降级。"""
        return False

    def cancel(self, ext_id: str, tag: str = "") -> None:
        """撤掉某个扩展发出的通知。"""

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
