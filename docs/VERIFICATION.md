# 验收（VERIFICATION）

## 一键门禁

```bash
python scripts/verify_all.py --fast    # Rust/Python 测试 + 8 局 smoke + TavernBench
python scripts/verify_all.py           # 再加 AZ 自对弈/PPO smoke
python scripts/baseline.py check       # 基线：权重与输入的 sha256、渲染命令与清单一致
```

| gate | 命令 | 预期 |
|---|---|---|
| rust_tests | `cargo test --release --no-fail-fast -p hsbg-engine` | 0 failed（45 个测试目标，932 项通过量级） |
| python_tests | `pytest tests -q` | 0 failed |
| engine_smoke | `hsbg_engine` 8 局全 bot | crashes=0 |
| tavernbench | `scripts/run_tavernbench.py --check` | 26/26 PASS |
| data_check | `tools/p2_data/gen_carddb_37.py --check` | 与 `data/p2/` 一致（缺上游 checkout 时 SKIP） |
| az_smoke | `scripts/az_selfplay_smoke.py --games 1 --epochs 1` | 0 illegal / 0 truncated；报告落 `runs/` |
| baseline | `scripts/baseline.py check` | `[baseline] OK` |

**上表是预期，不是现状。** 2026-11-23 的实测：Rust 有 1 项失败、pytest 有 26 项失败，都早于当天的清理；
逐项清单见 `CURRENT_STATE.md` §7。

两个容易误判的地方：

- `cargo test` 默认遇到第一个失败的测试二进制就停，后面的套件不会运行。必须加 `--no-fail-fast` 才能看到全貌。
- `verify_all.py` 的 `data_check` 校验的是 37.0.0 生成链（模型输入表的来源），不是引擎用的 37.0.2 数据。

## 关键专项

```bash
python -m pytest tests/test_rust_engine.py -q
python -m pytest tests/test_p2_data.py -q     # 需 HSBRSIM_AT_ROOT
python -m pytest tests/test_az_search.py tests/test_az_train.py tests/test_az_entity_model.py -q
python -m pytest tests/test_baseline_launcher.py -q
python scripts/run_tavernbench.py --check
```

## 数据版本

```bash
python -c "import hsbg_engine as E; print(E.game_version(), E.data_info())"
# 37.0.2.256589 {'cards': 3983, 'game_version': '37.0.2.256589', 'server_rules_version': '37.0.2', 'n_cards': 3984}
```

## 硬标准

- 0 failed / 0 crash / 0 invalid；非法动作不推进状态。
- 同 seed 轨迹逐位一致；`state_json` save→load→save 字节相等。
- 观测只含公开信息；动作 mask 精确。
- 纯文档改动只做链接/路径自检；不得为变绿删测试/放宽断言。随代码一起退役的测试可以删，并在提交说明里列出来。
- 交付时把改前、改后的失败项逐项对照：不得引入新的失败，也不得把改前就失败的项算作通过。
