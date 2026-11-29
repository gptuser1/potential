"""选平台。只在 bootstrap 里调一次 init()，其余地方用 get()。"""

import sys
import traceback

from .base import Platform
from .sandbox import SandboxPlatform

_instance = None


def init(root: str = ".", log=None, force_sandbox: bool = False) -> Platform:
    global _instance
    if _instance is not None:
        return _instance

    if not force_sandbox:
        try:
            from .android import AndroidPlatform

            _instance = AndroidPlatform()
            return _instance
        except ImportError:
            # 没有 java 模块 = 普通 CPython。这是沙箱里的正常情况，不是错误。
            pass
        except Exception as e:
            # 真机上 java 模块在，但 Notifier 类没找到之类。
            # 这个必须留痕——否则表现是「通知静默不出现」，极难查。
            msg = f"AndroidPlatform 初始化失败，降级到沙箱实现：{type(e).__name__}: {e}"
            if log is not None:
                log.error(msg + "\n" + traceback.format_exc())
            else:
                print(msg, file=sys.stderr)

    _instance = SandboxPlatform(root)
    return _instance


def get() -> Platform:
    global _instance
    if _instance is None:
        _instance = SandboxPlatform(".")
    return _instance
