"""仓库内 shell 脚本的静态检查。"""

import re
from pathlib import Path

SCRIPTS = sorted(Path(__file__).resolve().parents[1].joinpath("scripts").rglob("*.sh"))
# bash 在 UTF-8 环境下会把紧跟在 $NAME 后面的非 ASCII 字符（如全角括号）读进变量名，
# 在 set -u 下直接报 unbound variable。这类位置必须写成 ${NAME}。
UNBRACED_BEFORE_NON_ASCII = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*(?=[^\x00-\x7f])")


def test_scripts_exist() -> None:
    assert SCRIPTS


def test_no_unbraced_variable_before_non_ascii() -> None:
    offenders = [
        f"{path.name}:{lineno}: {line.strip()}"
        for path in SCRIPTS
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if UNBRACED_BEFORE_NON_ASCII.search(line)
    ]
    assert not offenders, "以下变量紧跟非 ASCII 字符，请改成 ${NAME}：\n" + "\n".join(offenders)
