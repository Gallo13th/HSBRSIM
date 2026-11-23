# data/real_library — 人类战团注入库

当前训练基线的对手分布里，有 5 席在每回合开始前被注入这里的人类盘面。设计说明见
[`docs/HUMAN_BOARD_OPPONENT.md`](../../docs/HUMAN_BOARD_OPPONENT.md) 与
[`docs/FIDELITY_INJECTION.md`](../../docs/FIDELITY_INJECTION.md)。

## 文件

| 文件 | 行数 | 用途 | 入库 |
|---|---:|---|---|
| `library_real_quasi_full.jsonl` | 1,961 | **训练用**：`--human-boards` 的默认库（full 保真、p75、p0.9、5 席） | 否 |
| `library_real_degraded.jsonl` | 4,284 | 训练内 dev 面板的默认库（board-only） | 否 |
| `library_firestone_recent.jsonl` | 10,811 | Firestone 近期对局库；`tests/test_human_board_pool.py` 用它核对 payload 字段 | 否 |
| `*_stats.json` | — | 上面各库构建时的统计（行数、来源、丢弃原因） | 是 |
| `strength_calibration.json` | — | 真实玩家按回合的强度分位，`quality_monitor.py` 的对照基准 | 是 |
| `obs/` | 376 个观测文件 | 原始观测的脱敏副本，上面各库的来源 | 部分 |
| `observations_10k_57games.zip` | — | 早期 57 局观测包 | 否 |

`*.jsonl` 被 `.gitignore` 排除，三个库文件只存在于本机；基线用到的两个在
`checkpoints/baseline_sota_block2/inputs/` 有备份，sha256 记在 `data/baseline_sota.json`。

## 来源

- `obs/` 是 Firestone 数据的**脱敏副本**（`obs/README.md`、`obs/redaction_manifest.json`，2026-10-28）：
  对局 ID 已随机化，昵称、BattleTag、积分与名次、精确时间、下载链接都已删除。
  观测覆盖多个客户端版本（build 223542 到 253216），**早于当前的引擎数据 37.0.2.256589**。
- `library_real_degraded.jsonl`：`scripts/import_real_library.py` 从 `obs/observations` 的 13,120 行里保留 4,284 行。
- `library_real_quasi_full.jsonl`：`scripts/build_fidelity_library.py` 在 2026-10-31 构建，保留 1,961 个回合末帧，
  带 hand 与可得的 counters。它仍然是近似对手状态：金币、商店、共享池差量、玩家级饰品与任务不可得。
- `library_firestone_recent.jsonl`：Firestone 的 perfect-games 公开数据源，共 500 局。

## 注意

- **授权**：仓库里没有记录这些人类对局数据的使用许可或再分发条款。它们不入库；对外分享前需要自行确认。
- **版本**：库里的卡牌是按当时的卡表记录的。换引擎数据后要重新核对卡牌下标（见 `docs/DATA.md`）。
- `obs/README.md` 里写着一个旧的 source hash 兼容性说明，指的是当时的加载器，与现在的库构建脚本无关。
