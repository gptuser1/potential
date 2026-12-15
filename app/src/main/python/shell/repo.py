"""repo 内核能力 facade（供 core-repo 扩展使用）。

仓库业务（配置、线路、清单、下载、安装编排）已经迁到 `core-repo` 内核级
扩展；内核只保留最小安装原语，不碰网络、不保存仓库配置：

  - install_zip(filename, data, confirm=False)：走 importer 安装一个扩展 zip
  - check_deps(deps)：获取前检查运行时库依赖是否已装齐

core 扩展通过 ctx.kernel.repo（manifest type=core + kernel 含 repo）访问。
"""


class RepoFacade:

    def __init__(self, kernel):
        self._k = kernel

    def install_zip(self, filename: str, data: bytes, confirm: bool = False) -> dict:
        """安装一个扩展 zip。返回结构同 importer.install_from_bytes；
        若目标是未确认的 core 扩展，会返回 need_confirm + 一次性 token。"""
        from . import importer

        return importer.install_from_bytes(
            self._k, str(filename or "upload.zip"), data or b"", confirm=bool(confirm)
        )

    def check_deps(self, deps) -> dict:
        """检查运行时库依赖，返回 pkgmgr.check_deps 的结构。"""
        from . import pkgmgr

        return pkgmgr.check_deps(list(deps or []))
