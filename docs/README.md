# 文档索引

> 状态：现行 · 最后核对：2026-12-13

`docs/` 是项目文档的唯一入口。每篇文档只有一个主题，不互相镜像内容。

| 文档 | 定位 | 读者 |
|---|---|---|
| [SPEC.md](SPEC.md) | 需求规格：FR / NFR / TC，需求的事实来源 | 要改需求的人 |
| [EXTENSIONS.md](EXTENSIONS.md) | 扩展开发手册：manifest、`ctx` 全部接口、网页、发布 | 要写扩展的人 |
| [PHILOSOPHY.md](PHILOSOPHY.md) | 设计取舍：为什么是现在这样 | 要改架构的人 |
| [STATUS.md](STATUS.md) | 当前状态、待办、真机待验清单 | 想知道「到哪一步了」的人 |
| [CHANGELOG.md](CHANGELOG.md) | 按时间记录用户可感知的变更 | 想知道「最近改了什么」的人 |

## 特性文档

| 特性 | 文档 | 状态 |
|---|---|---|
| 运行时 pip | [features/runtime-pip/README.md](features/runtime-pip/README.md) | 实验性，真机待验 |
| 桌面主题包 | [features/themes/README.md](features/themes/README.md) | 可用 |

## 收录规则

1. `docs/` 下每个 `.md` 必须在本页出现一次，漏收录由 `tools/check_docs.py` 判定失败。
2. 每篇文档顶部有状态行：`> 状态：现行 · 最后核对：YYYY-MM-DD`；归档文档标 `归档`，不进上表。
3. 文档里出现的仓库路径、workflow 名与 `ctx.*` 名称必须真实存在，同一脚本校验。
4. 能力说明集中在 EXTENSIONS.md；只有长到需要单独讲实现时，才拆进 `docs/features/`。
