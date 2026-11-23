"""入口脚本目录。

本文件只用于把 ``scripts/`` 声明为包，让测试能以 ``import scripts.<name>`` 的形式
加载入口脚本（如 ``scripts.quality_monitor``）。评测指标的正式位置是
``hsbg.eval.metrics``，不要从 ``scripts`` 导入它们。
"""
