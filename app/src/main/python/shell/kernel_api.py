"""内核能力 facade 注册表与 core 扩展的访问对象。

core 扩展在 manifest 的 kernel 数组里声明要用的模块（repo / backup / pkg /
storage），运行时通过 ctx.kernel.<模块> 拿 facade。内核实现模块保持私有：
不开放 import，所有入口都经这里校验「类型 + 声明能力 + facade 已注册」。

facade 本身由内核侧模块在初始化时 register；扩展无法注册或替换 facade。
"""

_facades = {}


def register(name: str, facade) -> None:
    """内核模块注册自己的 facade。重复注册直接覆盖（测试/重载场景）。"""
    _facades[name] = facade


def unregister(name: str) -> None:
    _facades.pop(name, None)


def get(name: str):
    return _facades.get(name)


def clear() -> None:
    """测试用：清空所有 facade。"""
    _facades.clear()


class KernelAccess:
    """ctx.kernel。按 manifest 的 kernel 数组做门控。

    与权限门控同口径：未声明时调用点抛 PermissionError 并说明缺什么；
    声明了但当前内核没注册该 facade（模块未接入/被禁用）抛 RuntimeError。
    """

    def __init__(self, ext_id: str, abilities, ext_type: str):
        object.__setattr__(self, "_ext_id", ext_id)
        object.__setattr__(self, "_abilities", tuple(abilities or ()))
        object.__setattr__(self, "_is_core", ext_type == "core")

    def can(self, name: str) -> bool:
        return name in self._abilities

    def __getattr__(self, name: str):
        ext_id = object.__getattribute__(self, "_ext_id")
        if not object.__getattribute__(self, "_is_core"):
            raise PermissionError(
                f"扩展 {ext_id} 不是内核级扩展（manifest 的 type 需为 \"core\"），"
                f"不能访问 kernel.{name}"
            )
        if name not in object.__getattribute__(self, "_abilities"):
            raise PermissionError(
                f"扩展 {ext_id} 未声明内核能力 «{name}»。"
                f"在 manifest.json 的 kernel 数组里加上 \"{name}\" 再重载。"
            )
        facade = _facades.get(name)
        if facade is None:
            raise RuntimeError(f"内核能力 «{name}» 当前不可用（内核未注册对应 facade）")
        return facade

    def __repr__(self):
        return (
            f"<KernelAccess core={object.__getattribute__(self, '_is_core')} "
            f"abilities={','.join(object.__getattribute__(self, '_abilities')) or '-'}>"
        )
