# Potential 运行时 pip 改造方案（Chaquopy 源 + Py Extra Wheels）

> 调研对象：QPython 3.0.0（`qpython-android/qpython`，commit `eb98f7f`）
> 补充来源：Chaquopy wheel 仓库、Py Extra Wheels
> 调研基线：0.7.3（Chaquopy 17.2.0 / CPython 3.10 / arm64-v8a）
> 日期：2026-11-30
> 状态：现行 · 最后核对：2026-12-13
>
> 运行时 pip 已接入（实验性），真机待验；§13 记录 numpy 导入问题的根因与修复

---

## 0. 结论

**可行，而且可以覆盖原生包，但必须把「源」「tag」「原生库加载」三件事同时做对。**

推荐路线：

1. 使用 **Chaquopy 官方 wheel 仓库**作为 Android 原生包的主来源；
2. 使用 **Py Extra Wheels** 补充 Chaquopy 没有收录或版本较旧的包；
3. 运行时使用 **Chaquopy 打过 Android tag 补丁的 pip**，或显式传
   `--platform android_<api>_arm64_v8a`；
4. 安装到 App 私有目录，导入前**预加载** `chaquopy/lib/*.so` 这类原生依赖；
5. Android 14+ 把安装出来的 `.so` / `.py` 设为只读，满足动态代码加载要求。

仍然不支持：

- sdist 现场编译（设备上没有编译器）；
- PyPI 的 manylinux / Windows / macOS 原生 wheel；
- 任意 URL、VCS、editable 安装；
- 给不同扩展隔离不同版本的包（单解释器、共享 `sys.modules`）。

我在沙箱里用 Chaquopy 的 patched pip 做过一次双索引解析实测：

```
Looking in indexes: https://pypi.org/simple,
                    https://chaquo.com/pypi-13.1,
                    https://ririv.github.io/py-extra-wheels/
Downloading numpy-1.26.2-0-cp310-cp310-android_21_arm64_v8a.whl
Downloading zstandard-0.25.0-cp310-cp310-android_24_arm64_v8a.whl
Downloading lxml-6.1.3-cp310-cp310-android_24_arm64_v8a.whl
Downloading chaquopy_libcxx-180000-0-py3-none-android_24_arm64_v8a.whl
Downloading chaquopy_openblas-0.2.20-5-py3-none-android_21_arm64_v8a.whl
Downloading chaquopy_libgfortran-4.9-0-py3-none-android_21_arm64_v8a.whl
Successfully downloaded numpy zstandard lxml ...
```

说明「双索引 + cp310 + arm64」这条链路是通的。真正需要在真机上验证的是：
**把这些 wheel 解压到 `filesDir` 后，Chaquopy 的 Python 能否 `dlopen` 其中的 `.so` 并正常 import。**

---

## 1. QPython 的参考价值

QPython 不是把 Python 嵌进进程，而是把一套完整 CPython 发行版解压到 App 私有目录：

- `filesDir/bin/python3`、`filesDir/bin/pip3`、`filesDir/bin/qpypi.py`
- `filesDir/lib/python3.6/`（或 3.7）标准库
- `filesDir/lib/python3.6/site-packages/`
- 外部存储还有一份 `qpython/lib/python3.6/site-packages/`

执行脚本时设置：

```
PYTHONHOME=filesDir
PYTHONPATH=filesDir/lib/python3.6/site-packages:
           filesDir/lib/python3.6/:
           filesDir/lib/python36.zip:
           filesDir/lib/python3.6/lib-dynload/:
           /sdcard/qpython/lib/python3.6/site-packages/
LD_LIBRARY_PATH=filesDir/lib
```

所以 `pip install` 天然可用。对应代码：

- `qpython/src/main/java/org/qpython/qpy/console/ScriptExec.java`
- `qpython/src/main/java/org/qpython/qpy/main/app/CONF.java`
- `qpython/src/main/java/org/qpython/qpy/main/fragment/LibProjectFragment.java`
- `qpython/src/main/java/org/qpython/qpy/main/activity/QWebViewActivity.java`

QPython 的包策略：

- 纯 Python 包允许直接从 PyPI 安装；
- C/C++/Rust 包由 QPython 团队预编译成 Android wheel；
- 包名带 `-qpython` / `-aipy` 后缀，放在 QPyPi 索引里；
- 官方文档明确说设备上没有编译器工具链。

参考：<https://github.com/qpython-android/qpython.org/blob/master/source/zh/qpypi-guide.md>

**能借鉴的是「纯 Python + 预编译 Android wheel 双轨」；不能照搬的是完整 CPython 发行版和外部进程 pip。**

---

## 2. Potential 当前运行时

`app/build.gradle.kts`：

```kotlin
chaquopy {
    defaultConfig {
        pip {
            install("requests")
            install("pillow")
        }
    }
}
```

注释写着：

> Chaquopy 的产物在构建期就固定下来：运行时没有 pip，加库必须重新编译。

运行时事实：

- CPython **3.10**
- 仅 `arm64-v8a`
- 标准库、`requests`、`pillow`、应用 Python 代码都打包进 APK
- Chaquopy 用自定义 importer 从 APK assets / zip 加载模块
- `sys.path` 前几项是 stdlib、requirements、app（`java/android/importer.py`）
- 扩展目录是 `sys.path.append(plugins_dir)`（`shell/loader.py::_ensure_path`）

没有的东西：

- 没有 `pip`、没有 `ensurepip`；`site-packages` 不可写
- 没有 `bin/python`，不能 `subprocess.run(["python", "-m", "pip", ...])`
- 没有编译器、NDK、setuptools 构建链
- 没有 per-extension venv；全进程一个解释器

Chaquopy 源码可以确认：

- CPython 配置 `--without-ensurepip`（`target/python/build.sh:102`）
- 打包时删除 `ensurepip`（`target/package-target.sh:133`）
- 运行时文档把 `ensurepip` 列为 unsupported（`product/runtime/docs/sphinx/android.rst:524`）
- pip 只存在于 Gradle 插件里（`product/gradle-plugin/src/main/python/pip/`）
- Chaquopy 构建期就是这样调 pip 的（`product/gradle-plugin/src/main/python/chaquopy/pip_install.py`）：

```python
cmdline = [
    sys.executable, "-m", "pip", "install",
    "--disable-pip-version-check",
    "--only-binary", ":all:",
    "--no-compile",
    "--target", abi_dir,
    "--platform", self.platform_tag(abi),   # android_<minApi>_<abi>
] + (
    ["--extra-index-url", "https://chaquo.com/pypi-13.1"]
    if not any(opt in self.pip_options for opt in ["--index-url", "-i"])
    else []
) + self.pip_options + reqs
```

这段就是运行时安装器的原型：把 `--target` 指向 App 私有目录，把
`--platform` 指向设备 API 与 ABI 即可。

---

## 3. 双索引与 wheel 兼容性

### 3.1 两个索引

| 索引 | 地址 | 作用 |
|---|---|---|
| Chaquopy | `https://chaquo.com/pypi-13.1/` | Chaquopy 官方 Android 原生包，包含 numpy/scipy/pandas/matplotlib/pillow 等 cp310 wheel |
| Py Extra Wheels | `https://ririv.github.io/py-extra-wheels/` | 社区维护的 Android wheel，补充 Chaquopy 没有或版本较旧的包 |
| PyPI | `https://pypi.org/simple/` | 纯 Python 包与依赖 |

Py Extra Wheels 的定位（README）：

- 为 Android 构建 wheel，配合 Chaquopy 或嵌入式 Python 使用；
- Python 3.10–3.15；
- 默认 Android API 24；
- ABI 为 `arm64-v8a` 与 `x86_64`；
- 当前矩阵约 624 个 wheel、54 个包；
- 部分科学计算包只覆盖 Python 3.12–3.15（因为依赖的 numpy 等版本限制）；
- 构建使用 maturin、cibuildwheel 或 Chaquopy。

参考：<https://github.com/ririv/py-extra-wheels>

### 3.2 cp310 覆盖情况（实测抽样）

| 包 | Chaquopy 仓库 | Py Extra Wheels | 建议 |
|---|---|---|---|
| numpy | ✅ `1.26.2-0` cp310 | ❌ 仅 3.12+ | 用 Chaquopy |
| scipy | ✅ `1.8.1-1` cp310 | 主要 3.12+ | 用 Chaquopy |
| pandas | ✅ `2.1.3-1` cp310 | 主要 3.12+ | 用 Chaquopy |
| matplotlib | ✅ `3.6.0` cp310 | 主要 3.12+ | 用 Chaquopy |
| pillow | ✅ `11.0.0-0` cp310 | 无 cp310 | 用 Chaquopy |
| lxml | ✅ `5.3.0-0` cp310 | ✅ `6.1.3` cp310 | 优先 Py Extra |
| cryptography | ✅ `42.0.8-0` cp310 | ✅ `50.0.2` cp310 | 优先 Py Extra |
| zstandard | ✅ `0.15.2-1` cp310 | ✅ `0.25.0` cp310 | 优先 Py Extra |
| pyyaml | ✅ `6.0.3-0` cp310 | ✅ `7.0.0.dev0` cp310 | 优先 Chaquopy 稳定版 |
| cffi | ✅ `1.17.1-1` cp310 | ✅ `2.1.1` cp310 | 优先 Py Extra |
| msgpack | ❌ | ✅ `1.2.4` cp310 | 用 Py Extra |

**结论：两个索引是互补的，不是二选一。** Chaquopy 解决 cp310 的科学计算老版本，
Py Extra Wheels 解决新版本和其他原生包。

### 3.3 wheel tag 必须匹配

目标 wheel 的 tag 形如：

```
zstandard-0.25.0-cp310-cp310-android_24_arm64_v8a.whl
numpy-1.26.2-0-cp310-cp310-android_21_arm64_v8a.whl
```

允许：

- `cp310-cp310-android_<api>_arm64_v8a`
- `py3-none-any` / `py2.py3-none-any`

拒绝：

- `manylinux*`、`musllinux*`
- `win*`、`macosx*`
- `cp311/cp312/...`
- `android_*_x86_64`、`android_*_armeabi_v7a`
- API 高于设备 API 的 wheel（例如设备 API 26 不接受 `android_34`）

Chaquopy 的 pip 补丁会把 `android_26_arm64_v8a` 展开成 26 到 16 的 tag 列表，
所以 `android_21`、`android_24` 的 wheel 都能被选中。用原版 pip 时，要么重复传
多个 `--platform`，要么自己维护 tag 列表；建议直接内置 Chaquopy patched pip。

### 3.4 原生依赖是真正的坑

以 numpy 为例，它依赖：

```
numpy
├── chaquopy-libcxx
├── chaquopy-openblas
└── chaquopy-libgfortran
```

这些依赖也是 Android wheel，但内容不是 Python 包，而是：

```
chaquopy/lib/libc++_shared.so
chaquopy/lib/libopenblas.so
chaquopy/lib/libgfortran.so.3
```

Chaquopy 构建期会把这些 `.so` 移进 APK 的 `lib/arm64-v8a/`，所以运行时链接器
能直接找到。**运行时 pip 安装不会做这一步**，它们会留在
`site/chaquopy/lib/`，而 `numpy/core/_multiarray_umath.so` 的 `DT_NEEDED` 是
`libopenblas.so`，没有 RUNPATH 指向这个目录。

因此需要：

1. 安装完成后扫描 `site/chaquopy/lib/*.so`；
2. 用 `ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)` 按依赖顺序预加载；
3. 预加载成功后再 import numpy。

`libgfortran` 要先于 `libopenblas`，`libc++_shared` 独立。可以用「多轮尝试」：

```python
pending = list(libs)
while pending:
    progressed = False
    for p in pending[:]:
        try:
            ctypes.CDLL(str(p), mode=ctypes.RTLD_GLOBAL)
            pending.remove(p)
            progressed = True
        except OSError:
            pass
    if not progressed:
        break  # 记录未加载的库，报错给用户
```

Py Extra Wheels 的 wheel 通常自带 `RUNPATH`，例如 lxml：

```
RUNPATH: $ORIGIN/../lxml.libs
NEEDED:  libxslt-...so, libexslt-...so, libxml2-...so
```

Android 7.0+（API 24+）支持 `DT_RUNPATH` 和 `$ORIGIN`，Potential 的 minSdk 26
满足条件。所以 lxml 这类包不需要预加载，只要整个 wheel 解压到同一目录即可。

### 3.5 Android 14+ 的动态代码加载限制

targetSdk 34 的应用，动态加载的文件必须是只读的，否则系统抛异常。
安装完成后要：

- 把 `site/**/*.so`、`site/**/*.py` 设为 `0444`；
- 目录保持可遍历/可写（`0755`），否则后续卸载不好处理；
- 或者设置 `sys.dont_write_bytecode = True`，避免在只读目录写 `.pyc`。

这一步不做，Android 14 真机上可能在 import 原生模块时直接失败。

---

## 4. 可行性矩阵

| 场景 | 结论 | 说明 |
|---|---|---|
| PyPI 纯 Python wheel | ✅ | 直接可用 |
| Chaquopy 的 cp310 Android wheel | ✅（需预加载） | numpy/scipy/pandas 等 |
| Py Extra Wheels 的 cp310 Android wheel | ✅（多数自带 RUNPATH） | lxml/cryptography/zstandard 等 |
| 两个索引混合解析 | ✅ | 已用 patched pip 实测 |
| 离线 wheelhouse | ✅ | `--no-index --find-links` |
| sdist / 源码构建 | ❌ | 无编译器 |
| PyPI manylinux 原生 wheel | ❌ | ABI/libc 不匹配 |
| 任意 URL / VCS / editable | ❌ | 供应链不可控 |
| 不同扩展不同版本 | ❌ | 单解释器、共享 `sys.modules` |
| 每个扩展独立 venv | ❌ | 无 venv/ensurepip |
| 安装后不重启即完全生效 | ⚠️ | 新模块可导入，已导入模块不重载 |

---

## 5. 方案比较

### 方案 A：双索引 + 运行时 pip（推荐）

- 内置 Chaquopy patched pip；
- `--target` 到 `filesDir/pkg/site`；
- 三个索引：PyPI + Chaquopy + Py Extra Wheels；
- 原生依赖预加载；
- 声明式包集合，安装/卸载都重建。

优点：覆盖面最大，纯 Python 和原生都能用；与 Chaquopy 构建期行为一致。
缺点：需要处理 tag、原生库、只读、体积和启动时间。

### 方案 B：只允许纯 Python

实现简单，但用户最想要的 numpy/lxml/cryptography 都用不了，不满足本次目标。

### 方案 C：只做预编译包仓库

像 QPyPi 一样只允许审核过的包，最稳，但没有「运行时 pip」的灵活性。
可以作为方案 A 的「稳定包清单」层，而不是替代品。

### 方案 D：换回完整 CPython 发行版

等于重写运行时，丢掉 Chaquopy 的打包和 ABI 体系，不做。

---

## 6. 推荐架构

### 6.1 目录

```
filesDir/
  pkg/
    pkgs.json          # 用户声明的包集合
    lock.json          # 解析结果、wheel 文件名、sha256
    site/              # 当前运行时装包目录（sys.path 的一项）
    site.prev/         # 上一次成功版本，用于回滚
    wheels/            # 下载缓存，可清理
    staging/           # 安装中的临时目录，启动时清空
    logs/install.log
```

### 6.2 包集合，而不是逐包卸载

`pkgs.json` 保存用户想要的顶层包，例如：

```json
{"specs": ["numpy==1.26.2", "lxml==6.1.3", "httpx==0.27.2"]}
```

安装、升级、移除都重新解析整个集合，安装到 `staging/site`，成功后原子替换。
理由：原生依赖与共享库很多，逐文件删除很容易破坏别的包。

### 6.3 pip 调用

```bash
python -m pip install \
  --disable-pip-version-check \
  --only-binary :all: \
  --no-compile \
  --ignore-installed \
  --target <staging>/site \
  --platform android_<deviceApi>_arm64_v8a \
  --python-version 3.10 \
  --implementation cp \
  --abi cp310 \
  --extra-index-url https://chaquo.com/pypi-13.1 \
  --extra-index-url https://ririv.github.io/py-extra-wheels/ \
  -r <requirements.txt>
```

要点：

- `--platform` 必须显式给，且用设备 API（不是固定 24），否则 `android_24`
  的 wheel 可能被拒；
- `--only-binary :all:` 阻止 sdist；
- `--ignore-installed` 避免把宿主已有的 `requests`/`pillow` 当成已满足依赖；
- 宿主环境里的包仍可能让 pip 打印依赖冲突警告，安装日志里过滤即可，不影响 target；
- `--no-compile` 避免安装时写 `.pyc`；
- 使用 Chaquopy patched pip，才能把 `android_26_arm64_v8a` 展开成 26..16
  并正确处理 `platform_system == "Android"` 的 marker。

### 6.4 安装流水线

1. 校验 requirement：只允许 `name` / `name==version` / 版本范围；拒绝 URL、
   VCS、`-e`、本地路径、`--` 注入。
2. `pip download` 到 `staging/wheels`，带两个 extra index。
3. 校验每个 wheel：
   - tag 必须是 `cp310-cp310-android_*_arm64_v8a` 或 `py3-none-any`；
   - API 不高于设备 API；
   - 解开 `*.dist-info/WHEEL` 确认 tag；
   - 拒绝 manylinux/win/macos/其他 ABI。
4. `pip install --no-index --find-links staging/wheels --target staging/site ...`。
5. 清理无用文件：
   - `bin/`、`include/`、`chaquopy/include/`、`chaquopy/lib/pkgconfig/`、
     `chaquopy/share/doc`、`chaquopy/share/man`、`chaquopy/lib/cmake`；
   - 保留 `chaquopy/lib/*.so`，它们是原生依赖。
6. 校验落盘产物：逐个 `resolve`，实际文件与符号链接必须落在 `site` 内。
   不解析 `RECORD` 路径文本——`pip --target` 会把 wheel 的 data/scripts 记成
   `../../bin/x`、`../../share/man/x`，但文件实际都在 target 内，前导 `../`
   只是记录约定；目录名白名单无法穷举合法 data 子路径，反而误报。
7. 统计体积、文件数，写 `lock.json`。
8. 设置只读：`.so` / `.py` → `0444`；目录保留 `0755`。
9. 原子替换 `site` / `site.prev`，失败回滚。
10. 提示重启内核；启动时预加载原生依赖，再把 `site` 加入 `sys.path`。

### 6.5 原生库预加载

启动顺序建议：

```
Python start
  → 初始化 pkg 目录
  → 预加载 site/chaquopy/lib/*.so（RTLD_GLOBAL）
  → 把 site 追加到 sys.path
  → import bootstrap / 扩展
```

只预加载「依赖库」，不要预加载所有 `.so`：

- `site/chaquopy/lib/*.so`：Chaquopy 原生依赖，必须预加载；
- `site/*.libs/*.so`：Py Extra Wheels 自带 RUNPATH，通常不需要；
- `site/**/包内扩展.so`：交给 Python 的 ExtensionFileLoader 正常 import，
  不要提前 `dlopen`。

预加载失败要记录具体库名，不要静默；失败时禁用对应包并提示重装。

### 6.6 sys.path 策略

推荐追加到末尾：

```
stdlib → Chaquopy requirements → app → plugins → 运行时 site
```

理由：

- 不覆盖标准库；
- 不覆盖内置 `requests` / `pillow`，保护 `ctx.http` 与图片能力；
- 扩展目录里的同名模块优先。

代价：运行时安装的新版 `requests`、`urllib3` 不会覆盖内置版本。
第一期明确写入文档：**内置基线库不可在运行时升级**。

### 6.7 重启与回滚

- 安装成功后提示「需要重启内核」；
- 重启后重新预加载、重新挂 `sys.path`；
- 若新环境 import 失败，自动回滚到 `site.prev` 并提示；
- 旧版本目录保留一份，确认稳定后再清理。

---

## 7. API 与 UI

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/api/pkgs` | 当前集合、版本、类型（pure/native）、体积、状态 |
| POST | `/api/pkgs/add` | 添加 requirement，后台安装 |
| POST | `/api/pkgs/remove` | 移除，重建 |
| POST | `/api/pkgs/reset` | 清空运行时包 |
| GET | `/api/pkgs/status` | 阶段、日志尾部、错误 |
| POST | `/api/pkgs/clear-cache` | 清理 wheel 缓存 |

设置页「运行时包」显示：

- `Python 3.10 · arm64-v8a · 支持 Android wheel`
- 索引来源：Chaquopy + Py Extra Wheels
- 输入框：`包名[==版本]`
- 列表：名称、版本、pure/native、来源、体积、依赖
- 警告：原生包可能与设备/API 不兼容；安装后需重启；代码以 App 权限运行

安装动作必须经过 Android 侧确认，不能只靠 HTTP 参数（扩展页面与宿主同源）。

---

## 8. 安全与稳定性

- 只允许 HTTPS 索引；默认只信 Chaquopy / Py Extra Wheels / PyPI；
- 只允许 wheel，禁止 sdist、URL、VCS、editable；
- 记录 wheel sha256，支持 `--require-hashes`；
- 安装前展示包名、版本、来源、pure/native、体积；
- 默认不覆盖内置 `requests` / `pillow` / `certifi` / `urllib3`；
- Android 14+ 安装后设置只读；
- `.pth` 只处理路径行，不执行 `import` 行；
- 设置包大小、总大小、文件数上限；
- 失败不替换现有 `site`；
- 安装日志单独保存，便于定位原生库加载失败。

---

## 9. 测试计划

### 沙箱可测

- 双索引解析：numpy、lxml、zstandard、cryptography、msgpack；
- wheel tag 校验：拒绝 manylinux、x86_64、cp312、android_34（设备 26）；
- 原生依赖解析：chaquopy-libcxx/openblas/libgfortran；
- 落盘路径不越界（含符号链接逃逸）、体积统计、原子替换、回滚；
- `site` 只读后的 import 行为；
- API 状态机、并发安装拒绝。

### 真机必须验证

1. Chaquopy 里 `import pip` / `pip --version` 是否正常；
2. `pip install --target` 双索引安装纯 Python 包；
3. 安装 numpy（Chaquopy 源）后预加载 libopenblas/libgfortran，`import numpy` 是否成功；
4. 安装 lxml（Py Extra）后 `import lxml.etree` 是否成功；
5. 安装 cryptography / zstandard / msgpack 后 import 与基本功能；
6. Android 14 只读设置后是否仍能 import；
7. 安装中断、重启、回滚；
8. 冷启动时间、内存、磁盘占用；
9. 弱网/代理/镜像不可用时的错误信息。

建议的真机矩阵：Android 8、10、13、15，至少两台 arm64。

---

## 10. 分阶段

### Phase 0：真机 spike（go / no-go）

- 内置 Chaquopy patched pip；
- 双索引安装 numpy、lxml、zstandard；
- 实现最小原生库预加载；
- 验证 import 与基本计算/解析；
- 记录 `sys.path`、`LD_LIBRARY_PATH`、失败库名、耗时、内存。

### Phase 1：安装核心

- `shell/pkgmgr.py`：包集合、lock、staging、原子替换、回滚；
- 安装线程与状态机；
- wheel 校验、文件清理、只读设置；
- 原生库预加载；
- `/api/pkgs` 系列接口；
- 重启内核。

### Phase 2：UI 与安全

- 设置页「运行时包」；
- Android 侧确认；
- 体积/缓存统计、清理；
- 日志查看；
- 镜像配置、hash 校验、上限；
- 文档：共享版本、基线库不可升级、原生包兼容性。

### Phase 3：稳定包清单

- 针对 cp310 / arm64 / API 26 维护「已验证包 + 版本」；
- 失败包自动降级或提示替代版本；
- 可选：只允许清单内原生包，其他标记实验性。

---

## 11. 风险清单

| 风险 | 级别 | 处理 |
|---|---|---|
| Chaquopy 里 pip 跑不起来（`sysconfig`/`sys.executable`） | 高 | Phase 0 先验证 |
| numpy 等 Chaquopy 原生库没有 RUNPATH，预加载失败 | 高 | 预加载 `chaquopy/lib/*.so`，真机验证 |
| Android 14 只读限制导致 import 失败 | 中 | 安装后 chmod，`dont_write_bytecode` |
| 原生 wheel API 高于设备 | 中 | 校验 tag，限制 API |
| 不同扩展版本冲突 | 中 | 声明式单集合，文档明确共享 |
| 安装中断留下半套文件 | 中 | staging + 原子替换 + 启动清理 |
| 安装接口被扩展页面调用 | 中 | Android 侧确认 |
| APK 体积增加 | 中 | 固定 pip 版本；按需下载 |
| 原生包 ABI/依赖不匹配 | 中 | 只信两个 Android 索引 + 包清单 |
| Python 版本升级 | 中 | 按 `cp310-arm64` 分代，升级时重建 |

---

## 12. 参考

### 索引与 wheel

- Chaquopy wheel 仓库：<https://chaquo.com/pypi-13.1/>
- Py Extra Wheels：<https://ririv.github.io/py-extra-wheels/>
- Py Extra Wheels 源码与构建说明：<https://github.com/ririv/py-extra-wheels>

### Chaquopy

- FAQ：<https://chaquo.com/chaquopy/doc/17.0/faq.html>
- Gradle 插件与 pip 块：<https://chaquo.com/chaquopy/doc/17.0/android.html>
- 运行时文档：`product/runtime/docs/sphinx/android.rst`
- 构建期 pip 原型：`product/gradle-plugin/src/main/python/chaquopy/pip_install.py`
- `--without-ensurepip`：`target/python/build.sh`
- 删除 ensurepip：`target/package-target.sh`
- Android tag 补丁：`product/gradle-plugin/src/main/python/pip/_internal/utils/compatibility_tags.py`

### QPython

- 仓库：<https://github.com/qpython-android/qpython>
- QPyPi 说明：<https://github.com/qpython-android/qpython.org/blob/master/source/zh/qpypi-guide.md>
- 运行时路径：`qpython/src/main/java/org/qpython/qpy/console/ScriptExec.java`
- pip 调用：`qpython/src/main/java/org/qpython/qpy/main/activity/QWebViewActivity.java`

### Android

- Android 10 执行权限变更：<https://developer.android.google.cn/about/versions/10/behavior-changes-10>
- Android 14 动态代码加载：<https://developer.android.google.cn/about/versions/14/behavior-changes-14>
- Android linker `DT_RUNPATH` / `$ORIGIN`：<https://android.googlesource.com/platform/bionic/+/master/android-changes-for-ndk-developers.md>

### Potential

- 构建配置：`app/build.gradle.kts`
- 扩展路径：`app/src/main/python/shell/loader.py`
- 启动入口：`app/src/main/python/bootstrap.py`
- 存储统计：`app/src/main/python/shell/storage.py`

---

## 13. 已知问题：numpy 等原生包 import 失败（已修复，待真机验证）

**现象**：运行时 pip 安装 `numpy==1.26.2` 成功（numpy → openblas → libgfortran 依赖链完整落盘），
REPL 里 `import numpy` 报
`dlopen failed: library "libopenblas.so" not found: needed by .../_multiarray_umath.so`。
纯 Python 包与自带 RUNPATH 的原生包（lxml 等）均正常。

**根因**：两处预加载代码（`bootstrap.py::_mount_runtime_site`、`shell/pkgmgr.py::_preload_native`）
都用 `glob("chaquopy/lib/*.so")` 匹配，**匹配不到带版本号后缀的 `libgfortran.so.3`**。
该库从未被 dlopen → 不在 linker namespace 里 → `libopenblas.so` 的 `DT_NEEDED` 失败 →
import numpy 失败。旁证：Chaquopy 自己识别 `.so` 用的是正则 `\.so(\.|$)`
（`importer.py:876`），正是为了覆盖带版本号的库名。依赖 wheel 本身不缺——已发布 wheel 的
METADATA 声明了依赖，pip 能自动装齐整条链。

**修复**：预加载匹配放宽为 `*.so*`（或等价 `re.search(r"\.so(\.|$)", name)`），
保留多轮按序加载逻辑。补丁已实施，待真机验证。

**真机验证方法**（REPL 直接跑，端口换成 App 状态栏显示的）：

```python
import os, glob
d = "/data/user/0/com.potential.shell/files/pkg/site/chaquopy/lib"
print(os.listdir(d))            # 应出现 libgfortran.so.3

import ctypes
pending = sorted(glob.glob(d + "/*.so*"))
while pending:
    prog = False
    for l in pending[:]:
        try:
            ctypes.CDLL(l, mode=ctypes.RTLD_GLOBAL); pending.remove(l); prog = True
        except OSError as e:
            print("FAIL", l.rsplit("/", 1)[-1], str(e)[:160])
    if not prog: break

import numpy as np; print(np.array([1, 2, 3]).sum())   # 应输出 6.0
```
