"""项目路径常量（唯一权威，禁止在别处硬编码相对路径）。"""

from __future__ import annotations

from pathlib import Path

#: 仓库根目录（pyproject.toml 所在目录）
ROOT = Path(__file__).resolve().parent.parent
#: 37.0.0.255790 生成链的派生数据（模型输入表的来源）；引擎数据在 rust/crates/hsbg-engine/data/cards.json（37.0.2.256589）
DATA_DIR = ROOT / "data"
#: 原始 hsdata（CardDefs.Bacon.xml 等；数据更新时使用）
HSDATA_DIR = ROOT / "reversed"
#: 运行产物：checkpoint / 训练日志 / 评测结果
RUNS_DIR = ROOT / "runs"
#: 文档
DOCS_DIR = ROOT / "docs"


def ensure_runs_dir(*parts: str) -> Path:
    """创建并返回 ``runs/`` 下的子目录。"""
    p = RUNS_DIR.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p
