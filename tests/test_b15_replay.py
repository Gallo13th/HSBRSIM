"""设计 §11 指定的 replay 测试入口：转发到 ``tests/test_comp_replay.py``。

保留两个文件名是为了兼容设计文档命令与实现者建议命名；测试体只有一份。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_comp_replay import *  # noqa: F401,F403,E402
