# 桌面主题包（Theme）

> 状态：现行 · 最后核对：2026-12-13

主题包是**一种扩展**，从扩展仓库安装，和普通扩展走同一套下载/更新流程。区别在于它是纯样式：不在桌面占图标，只在「设置 → 个性化 → 主题包」里被选中后覆盖桌面样式。

目标是把样式从源码里剥离出来：内核只保留渲染逻辑和一份内置默认样式，换肤靠安装主题包完成，**不需要改任何源码**。类似 oh-my-zsh 的主题机制。

## 概念对照

| oh-my-zsh | Potential |
|---|---|
| `$ZSH_THEME="robbyrussell"` | `settings.ui.skin = "theme-midnight"` |
| `themes/xxx.zsh-theme` | 扩展目录里的 `theme.css` |
| 启动 `source` 覆盖 | 首屏注入 `<style data-skin>`，切 `disabled` |
| 改配置重启 shell | 设置里点一下，零请求零闪屏 |

## 做一个主题包

目录结构（就是一个扩展）：

```
theme-<名字>/
├── manifest.json   # 声明 type=theme、theme=<css 文件>
├── theme.css       # 主题本体
└── main.py         # 空 setup() 占位（装载流程要求 entry 存在）
```

`manifest.json`：

```json
{
  "id": "theme-midnight",
  "name": "午夜蓝",
  "version": "1.0.0",
  "entry": "main",
  "type": "theme",
  "theme": "theme.css",
  "description": "深蓝毛玻璃主题"
}
```

| 字段 | 说明 |
|---|---|
| `type` | `"theme"` = 主题包（不占桌面图标）；不写或 `"app"` = 普通扩展 |
| `theme` | 相对扩展根目录的 CSS 路径；文件不存在则视为无效主题，但扩展本身仍可加载 |

在扩展仓库的 `index.json` 里像普通扩展一样登记，`files` 要把 CSS 列进去：

```json
{
  "id": "theme-midnight", "name": "午夜蓝主题", "version": "1.0.0",
  "type": "theme", "permissions": [], "path": "theme-midnight",
  "files": ["manifest.json", "main.py", "theme.css"]
}
```

用户从「扩展仓库」安装后，到「设置 → 个性化 → 主题包」选中即可。取消选择（选「内置」）回到默认样式。

## CSS 覆盖契约

主题 CSS 注入在内置样式**之后**，同名规则天然覆盖。分两层定制：

### 1. 变量层（推荐）

只覆写变量就能整体换肤，不用碰结构：

| 变量 | 作用 |
|---|---|
| `--bg` `--panel` `--panel2` `--line` | 底色、面板、描边 |
| `--text` `--dim` `--accent` | 文字、次要文字、强调色 |
| `--ok` `--warn` `--err` | 状态色 |
| `--glass` `--glass-bd` | 毛玻璃面板背景与描边 |
| `--glow1` `--glow2` | 页面背景两处光晕颜色 |
| `--pane-radius` `--pane-blur` `--pane-sat` | 面板圆角、模糊、饱和度 |
| `--pane-pad` `--pane-gap` | 面板内边距、面板之间间距 |

### 2. 选择器层（按需）

需要更细的控制时直接写选择器。常用钩子：

| 选择器 | 对应桌面元素 |
|---|---|
| `.grp` | 每个分组的毛玻璃面板 |
| `.gh` | 分组标题 |
| `.grid` / `.grid.listview` | 宫格 / 列表容器 |
| `.ti` | 扩展图标底块 |
| `.tn` / `.tsub` | 图标名称 / 列表副标题 |
| `.card` | 数值卡片 |
| `.edbar` | 编辑态底部条 |
| `header` | 顶栏 |

示例：

```css
:root{ --bg:#080C18; --glass:rgba(18,26,46,.6); --pane-radius:22px; }
.ti{ box-shadow:0 6px 18px rgba(0,0,0,.3); }
```

## 切换与存储

- 选中的主题 id 存进 `settings.json` 的 `ui.skin`，随「备份与恢复」一起迁移。
- 首屏把每个可用主题的 CSS 内联成 `<style data-skin="<id>" disabled>`；切换时 JS 只改 `disabled`，不发请求、不重载页面。
- 主题被禁用或从仓库移除后，对应的 style 失效，桌面自动回落到内置样式，`ui.skin` 里的值保留（下次装回来还能用）。

## 安全约束

主题来自用户自己安装的本地扩展，风险低，但注入前仍会做清洗：

- 断开 `</style`（防止闭合标签注入 HTML/脚本）；
- 去掉 `@import`（离线应用不该偷跑外部网络请求）；
- 去掉 `expression(...)` / `javascript:`（老式 CSS 执行向量）；
- 单个主题 CSS 上限 256 KB，避免首屏 HTML 被撑爆。

## 示例

`potential-extensions/theme-midnight/` 是一个可安装的完整主题包，作为模板参考。
