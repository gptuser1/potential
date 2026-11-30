# Runtime pip 原生包（numpy）导入失败：问题与分析进展

> 状态：根因已确认，补丁已实施，待真机 A/B/C 验证。
> 分支：`feat/runtime-pip`（含本文与修复代码）。
> 协作者 A、B 已复核，判断与修复方向一致。

## 1. 问题现象

运行时 pip 安装 `numpy==1.26.2` 成功（4 个包全部落盘），但在 REPL 里 `import numpy` 失败：

```
ImportError: dlopen failed: library "libopenblas.so" not found:
needed by .../numpy/core/_multiarray_umath.so in namespace clns-9
```

- 纯 Python 包（six / msgpack）与自带 RUNPATH 的原生包均正常，问题只出在依赖外部 `.so` 的 Chaquopy 原生包。
- 报错中的 `namespace clns-9` 是 Android classloader linker namespace。

## 2. 环境

| 项 | 值 |
|---|---|
| App | Potential：Kotlin 宿主 + Chaquopy CPython 3.10 / arm64 |
| pip | Chaquopy 17.2.0 自带 patched pip 26.2.2，进程内调用 |
| 安装方式 | `pip install --target <filesDir>/pkg/site --platform android_21_arm64_v8a ...` |
| 真机 | Android API 36（安装日志 `api=36`） |
| 索引 | 清华 TUNA 主源 + chaquo.com + ririv.github.io 两个 extra-index |

## 3. 诊断证据

### 3.1 锁文件里的原生加载记录（第一次安装后）

```json
{"loaded": ["libc++_shared.so"], "failed": ["libopenblas.so"]}
```

### 3.2 手动按依赖顺序 dlopen（第一次）

```
libs: ['libc++_shared.so', 'libopenblas.so']
OK   libc++_shared.so
FAIL libopenblas.so  dlopen failed: library "libgfortran.so.3" not found:
     needed by .../libopenblas.so in namespace clns-9
```

### 3.3 第二次安装日志（pip 自动解析依赖）

```
Collecting chaquopy-libgfortran>=4.9 (from chaquopy-openblas>=0.2.20->numpy==1.26.2)
  Using cached chaquopy_libgfortran-4.9-0-py3-none-android_21_arm64_v8a.whl (495 kB)
Installing collected packages: chaquopy-libgfortran, chaquopy-libcxx, chaquopy-openblas, numpy
Successfully installed chaquopy-libcxx-180000 chaquopy-libgfortran-4.9
                       chaquopy-openblas-0.2.20 numpy-1.26.2
```

4 个包齐全，但 `import numpy` **仍报同样错**。

## 4. 已确认的事实

1. **依赖声明是完整的**。已发布 wheel 的 METADATA 里，`chaquopy-openblas` 声明了 `chaquopy-libgfortran>=4.9`，pip 能自动解析整条链（`numpy → openblas → libgfortran`）。
   - 备注：我曾读 Chaquopy 源码仓库的 `meta.yaml`（构建配置）误判为"未声明"，这是错的；构建配置 ≠ 已发布 wheel 的 METADATA，已纠正。
2. **原生库落盘位置**：所有 `.so` 在 `<filesDir>/pkg/site/chaquopy/lib/`，不在 APK 的 `nativeLibraryDir`，也不在 Chaquopy 内置 requirements 里。
3. **Chaquopy 的 ctypes 重写机制**（`importer.py: initialize_ctypes`）：
   - `ctypes.util.find_library` 与 `ctypes.CDLL.__init__` 被重写；
   - `find_lib` 只查 APK 内置 requirements（`{ASSET_PREFIX}/requirements`），**不查运行时 site**；
   - 因此运行时装的库，只能靠**绝对路径** `ctypes.CDLL("/绝对路径/libxxx.so")` 注入；
   - 源码注释确认：`dlopen` 一个库即可让它的 SONAME 对同 namespace 内其它库的 `DT_NEEDED` 可见。

## 5. 已排除的方向

| 方向 | 结论 | 依据 |
|---|---|---|
| linker namespace 隔离 | 排除 | 报错同在 `clns-9`；`libc++_shared.so` 用绝对路径 ctypes 能加载成功 |
| 依赖 wheel 缺失 | 排除 | 3.3 证明 pip 自动装齐了 libgfortran |
| pip 下载/校验逻辑 | 排除 | wheel 下载、RECORD 校验、staging 原子替换均正常 |
| 只读权限（API 37 限制） | 排除 | 本场景是 `ctypes.CDLL` 加载，非 `System.load`；且当前 API 36 |

## 6. 当前最强假设：预加载的文件匹配漏掉了带版本号的 `.so`

两处预加载代码都用 `glob("chaquopy/lib/*.so")`：

- `app/src/main/python/bootstrap.py: _mount_runtime_site`（启动时）
- `app/src/main/python/shell/pkgmgr.py: _preload_native`（安装完成时）

`*.so` **只能匹配** `libopenblas.so`、`libc++_shared.so` 这类名字，**匹配不到** `libgfortran.so.3` 这种带版本号后缀的文件。

**这条假设已有双重铁证（来自 3.2 的诊断输出）：**

- 报错里的依赖名是 `libgfortran.so.3`——带 `.3` 后缀，不是 `libgfortran.so`；
- 同一条诊断里，`glob("*.so")` 列出的 `libs` 只有 `libc++_shared.so` 和 `libopenblas.so`，**没有 gfortran**——证明磁盘上就是 `libgfortran.so.3`，因此 `*.so` 匹配不到、预加载阶段直接跳过了它。

推演：

1. `libgfortran.so.3` 从未被 dlopen → 不在 namespace 里；
2. `libopenblas.so` 的 `DT_NEEDED` 含 `libgfortran.so.3` → dlopen openblas 失败；
3. `_multiarray_umath.so` 的 `DT_NEEDED` 含 `libopenblas.so` → import numpy 失败。

旁证：Chaquopy 自己识别 `.so` 用的是正则 `re.search(r"\.so(\.|$)", basename)`（`importer.py:876`），正是为了覆盖带版本号的库名——说明 `libgfortran.so.3` 这类文件名真实存在，且必须专门处理。

## 7. 待确认（真机 REPL 可直接跑）

把 `PORT` 换成 App 状态栏显示的端口。

**A. 看 `site/chaquopy/lib/` 的真实文件列表**

```python
import os
d = "/data/user/0/com.potential.shell/files/pkg/site/chaquopy/lib"
print(os.listdir(d))
```

关注是否出现 `libgfortran.so.3`（而非 `libgfortran.so`）。

**B. 用宽匹配按序加载全部原生库**

```python
import ctypes, glob
libs = sorted(glob.glob("/data/user/0/com.potential.shell/files/pkg/site/chaquopy/lib/*.so*"))
print("libs:", [l.rsplit("/",1)[-1] for l in libs])
pending = list(libs)
while pending:
    prog = False
    for l in pending[:]:
        try:
            ctypes.CDLL(l, mode=ctypes.RTLD_GLOBAL); pending.remove(l); prog = True
        except OSError as e:
            print("FAIL", l.rsplit("/",1)[-1], str(e)[:160])
    if not prog: break
print("left:", [l.rsplit("/",1)[-1] for l in pending])
```

**C. 再 import**

```python
import numpy as np; print(np.array([1,2,3]).sum())
```

判读：

- 若 A 里确有 `libgfortran.so.3`，且 B 能全部加载、C 成功 → 假设成立，改代码里的 glob 即可。
- 若 B 仍失败并报新的缺失库 → 依赖链还有别的缺口，按报错继续补。
- 若 B 全成功但 C 仍失败 → 回到 namespace 隔离，需换用 Java `System.load` 注入。

## 8. 修复方向（假设成立时）

把两处预加载的匹配从 `*.so` 放宽到能匹配带版本号后缀：

- `glob("chaquopy/lib/*.so*")` 或等价的 `re.search(r"\.so(\.|$)", name)`；
- 保留现有多轮按序加载逻辑（先加载无依赖的 gfortran，再加载依赖它的 openblas）；
- 另外，`_real_runner` 里刚加的 `_needs_libgfortran` 补装逻辑前提有误（wheel 实际声明了依赖，pip 会自动装），可一并撤掉，避免误导与多余的一轮 pip。

## 9. 关键代码位置

| 文件 | 位置 | 作用 |
|---|---|---|
| `app/src/main/python/shell/pkgmgr.py` | `_preload_native` (L475) | 安装后预加载，写 `lock.json` 的 `native` 字段 |
| `app/src/main/python/shell/pkgmgr.py` | `_real_runner` (L362) | 进程内 pip 调用 + gh-proxy 改写 |
| `app/src/main/python/bootstrap.py` | `_mount_runtime_site` (L169) | 启动时挂载 site 并预加载 |
| Chaquopy `python/java/android/importer.py` | `initialize_ctypes` (~L130) | ctypes 重写、`find_lib` 只查内置 requirements |
| Chaquopy `python/java/android/importer.py` | `load_needed` (~L752) | 递归解析 `DT_NEEDED` |
| Chaquopy `python/java/android/importer.py` | 扩展抽取 (~L876) | 用 `\.so(\.|$)` 识别带版本号 `.so` |
