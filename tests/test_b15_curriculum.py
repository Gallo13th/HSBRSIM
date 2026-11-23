"""设计 §11 指定的课程测试入口：只收集课程/gate 相关用例（测试体在
``tests/test_comp_replay.py``，避免重复实现）。"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_comp_replay import (  # noqa: F401,E402
    test_curriculum_gate_fail_never_advances_and_rollback,
    test_curriculum_gate_pass_and_allow_next,
    test_curriculum_plan_requires_ready,
    test_gates_all_pass_and_insufficient,
    test_upgrade_bias_schedule_last_quarter_free,
    test_build_pipeline_end_to_end,
)
