"""平台抽象：能力层与操作系统之间唯一的缝。

B3 的能力分两类：

  纯 Python —— kv / fs / db / task / port，任何有文件系统和线程的地方都能跑
  平台相关 —— notify（要通知栏）、device（要 Build 信息）

只有后一类需要这层。前一类刻意不抽象，因为它们不需要——多一层间接只会
让「沙箱里测试」变成「测试一套假的实现」。

Chaquopy 下走 AndroidPlatform，其余环境走 SandboxPlatform。这样能力层的
单测可以在没有 Android 的机器上跑完，不用每次装 APK 才知道对不对。
"""


class Platform:
    """平台能力的最小集合。子类只需覆盖真正有差异的部分。"""

    name = "base"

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

        基类返回 None：核心可以用任何平台起，只是挂载卷会退化成 MountGone
        替身，而不是让缺少后端变成启动错误。
        """
        return None

    def __repr__(self):
        return f"<Platform {self.name}>"
