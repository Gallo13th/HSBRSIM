"""持久 PPO trainer：同一个 Adam/调度器/RNG 跨多个 iteration。

当前 ``scripts/train_az_ppo.py`` 每个进程只调一次 ``train_ppo``，Adam 每次重建；
``train_az_ppo_loop.py`` 又用子进程循环，优化器状态无法保留。本模块提供
``PPOTrainer``：

- 持有 model / Adam / LambdaLR / numpy Generator；
- ``update(batch)`` 调用 ``train_ppo(..., optimizer=..., rng=...)``；
- ``state_dict()/load_state_dict()`` 持久化优化器、调度器、RNG 和 update 计数；
- **KL anchor**：``set_anchor()`` 冻结 stage 起点策略，``config.anchor_coef`` > 0 时
  在损失里加 ``β·KL(π_θ ‖ π_anchor)``（AutoTavern 论文 Table 7：β=0.1，前 100 个
  iteration）。anchor 分布对整个 batch 只算一次（no_grad），再按 minibatch 切片，
  因此额外开销 ≈ 每 iteration 一次前向，而不是每个 minibatch 一次；
- **训练侧编译**（``config.compile_train>0``）：启动时用 ``build_train_forward`` 编译
  learner 的训练 fwd+bwd 与 anchor 参考前向并 warmup；失败自动回退 eager。两条路径
  都只在 **learner** 进程，与叶前向/自对弈/评测无关（docs/TRAINING_COMPILE.md）。
- 不建议跨进程“伪续训”：每个进程必须 load 完整 trainer state。

注意：短实验可接受每轮重置 Adam；P0 baseline 用本类。
"""

from __future__ import annotations

import contextlib
import copy
from typing import Any, Dict, Optional, Tuple

import numpy as np

from .ppo import (PPOConfig, PPOBatch, DeferredAdamStep, _torch, build_train_forward,
                  compile_train_mode, forward_model, masked_log_softmax_torch,
                  split_model_outputs, train_ppo)
from .bc_aux import (DEFAULT_BC_SAMPLES_PATH, bc_pool_summary, load_bc_samples,
                     parse_bc_coef_ramp)
from .dpo_upgrade import UpgradeSamples, load_upgrade_samples
from .board_problems import (DEFAULT_PROBLEM_PATH, BoardProblemBatch,
                             BoardProblemPool, load_problem_pool,
                             problem_obs_batch)

#: anchor 参考前向的分块大小（= 编译图的固定 batch；尾块走 eager）。
ANCHOR_CHUNK = 4096


class PPOTrainer:
    """单模型、单 learner 的持久 PPO 更新器。"""

    def __init__(self, model: Any, config: Optional[PPOConfig] = None, *,
                 lr_min_ratio: float = 0.1, max_updates: int = 100000,
                 state: Optional[Dict[str, Any]] = None,
                 bc_pool: Optional[Any] = None,
                 dpo_pool: Optional[UpgradeSamples] = None):
        torch = _torch()
        self.model = model
        self.config = config or PPOConfig()
        self.device = torch.device(self.config.device)
        self.model.to(self.device)
        self.model.eval()
        self.lr_min_ratio = float(lr_min_ratio)
        self.max_updates = max(1, int(max_updates))
        self.optimizer = torch.optim.Adam(
            self.model.parameters(), lr=float(self.config.lr))
        self.scheduler = torch.optim.lr_scheduler.LambdaLR(
            self.optimizer,
            lr_lambda=lambda step: max(
                self.lr_min_ratio,
                1.0 - (1.0 - self.lr_min_ratio) * float(step) / float(self.max_updates)),
        )
        #: 跨 iteration 的梯度累积（``config.accum_iters > 1``，D-20261124-26）：train_ppo 拿到的是这个代理，
        #: 前 K−1 个 iteration 只把整批梯度累加起来，第 K 个才裁剪并走一步。默认 1 = None，路径逐位不变。
        self.accum_iters = max(1, int(getattr(self.config, "accum_iters", 1) or 1))
        self._step_opt: Optional[DeferredAdamStep] = (
            DeferredAdamStep(self.optimizer, self.accum_iters) if self.accum_iters > 1 else None)
        self.rng = np.random.default_rng(int(self.config.seed))
        #: BC 采样专用 RNG（与 PPO permutation/采样解耦；跨 iteration 持久）
        self.bc_rng = np.random.default_rng([int(self.config.seed), 0xBC])
        #: upgrade DPO 采样专用 RNG（同样解耦：coef=0 与 >0 的 PPO 序列逐位一致）
        self.dpo_rng = np.random.default_rng([int(self.config.seed), 0x0D0])
        #: 场面题采样专用 RNG（同样解耦：coef=0 与 >0 的 PPO 序列逐位一致）
        self.problem_rng = np.random.default_rng([int(self.config.seed), 0x9B0])
        self.updates = 0
        self.extra: Dict[str, Any] = {}
        #: 真实人类 BC 样本池（``bc_coef=0`` 时 None；加载失败自动关闭）
        self.bc_pool: Any = bc_pool
        self._bc_warned = False
        #: upgrade 子集 DPO 样本池（``dpo_coef=0`` 时 None；惰性加载 ~7s）
        self.dpo_pool: Optional[UpgradeSamples] = dpo_pool
        self._dpo_warned = False
        #: 场面题池（``problem_bc_coef=strength_aux_coef=0`` 时 None；惰性加载）
        self.problem_pool: Optional[BoardProblemPool] = None
        self._problem_warned = False
        #: KL anchor（stage 起点策略的冻结副本）；由 ``set_anchor()`` 建立
        self.anchor_model: Optional[Any] = None
        #: 训练侧编译包装（compile_train=0 时 None）；失败自动回退 eager
        self.train_forward: Optional[Any] = None
        #: anchor 参考前向的编译包装（同样受 compile_train 控制）
        self.anchor_forward: Optional[Any] = None
        if state is not None:
            self.load_state_dict(state)
        # BC 池：bc_coef=0（默认）时完全不加载；失败只 warn 一次并自动关闭
        self._ensure_bc_pool()
        # upgrade DPO 池：dpo_coef=0（默认）时同样完全不加载（~7s 惰性）
        self._ensure_dpo_pool()
        # 场面题池：两个 coef 都是 0（默认）时完全不加载、不读 problems.jsonl
        self._ensure_problem_pool()
        # 编译放在最后：权重/优化器状态就绪后再固定形状 warmup（计时之外）
        if compile_train_mode(getattr(self.config, "compile_train", 0)) > 0:
            self.train_forward = build_train_forward(self.model, self.config)

    # -- KL anchor ---------------------------------------------------------
    def set_anchor(self) -> None:
        """把当前策略冻结为 stage 起点 anchor（不参与梯度、不进 optimizer）。"""
        torch = _torch()
        self.anchor_model = copy.deepcopy(self.model).to(self.device)
        self.anchor_model.eval()
        for p in self.anchor_model.parameters():
            p.requires_grad_(False)
        self.extra["anchor_set"] = True
        self.anchor_forward = None
        if compile_train_mode(getattr(self.config, "compile_train", 0)) > 0:
            self.anchor_forward = build_train_forward(
                self.anchor_model, self.config, minibatch=ANCHOR_CHUNK,
                need_aux=False, need_bc=False, use_amp=self._anchor_use_amp(),
                warmup_backward=False, verbose=False)

    def clear_anchor(self) -> None:
        self.anchor_model = None
        self.anchor_forward = None
        self.extra["anchor_set"] = False

    def _anchor_use_amp(self) -> bool:
        """anchor 参考前向是否走 autocast：需要 anchor_amp + amp=bf16 + CUDA。"""
        amp = str(getattr(self.config, "amp", "off")).strip().lower()
        return (bool(getattr(self.config, "anchor_amp", False))
                and amp in ("bf16", "bfloat16")
                and self.device.type == "cuda")

    def _anchor_logp(self, batch: PPOBatch, chunk: int = ANCHOR_CHUNK) -> Any:
        """整个 batch 上的 anchor masked log-prob，形状 ``[n, 245]``（no_grad）。"""
        torch = _torch()
        if self.anchor_model is None:
            raise RuntimeError("anchor_coef>0 但未 set_anchor()")
        outs = []
        device = self.device
        amp_ctx = (torch.autocast("cuda", dtype=torch.bfloat16)
                   if self._anchor_use_amp() else contextlib.nullcontext())
        with torch.no_grad(), amp_ctx:
            for start in range(0, len(batch), int(chunk)):
                sl = slice(start, start + int(chunk))
                x = torch.from_numpy(
                    np.ascontiguousarray(batch.features[sl].astype(np.float32))).to(device)
                c = torch.from_numpy(
                    np.ascontiguousarray(batch.cards[sl].astype(np.int64))).to(device)
                m = torch.from_numpy(
                    np.ascontiguousarray(batch.masks[sl].astype(bool))).to(device)
                out = (self.anchor_forward.main(x, c, m)
                       if self.anchor_forward is not None
                       else forward_model(self.anchor_model, x, c, m))
                logits, _rank_logits, _scalar = split_model_outputs(out)
                outs.append(masked_log_softmax_torch(logits, m))
        return torch.cat(outs, dim=0) if len(outs) > 1 else outs[0]

    # -- BC auxiliary ------------------------------------------------------
    def bc_enabled(self) -> bool:
        """配置是否要求 BC（常数系数 >0，或 ramp 中存在正系数）。"""
        if float(getattr(self.config, "bc_coef", 0.0) or 0.0) > 0.0:
            return True
        try:
            points = parse_bc_coef_ramp(
                str(getattr(self.config, "bc_coef_ramp", "") or ""))
        except ValueError:
            return False
        return any(float(c) > 0.0 for _f, c in points)

    def set_bc_pool(self, pool: Any) -> None:
        """外部（如 CLI）预加载好 BC 池后注入，避免重复读 12 MB JSONL。"""
        self.bc_pool = pool

    def _ensure_bc_pool(self) -> Any:
        if self.bc_pool is not None or not self.bc_enabled():
            return self.bc_pool
        path = str(getattr(self.config, "bc_samples_path", "")
                   or DEFAULT_BC_SAMPLES_PATH)
        try:
            pool = load_bc_samples(
                path, mmr_min=int(getattr(self.config, "bc_mmr_min", 6000)),
                mmr_boost=float(getattr(self.config, "bc_mmr_boost", 1.0)),
                class_weight_overrides=getattr(
                    self.config, "bc_class_weights", None))
            if len(pool) == 0:
                raise ValueError("BC 样本池为空（白名单/MMR 过滤后 0 条）")
            self.bc_pool = pool
        except Exception as exc:  # noqa: BLE001 - BC 可选，失败不中断训练
            if not self._bc_warned:
                print(f"[ppo][warn] BC 辅助正则加载失败，自动关闭 bc_coef=0："
                      f"{type(exc).__name__}: {exc}", flush=True)
                self._bc_warned = True
            self.config.bc_coef = 0.0
            self.config.bc_coef_ramp = ""
            self.bc_pool = None
        return self.bc_pool

    def bc_summary(self) -> Optional[Dict[str, Any]]:
        """BC 池摘要（启动打印/summary 用；未启用返回 None）。"""
        return bc_pool_summary(self.bc_pool) if self.bc_pool is not None else None

    # -- upgrade DPO -------------------------------------------------------
    def dpo_enabled(self) -> bool:
        """配置是否要求 DPO（``dpo_coef>0``）。"""
        return float(getattr(self.config, "dpo_coef", 0.0) or 0.0) > 0.0

    def set_dpo_pool(self, pool: Optional[UpgradeSamples]) -> None:
        """外部（如 CLI）预加载好 upgrade 池后注入，避免重复读 12 MB JSONL。"""
        self.dpo_pool = pool

    def _ensure_dpo_pool(self) -> Optional[UpgradeSamples]:
        """惰性加载 upgrade 池（~3050 条 / ~7s）；失败只 warn 一次并自动关闭。"""
        if self.dpo_pool is not None or not self.dpo_enabled():
            return self.dpo_pool
        path = str(getattr(self.config, "dpo_samples", "") or DEFAULT_BC_SAMPLES_PATH)
        try:
            pool = load_upgrade_samples(path)
            if len(pool) == 0:
                raise ValueError("upgrade 样本池为空（白名单/MMR 过滤后 0 条）")
            self.dpo_pool = pool
        except Exception as exc:  # noqa: BLE001 - DPO 可选，失败不中断训练
            if not self._dpo_warned:
                print(f"[ppo][warn] upgrade DPO 样本加载失败，自动关闭 dpo_coef=0："
                      f"{type(exc).__name__}: {exc}", flush=True)
                self._dpo_warned = True
            self.config.dpo_coef = 0.0
            self.dpo_pool = None
        return self.dpo_pool

    def dpo_summary(self) -> Optional[Dict[str, Any]]:
        """upgrade 池摘要（启动打印用；未启用/未加载返回 None）。"""
        pool = self.dpo_pool
        if pool is None:
            return None
        return {"samples": int(len(pool)), "path": str(pool.path),
                "mmr_min": int(pool.mmr_min),
                "action_index": int(pool.action_index[0]) if len(pool) else None}

    def _dpo_batch(self) -> Optional[UpgradeSamples]:
        """按 iteration 周期抽一批 upgrade 样本；不满足条件返回 None。

        周期口径：``dpo_every`` 按 **iteration**（= 本类 ``update()`` 调用次数）计，
        ``updates % dpo_every == 0`` 的 iteration 才做（第 0 个 iteration 必做）。
        采样用独立 ``dpo_rng``：不影响 PPO 的 permutation/采样序列。
        """
        if not self.dpo_enabled():
            return None
        pool = self._ensure_dpo_pool()
        if pool is None or len(pool) <= 0:
            return None
        every = max(1, int(getattr(self.config, "dpo_every", 1) or 1))
        if every > 1 and (int(self.updates) % every) != 0:
            return None
        k = min(int(getattr(self.config, "dpo_batch", 128) or 128), len(pool))
        sel = self.dpo_rng.choice(len(pool), size=int(k), replace=False)
        return pool.take(sel)

    # -- 场面题（soft-label CE + 强度辅助头，默认关闭）--------------------
    def problem_enabled(self) -> bool:
        """配置是否要求场地题（任一系数 > 0）。"""
        return (float(getattr(self.config, "problem_bc_coef", 0.0) or 0.0) > 0.0
                or float(getattr(self.config, "strength_aux_coef", 0.0) or 0.0) > 0.0)

    def set_problem_pool(self, pool: Optional[BoardProblemPool]) -> None:
        """外部（CLI）预加载好题目池后注入，避免重复读 JSONL。"""
        if pool is not None:
            self.problem_pool = pool

    def _ensure_problem_pool(self) -> Optional[BoardProblemPool]:
        """惰性加载题目池；失败只 warn 一次并自动关闭两个系数（不中断训练）。"""
        if not self.problem_enabled():
            return self.problem_pool
        if self.problem_pool is not None:
            return self.problem_pool
        path = str(getattr(self.config, "problem_pool_path", "") or
                   DEFAULT_PROBLEM_PATH)
        try:
            pool = load_problem_pool(
                path,
                min_strength_delta=float(
                    getattr(self.config, "problem_min_strength_delta", 0.0) or 0.0),
                turn_weights=str(
                    getattr(self.config, "problem_turn_weight", "") or ""))
            if len(pool) == 0:
                raise ValueError(f"题目池为空/不存在: {path}")
            self.problem_pool = pool
        except Exception as exc:  # noqa: BLE001 - 可选辅助，失败不中断训练
            if not self._problem_warned:
                print(f"[ppo][warn] 场面题池加载失败，自动关闭 problem_bc_coef/"
                      f"strength_aux_coef：{type(exc).__name__}: {exc}", flush=True)
                self._problem_warned = True
            self.config.problem_bc_coef = 0.0
            self.config.strength_aux_coef = 0.0
            self.problem_pool = None
        return self.problem_pool

    def problem_summary(self) -> Optional[Dict[str, Any]]:
        pool = self.problem_pool
        return pool.summary() if pool is not None else None

    def problem_report(self) -> Dict[str, Any]:
        """池过滤报告（进训练 history：池大小 / 按 delta 丢 / 按 turn 丢）。

        默认（空权重 + delta=0）时 ``dropped_*`` 全 0、``problem_pool_used ==
        problem_pool_size``，且这份报告只在启用场面题时被读取（未启用返回空字典）。
        """
        pool = self.problem_pool
        if pool is None:
            return {}
        rep = dict(getattr(pool, "filter_report", {}) or {})
        rep.setdefault("problem_pool_size", int(len(pool)))
        rep.setdefault("problem_pool_used", int(len(pool)))
        rep.setdefault("problem_pool_dropped_by_delta", 0)
        rep.setdefault("problem_pool_dropped_by_turn", 0)
        rep["problem_pool_min_strength_delta"] = float(
            getattr(self.config, "problem_min_strength_delta", 0.0) or 0.0)
        rep["problem_pool_turn_weight"] = str(
            getattr(self.config, "problem_turn_weight", "") or "")
        rep["turn_weights"] = {str(t): float(w) for t, w in
                               dict(getattr(pool, "turn_weights", {}) or {}).items()}
        return rep

    def _problem_batch(self) -> Tuple[Optional[BoardProblemBatch], float, float]:
        """按 iteration 周期抽一批题目 -> ``(batch|None, bc_coef, aux_coef)``。

        两个系数各自按 ``problem_bc_every`` / ``strength_aux_every`` 周期门控（都默认 1
        = 每 iteration）；周期不匹配的损失**完全不计算**（系数传 0），因此 B/C/D 三臂
        只在「该开的那一项」上加梯度。采样用独立 ``problem_rng``，不影响 PPO 序列。
        """
        if not self.problem_enabled():
            return None, 0.0, 0.0
        pool = self._ensure_problem_pool()
        if pool is None or len(pool) <= 0:
            return None, 0.0, 0.0
        bc_coef = float(getattr(self.config, "problem_bc_coef", 0.0) or 0.0)
        aux_coef = float(getattr(self.config, "strength_aux_coef", 0.0) or 0.0)
        every_bc = max(1, int(getattr(self.config, "problem_bc_every", 1) or 1))
        every_aux = max(1, int(getattr(self.config, "strength_aux_every", 1) or 1))
        upt = int(self.updates)
        if (bc_coef > 0.0 and (upt % every_bc) == 0):
            bc_coef = bc_coef
        else:
            bc_coef = 0.0
        if (aux_coef > 0.0 and (upt % every_aux) == 0):
            aux_coef = aux_coef
        else:
            aux_coef = 0.0
        if bc_coef <= 0.0 and aux_coef <= 0.0:
            return None, 0.0, 0.0
        k = min(int(getattr(self.config, "problem_batch", 128) or 128), len(pool))
        sel = self.problem_rng.choice(len(pool), size=int(k), replace=False)
        batch = problem_obs_batch(pool, sel,
                                  only_bc=bool(bc_coef > 0.0 and aux_coef <= 0.0),
                                  only_aux=bool(aux_coef > 0.0 and bc_coef <= 0.0))
        return batch, float(bc_coef), float(aux_coef)

    # -- update ------------------------------------------------------------
    def update(self, batch: PPOBatch) -> Dict[str, Any]:
        anchor_logp = None
        if float(self.config.anchor_coef) > 0.0:
            anchor_logp = self._anchor_logp(batch)
        # upgrade DPO：按 iteration 周期抽一批（coef=0/池空/未到周期 -> None）
        dpo_batch = self._dpo_batch()
        problem_batch, pbc_coef, saux_coef = self._problem_batch()
        stats = train_ppo(self.model, batch, self.config,
                          optimizer=(self.optimizer if self._step_opt is None else self._step_opt),
                          rng=self.rng,
                          anchor_logp=anchor_logp,
                          train_forward=self.train_forward,
                          bc_pool=self.bc_pool,
                          bc_rng=self.bc_rng,
                          dpo_batch=dpo_batch,
                          problem_batch=problem_batch,
                          problem_bc_coef=pbc_coef,
                          strength_aux_coef=saux_coef)
        if stats.get("optimizer_stepped", True):
            # 学习率按真实的 Adam 步数退火：跨 iteration 累积时被推迟的 iteration 不推进调度器
            self.scheduler.step()
        self.updates += 1
        stats["trainer_updates"] = int(self.updates)
        stats["lr"] = float(self.optimizer.param_groups[0]["lr"])
        stats["anchor_coef"] = float(self.config.anchor_coef)
        if "problem_bc_loss" in stats or "strength_aux_loss" in stats:
            # 池过滤口径（默认 0/空 -> 全 0）：只在**真的算了题目损失**的步出现，
            # 保证默认关闭时 stats 结构/浮点与旧版逐位一致。
            stats.update(self.problem_report())
        if self.anchor_forward is not None:
            stats["anchor_compile"] = self.anchor_forward.describe()
        return stats

    def state_dict(self) -> Dict[str, Any]:
        # 默认 gae 时把新增的信用分配字段从 trainer.pt 里剔除，保持旧 checkpoint
        # 字节级兼容（load 时 PPOConfig(**state["config"]) 会取同样的默认值）。
        cfg = dict(self.config.__dict__)
        if str(cfg.get("adv_estimator", "gae")).strip().lower() == "gae" \
                and int(cfg.get("baseline_action_dependent", 0)) == 0:
            for _key in ("adv_estimator", "power_alpha", "power_kappa",
                         "power_normalize", "power_cutoff", "credit_timebase",
                         "baseline_action_dependent"):
                cfg.pop(_key, None)
        return {
            "model": self.model.state_dict(),
            "optimizer": self.optimizer.state_dict(),
            "scheduler": self.scheduler.state_dict(),
            "rng": self.rng.bit_generator.state,
            "bc_rng": self.bc_rng.bit_generator.state,
            "dpo_rng": self.dpo_rng.bit_generator.state,
            "problem_rng": self.problem_rng.bit_generator.state,
            "updates": int(self.updates),
            "lr_min_ratio": float(self.lr_min_ratio),
            "max_updates": int(self.max_updates),
            "config": cfg,
            "extra": dict(self.extra),
        }

    def load_state_dict(self, state: Dict[str, Any]) -> None:
        self.model.load_state_dict(state["model"])
        self.optimizer.load_state_dict(state["optimizer"])
        # 恢复 scheduler 的超参后再重建，避免新实例参数覆盖旧 schedule
        self.lr_min_ratio = float(state.get("lr_min_ratio", self.lr_min_ratio))
        self.max_updates = int(state.get("max_updates", self.max_updates))
        torch = _torch()
        self.scheduler = torch.optim.lr_scheduler.LambdaLR(
            self.optimizer,
            lr_lambda=lambda step: max(
                self.lr_min_ratio,
                1.0 - (1.0 - self.lr_min_ratio) * float(step) / float(self.max_updates)),
        )
        self.scheduler.load_state_dict(state["scheduler"])
        # LambdaLR.load_state_dict 只恢复 last_epoch，不会重算 lr；显式对齐
        for group, lr in zip(self.optimizer.param_groups, self.scheduler.get_last_lr()):
            group["lr"] = float(lr)
        self.rng.bit_generator.state = state["rng"]
        if "bc_rng" in state:  # 旧 trainer.pt 没有该键：保留构造期的新 RNG
            self.bc_rng.bit_generator.state = state["bc_rng"]
        if "dpo_rng" in state:  # 旧 trainer.pt 没有该键：保留构造期的新 RNG
            self.dpo_rng.bit_generator.state = state["dpo_rng"]
        if "problem_rng" in state:  # 旧 trainer.pt 没有该键：保留构造期的新 RNG
            self.problem_rng.bit_generator.state = state["problem_rng"]
        self.updates = int(state.get("updates", 0))
        self.extra = dict(state.get("extra") or {})

    def reschedule(self, max_updates: Optional[int] = None,
                   base_lr: Optional[float] = None) -> Dict[str, Any]:
        """续训时换学习率的调度：``max_updates`` 换退火所用的步数、``base_lr`` 换基准学习率（都不给就没有变化）。
        已经走过的步数、Adam 的状态不变。默认不调用——从 trainer.pt 恢复的块沿用它自己存的调度（旧块的
        ``max_updates`` 走满后学习率停在 ``lr_min_ratio`` 上；要接着长跑就得把这一段拉长）。

        **``--lr`` 在续训时不生效**：优化器里存着原来的基准学习率，这里的 ``base_lr`` 才是换它的入口
        （D-20261128-02：第一次起学习率 ×3 的臂时 ``--lr 3e-5`` 被静默忽略，起出来的是续跑的副本）。
        返回换前换后的学习率与基准。"""
        torch = _torch()
        last = int(self.scheduler.last_epoch)
        if base_lr is not None:
            base_lr = float(base_lr)
            if not (base_lr > 0.0):
                raise ValueError(f"base_lr 必须为正，得到 {base_lr}")
            for group in self.optimizer.param_groups:
                group["initial_lr"] = base_lr
        base = [float(g.get("initial_lr", g["lr"])) for g in self.optimizer.param_groups]
        before = float(self.optimizer.param_groups[0]["lr"])
        if max_updates is not None:
            self.max_updates = max(1, int(max_updates))
        self.scheduler = torch.optim.lr_scheduler.LambdaLR(
            self.optimizer,
            lr_lambda=lambda step: max(
                self.lr_min_ratio,
                1.0 - (1.0 - self.lr_min_ratio) * float(step) / float(self.max_updates)),
        )
        self.scheduler.base_lrs = list(base)
        self.scheduler.last_epoch = last
        lrs = [float(b) * float(fn(last)) for b, fn in zip(base, self.scheduler.lr_lambdas)]
        self.scheduler._last_lr = list(lrs)
        for group, lr in zip(self.optimizer.param_groups, lrs):
            group["lr"] = float(lr)
        return {"max_updates": int(self.max_updates), "last_epoch": last, "base_lr": base[0],
                "lr_before": before, "lr_after": float(lrs[0])}

    def save(self, path: str) -> str:
        import os
        torch = _torch()
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        tmp = path + ".tmp"
        torch.save(self.state_dict(), tmp)
        os.replace(tmp, path)
        return path

    @classmethod
    def load(cls, model: Any, path: str, config: Optional[PPOConfig] = None, *,
             device: str = "cpu", bc_pool: Optional[Any] = None,
             dpo_pool: Optional[UpgradeSamples] = None) -> "PPOTrainer":
        torch = _torch()
        try:
            state = torch.load(path, map_location=device, weights_only=False)
        except TypeError:  # torch < 2.0
            state = torch.load(path, map_location=device)
        cfg = config or PPOConfig(**state.get("config", {}))
        cfg.device = str(device)
        return cls(model, cfg, lr_min_ratio=float(state.get("lr_min_ratio", 0.1)),
                   max_updates=int(state.get("max_updates", 100000)), state=state,
                   bc_pool=bc_pool, dpo_pool=dpo_pool)


__all__ = ["PPOTrainer", "ANCHOR_CHUNK"]
