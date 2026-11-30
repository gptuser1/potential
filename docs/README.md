# 文档索引

Potential 的文档分两层：`docs/` 放项目整体文档，`docs/features/<feature>/` 放单个特性的
独立文档。本页是唯一索引。

## 整体文档

| 文档 | 定位 |
|---|---|
| [PHILOSOPHY.md](PHILOSOPHY.md) | 设计哲学：缘起、主线、架构取舍、业界参照 |
| [SPEC.md](SPEC.md) | 需求规格（唯一事实来源，FR / NFR / TC） |
| [EXTENSIONS.md](EXTENSIONS.md) | 扩展开发完整参考：清单、ctx 全部接口、网页、发布 |
| [PROGRESS.md](PROGRESS.md) | 进度台账：批次状态、验证记录、下一步 |

## 特性文档（docs/features/）

| 特性 | 文档 | 状态 |
|---|---|---|
| 运行时 pip | [features/runtime-pip/README.md](features/runtime-pip/README.md) | 实验性，真机待验 |
| 桌面主题包 | [features/themes/README.md](features/themes/README.md) | 可用，示例见扩展仓 `theme-midnight/` |

## 未独立成档的能力

挂载卷（`ctx.mount`）、通信三层（Store / Bus / Service）、备份恢复、远端扩展仓库等
暂以章节形式收录在 [EXTENSIONS.md](EXTENSIONS.md) 与 [SPEC.md](SPEC.md)，
待内容长到值得拆分时再移入 `features/`。
