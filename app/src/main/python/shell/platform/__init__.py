"""选宿主实现。只在 bootstrap 里调一次 init()，其余地方用 get()。

这是**唯一**知道具体实现类名的地方：探测到 java 模块就用嵌入式宿主，
否则用系统宿主。内核其余代码只读能力表，不认识任何宿主名字。
"""

import sys
import traceback

from .base import Host
from .system import SystemHost

_instance = None


def init(root: str = ".", log=None, force_system: bool = False,
         caps=None) -> Host:
    """caps 是启动器声明的能力覆盖，例如桌面启动器把所有系统集成都关掉。

    能力由数据决定，不由类名决定：同一个 SystemHost 在桌面上没有通知、
    没有选择器，在服务器上连挂载都没有，区别只在这份 dict 里。
    """
    global _instance
    if _instance is not None:
        return _instance

    if not force_system:
        try:
            from .embedded import EmbeddedHost

            _instance = EmbeddedHost()
            return _instance
        except ImportError:
            # 没有 java 模块 = 普通 CPython。这是桌面与沙箱的正常情况。
            pass
        except Exception as e:
            # 真机上 java 模块在，但 Notifier 类没找到之类。
            # 这个必须留痕——否则表现是「通知静默不出现」，极难查。
            msg = f"EmbeddedHost 初始化失败，降级到系统宿主：{type(e).__name__}: {e}"
            if log is not None:
                log.error(msg + "\n" + traceback.format_exc())
            else:
                print(msg, file=sys.stderr)

    _instance = SystemHost(root, caps=caps)
    return _instance


def get() -> Host:
    global _instance
    if _instance is None:
        _instance = SystemHost(".")
    return _instance
