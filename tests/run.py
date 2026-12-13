#!/usr/bin/env python3
"""沙箱测试统一入口。

    python3 tests/run.py              # 全部 scope
    python3 tests/run.py storage ui   # 只跑指定 scope
    python3 tests/run.py --list       # 只列出用例，不执行

用例按 scope 分目录：runtime / storage / delivery / ui。每个用例是独立脚本
（末尾 sys.exit），所以逐个起子进程跑，一个挂了不影响后面的；任一非 0 则整体非 0。

SRC / ASSETS 环境变量照旧透传，用于验证解包目录或打包后的 pyc。
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SKIP_DIRS = {"fixtures", "__pycache__"}


def discover(scopes):
    cases = []
    for scope_dir in sorted(p for p in HERE.iterdir() if p.is_dir()):
        if scope_dir.name in SKIP_DIRS or scope_dir.name.startswith((".", "_")):
            continue
        if scopes and scope_dir.name not in scopes:
            continue
        for case in sorted(scope_dir.glob("test_*.py")):
            cases.append((scope_dir.name, case))
    return cases


def main(argv):
    args = argv[1:]
    scopes = {a for a in args if not a.startswith("-")}
    cases = discover(scopes)

    if "--list" in args or "-l" in args:
        for scope, case in cases:
            print(f"{scope:9} {case.relative_to(HERE)}")
        return 0

    if not cases:
        known = sorted(p.name for p in HERE.iterdir()
                       if p.is_dir() and p.name not in SKIP_DIRS)
        print(f"没有匹配的用例；scope 可选：{', '.join(known)}", file=sys.stderr)
        return 1

    failed = []
    for scope, case in cases:
        rel = case.relative_to(REPO)
        print(f"\n=== {rel} " + "=" * max(0, 58 - len(str(rel))))
        if subprocess.call([sys.executable, str(case)], cwd=REPO) != 0:
            failed.append(rel)

    print("\n" + "=" * 66)
    print(f"共 {len(cases)} 个用例，通过 {len(cases) - len(failed)}，失败 {len(failed)}")
    for rel in failed:
        print(f"  ✗ {rel}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
