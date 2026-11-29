"""从 zip 安装扩展。

手机上唯一的扩展投放入口。整个流程在 Python 侧完成，Kotlin 只负责把
用户在文件选择器里挑中的字节读出来——解压、校验、备份、替换都在这里，
好处是这些逻辑在 PC 上也能测。

zip 的形态允许两种：
  convert.zip  →  convert/manifest.json ...
  x.zip        →  manifest.json ...
（即：有一层与 id 同名的目录，或者直接是扩展内容）
"""

import json
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from . import manifest as mf

MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_FILES = 3000
MAX_UNPACKED = 96 * 1024 * 1024
KEEP_BACKUPS = 10


class ImportError_(Exception):
    """导入失败，message 直接展示给用户。"""


def _tmp(kernel) -> str:
    """所有临时文件落在 filesDir/tmp，而不是系统 tempdir。

    Android 上 tempfile 的默认目录取决于 TMPDIR 有没有被设置，指向哪里
    不确定；用一个自己建的、启动时清空的目录，删起来才说得清。
    """
    p = Path(kernel.tmp_dir)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(p)


def install_from_bytes(kernel, filename: str, data: bytes) -> dict:
    if not data:
        raise ImportError_("文件是空的")
    if len(data) > MAX_ZIP_BYTES:
        raise ImportError_(f"zip 太大（{len(data) // 1048576} MB），上限 32 MB")
    if not filename.lower().endswith(".zip"):
        filename += ".zip"

    tmp_root = Path(tempfile.mkdtemp(prefix="import-", dir=_tmp(kernel)))
    try:
        archive = tmp_root / "src.zip"
        archive.write_bytes(data)

        with tempfile.TemporaryDirectory(prefix="unzip-", dir=_tmp(kernel)) as td:
            stage = Path(td)
            _extract(archive, stage)

            root = _locate_root(stage)
            if root is None:
                raise ImportError_("zip 里既没有 manifest.json，也没有含 manifest.json 的子目录")

            try:
                man = mf.parse(root, require_dir_name=False)
            except mf.ManifestError as e:
                raise ImportError_(f"清单不合法：{e.message}")

            ext_id = man["id"]
            if root.name != ext_id:
                # 名为 convert.zip 但里面是别的 id：以 manifest 为准，重命名
                renamed = stage / ext_id
                if renamed.exists():
                    shutil.rmtree(renamed, ignore_errors=True)
                if root == stage:
                    # 内容直接铺在解压根目录，没法把 stage 移进它自己，
                    # 只能反过来：新建一个以 id 命名的子目录，把内容搬进去
                    renamed.mkdir()
                    for item in list(stage.iterdir()):
                        if item == renamed:
                            continue
                        shutil.move(str(item), str(renamed / item.name))
                else:
                    shutil.move(str(root), str(renamed))
                root = renamed

            return _install_dir(kernel, ext_id, root, filename, man)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _extract(archive: Path, dest: Path):
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile:
        raise ImportError_("不是有效的 zip 文件（可能扩展名被改了）")

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise ImportError_(f"文件太多（{len(infos)} 个），上限 {MAX_FILES}")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise ImportError_("解压后超过 96 MB，不像是一个扩展")

        dest_root = dest.resolve()
        for info in infos:
            rel = Path(info.filename.replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts:
                raise ImportError_(f"zip 里有非法路径：{info.filename}")
            if rel.parts and rel.parts[0] in ("__MACOSX",):
                continue

            target = (dest / rel).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError:
                raise ImportError_(f"zip 里有越界路径：{info.filename}")

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 64 * 1024)


def _locate_root(stage: Path):
    """找到真正的扩展根目录。"""
    if (stage / "manifest.json").is_file():
        return stage
    subs = [d for d in stage.iterdir() if d.is_dir() and not d.name.startswith(".")]
    if len(subs) == 1 and (subs[0] / "manifest.json").is_file():
        return subs[0]
    for d in subs:
        if (d / "manifest.json").is_file():
            return d
    return None


def _install_dir(kernel, ext_id: str, src: Path, filename: str, man: dict) -> dict:
    plugins = kernel.plugins_dir
    plugins.mkdir(parents=True, exist_ok=True)
    target = plugins / ext_id

    backup = None
    if target.exists():
        backup = _backup(kernel, ext_id)

    # data/ 不随包覆盖：扩展的私有数据属于用户，不属于 zip
    preserved = None
    if (target / "data").is_dir():
        preserved = Path(tempfile.mkdtemp(prefix="data-", dir=_tmp(kernel)))
        shutil.copytree(target / "data", preserved / "data")

    try:
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target)

        if preserved and (preserved / "data").is_dir():
            shutil.copytree(preserved / "data", target / "data", dirs_exist_ok=True)
    except OSError as e:
        if backup:
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(backup, target)
        raise ImportError_(f"写入失败：{e.strerror}，已回退到安装前状态")
    finally:
        if preserved:
            shutil.rmtree(preserved, ignore_errors=True)

    kernel.scan()
    ext = kernel.get(ext_id)
    if ext is not None:
        kernel.reload(ext_id)
        ext = kernel.get(ext_id)

    return {
        "ok": True,
        "id": ext_id,
        "name": man["name"],
        "version": man["version"],
        "message": f"已安装 {man['name']} {man['version']}",
        "backup": str(backup) if backup else None,
        "state": ext.state if ext else "unknown",
        "ext": ext.to_dict() if ext else None,
    }


def _backup(kernel, ext_id: str):
    """装之前留一份，装坏了能退回去。"""
    target = kernel.plugins_dir / ext_id
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = kernel.backup_dir / ext_id / stamp
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(target, dest, ignore=shutil.ignore_patterns("__pycache__"))
    except OSError:
        return None

    # 只留最近 KEEP_BACKUPS 份
    try:
        olds = sorted(
            (d for d in dest.parent.iterdir() if d.is_dir()), key=lambda p: p.name
        )
        for d in olds[:-KEEP_BACKUPS]:
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass
    return dest


def list_backups(kernel, ext_id: str) -> list:
    root = kernel.backup_dir / ext_id
    if not root.is_dir():
        return []
    return sorted(
        ({"id": d.name, "path": str(d)} for d in root.iterdir() if d.is_dir()),
        key=lambda x: x["id"],
        reverse=True,
    )


def restore_backup(kernel, ext_id: str, stamp: str) -> dict:
    src = kernel.backup_dir / ext_id / stamp
    if not src.is_dir():
        raise ImportError_(f"找不到备份 {stamp}")
    target = kernel.plugins_dir / ext_id
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(src, target)
    kernel.scan()
    kernel.reload(ext_id)
    return {"ok": True, "message": f"已恢复到 {stamp}"}


def install_json(kernel, filename: str, data: bytes) -> str:
    """给 Kotlin 侧用的入口：吞掉异常，永远返回一段可直接塞进 JS 的 JSON。"""
    try:
        return json.dumps(
            install_from_bytes(kernel, filename, data), ensure_ascii=False
        )
    except ImportError_ as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
        )
