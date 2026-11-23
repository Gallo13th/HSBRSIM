# B15 第七轮复审：F1–F4 修复核验与 comp20 启动 gate

**结论：PASS_WITH_FIXES；当前 NO-GO（不允许按现有 resolved 命令启动 comp20 课程训练）。**

审阅日期：2026-11-17。对象：[V6 复审](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_REVIEW_V6.md)、[V2 设计](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md)、[Brief](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_BRIEF.md)，以及本轮修复涉及的 `hsbg/az/train/`、`scripts/`、`artifacts/b15_replay_v5/`、`artifacts/b15_coverage_v1/`、`runs/b15_accept/`。

本次**只读**：没有启动训练，没有改源码，没有改原始 replay，没有改任何 `artifacts/`；独立复算和篡改反例只写 `/tmp/b15_review_v7_*`。

---

## 0. 三行结论

1. **F1（comp20 样本）PASS。** active comp20 已有真实样本：`samples_c20.jsonl` **8259** 条、253 个 train episode、executed 7569、preference 690、offer_take 45、lineup_frame 21；manifest 的 file/shard/steps sha 全部一致。临时 dry-run 返回 `status=ready`、`state=active_bootstrap`、`active_comp=20`、`activated=true`，且数据门 pass。把 `samples_n_total` 改成 1999 的负例返回 `insufficient`，不生成 command，不 activate。
2. **F2（activate / gate）PASS（有残余）。** `run_comp_curriculum` 的 execute 路径确实调用 `st.activate` 并保存 state；state 中 checkpoint sha、spec sha、seed、stage 都落盘。数据门不是摆设。但 `train_entity_sync` 只检查 state/active_comp，不校验 `active_checkpoint`/`active_spec_sha`/`active_seed_base`，直接调用训练入口仍可绕过这些绑定；`--dry-run` 也会写 state（副作用）。
3. **F3（provenance）PARTIAL；F4（A 面板）FAIL。**
   - 只改 samples 的“合法错标”和 `source_sha256` 已被拒绝；但 **samples + digest + manifest 协同篡改仍能装载**，且 `build_step_digest` 的 `source_action` 是从样本标签复制，不是从源 replay 独立提取。
   - A 面板是真实的 96 局 free、bot-only、clean、ban=0、t15 指标面板，不是伪造；但 **96 < 设计 320**，且报告用 `--games-min 96` 把 `panel_evidence` 门槛降了。A3/A4 仍 fail。
   - 更关键：`train_entity_sync` 在 curriculum 存在时会用**课程进度**覆盖 `upgrade_bias_w`；当前进度 0 强制 `w=0.5`。也就是说 A3/A4 fail 后设计要求的 `w=0` 并没有被执行，当前任何 comp20 execute 都会实际跑 `w=0.5`。
4. **feasible 和 engine 证据仍成立。** 独立复算 train 253/320、`feasible=2`（20、19），missing distinct 21、instances 48；`validate.json` 仍 `ok=true`、`engine_verified=320`（308 条内容哈希复用 + 12 条 v5 抽检）。

---

## 1. F1：comp20 样本数与路径

### 1.1 实际落盘

`artifacts/b15_replay_v5/manifest.json` 的 `samples` 块：

```text
comp              = "20"
file              = "samples_c20.jsonl"
shard             = "samples_c20_shard.npz"
steps_file        = "samples_c20_steps.jsonl"
stats.n_samples_total       = 8259
stats.n_executed            = 7569
stats.n_preference          = 690
stats.n_offer_take          = 45
stats.n_lineup_frame        = 21
n_train_episodes            = 253
source_replay_sha256        = d93a74703e68f61204043e3ad5792948e7e32ebeec95875a4d5d95b4c52bd04c
```

文件实测：

| 文件 | 行/形状 | sha256 |
|---|---:|---|
| `samples_c20.jsonl` | 8259 行 | `5adbde4e15fd41fce0bfa50b92ee6f239bd393fe6559266082b63fb1a55ceceb` |
| `samples_c20_steps.jsonl` | 8259 行 | `7f907ba1fbf43a6ea3b8cc6231f30a5c0975b3cef55f8adb83f6e7e680864748` |
| `samples_c20_shard.npz` | features `(8259, 3227)` float16；cards `(8259,124)` int16；masks `(8259,245)` uint8 | `620c434fcfea74334038f23e584ce50bb0a7f8add64f59244ae730c1401c84ce` |

manifest 中 `comps["20"]` 的 `samples_path/samples_shard/samples_steps_file` 分别指向上述三个文件；`samples_n_total=8259`、`samples_n_offer_take=45`、`samples_n_preference=690`、`samples_n_lineup_frame=21`。旧 comp25 的 13235 条样本在 `samples_history` 中，标为 `superseded_by_comp20`，不再冒充 active 样本。

样本内容复核：

```text
kind      = owned_hold 5479, econ_general 2024, offer_prefer 690,
            offer_take 45, lineup_frame 21
label     = executed 7569, preference 690
episodes  = 253 distinct
split     = train 8259/8259
quality   = engine_verified=true 8259, clean=true 8259
```

`TargetSampleDataset.from_manifest(..., comp="20", split="train")` 实测：

```text
loaded = 8259
executed = 7569
preference = 690
provenance_verified = True
```

路径和 sha 都由 `from_manifest` 校验（[target_samples.py:918-L943](../../hsbg/az/train/target_samples.py#L918-L943)）；`samples_path` 字段存在，`samples_file` 不是本 loader 使用的键，不构成缺失。

### 1.2 dry-run：ready / active 20 / gate pass

在 `/tmp/b15_review_v7_dry` 复制 state 后执行（不写 `artifacts/`）：

```bash
python scripts/run_comp_curriculum.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --state /tmp/b15_review_v7_dry/state.json \
  --out /tmp/b15_review_v7_dry \
  --checkpoint runs/b15_lowpressure_300m_v2/model.pt \
  --minutes 30 --seed-base 730000 --dry-run
```

结果：

```text
status          = ready
state           = active_bootstrap
active_comp     = 20
activated       = true
activation.comp = 20
activation.stage= active_bootstrap
activation.checkpoint = 4978b39e…bea88f
activation.spec_sha   = 40b4328d…a515855
activation.seed_base  = 730000
replay_data.n_samples_total = 8259
replay_data.samples = samples_c20.jsonl
gate_preview.data.status = pass
warnings = []
```

`gate_preview.data.checks` 全部 true：coverage_lineup=1、min_episodes>=1、beneficiary_observed、channels/gold/encoding/ban、candidate_status feasible_seed、n_episodes_with_target_offer=86>=20、n_samples_total=8259>=2000。

负例：复制 manifest 并把 `comps["20"].samples_n_total` 改为 1999，其他不变，再跑同一 dry-run：

```text
status = insufficient
gate_preview.data.status = fail
gate_preview.data.checks["n_samples_total>=2000"] = false
activated = None
command 字段不存在
```

说明数据门会真实拦住，不是无条件 ready。**但注意**：dry-run 只读 manifest 计数器，不实例化 samples、不校验 samples sha；真正的 sha/行数检查发生在 `train_entity_sync` 的 `from_manifest`。当前 artifact 的计数器与文件一致（8259），所以本套数据没有这个问题；这是 gate 的残余弱点，见 §6。

### 1.3 判定：PASS

comp20 样本数、路径、sha、stats 与 loader 结果一致；253 个 train episode、8259 条样本、45 个 offer_take、690 个 preference、21 个 lineup_frame 都是真实文件内容，不是旧 comp25 的 13235 条。

---

## 2. F2：activate 是否真实、gate 是否未绕过

### 2.1 activate 是真实状态迁移

`run_comp_curriculum._activate_ready`（[run_comp_curriculum.py:373-L407](../../scripts/run_comp_curriculum.py#L373-L407)）在 `status=ready` 且 `gate_preview.data.status=pass` 时调用：

```python
st.activate(active, comps=comps, stage="active_bootstrap",
            checkpoint=..., spec_sha=..., seed_base=...,
            allow_feasible_seed=True)
```

`CurriculumState.activate`（[comp_curriculum.py:1174-L1218](../../hsbg/az/train/comp_curriculum.py#L1174-L1218)）会检查：

- comp 存在；
- `candidate_status ∈ {feasible_seed, replay_ready}`（`allow_feasible_seed=True`）；
- stage 合法；
- 上一套未 mastered 时禁止切到别的 comp；
- 只允许 `order` 中最靠前的 eligible comp。

然后写 `active_comp`、`state=active_bootstrap`、`active_checkpoint`、`active_spec_sha`、`active_seed_base`，并追加 `event=activate` 历史。实测 state：

```text
state = active_bootstrap
active_comp = 20
active_checkpoint = 4978b39e429bbe91fd93a07e7efcb221c1931911b6de9259e13b5724b3bea88f
active_spec_sha   = 40b4328d112ef34fc59922775f90a2d6a9531db2f4fa6fd7131ec2b46a515855
active_seed_base  = 730000
history           = [..., {"event":"activate","comp":"20","stage":"active_bootstrap",...}]
```

checkpoint 文件实际 sha 与 state 一致：`4978b39e…`；spec 文件实际 sha 与 state 一致：`40b4328d…`。所以不是只改 `resolved.json` 的假激活。

### 2.2 gate 没有在 launcher 被绕过

`resolve` 在 `coverage_status` 存在时会检查 `gate_preview.data.status`，非 pass 直接 `status=insufficient`（[run_comp_curriculum.py:283-L292](../../scripts/run_comp_curriculum.py#L283-L292)）。`_activate_ready` 又独立检查 `gate_preview.data.status == "pass"`，失败则把 status 降级、删除 command/argv（[run_comp_curriculum.py:382-L386](../../scripts/run_comp_curriculum.py#L382-L386)、[:509-L525](../../scripts/run_comp_curriculum.py#L509-L525)）。负例已验证不会 activate。

`activate` 本身也检查 comp 的 eligible status 和 order 栅栏，不能直接激活 `needs_offer_capture` 的 comp。comp20 是 `feasible_seed`、coverage_lineup=1、order 首位，符合允许路径。

### 2.3 残余缺口（非 F2 主判定）

1. **训练入口不校验 state 绑定。** `train_entity_sync.py:3513-L3535` 只检查 `curriculum.state ∈ active_*`、active_comp 与 `--replay-target-comp` 一致、未 mastered、未超预算；没有检查 `--checkpoint` 的 sha 是否等于 `curriculum.active_checkpoint`，也没有检查 `--comp-plan-spec` 的 sha 是否等于 `active_spec_sha`，更没有检查 seed_base。也就是说，直接构造一个 state=active_bootstrap 的 state 文件、再直接调 `train_entity_sync`，可以绕开 launcher 的 checkpoint/spec/seed 绑定。当前 resolved 命令传的是同一 checkpoint/spec，所以本套命令没有错配，但“绑定”不是 fail-closed。
2. **dry-run 会写 state。** `_activate_ready` 在 dry-run 路径也会执行并保存 state（[run_comp_curriculum.py:509-L525](../../scripts/run_comp_curriculum.py#L509-L525)），因此 dry-run 后 state 已经是 active_bootstrap。真实 artifact 的 state 修改时间与 resolved 一致，history 中有两次 activate（一次 spec_sha 为空、一次带 spec_sha）。这不是训练，但会让“dry-run 无副作用”的预期失效，也让 state 在 Lead 批准前就进入 active。
3. **gate 只看 manifest 计数器。** dry-run 不读 samples 文件；如果 manifest 的 `samples_n_total` 被写大、实际 samples 很少，数据门仍会 pass。当前 artifact 计数器与文件一致，故不是本套数据的漏洞；但 fail-closed 应由 loader 或 gate 交叉校验 samples 文件/sha/行数。

### 2.4 判定：PASS（launcher 路径），有 P2 绑定缺口

activate 真实，数据门在 launcher 没有被绕过；但 checkpoint/spec/seed 绑定只在 state 里，不在训练入口强制执行。

---

## 3. F3：provenance 是否拒绝合法错标/篡改

### 3.1 已修的部分

`from_files` 现在会：

- 检查 executed 的 `label_action ∈ mask`；
- 检查 preference 两侧都在 mask 且不同；
- 读取 `samples_c20_steps.jsonl` digest；
- 逐条比对 `step_sha256`、`pre_state_hash`、`source_sha256`、`replay_sha256`；
- 逐条比对 **源 action**（executed 的 `label_action`，preference 的 `dispreferred_action`）；
- 用 digest 的 `mask_sha256/features_sha256/cards_sha256` 检查 shard 数组。

见 [target_samples.py:782-L879](../../hsbg/az/train/target_samples.py#L782-L879)、[:1025-L1107](../../hsbg/az/train/target_samples.py#L1025-L1107)。本次实测：

```text
# 把第 0 条 executed 的 label_action 从 30 改成同 mask 合法的 31
ValueError: executed label_action=31 != 源 action=30
（拒绝同 mask 内换动作的错标）

# 只把 sample 的 source_sha256 改成 f*64
ValueError: source_sha256 与 digest 不一致 ...
```

`tests/test_b15_target_samples.py` 也覆盖了 mask 外标签、preference 换动作、shard mask 篡改、manifest replay sha 不一致等；本次定向测试 82 collected，执行 exit 0，4 个 skip 全是 `torch` 不可用。

### 3.2 但 digest 不是独立的“源 action”证据

`build_step_digest`（[target_samples.py:485-L524](../../hsbg/az/train/target_samples.py#L485-L524)）的 `source_action` 实际来自：

```python
source_action = (int(row.get("dispreferred_action", -1))
                 if label == LABEL_PREFERENCE
                 else int(row.get("label_action", -1)))
```

也就是说，digest 把**样本自己的标签**抄进 `source_action`，并没有从源 replay 重新提取动作。它只能发现“只改样本、不改 digest”的错标；如果同时改 samples 和 digest，digest 会跟着改，无法独立证明源动作。`b15_build_comp_replay.py:1621` 调用 `build_step_digest(index, arrays, ...)` 时也没有传入源 episode/action。

### 3.3 协同篡改实测：仍能装载

我在 `/tmp/b15_review_v7_tamper` 复制了 samples/shard/steps/manifest，做以下三步：

1. 把第 0 条 executed 的 `label_action` 从 30 改成同 mask 合法的 31；
2. 把 steps 侧车同 episode/step 的 `source_action` 也改成 31；
3. 更新 manifest 的 `samples.sha256` 和 `samples.steps_sha256`。

结果：

```text
TargetSampleDataset.from_manifest(..., comp="20")
  -> LOADED n=8259, provenance_verified=True
```

`from_manifest` 没有传 `source_replay` / `expected_source_sha`（[target_samples.py:936-L943](../../hsbg/az/train/target_samples.py#L936-L943)）；它只校验 digest 与 manifest 的 sha。协同修改 samples + digest + manifest 后，所有哈希都自洽，loader 无法发现。这不是“当前 artifact 已伪造”（当前 artifact 是诚实的，见 3.4），而是**训练入口的 fail-closed 仍未成立**。

### 3.4 当前 artifact 的诚实性：全量源动作检查通过

为了区分“当前数据假”与“loader 不够强”，我对 `samples_c20.jsonl` 做了独立源 replay 流式检查：

```text
samples = 8259
episodes_seen = 253/253
ok = 8259
bad = 0
elapsed = 147.9s
```

检查内容：源 episode 的 `step_sha256`、源 `action` 与 executed/preference 标签一致、每 episode `source_sha256` 一致。也就是说，**当前 8259 条标签与源 replay 的真实动作逐条一致**；问题在于 loader 不能在协同篡改下证明它。

另做了 arrays 抽查：episode 64 step 209 的 cards/mask 与源 step 完全相等；features 的 float16 量化最大差 0.0125，属于存储精度，不是数据错位。

### 3.5 源 replay 校验路径本身有误拒

`_verify_against_replay` 对 features 用：

```python
np.allclose(features[idx], view.features, atol=2e-3, rtol=0.0)
```

（[target_samples.py:1167-L1182](../../hsbg/az/train/target_samples.py#L1167-L1182)）。但 shard 的 features 是 float16，源 step 是 float32；对较大数值（例如 10.5），float16 量化误差可达 0.003–0.012，超过 2e-3。实测：

```text
episode b15cap320:3:0:1794821000726 step 177
action=32, label=32（动作一致）
features maxabs = 0.003125, 3 个元素 > 2e-3
-> ValueError: features 与源 step 不一致
```

因此 `from_files(source_replay=...)` 对**诚实数据**会误拒；`tests/test_b15_target_samples.py` 的 source-replay 测试使用 float32，覆盖不到这个真实 dtype。要让它成为真正的 fail-closed 第二证据，需要把 `pack_samples` 存 float32（成本更高）或按 dtype 放宽/量化后比较，并补真实 float16 用例。

### 3.6 判定：PARTIAL

- 只改 samples 的合法错标：**拒绝**。
- 只改 source_sha：**拒绝**。
- samples + digest + manifest 协同篡改：**装载成功**（P1 fail-closed 缺口）。
- 当前 artifact：**诚实**（8259/8259 源动作匹配）。
- 源 replay 校验：**对真实 float16 误拒**（P2）。

---

## 4. F4：A free_base/free_upbias 面板

### 4.1 面板是真实的

`runs/b15_human_eval/free_base.json` 与 `free_upbias.json` 是 `quality_monitor` 的真实输出（含 96 局的 placements、upgrades_per_game、alive_turns、boards），再由 `b15_comp_eval_human.py` 写成 `runs/b15_accept/free_base.json` / `free_upbias.json`。关键字段：

| 项 | free_base | free_upbias |
|---|---:|---:|
| games | 96 | 96 |
| seed_base | 520000 | 520000 |
| checkpoint | `runs/b15_lowpressure_300m_v2/model.pt` | 同 |
| `free_config.upgrade_bias_w` | 0.0 | 0.5 |
| force_upgrade / comp_plan_w / keep_w | 0 / 0 / 0 | 0 / 0 / 0 |
| `panel_free` | true | true |
| `bot_only` | true | true |
| `clean` | true | true |
| `ban_hits` | 0 | 0 |
| mean_rank | 2.3125 | 1.90625 |
| top4 | 0.90625 | 0.989583 |
| upgrades/game | 0.96875 | 0.958333 |
| zero-upgrade ratio | 0.197917 | 0.177083 |
| tier≥3@t12 | 0.145833 | 0.104167 |
| survive_t15 | 0.604167 | 0.791667 |
| game_turn_p50 | 15 | 16 |

所以：**bot-only、clean、free、ban=0 是真的；t15 指标存在**（survive_t15、tier@t15、game_turn_p50），但不是显式 `continue_until_turn=15`/`max_turns=15` 字段，见 4.4。

### 4.2 A3/A4 实际 fail

`runs/b15_accept/upgrade_accept.md.json`：

```text
all_pass = false
failed = [A3_upgrade_gain, A3_zero_upgrade_drop, A4_tier3_t12_gain]

A3_upgrade_gain      = -0.0104  (要求 >= +0.30)
A3_zero_upgrade_drop = +0.0208  (要求 <= -0.10，即 0 升级局应下降)
A4_tier3_t12_gain    = -0.0417  (要求 >= +0.10)
A5_health_t12_drop   = 0.0000   pass
A5_survive_drop      = -0.1875  pass
A6_mean_rank_diff    = -0.4062  pass
A6_top4_drop         = -0.0833  pass
```

A3 升级率没有上升，反而略降；A4 tier≥3@t12 从 14.58% 降到 10.42%。按设计 §8.2 的失败处置，应 **`w=0`**，保留面板与指标，不改课程（[V2 设计:443-L470](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md#L443-L470)）。`upgrade_accept.md` 的结论也写了“失败：A3/A4；按设计 w=0”。

### 4.3 96 局与 `--games-min 96` 是证据缩水

设计 §10 的 A 面板命令明确 `--games 320`（[V2 设计:558-L566](B15_BIAS_UPGRADE_AND_REPLAY_CURRICULUM_V2.md#L558-L566)）；`b15_upgrade_accept.py` 的 `--games-min` 默认是 **320**（[b15_upgrade_accept.py:321](../../scripts/b15_upgrade_accept.py#L321)）。实际报告：

```text
runs/b15_accept/upgrade_accept.md.json
panel_evidence.detail = {
 "base:games>=96": true, "arm:games>=96": true, ...
}
```

而 `b15_comp_eval_human.py` 的 `--games` 默认是 **96**（[b15_comp_eval_human.py:57](../../scripts/b15_comp_eval_human.py#L57)）。这解释了两块面板为何是 96：命令没有显式 `--games 320`。随后 `b15_upgrade_accept.py` 被以 `--games-min 96` 调用，否则默认 320 会把 `panel_evidence` 判成 insufficient。

这不是“面板造假”（面板是真实的），但**不是设计的 320 局 A 证据**，而且 `panel_evidence=pass` 是降低门槛后的 pass。若 Lead 接受 96，应显式写明 waiver 并保留原始 raw panel，不能把它当作 320 证据。

### 4.4 A 面板的 t15/字段缺口

`quality_monitor` 输出了 `survive_t15_ratio`、`tier_ge3_t12_ratio`、`tier_p50_t15` 等，但没有显式 `continue_until_turn` / `max_turns` 字段；`b15_upgrade_accept.py` 的 panel_evidence 也只检查 games/free/bot-only/clean/ban_hits，不检查 t15 上限。因此 A 面板的 t15 是“指标层”证据，不是 `behavior_gate_v2` 要求的 `continue_until_turn==15 && max_turns==15` 结构证据。用于 A3–A6 足够，用于 behavior gate 仍不足。

### 4.5 更关键：训练端会强制 `w=0.5`

`CurriculumState.upgrade_bias_w` 的调度是：

```python
UPGRADE_BIAS_SCHEDULE = ((0.40, 0.5), (0.70, 0.25), (1.01, 0.0))
```

（[comp_curriculum.py:84](../../hsbg/az/train/comp_curriculum.py#L84)、[:1306-L1314](../../hsbg/az/train/comp_curriculum.py#L1306-L1314)）。当前 `state.comp_decisions=0`，progress=0，因此 `w=0.5`。

`train_entity_sync` 在构造 collector config 后，如果 `curriculum is not None`，会执行：

```python
_prog_cfg = float(curriculum.progress())
_w_cfg = float(CurriculumState.upgrade_bias_w(_prog_cfg))
...
c_cfg.upgrade_bias_w = _w_cfg
```

（[train_entity_sync.py:4214-L4225](../../scripts/train_entity_sync.py#L4214-L4225)）。这会**覆盖** CLI `--upgrade-bias-w` 和 env `HSBRSIM_UPGRADE_BIAS_W`。`run_comp_curriculum` 也没有 `--upgrade-bias-w` 参数，它生成的命令固定带 `--upgrade-bias-w 0.5`（[run_comp_curriculum.py:301-L333](../../scripts/run_comp_curriculum.py#L301-L333)）。

所以：

- A3/A4 fail 后，设计要求 `w=0`；
- 但当前 comp20 任何 `--execute` 都会在训练循环里被 curriculum progress 重新设成 0.5；
- 即使手工把 resolved command 的 `--upgrade-bias-w` 改成 0，训练端仍会覆盖成 0.5；
- 唯一能改的方式是改代码/schedule 或把 state 进度推到 free tail（后者会破坏课程语义）。

这是新的 **P1 启动 blocker**：A 的失败没有被训练执行层尊重，当前“小训练”不是 free W-off 的 comp20 BC，而是带未通过验收的 `w=0.5`。

### 4.6 起点 checkpoint 也不是 clean-free

resolved 的起点是 `runs/b15_lowpressure_300m_v2/model.pt`，sha `4978b39e…`。该 run 的 `BLOCK_INFO.txt:23` 训练命令含：

```text
--forced-upgrade 1 --forced-upgrade-margin -3 --forced-upgrade-max-tier 5
--comp-plan-w 1.0
```

也就是说，这个 checkpoint 是在**旧硬强制升本 + comp plan w=1.0** 下训练出来的；`free_base/free_upbias` 只是对它做 free 评测，不等于它是 V6 要求的“clean、free 起点”。如果 V6 的 `$CK` 条件仍然有效，当前起点应先由 Lead 明确豁免或换成 clean-free 训练产物；否则“从 clean free 起点开始”这一条没有证据。

### 4.7 判定：FAIL

A 面板真实，但 96<320、`--games-min 96` 降门槛、A3/A4 fail；训练端还强制 `w=0.5`，与设计 §8.2 的 `w=0` 相反。A 项不能签“通过”，当前 resolved 命令不能作为 comp20 课程训练启动。

---

## 5. 仍然 2 feasible、320 engine verified

### 5.1 独立 coverage 复算

只读复算（输出 `/tmp/b15_review_v7_cov`）：

```bash
HSBRSIM_BAN_TRINKETS=BG36_MagicItem_414 \
python scripts/b15_offer_coverage.py \
  --replay artifacts/b15_replay_v5/replays.jsonl \
  --spec data/comp_bias_current_25.json \
  --out /tmp/b15_review_v7_cov --split train \
  --require-ban BG36_MagicItem_414
```

```text
episodes=253/320 train=253 steps=64884
feasible=2 needs=23 blockers=0 missing_distinct=21
feasible ['20', '19']
```

与 `artifacts/b15_coverage_v1/coverage.json` 的 summary 逐字一致：

| comp | name | coverage_lineup | n_episodes_with_target_offer | n_offer_take | status |
|---|---|---:|---:|---:|---|
| 20 | 野猪人-抉择 | 1.000000 | 86 | 45 | feasible_seed |
| 19 | 鱼人-烈毒搅局 | 1.000000 | 43 | 19 | feasible_seed |
| 25 | 亡灵-永恒骑士 | 0.833333 | 107 | 359 | needs_offer_capture（缺 456 永恒召唤者 T5） |

missing distinct=21、instances=48、spec_blocker=0；comp25 仍不是 feasible/active。

复算的 `stats` 与 artifact 只有一个非实质差异：`n_steps_digested` artifact=13235、复算=0（复算命令没有生成 digest 侧车）；`episodes_admitted=253`、`n_train_episodes=253`、`episodes_not_train=67` 等一致。

### 5.2 engine_verified=320

`artifacts/b15_replay_v5/validate.json`：

```text
ok = true
engine.episodes = 320
engine.verified_episodes = 320
engine.skipped_no_state_episodes = 0
engine.binding.reuse.n_reports = 320
engine.binding.reuse.n_reused_ok = 320
engine.binding.reuse.content_binding.equal = true
engine.binding.reuse.content_binding.n_episodes = 320
engine.binding.sampled_replay = {indices: 12, n_requested: 12, n_replayed: 12}
stats.splits = {train:253, val:37, test:30}
stats.invalid_episodes = 0
stats.ban_hits = 0
```

manifest 的 `engine_report_binding.report_sha256 = 0925148c…` 与 `validate.json` 实际 sha 一致；`replay_sha256 = d93a7470…` 与 manifest/replay 一致。308 条是 v4 报告的 canonical 内容哈希复用（`canonical_sha256_v4 == canonical_sha256_v5`，320 条），12 条是在 v5 replay 上由当前引擎分位抽样重放。按 V5/V6 的“内容 hash 绑定 + 抽检”口径，`320/320` 仍成立；不是“v5 上逐条重跑 320 局”，但证据链没有退化。

`validate_engine1.json` 是旧的单 episode 结果（`ok=false`），manifest 不绑定它；不要拿它当 320 证据。

### 5.3 判定：PASS

feasible=2、320 engine verified 都仍然成立；没有从 320 退回 253 或从 2 退回 1。

---

## 6. Blocking / 残余问题

### B1（P1，启动 gate）：A 证据只有 96 局，且用 `--games-min 96` 降低门槛

- `free_base/free_upbias` 各 96 局，设计 §10 要求 `--games 320`。
- `b15_upgrade_accept.py` 默认 `games_min=320`，报告却出现 `base:games>=96`，说明显式传了 96。
- A3/A4 本身 fail（`-0.0104`、`+0.0208`、`-0.0417`），且 `all_pass=false`。
- 结论：A 项不能签“通过”；96 局面板不能当作 320 证据。

### B2（P1，启动 gate）：训练端强制 `w=0.5`，不执行 A 失败后的 `w=0`

- `train_entity_sync.py:4214-L4225` 用 `curriculum.progress()` 覆盖 `c_cfg.upgrade_bias_w`。
- 当前 progress=0 -> `w=0.5`；`run_comp_curriculum` 没有覆盖参数。
- 因此即使 A3/A4 fail，任何 comp20 execute 都会实际跑 `w=0.5`；设计与当前执行不一致。

### B3（P1，provenance）：协同篡改仍能通过

- `build_step_digest` 的 `source_action` 复制样本标签（[target_samples.py:501-L503](../../hsbg/az/train/target_samples.py#L501-L503)）。
- `from_manifest` 不传 `source_replay`/`expected_source_sha`（[target_samples.py:936-L943](../../hsbg/az/train/target_samples.py#L936-L943)）。
- samples+digest+manifest 同步修改后 `from_manifest` 仍 `provenance_verified=True`。
- 当前 artifact 诚实（8259/8259 源动作匹配），所以这不是“已发现伪造”；但 fail-closed 宣称不成立。

### B4（P1，起点）：checkpoint 不是 clean-free 训练产物

- `runs/b15_lowpressure_300m_v2/BLOCK_INFO.txt:23` 是 `--forced-upgrade 1 --comp-plan-w 1.0`。
- resolved 直接从这个 checkpoint 起训；free_base/free_upbias 只是评测，不是 clean-free 训练证明。
- 需 Lead 明确接受，或换 clean-free 起点。

### P2/P3（不单独阻止，但应修）

1. **训练入口不校验 checkpoint/spec/seed 绑定**（`train_entity_sync.py:3513-L3535`）。state 里写了 `active_checkpoint/active_spec_sha/active_seed_base`，但训练命令可以直接传别的 checkpoint/spec；当前命令恰好一致，不是本轮数据错配。
2. **dry-run 写 state**：`run_comp_curriculum` 在 `--dry-run` 路径也调用 `_activate_ready` 并保存 state；真实 state 已有 activate 记录。建议 dry-run 只 resolve，不落 state，或显式 `--activate`。
3. **gate 只看 manifest 计数器**：dry-run 不读 samples 文件，伪造 `samples_n_total` 可让 8259 的计数器对应 1 行文件；当前文件真实，但 gate 应交叉校验 samples 行数/sha。
4. **源 replay 校验对 float16 误拒**：`atol=2e-3` 与 float16 量化不兼容；实测 episode 3 step 177 动作正确但 features maxabs=0.003125，被拒绝。`from_files(source_replay=...)` 目前不能作为诚实数据的 fail-closed 第二证据。
5. **A 面板无显式 `continue_until_turn/max_turns`**：只有 t15 指标，没有 behavior gate 的结构字段。
6. **samples 统计字段名歧义**：`stats.n_episodes_with_target_offer=253` 实际是“有样本的 episode 数”，coverage 的真实目标可选局是 86；gate 读 comp 的 coverage 字段，当前不受影响，但日志易误读。
7. **manifest.curriculum.state 仍是 replay_ready**，而 state 文件是 active_bootstrap；run_comp 用 `--state` 时以 state 为准，但两者不一致会让新读者困惑。

---

## 7. 是否允许启动 comp20 小训练

### 7.1 当前决议

**不允许按现有 resolved 命令启动 comp20 课程训练。** 原因不是数据/engine，而是：

1. A 面板只有 96 局、A3/A4 fail；
2. 训练端强制 `w=0.5`，不执行 A 失败后的 `w=0`；
3. provenance 协同篡改未 fail-closed；
4. 起点 checkpoint 不是 clean-free 训练产物（需 Lead 豁免/更换）。

允许的只有：

- **dry-run / 只读检查**；
- 如果 Lead 明确把它定义为 **diagnostic smoke**，书面接受 `w=0.5` 与 A3/A4 fail，可以跑一个 30 min 小块，但不得记为 comp20 课程训练、不得作为 gate/晋级证据；
- B1/B2/B3/B4 关闭后的正式小训练。

### 7.2 最小 dry-run 命令（现在可跑）

```bash
python scripts/run_comp_curriculum.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum_state.json \
  --checkpoint runs/b15_lowpressure_300m_v2/model.pt \
  --minutes 30 --games 384 --seed-base 730000 --dry-run
```

当前实测：`status=ready`、`state=active_bootstrap`、`active_comp=20`、`samples=8259`、`gate_preview.data.status=pass`。

### 7.3 最小 execute 命令（**B1/B2 关闭后**；当前会跑 w=0.5）

```bash
python scripts/run_comp_curriculum.py \
  --manifest artifacts/b15_replay_v5/manifest.json \
  --state artifacts/b15_replay_v5/curriculum_state.json \
  --checkpoint runs/b15_lowpressure_300m_v2/model.pt \
  --minutes 30 --games 384 --seed-base 730000 \
  --execute --i-have-lead-approval
```

**警告：** 当前代码下这条命令实际执行的是 `--upgrade-bias-w 0.5`（见 §4.5），不是 A 失败处置要求的 0。只有在以下任一条件成立后才允许正式跑：

- A 320 局面板通过，`upgrade_accept.all_pass=true`；或
- 训练端改为尊重 A 失败（强制 `w=0`），并且 Lead 审核 resolved JSON 后明确批准；或
- Lead 明确将其归类为 diagnostic smoke，接受 `w=0.5`，不记课程/gate。

### 7.4 建议的最小修复顺序

1. **B2**：`train_entity_sync` 不要无条件覆盖 CLI/env 的 `upgrade_bias_w`；至少让 `run_comp_curriculum` 能传 `--upgrade-bias-w 0`，或在 A 未通过时强制 0。
2. **B1**：按设计跑 320 局 A 面板（或 Lead 书面接受 96 为 waiver），并让 `b15_upgrade_accept.py` 使用默认 `games_min=320`；不要用 96 冒充 320。
3. **B3**：`build_step_digest` 从源 replay 提取 `source_action`，或 `from_manifest` 显式传 `source_replay` 并修 float16 比较；补“协同篡改”反例测试。
4. **B4**：确认起点 checkpoint 的 clean-free 资格；否则换 checkpoint。
5. 重新 dry-run，确认 `status=ready/state=active_bootstrap/active=20/samples=8259/gate=pass`，再考虑 execute。

---

## 8. 测试与限制

通过的定向测试（只读，`PYTHONDONTWRITEBYTECODE=1`，`-p no:cacheprovider`）：

```text
82 collected
78 passed, 4 skipped
```

文件：

```text
tests/test_b15_target_samples.py
tests/test_b15_samples_only.py
tests/test_b15_curriculum_v2.py
tests/test_b15_blocking_fixes.py
tests/test_upgrade_bias_accept.py
```

4 个 skip 都是 `torch` 不可用（`libcublasLt.so.*[0-9]` 缺失），所以没有真实 torch 前向/偏好损失的端到端验证；A 面板是 `quality_monitor` 的真实输出，不是本次测试产生的。

独立复算/反例产物只在：

```text
/tmp/b15_review_v7_dry
/tmp/b15_review_v7_gate
/tmp/b15_review_v7_cov
/tmp/b15_review_v7_tamper
/tmp/b15_review_v7_verify_actions2.log
```

没有写入 `artifacts/`、`runs/` 或训练目录；没有启动训练。

---

## 9. 最终判定

**PASS_WITH_FIXES（当前 NO-GO）。**

- F1（comp20 样本/路径/dry-run ready/active 20）：**PASS**。
- F2（activate 真实、launcher gate 未绕过）：**PASS**，有训练入口绑定 P2 缺口。
- F3（合法错标/篡改）：**PARTIAL**。只改 samples 已拒绝；协同篡改仍装载；当前 artifact 诚实；source replay 路径有 float16 误拒。
- F4（A free_base/free_upbias）：**FAIL**。面板真实，但 96<320、A3/A4 fail、`--games-min 96` 降门槛；训练端强制 `w=0.5`。
- feasible=2、engine_verified=320：**PASS**。

**给 Lead 的一句话：** 数据、activate、2 feasible、320 engine 都已经成立；但 A 仍是 96 局且 A3/A4 fail，训练端又强制 `w=0.5`，所以现在只能 dry-run。先把 A 320/失败置 0 与 provenance 协同篡改补上，再执行 §7.3 的命令。
