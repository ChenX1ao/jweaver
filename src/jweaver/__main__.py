"""`python -m jweaver` 等价于 `jweaver` 命令。"""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
