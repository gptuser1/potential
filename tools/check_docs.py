#!/usr/bin/env python3
"""文档一致性检查：让文档跟代码一起变，而不是靠人记。

检查项（任一失败即退出码 1）：
  1. docs 下每篇 .md 顶部有状态行：`> 状态：现行|归档 · 最后核对：YYYY-MM-DD`
  2. 「现行」文档必须被 docs/README.md 收录
  3. 文档里反引号包裹的仓库路径（tests/ tools/ .github/ app/src/ 等）必须存在
  4. 文档里出现的 `ctx.<name>` 必须是 ctx 门面上的真实属性或方法
  5. docs/README.md 里的相对链接必须指向存在的文件
  6. 最后核对日期不能晚于今天

跑法：python3 tools/check_docs.py
"""

import re
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs"
CTX_PY = REPO / "app/src/main/python/shell/ctx.py"

# SPEC §FR-5 能力表里标 P1/P2 的规划项，以及已移除的历史名称。
# 这些名字允许出现在文档里；能力实现后请从本集合删掉，让检查重新生效。
PENDING = {"ai", "camera", "clipboard", "location", "open", "sensor", "share"}

STATUS_RE = re.compile(r"^> 状态：(现行|归档) · 最后核对：(\d{4}-\d{2}-\d{2})\s*$")
CTX_RE = re.compile(r"`ctx\.([a-z_]+)")
PATH_RE = re.compile(
    r"`((?:tests|tools|docs|ci|\.github|app/src)/[\w./-]+\.(?:py|yml|yaml|json|kts|md|keystore))`"
)
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s#]+)")

problems = []


def fail(msg):
    problems.append(msg)


def ctx_surface():
    """ctx 门面上真实存在的能力名：实例属性 + Ctx 的公开方法。"""
    src = CTX_PY.read_text(encoding="utf-8")
    attrs = set(re.findall(r"self\.([a-z_]+)\s*=", src))
    methods = set(re.findall(r"^    def ([a-z_]+)\(", src, re.M))
    return attrs | methods


def read_docs():
    docs = []
    for path in sorted(DOCS.rglob("*.md")):
        docs.append((path, path.read_text(encoding="utf-8")))
    return docs


def check_status_line(path, text):
    head = text.splitlines()[:15]
    for line in head:
        m = STATUS_RE.match(line.strip())
        if not m:
            continue
        state, day = m.group(1), m.group(2)
        try:
            if date.fromisoformat(day) > date.today():
                fail(f"{path}: 最后核对日期在未来（{day}）")
        except ValueError:
            fail(f"{path}: 最后核对日期格式错误（{day}）")
        return state
    fail(f"{path}: 缺少状态行 `> 状态：现行 · 最后核对：YYYY-MM-DD`")
    return None


def check_paths(path, text):
    for rel in sorted(set(PATH_RE.findall(text))):
        if not (REPO / rel).exists():
            fail(f"{path}: 引用了不存在的路径 {rel}")


def check_ctx(path, text, surface):
    for name in sorted(set(CTX_RE.findall(text))):
        if name not in surface and name not in PENDING:
            fail(f"{path}: ctx.{name} 不是内核能力（已改名或已删除？）")


def check_index(path, text):
    readme = DOCS / "README.md"
    for target in LINK_RE.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        if not (path.parent / target).exists():
            fail(f"{path}: 链接指向不存在的文件 {target}")
    return readme


def main():
    docs = read_docs()
    if not docs:
        print("docs/ 下没有文档")
        return 1

    surface = ctx_surface()
    readme = DOCS / "README.md"
    readme_text = readme.read_text(encoding="utf-8") if readme.exists() else ""
    if not readme.exists():
        fail("docs/README.md 不存在")

    for path, text in docs:
        rel = path.relative_to(DOCS).as_posix()
        state = check_status_line(rel, text)
        check_paths(rel, text)
        check_ctx(rel, text, surface)
        if path == readme:
            check_index(path, text)
        elif state == "现行" and rel not in readme_text:
            fail(f"docs/README.md: 未收录现行文档 {rel}")

    total = len(docs)
    if problems:
        print(f"check_docs: {total} 篇文档，{len(problems)} 个问题")
        for item in problems:
            print(f"  ✗ {item}")
        return 1

    print(f"check_docs: {total} 篇文档，全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
