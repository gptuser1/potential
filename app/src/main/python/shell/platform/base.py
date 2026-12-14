"""平台抽象：内核与操作系统之间唯一的缝。

内核只通过 `Host` 问系统能力，不 import `java`、不判断设备与 ABI。
两套实现：`AndroidHost`（Chaquopy 调 Kotlin）与 `SandboxHost`（普通 CPython）。

只抽象这几件事——通知、设备信息、挂载后端、运行时包环境、壳能力清单。
kv / fs / db / task / port 是纯 Python，刻意不抽象：多一层间接只会把
「在沙箱里测真的」变成「测一套假的实现」。
"""


class Host:
    """宿主能力契约。子类只覆盖有差异的部分，其余保持保守默认。"""

    name = "base"

    # ---- 内核侧：内核代码只认这五个 ----

    def notify(self, ext_id: str, title: str, body: str, tag: str = "") -> bool:
        """发一条通知。返回是否真的发出去了（无权限时返回 False）。"""
        return False

    def cancel(self, ext_id: str, tag: str = "") -> None:
        """撤掉某个扩展发出的通知。"""

    def device(self) -> dict:
        """设备信息。给扩展做适配用，不含任何隐私数据。"""
        return {}

    def mount_io(self):
        """挂载卷的后端策略。真机走 SAF Bridge，其余环境用本地目录。

        基类返回 None：核心可以在任何平台起，只是挂载卷会退化成 MountGone
        替身，而不是让缺少后端变成启动错误。
        """
        return None

    def package_env(self) -> dict:
        """运行时包环境。

        kind            android | desktop
        api             Android API level，桌面为 0
        abi             目标 ABI，桌面取本机架构
        wheel_platform  pip 的 --platform 值；桌面为 None，表示用本机 tag
        """
        return {"kind": "desktop", "api": 0, "abi": "", "wheel_platform": None}

    # ---- 界面侧：壳告诉页面自己有哪些原生能力，页面不猜平台 ----

    def shell_caps(self) -> dict:
        """页面可用的原生能力，键名与 JS 侧 `Shell.<name>` 一致。"""
        return {}

    def __repr__(self):
        return f"<Host {self.name}>"


# 旧名保留一个版本，避免外部 import 立刻失效。
Platform = Host
