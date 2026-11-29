"""注册表：扩展对内核作出的每一项登记，都记一笔撤销动作。

重载的正确性不依赖扩展自觉写 teardown。内核倒序回放撤销栈，把这次加载期间
产生的所有副作用抹掉，再重新 import。扩展写了 teardown 只是多一次机会清理
自己创建的运行状态（线程、临时文件），不写也不会留下幽灵路由。

这条设计在 B2 定下来，B3 加 kv/fs/db/http 时只是往 add() 里塞新的种类，
框架不用动。
"""

import threading
from collections import Counter


class Registry:

    def __init__(self, ext_id: str):
        self.ext_id = ext_id
        self._undo = []
        self._kinds = Counter()
        self._lock = threading.RLock()

    def add(self, kind: str, label: str, undo):
        """登记一项注册。undo 必须幂等且不抛异常（抛了也只记警告）。"""
        with self._lock:
            self._undo.append((kind, label, undo))
            self._kinds[kind] += 1

    def rollback(self):
        """倒序回放全部撤销。返回（撤销条数，失败描述列表）。"""
        with self._lock:
            items = list(reversed(self._undo))
            self._undo.clear()
            self._kinds.clear()

        errors = []
        for kind, label, undo in items:
            try:
                undo()
            except Exception as e:
                errors.append(f"{kind}:{label} → {type(e).__name__}: {e}")
        return len(items), errors

    def summary(self) -> dict:
        with self._lock:
            return dict(self._kinds)

    def count(self) -> int:
        with self._lock:
            return len(self._undo)
