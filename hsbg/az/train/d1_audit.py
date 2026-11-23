"""D1 度量审计（``docs/RL_FORMALIZATION.md`` §8.4 与 §17 的 S1）：在一个 PPO batch 上、在 θ_old 处
算五组诊断量。**不训练、不改权重**：只调用前向/反向，参数更新只发生在内存里的模型副本上。

1. **梯度噪声尺度**。按局分组：每局一个梯度 ``G_g = Σ_{i∈g} ∇ℓ_i / N``（``ℓ_i`` 是策略项的
   逐样本损失，forced 样本权重 0，``N`` 是整批有效样本数），所以 ``Σ_g G_g`` 等于整批梯度。
   参数范围 = trunk + pointer 打分参数 + 标量头（不含 ``rank_head`` / ``value_head`` / 辅助头）。
   为省内存，每个 ``G_g`` 只保留它在 ``k`` 个固定随机方向上的投影（``SRHTProjector``）；
   ``tr(Σ_game)`` 与 ``‖ḡ‖²`` 不需要投影（逐局梯度的范数与总和都是精确累加的）。
2. **按回合的优势残差** ``Var(u − V(o_t)) / Var(u)``，回合桶 {1–4, 5–8, 9–12, ≥13} 与全体。
3. **各损失项的梯度**：策略项 / 价值项 / 熵项各自的梯度范数（trunk 与全部参数各一份）、
   三者之和的范数、策略项与价值项梯度的余弦。
4. **只保留价值项时一步更新造成的策略 KL**：与当前 optimizer 同学习率、从空状态起一步 Adam
   （只在模型副本上做），分别对「只价值项」与「完整损失」各走一步，再在 batch 上算策略 KL。
   这是近似：真实 optimizer 带着动量历史，批量与归一化口径见 ``step_kl`` 一节的说明。
5. **KL 的数值地板与数据陈旧**：用当前权重重算 ``old_logp``，与 record 里的 ``old_logprob`` 比较。

**投影**（``SRHTProjector``）：``R = scale · S · H · D``。把全部策略参数的梯度拼成一条向量
（补零到 2 的幂），乘一个固定的 Rademacher 对角阵 ``D``，做 Walsh–Hadamard 变换 ``H``，再取 ``k``
个固定的随机行 ``S``。``R`` 的每一行都是一个固定的随机方向、与数据无关；相比稠密随机矩阵
（``k × 1400 万`` 个元素）它只需要存 ``D`` 的符号和 ``S`` 的行号。内积的投影误差量级是
``‖x‖‖y‖/√k``；用几个**独立**的投影各算一遍，它们之间的离散度就是这个误差的经验估计。

**优势归一化**：整批的均值与方差（只在非 forced 样本上估），与大批量训练时的做法一致。注意现行
训练里 :func:`hsbg.az.train.ppo.ppo_losses` 是按 512 的微批各自归一化的；第 4 项的「训练口径」
变体（``train_like``）沿用后者，另给一个整批口径的变体（``full_batch``）。

用法（由 ``scripts/train_entity_sync.py --d1-audit`` 调用；也可离线跑一个存下来的 batch）::

    from hsbg.az.train.d1_audit import audit_and_write
    audit_and_write(batch, model, trainer.config, optimizer=trainer.optimizer,
                    out_dir="runs/_d1", tag="pipe1_iter0", seed=0,
                    record_version=batch_version, learner_version=trainer.updates, lag=lag)

    python -m hsbg.az.train.d1_audit --batch runs/_d1/batch_iter0.npz \\
        --checkpoint runs/b15_16m_dynamic_frozen_block2/model.pt --out runs/_d1 --tag offline
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import math
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .common import N_RANKS, to_jsonable, utility_from_rank
from .ppo import (PPOBatch, PPOConfig, _torch, forward_model, masked_log_softmax_torch,
                  ppo_losses, split_model_outputs, value_from_rank_logits_torch)

__all__ = [
    "POLICY_HEAD_TOPS", "AUX_HEAD_TOPS", "CRITIC_HEAD_TOPS", "TURN_BUCKETS", "DEFAULT_B_LIST",
    "param_scopes", "normalize_advantages_whole_batch", "turn_bucket_of", "fwht_inplace",
    "SRHTProjector", "per_game_gradients", "noise_stats_exact", "half_split_inner_products",
    "snr2_curve", "interpolate_b_crit", "advantage_residual", "loss_term_gradients",
    "one_step_policy_kl", "kl_floor", "audit_batch", "write_reports", "audit_and_write",
    "render_markdown", "render_summary", "batch_mean_gradient", "lag_field", "render_lag_field",
]

#: entity 的策略头（trunk 之后只通向 action logits 的参数）；tiny 的策略头是 ``policy_head``
POLICY_HEAD_TOPS = (
    "scalar_head", "q_buy", "q_board", "buy_bias", "sell_bias", "activate_bias",
    "choose_bias", "play_bias", "magnetize_bias", "move_bias", "move_from", "move_to",
    "pos_play", "policy_head",
)
#: critic 头（价值项专用）
CRITIC_HEAD_TOPS = ("rank_head", "value_head")
#: 默认关闭的辅助头（基线的任何一项损失都不碰它们）
AUX_HEAD_TOPS = ("seq_head", "card_head", "strength_head", "process_head",
                 "ceiling_head", "comp_head")
#: 回合桶（标签, 下界, 上界）；回合 0 并入 1–4
TURN_BUCKETS: Tuple[Tuple[str, int, int], ...] = (
    ("1-4", 1, 4), ("5-8", 5, 8), ("9-12", 9, 12), ("13+", 13, 10 ** 9))
#: SNR²(b) 曲线的 b（局）
DEFAULT_B_LIST = (1, 2, 4, 8, 16, 32, 48, 64, 96)


# ══════════════════════════════════════════════════════════════════════════
# 0. 参数范围 / 小工具
# ══════════════════════════════════════════════════════════════════════════

def _top(name: str) -> str:
    return name.split(".")[0]


def param_scopes(model: Any) -> Dict[str, List[str]]:
    """三个参数范围（名字列表，顺序与 ``named_parameters`` 一致）。

    - ``trunk``：策略头与 critic 头共用的全部参数（不含任何头）；
    - ``policy``：trunk + 策略头（梯度噪声尺度的参数范围）；
    - ``all``：policy + ``rank_head`` / ``value_head``（辅助头不算）。
    """
    names = [n for n, _ in model.named_parameters()]
    policy = [n for n in names if _top(n) not in CRITIC_HEAD_TOPS + AUX_HEAD_TOPS]
    trunk = [n for n in policy if _top(n) not in POLICY_HEAD_TOPS]
    critic = [n for n in names if _top(n) in CRITIC_HEAD_TOPS]
    return {"trunk": trunk, "policy": policy, "all": policy + critic, "critic": critic}


def normalize_advantages_whole_batch(advantages: np.ndarray, valid: np.ndarray,
                                     eps: float = 1e-8) -> Tuple[np.ndarray, Dict[str, float]]:
    """整批优势归一化（只在 ``valid`` 样本上估均值/方差）；返回 ``(归一化优势 f32, 统计)``。"""
    a = np.asarray(advantages, dtype=np.float64).reshape(-1)
    w = np.asarray(valid, dtype=np.float64).reshape(-1)
    n = float(w.sum())
    if n <= 0:
        return np.zeros_like(a, dtype=np.float32), {"n_valid": 0.0, "mean": 0.0, "var": 0.0, "std": 0.0}
    mean = float((a * w).sum() / n)
    var = float((((a - mean) ** 2) * w).sum() / n)
    std = math.sqrt(max(var, 0.0))
    out = ((a - mean) / max(std, float(eps))).astype(np.float32)
    return out, {"n_valid": n, "mean": mean, "var": var, "std": std}


def turn_bucket_of(turn: int) -> str:
    t = int(turn)
    for label, lo, hi in TURN_BUCKETS:
        if lo <= t <= hi:
            return label
    return TURN_BUCKETS[0][0] if t < TURN_BUCKETS[0][1] else TURN_BUCKETS[-1][0]


def _chunks(n: int, size: int) -> List[slice]:
    return [slice(i, min(i + size, n)) for i in range(0, int(n), max(1, int(size)))]


def _mean_std(values: Sequence[float]) -> Dict[str, float]:
    v = np.asarray(values, dtype=np.float64)
    if v.size == 0:
        return {"n": 0, "mean": float("nan"), "std": float("nan")}
    return {"n": int(v.size), "mean": float(v.mean()),
            "std": float(v.std(ddof=1)) if v.size > 1 else 0.0}


# ══════════════════════════════════════════════════════════════════════════
# 1. 投影（SRHT）与 batch 的设备视图
# ══════════════════════════════════════════════════════════════════════════

def fwht_inplace(x: Any) -> None:
    """就地 Walsh–Hadamard 变换（长度必须是 2 的幂；不归一化）。"""
    n = int(x.numel())
    if n & (n - 1):
        raise ValueError(f"fwht 长度必须是 2 的幂，得到 {n}")
    h = 1
    while h < n:
        v = x.view(-1, 2 * h)
        a = v[:, :h].clone()
        b = v[:, h:]
        v[:, :h] += b
        v[:, h:] = a - b
        h *= 2


class SRHTProjector:
    """``R = scale · S · H · D``：把长度 ``ntot`` 的向量投影到 ``k`` 个固定随机方向。

    ``D`` 是按 ``seed`` 生成的 Rademacher 对角阵，``H`` 是 Walsh–Hadamard，``S`` 取 ``k`` 个固定的
    随机行。``E‖Rx‖² = ‖x‖²``（``npad ≥ k`` 时 scale = 1/√k；向量本身比 ``k`` 短时取全部行、
    scale = 1/√npad，此时是正交变换，没有投影误差）。
    """

    def __init__(self, ntot: int, k: int, seed: int, device: Any) -> None:
        torch = _torch()
        self.ntot = int(ntot)
        npad = 1 if self.ntot <= 1 else 1 << (self.ntot - 1).bit_length()
        self.npad = int(npad)
        g = torch.Generator()
        g.manual_seed(int(seed))
        signs = torch.randint(0, 2, (self.npad,), generator=g, dtype=torch.int8) * 2 - 1
        rows = torch.randperm(self.npad, generator=g)[:min(int(k), self.npad)]
        self.k = int(rows.numel())
        self.scale = float(1.0 / math.sqrt(self.k if self.npad >= int(k) else self.npad))
        self.signs = signs.to(device).to(torch.float32)
        self.rows = rows.to(device)
        self.buf = torch.zeros(self.npad, dtype=torch.float32, device=device)

    def __call__(self, flat: Any) -> Any:
        """``flat``：设备上的一维张量，长度 ``ntot``；返回长度 ``k`` 的投影（新张量）。"""
        torch = _torch()
        with torch.no_grad():
            buf = self.buf
            buf[:self.ntot] = flat.to(torch.float32) * self.signs[:self.ntot]
            if self.npad > self.ntot:
                buf[self.ntot:].zero_()
            fwht_inplace(buf)
            return buf.index_select(0, self.rows) * self.scale


class _DeviceBatch:
    """batch 在设备上的只读视图（一次搬完，后面多次前向直接索引）；优势已按整批归一化。"""

    def __init__(self, batch: PPOBatch, device: Any) -> None:
        torch = _torch()
        self.X = torch.from_numpy(np.ascontiguousarray(
            np.asarray(batch.features, dtype=np.float32))).to(device)
        self.C = torch.from_numpy(np.ascontiguousarray(batch.cards.astype(np.int64))).to(device)
        self.M = torch.from_numpy(np.ascontiguousarray(batch.masks.astype(bool))).to(device)
        self.A = torch.from_numpy(np.ascontiguousarray(batch.actions.astype(np.int64))).to(device)
        self.OLP = torch.from_numpy(np.ascontiguousarray(
            batch.old_logprobs.astype(np.float32))).to(device)
        self.RANK = torch.from_numpy(np.ascontiguousarray(batch.ranks.astype(np.int64))).to(device)
        self.RET = torch.from_numpy(np.ascontiguousarray(batch.returns.astype(np.float32))).to(device)
        valid_np = ~np.asarray(batch.forced, dtype=bool)
        self.VALID = torch.from_numpy(np.ascontiguousarray(valid_np.astype(np.float32))).to(device)
        advn, self.adv_stats = normalize_advantages_whole_batch(batch.advantages, valid_np)
        self.ADVN = torch.from_numpy(np.ascontiguousarray(advn)).to(device)
        self.n = int(self.X.shape[0])
        self.device = device
        self.n_valid = float(self.VALID.sum().item())


def _amp_ctx(config: PPOConfig, device: Any, fp32: bool = False) -> Any:
    """与训练相同的前向精度：``amp=bf16`` 且在 CUDA 上时用 autocast，否则不变。

    ``fp32=True`` 强制不用 autocast（配合 :func:`_matmul_precision` 关掉 TF32）。
    """
    torch = _torch()
    amp = str(getattr(config, "amp", "off")).strip().lower()
    if (not fp32) and amp in ("bf16", "bfloat16") and torch.device(device).type == "cuda":
        return torch.autocast("cuda", dtype=torch.bfloat16)
    return contextlib.nullcontext()


@contextlib.contextmanager
def _matmul_precision(fp32: bool) -> Any:
    """``fp32=True`` 时把 fp32 matmul 精度临时设为 ``highest``（关掉 TF32），出来时复原。

    训练进程里 ``build_train_forward`` 会把全局精度设成 ``high``（TF32）；梯度噪声尺度里的
    ``‖g‖² = ‖ḡ‖² − tr(Σ)/m`` 是两个只差 6 倍的数相减，bf16 / TF32 的舍入会放大到几十个百分点，
    所以梯度两节用全精度算。
    """
    torch = _torch()
    prev = torch.get_float32_matmul_precision()
    if fp32:
        torch.set_float32_matmul_precision("highest")
    try:
        yield
    finally:
        torch.set_float32_matmul_precision(prev)


def _check_batch_supported(batch: PPOBatch) -> None:
    """审计只覆盖基线这一类 batch：没有搜索混合 / collect 侧 bias / MCTS π。"""
    if getattr(batch, "behavior_logprobs", None) is not None:
        raise NotImplementedError("batch 带 behavior_logprobs（搜索混合）：D1 审计未覆盖")
    if getattr(batch, "behavior_bias", None) is not None:
        raise NotImplementedError("batch 带 behavior_bias（collect 侧加性偏置）：D1 审计未覆盖")
    if bool(np.asarray(batch.has_pi, dtype=bool).any()):
        raise NotImplementedError("batch 带 MCTS target_pi：D1 审计未覆盖")


def _forward(model: Any, D: _DeviceBatch, idx: Any, amp: Any) -> Tuple[Any, Any, Any]:
    """一次前向：``(logp[B,245], rank_logits[B,8] (fp32), scalar_value|None)``。"""
    with amp:
        out = forward_model(model, D.X[idx], D.C[idx], D.M[idx])
    logits, rank_logits, scalar_value = split_model_outputs(out)
    logp = masked_log_softmax_torch(logits.float(), D.M[idx])
    return logp, rank_logits.float(), (None if scalar_value is None else scalar_value.float())


def _policy_terms(model: Any, D: _DeviceBatch, idx: Any, config: PPOConfig, clip: float,
                  amp: Any) -> Dict[str, Any]:
    """整批口径的三项（都按 batch 内的求和/均值给出，调用方按需除以 N 或 n）。

    返回 ``per``（逐样本策略损失 ℓ_i）、``L_pol``（Σ valid·ℓ_i / N）、``ce``（逐样本名次 CE）、
    ``L_val``（名次 CE 的批内均值，含 forced，同 ``ppo_losses``）、``L_ent``（valid 加权平均熵）。
    """
    torch = _torch()
    logp, rank_logits, scalar_value = _forward(model, D, idx, amp)
    alp = logp.gather(1, D.A[idx].unsqueeze(1)).squeeze(1)
    ratio = torch.exp(alp - D.OLP[idx])
    a = D.ADVN[idx]
    per = -torch.minimum(ratio * a, torch.clamp(ratio, 1.0 - clip, 1.0 + clip) * a)
    valid = D.VALID[idx]
    L_pol = (per * valid).sum() / max(D.n_valid, 1e-8)
    ce = torch.nn.functional.cross_entropy(
        rank_logits, (D.RANK[idx] - 1).clamp(0, N_RANKS - 1), reduction="none")
    L_val = ce.mean()
    if scalar_value is not None and float(getattr(config, "value_head_coef", 0.0) or 0.0) > 0.0:
        L_val = L_val + float(config.value_head_coef) * torch.nn.functional.mse_loss(
            scalar_value.reshape(-1), D.RET[idx])
    m = D.M[idx]
    safe_logp = torch.where(m, logp, torch.zeros_like(logp))
    ent_all = -(logp.exp() * safe_logp).sum(dim=-1)
    L_ent = (ent_all * valid).sum() / valid.sum().clamp_min(1.0)
    return {"per": per, "L_pol": L_pol, "ce": ce, "L_val": L_val, "L_ent": L_ent}


# ══════════════════════════════════════════════════════════════════════════
# 2. 逐局梯度
# ══════════════════════════════════════════════════════════════════════════

def per_game_gradients(model: Any, batch: PPOBatch, config: PPOConfig, *,
                       device: Optional[Any] = None, chunk: int = 512,
                       n_proj: int = 4096, proj_seeds: Sequence[int] = (0,),
                       project: bool = True, fp32: bool = False) -> Dict[str, Any]:
    """逐局反传：返回每局梯度的投影、精确的逐局范数与总和、整批梯度。

    ``fp32=True``：不用 autocast、关掉 TF32（默认；梯度噪声尺度对舍入敏感，见 :func:`_matmul_precision`）。

    返回::

        P       float64[n_seeds, m, k]  每局梯度的投影；``project=False`` 时是 [1, m, ntot]
        norm2   float64[m]     精确的 ‖G_g‖²
        gbar    float64[ntot]  精确的 ḡ = (1/m)Σ_g G_g
        G_full  float64[ntot]  整批梯度 ∇(Σ_i ℓ_i / N)（不分组，一次多 chunk 反传）
        games   list[int]      局号（升序）
        names   list[str]      参数名（扁平布局的顺序）
    调用前后：模型参数不变；``.grad`` 被清空；``training`` 标志复原。
    """
    torch = _torch()
    dev = torch.device(device if device is not None else getattr(config, "device", "cpu"))
    _check_batch_supported(batch)
    names = param_scopes(model)["policy"]
    named = dict(model.named_parameters())
    params = [named[n] for n in names]
    sizes = [int(p.numel()) for p in params]
    ntot = int(sum(sizes))
    if ntot == 0:
        raise ValueError("模型没有策略参数")
    D = _DeviceBatch(batch, dev)
    if D.n_valid <= 0:
        raise ValueError("批次里没有有效样本")
    gid = np.asarray(batch.game_ids, dtype=np.int64)
    games = np.unique(gid)
    m = int(games.size)
    seeds = [int(s) for s in proj_seeds] or [0]
    projs = [SRHTProjector(ntot, n_proj, s, dev) for s in seeds] if project else None
    k = projs[0].k if projs is not None else ntot
    P = np.zeros((len(seeds), m, k), dtype=np.float64)
    norm2 = np.zeros(m, dtype=np.float64)
    gbar = torch.zeros(ntot, dtype=torch.float64, device=dev)
    flat = torch.zeros(ntot, dtype=torch.float32, device=dev)

    def _gather() -> None:
        with torch.no_grad():
            off = 0
            for p, sz in zip(params, sizes):
                flat[off:off + sz] = (0.0 if p.grad is None else p.grad.reshape(-1).to(torch.float32))
                off += sz

    was_training = model.training
    model.eval()
    try:
        with _matmul_precision(fp32):
            amp = _amp_ctx(config, dev, fp32)
            clip = float(config.clip)
            order = np.argsort(gid, kind="stable")
            gsorted = gid[order]
            for row in range(m):
                idx_np = order[np.searchsorted(gsorted, games[row], "left"):
                               np.searchsorted(gsorted, games[row], "right")]
                model.zero_grad(set_to_none=True)
                for sl in _chunks(idx_np.size, chunk):
                    idx = torch.from_numpy(np.ascontiguousarray(idx_np[sl])).to(dev)
                    terms = _policy_terms(model, D, idx, config, clip, amp)
                    terms["L_pol"].backward()          # 已除以整批的 N
                _gather()
                with torch.no_grad():
                    norm2[row] = float(flat.double().pow(2).sum().item())
                    gbar += flat.double()
                    if projs is not None:
                        for si, pr in enumerate(projs):
                            P[si, row] = pr(flat).double().cpu().numpy()
                    else:
                        P[0, row] = flat.double().cpu().numpy()
            # 整批梯度：不分组，一次多 chunk 反传（校验 Σ_g G_g 与它一致）
            model.zero_grad(set_to_none=True)
            for sl in _chunks(D.n, chunk):
                idx = torch.arange(sl.start, sl.stop, device=dev)
                terms = _policy_terms(model, D, idx, config, clip, amp)
                terms["L_pol"].backward()
            _gather()
            G_full = flat.double().cpu().numpy().copy()
    finally:
        model.zero_grad(set_to_none=True)
        model.train(was_training)
    npad = int(projs[0].npad) if projs is not None else ntot
    del D
    # gbar 在循环里累加的是总和；这里除以 m 得到 ḡ
    gbar_mean = (gbar.cpu().numpy() / max(m, 1)) if m > 0 else gbar.cpu().numpy()
    return {"P": P, "norm2": norm2, "gbar": gbar_mean, "G_full": G_full,
            "games": [int(g) for g in games], "names": names, "k": int(k), "ntot": ntot,
            "npad": npad, "n_seeds": len(seeds), "seeds": seeds}


def batch_mean_gradient(model: Any, batch: PPOBatch, config: PPOConfig, *, device: Optional[Any] = None,
                        chunk: int = 512, fp32: bool = True) -> np.ndarray:
    """整批平均梯度 ``ḡ = (1/N)Σ_i ∇ℓ_i``（策略项，整批归一化优势），策略参数的扁平向量（float64）。

    与 :func:`per_game_gradients` 的 ``G_full / m`` 同一个量，但只做一次不分组的反传（不逐局），用于
    「同一批数据在不同权重上的梯度方向」这类比较。
    """
    torch = _torch()
    dev = torch.device(device if device is not None else getattr(config, "device", "cpu"))
    _check_batch_supported(batch)
    names = param_scopes(model)["policy"]
    named = dict(model.named_parameters())
    params = [named[n] for n in names]
    D = _DeviceBatch(batch, dev)
    was_training = model.training
    model.eval()
    try:
        with _matmul_precision(fp32):
            amp = _amp_ctx(config, dev, fp32)
            model.zero_grad(set_to_none=True)
            for sl in _chunks(D.n, chunk):
                idx = torch.arange(sl.start, sl.stop, device=dev)
                terms = _policy_terms(model, D, idx, config, float(config.clip), amp)
                terms["L_pol"].backward()            # 已除以整批的 N：这是 Σ_g G_g
            with torch.no_grad():
                out = torch.cat([(p.grad.reshape(-1) if p.grad is not None else torch.zeros(p.numel(), device=dev))
                                 .to(torch.float64) for p in params]).cpu().numpy().copy()
        out /= max(int(np.unique(np.asarray(batch.game_ids)).size), 1)   # 再除以局数得 ḡ
    finally:
        model.zero_grad(set_to_none=True)
        model.train(was_training)
    del D
    return out


def lag_field(models: Dict[str, Any], batches: Dict[str, PPOBatch], config: PPOConfig, *,
              device: Optional[Any] = None, owners: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """每个「权重 × 数据」组合的平均梯度，以及它们两两的余弦。

    用来回答：数据比权重旧一个版本（lag = 1）时，首步梯度里有多少是**与数据无关、只依赖
    「权重离数据策略有多远」的相干分量**（把权重拉回数据策略的恢复力），又有多少是在线信噪比意义上的
    真信号。两批**不同**的旧数据在同一权重上的梯度若高度对齐（余弦接近 1），而同一批数据在新旧两个
    权重上方向相反，就是恢复力。

    ``owners``（数据 → 采集它的权重名）给定时再算差分 ``Δ(θ, b) = ḡ(θ, b) − ḡ(owner(b), b)``，即同一批数据
    在「当前权重」与「采集它的权重」上的梯度之差：它去掉了一批数据自己的在线梯度（信号 + 噪声），剩下的
    应当只依赖 (θ_采集, θ_当前)。同时给出 ``Δ(θ, b)`` 与参数位移 ``θ − θ_采集`` 的余弦。
    """
    keys_m, keys_b = list(models), list(batches)
    g = {(m, b): batch_mean_gradient(models[m], batches[b], config, device=device) for m in keys_m for b in keys_b}
    cos = {(m1, b1, m2, b2): float(g[(m1, b1)] @ g[(m2, b2)]
                                  / max(np.linalg.norm(g[(m1, b1)]) * np.linalg.norm(g[(m2, b2)]), 1e-300))
           for (m1, b1) in g for (m2, b2) in g}
    out: Dict[str, Any] = {"models": keys_m, "batches": keys_b,
                           "norm": {f"{m}|{b}": float(np.linalg.norm(g[(m, b)])) for (m, b) in g}, "cos": cos}
    if owners:
        torch = _torch()
        own = {b: owners.get(b) for b in keys_b}
        delta = {(m, b): g[(m, b)] - g[(own[b], b)] for m in keys_m for b in keys_b
                 if own[b] is not None and m != own[b]}
        flat = {}
        for m in keys_m:
            named = dict(models[m].named_parameters())
            flat[m] = np.concatenate([named[n].detach().reshape(-1).to(torch.float64).cpu().numpy()
                                      for n in param_scopes(models[m])["policy"]])
        dth = {(m, o): flat[m] - flat[o] for m in keys_m for o in keys_m if m != o}

        def _cos(a: np.ndarray, b: np.ndarray) -> float:
            return float(a @ b / max(np.linalg.norm(a) * np.linalg.norm(b), 1e-300))
        out["owners"] = {b: str(v) for b, v in own.items() if v is not None}
        out["delta_norm"] = {f"{m}|{b}": float(np.linalg.norm(v)) for (m, b), v in delta.items()}
        out["delta_cos"] = {f"{m1}|{b1}|{m2}|{b2}": _cos(v1, v2) for (m1, b1), v1 in delta.items()
                            for (m2, b2), v2 in delta.items()}
        out["delta_cos_with_dtheta"] = {f"{m}|{b}": _cos(v, dth[(m, own[b])]) for (m, b), v in delta.items()}
        out["dtheta_norm"] = {f"{m}|{o}": float(np.linalg.norm(v)) for (m, o), v in dth.items()}
    return out


def render_lag_field(res: Dict[str, Any], notes: Optional[Dict[str, Any]] = None) -> str:
    """把 :func:`lag_field` 的结果渲染成 Markdown。"""
    L: List[str] = []
    L.append("# lag = 1 时首步梯度的方向 — 平均梯度在「权重 × 数据」上的余弦")
    L.append("")
    L.append("每个组合算整批平均梯度 ``ḡ = (1/N)Σ_i ∇ℓ_i``（策略项，整批归一化优势，全精度）。"
             "行、列的标签是「权重 ← 数据」。")
    L.append("")
    L.append("| 组合 | ‖ḡ‖ |")
    L.append("|---|---:|")
    for k, v in res["norm"].items():
        m, b = k.split("|")
        L.append(f"| {m} ← {b} | {_sci(v)} |")
    L.append("")
    L.append("| 余弦 | " + " | ".join(f"{m} ← {b}" for m in res["models"] for b in res["batches"]) + " |")
    L.append("|---|" + "---:|" * (len(res["models"]) * len(res["batches"])))
    for m1 in res["models"]:
        for b1 in res["batches"]:
            cells = [f"{res['cos'][(m1, b1, m2, b2)]:+.3f}" for m2 in res["models"] for b2 in res["batches"]]
            L.append(f"| **{m1} ← {b1}** | " + " | ".join(cells) + " |")
    if res.get("delta_cos"):
        L.append("")
        L.append("## 差分：同一批数据在「当前权重」与「采集它的权重」上的梯度之差")
        L.append("")
        L.append("Δ(θ, b) = ḡ(θ, b) − ḡ(θ_采集(b), b)。它去掉了这批数据自己的在线梯度（信号 + 噪声），"
                 "只应依赖 (θ_采集, θ_当前)。")
        L.append("")
        L.append("| 差分 | ‖Δ‖ | 与参数位移 θ − θ_采集 的余弦 |")
        L.append("|---|---:|---:|")
        for k, v in res["delta_norm"].items():
            m, b = k.split("|")
            L.append(f"| {m} ← {b} | {_sci(v)} | {res['delta_cos_with_dtheta'][k]:+.3f} |")
        L.append("")
        dks = list(res["delta_norm"])
        L.append("| 余弦 | " + " | ".join(dks) + " |")
        L.append("|---|" + "---:|" * len(dks))
        for k1 in dks:
            L.append(f"| **{k1}** | " + " | ".join(f"{res['delta_cos'][k1 + '|' + k2]:+.3f}" for k2 in dks) + " |")
        L.append("")
        L.append("参数位移：")
        for k, v in res.get("dtheta_norm", {}).items():
            m, o = k.split("|")
            L.append(f"- ‖θ({m}) − θ({o})‖ = {_sci(v)}（策略参数，14.8M 维）")
    if notes:
        L.append("")
        L.append("## 说明")
        L.append("")
        for k, v in notes.items():
            L.append(f"- {k}：{v}")
    L.append("")
    return "\n".join(L)


# ══════════════════════════════════════════════════════════════════════════
# 3. 纯 numpy 的估计量（测试与投影后的向量共用）
# ══════════════════════════════════════════════════════════════════════════

def noise_stats_exact(G: np.ndarray) -> Dict[str, Any]:
    """由逐局梯度 ``G[m, d]`` 算 ``ḡ``、``tr(Σ_game)`` 的无偏估计、逐局范数。

    ``Σ_game = Cov(G_g)``；无偏估计是样本协方差的迹 ``tr(Σ_game) = Σ_g‖G_g − ḡ‖² / (m − 1)``
    （``E‖ḡ − g‖² = tr(Σ_game)/m``，§8.1）。注意任务书里写的 ``m/(m−1)·Σ_g`` 多了一个因子 m，
    那样不是无偏的：合成高斯梯度上它给出 ``m·d·σ²`` 而不是 ``d·σ²``（见单测）。
    """
    G = np.asarray(G, dtype=np.float64)
    m = int(G.shape[0])
    gbar = G.mean(axis=0) if m else np.zeros(G.shape[1])
    out: Dict[str, Any] = {"m": m, "gbar_norm2": float(gbar @ gbar),
                           "game_norm2": (G * G).sum(axis=1)}
    out["tr_sigma_game"] = (float(((G - gbar) ** 2).sum() / (m - 1)) if m > 1 else None)
    return out


def _pair_stats(M: np.ndarray) -> Tuple[float, float]:
    """组均值矩阵 ``M[G, k]``：所有不同组对的平均内积与平均平方差。"""
    G = int(M.shape[0])
    Q = float((M * M).sum())
    S = M.sum(axis=0)
    ip = (float(S @ S) - Q) / (G * (G - 1))
    return ip, 2.0 * Q / G - 2.0 * ip


def half_split_inner_products(P: np.ndarray, n_splits: int = 200,
                              rng: Optional[np.random.Generator] = None) -> Dict[str, np.ndarray]:
    """对半分组：每次随机把 m 局分成两半，``⟨G_A, G_B⟩`` 是 ``‖g‖²`` 的无偏估计。"""
    rng = rng or np.random.default_rng(0)
    Pm = np.asarray(P, dtype=np.float64)
    m = int(Pm.shape[0])
    if m < 4:
        raise ValueError("对半分组至少需要 4 局")
    half = m // 2
    ips = np.empty(int(n_splits))
    diffs = np.empty(int(n_splits))
    for s in range(int(n_splits)):
        perm = rng.permutation(m)
        X = Pm[perm[:half]].mean(axis=0)
        Y = Pm[perm[half:2 * half]].mean(axis=0)
        ips[s] = float(X @ Y)
        diffs[s] = float(((X - Y) ** 2).sum())
    return {"ip": ips, "diff": diffs, "b": half, "n_splits": int(n_splits)}


def snr2_curve(P: np.ndarray, b_list: Sequence[int] = DEFAULT_B_LIST, n_splits: int = 200,
               rng: Optional[np.random.Generator] = None) -> Dict[int, np.ndarray]:
    """``SNR²(b) = 2·⟨G_k, G_l⟩ / ‖G_k − G_l‖²``（k、l 是两个不同的 b 局组）。

    每次随机把 m 局分组（只用 ``floor(m/b)·b`` 局，组数 ≥ 2 才算），返回 ``b -> [n_splits]``。
    """
    rng = rng or np.random.default_rng(0)
    Pm = np.asarray(P, dtype=np.float64)
    m = int(Pm.shape[0])
    out: Dict[int, np.ndarray] = {}
    for b in b_list:
        b = int(b)
        n_groups = m // b
        if b < 1 or n_groups < 2:
            continue
        vals = np.empty(int(n_splits))
        for s in range(int(n_splits)):
            perm = rng.permutation(m)[:n_groups * b]
            M = Pm[perm].reshape(n_groups, b, -1).mean(axis=1)
            ip, diff = _pair_stats(M)
            vals[s] = 2.0 * ip / diff if diff > 0 else np.nan
        out[b] = vals
    return out


def interpolate_b_crit(b_list: Sequence[int], snr2_mean: Sequence[float]) -> Dict[str, Any]:
    """SNR² = 1 对应的 b：相邻两点间线性插值；超出范围给出 ``"< 1"`` / ``"> bmax"``。"""
    pts = [(int(b), float(y)) for b, y in zip(b_list, snr2_mean) if y == y]
    if not pts:
        return {"b_crit": None, "range": "no data", "b_crit_log_interp": None}
    if pts[0][1] >= 1.0:
        return {"b_crit": None, "range": f"< {pts[0][0]}", "b_crit_log_interp": None}
    if pts[-1][1] < 1.0:
        return {"b_crit": None, "range": f"> {pts[-1][0]}", "b_crit_log_interp": None}
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if y0 < 1.0 <= y1:
            lin = x0 + (1.0 - y0) * (x1 - x0) / (y1 - y0)
            with np.errstate(divide="ignore", invalid="ignore"):
                lg = (math.exp(math.log(x0) + (1.0 - y0) * (math.log(x1) - math.log(x0)) / (y1 - y0))
                      if x0 > 0 else None)
            return {"b_crit": float(lin), "range": "in range", "bracket": [x0, x1],
                    "b_crit_log_interp": float(lg)}
    return {"b_crit": None, "range": "unknown", "b_crit_log_interp": None}


def _fit_through_origin(bs: Sequence[int], ys: Sequence[float]) -> Dict[str, Any]:
    """``SNR²(b) = b / B``：过原点最小二乘（权重 b²）给出 ``B = 1/slope``。"""
    b = np.asarray(bs, dtype=np.float64)
    y = np.asarray(ys, dtype=np.float64)
    slope = float((b * y).sum() / max((b * b).sum(), 1e-300))
    pred = slope * b
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float((y ** 2).sum())
    return {"slope": slope, "B_fit": (1.0 / slope) if slope > 0 else None,
            "r2": (1.0 - ss_res / ss_tot) if ss_tot > 0 else None}


def _noise_section(gr: Dict[str, Any], *, n_splits: int, b_list: Sequence[int],
                   rng: np.random.Generator, games_per_step: Optional[float]) -> Dict[str, Any]:
    """把逐局梯度变成报告里的 ``grad_noise`` 段（精确量 + 每个投影种子的估计 + 种子间离散度）。"""
    gbar = np.asarray(gr["gbar"], dtype=np.float64)
    norm2 = np.asarray(gr["norm2"], dtype=np.float64)
    m = int(norm2.size)
    out: Dict[str, Any] = {
        "m_games": m,
        "n_policy_params": int(gr["ntot"]), "proj_dim_per_seed": int(gr["k"]),
        "proj_pad_dim": int(gr["npad"]), "proj_seeds": [int(s) for s in gr["seeds"]],
        "proj_is_lossless": bool(gr["k"] == gr["ntot"]),
        "game_norm2": {**_mean_std(norm2.tolist()), "min": float(norm2.min()),
                       "max": float(norm2.max()), "sum": float(norm2.sum()),
                       "p50": float(np.median(norm2))},
        "sum_consistency_rel_err": float(np.linalg.norm(m * gbar - gr["G_full"])
                                         / max(np.linalg.norm(gr["G_full"]), 1e-300)),
        "gbar_vs_full_rel_err": float(np.linalg.norm(gbar - gr["G_full"] / max(m, 1))
                                      / max(np.linalg.norm(gr["G_full"]) / max(m, 1), 1e-300)),
    }
    if m > 1:
        gbar_norm2 = float(gbar @ gbar)
        # Σ_g‖G_g − ḡ‖² = Σ_g‖G_g‖² − m‖ḡ‖²；无偏估计再除以 (m − 1)
        tr = float((norm2.sum() - m * gbar_norm2) / (m - 1))
        g_identity = gbar_norm2 - tr / m
        out["exact"] = {"gbar_norm2": gbar_norm2, "tr_sigma_game": tr, "tr_over_m": tr / m,
                        # E‖ḡ‖² = ‖g‖² + tr(Σ)/m 的反解。‖ḡ‖² 与 tr(Σ) 都是精确累加的量，所以这不需要投影；
                        # 对半分组内积是它的投影版交叉核对
                        "g_norm2_from_gbar": g_identity,
                        "b_simple": (tr / g_identity) if g_identity > 0 else None}
    per_seed: List[Dict[str, Any]] = []
    for si in range(int(gr["P"].shape[0])):
        P = gr["P"][si]
        st = noise_stats_exact(P)
        ratio = ((P * P).sum(axis=1) / np.maximum(norm2, 1e-300)) if m else np.zeros(0)
        hs = half_split_inner_products(P, n_splits, rng)
        curve = snr2_curve(P, b_list, n_splits, rng)
        bs = sorted(curve)
        snr_mean = [float(np.nanmean(curve[b])) for b in bs]
        tr_p = float(st["tr_sigma_game"]) if st["tr_sigma_game"] is not None else float("nan")
        g_half = float(hs["ip"].mean())
        seed_out: Dict[str, Any] = {
            "seed": int(gr["seeds"][si]),
            "projection": {"norm_ratio_sq": {**_mean_std(ratio.tolist()),
                                             "min": float(ratio.min()) if m else None,
                                             "max": float(ratio.max()) if m else None},
                           "gbar_norm_ratio_sq": float(st["gbar_norm2"] / max(gbar_norm2, 1e-300))
                           if m > 1 else None},
            "tr_sigma_game": tr_p,
            "gbar_norm2": float(st["gbar_norm2"]),
            "g_norm2_half_split": {"mean": g_half, **_mean_std(hs["ip"].tolist()),
                                   "se_of_mean": float(hs["ip"].std(ddof=1) / math.sqrt(hs["ip"].size)),
                                   "b_per_half": int(hs["b"]), "n_splits": int(hs["n_splits"])},
            "snr2_half_split": float(2.0 * hs["ip"].mean() / hs["diff"].mean()),
            "snr2": [{"b": int(b), "mean": float(np.nanmean(curve[b])),
                      "std": float(np.nanstd(curve[b], ddof=1)),
                      "p05": float(np.nanpercentile(curve[b], 5)),
                      "p95": float(np.nanpercentile(curve[b], 95)),
                      "n_splits": int(np.isfinite(curve[b]).sum())} for b in bs],
            "b_crit": interpolate_b_crit(bs, snr_mean),
            "b_simple": float(tr_p / g_half) if g_half > 0 else None,
            "snr2_over_b_fit": _fit_through_origin(bs, snr_mean),
        }
        if games_per_step:
            seed_out["snr2_at_step_games"] = {
                "b": float(games_per_step),
                # SNR²(b) = b·‖g‖²/tr(Σ)（组彼此独立时精确成立）
                "from_half_split": float(games_per_step * g_half / tr_p) if tr_p > 0 else None}
        per_seed.append(seed_out)
    out["per_seed"] = per_seed
    if len(per_seed) > 1:
        # 种子间的离散度 = 投影误差的经验估计（同一条梯度、不同随机方向）
        def _spread(key: str) -> Dict[str, float]:
            vals = []
            for s_ in per_seed:
                v = s_
                for part in key.split("."):
                    v = v[part]
                vals.append(float(v))
            return {"values": vals, "mean": float(np.mean(vals)),
                    "rel_std": float(np.std(vals, ddof=1) / abs(np.mean(vals))) if np.mean(vals) != 0 else None}
        out["across_seeds"] = {
            "g_norm2_half_split": _spread("g_norm2_half_split.mean"),
            "tr_sigma_game": _spread("tr_sigma_game"),
        }
        snr_lists = [[e["mean"] for e in s_["snr2"]] for s_ in per_seed]
        out["across_seeds"]["snr2_at_b"] = {
            str(per_seed[0]["snr2"][j]["b"]): {
                "values": [float(x[j]) for x in snr_lists],
                "mean": float(np.mean([x[j] for x in snr_lists])),
                "rel_std": float(np.std([x[j] for x in snr_lists], ddof=1)
                                 / abs(np.mean([x[j] for x in snr_lists])))
                if np.mean([x[j] for x in snr_lists]) != 0 else None}
            for j in range(len(per_seed[0]["snr2"]))}
    return out


# ══════════════════════════════════════════════════════════════════════════
# 4. 优势残差
# ══════════════════════════════════════════════════════════════════════════

def advantage_residual(batch: PPOBatch, rank_ce: Optional[np.ndarray] = None,
                       value_now: Optional[np.ndarray] = None) -> Dict[str, Any]:
    """``Var(u − V)/Var(u)``（全体与按回合桶）；``u = 1 − 2(r−1)/7``，``V`` 取 batch 里的 ``values``。

    ``resid_ratio_within`` 的分母是桶内的 ``Var(u)``，``resid_ratio_vs_global_var_u`` 的分母是
    全体的 ``Var(u)``（§6.3 用的口径）。``rank_ce`` / ``value_now`` 来自当前权重的前向（可选）。
    """
    u = utility_from_rank(np.asarray(batch.ranks, dtype=np.int64)).astype(np.float64)
    v = np.asarray(batch.values, dtype=np.float64)
    e = u - v
    adv = np.asarray(batch.advantages, dtype=np.float64)
    turns = np.asarray(batch.turns, dtype=np.int64)
    var_u_all = float(np.var(u))

    def _stats(mask: np.ndarray) -> Dict[str, Any]:
        if not mask.any():
            return {"n": 0}
        uu, vv, ee, aa = u[mask], v[mask], e[mask], adv[mask]
        out: Dict[str, Any] = {
            "n": int(mask.sum()),
            "share_of_decisions": float(mask.mean()),
            "var_u": float(np.var(uu)), "mean_u": float(uu.mean()),
            "mean_rank": float(np.asarray(batch.ranks)[mask].mean()),
            "var_v": float(np.var(vv)), "mean_v": float(vv.mean()),
            "var_resid": float(np.var(ee)), "mean_resid": float(ee.mean()),
            "mse_resid": float((ee ** 2).mean()),
            "var_adv_raw": float(np.var(aa)), "mean_adv_raw": float(aa.mean()),
            "resid_ratio_within": float(np.var(ee) / np.var(uu)) if np.var(uu) > 0 else None,
            "resid_ratio_vs_global_var_u": float(np.var(ee) / var_u_all) if var_u_all > 0 else None,
        }
        if rank_ce is not None:
            out["rank_ce"] = float(np.asarray(rank_ce, dtype=np.float64)[mask].mean())
        if value_now is not None:
            out["value_now_absdiff_mean"] = float(np.abs(
                np.asarray(value_now, dtype=np.float64)[mask] - vv).mean())
        return out

    out: Dict[str, Any] = {"all": _stats(np.ones(u.size, dtype=bool)),
                           "var_u_global": var_u_all,
                           "var_adv_raw_all": float(np.var(adv)),
                           "turn_min": int(turns.min()), "turn_max": int(turns.max())}
    labels = [t[0] for t in TURN_BUCKETS]
    for i, (label, lo, hi) in enumerate(TURN_BUCKETS):
        lower = (turns <= hi) if i == 0 else ((turns >= lo) & (turns <= hi))
        out[f"turn_{label}"] = _stats(lower)
    out["turn_0_count"] = int((turns == 0).sum())
    out["turn_buckets"] = labels
    return out


# ══════════════════════════════════════════════════════════════════════════
# 5. 各损失项的梯度 / 一步 Adam 的策略 KL / KL 地板
# ══════════════════════════════════════════════════════════════════════════

def loss_term_gradients(model: Any, batch: PPOBatch, config: PPOConfig, *,
                        device: Optional[Any] = None, chunk: int = 512,
                        fp32: bool = False) -> Dict[str, Any]:
    """策略项 / 价值项 / 熵项各自的整批梯度（``all`` 范围的扁平向量），按范围给出范数与余弦。

    - 策略项 ``L_pol = Σ_i valid_i·ℓ_i / N``（整批归一化优势）；
    - 价值项 ``value_coef · mean_i CE(rank_i)``（全部样本，含 forced，同 ``ppo_losses``）；
    - 熵项 ``−entropy_coef · H``（按它在 ``total`` 里的符号）。三者之和 = ∇total（基线无其它项）。
    """
    torch = _torch()
    dev = torch.device(device if device is not None else getattr(config, "device", "cpu"))
    _check_batch_supported(batch)
    scopes = param_scopes(model)
    names = scopes["all"]
    named = dict(model.named_parameters())
    params = [named[n] for n in names]
    sizes = [int(p.numel()) for p in params]
    offs = np.concatenate([[0], np.cumsum(sizes)]).astype(np.int64)
    ntot = int(offs[-1])
    D = _DeviceBatch(batch, dev)
    grads = {k: torch.zeros(ntot, dtype=torch.float64, device=dev) for k in ("policy", "value", "entropy")}
    sums = {"policy_loss": 0.0, "value_loss": 0.0, "entropy": 0.0}
    was_training = model.training
    model.eval()
    try:
        with _matmul_precision(fp32):
            amp = _amp_ctx(config, dev, fp32)
            clip = float(config.clip)
            for sl in _chunks(D.n, chunk):
              idx = torch.arange(sl.start, sl.stop, device=dev)
              model.zero_grad(set_to_none=True)
              terms = _policy_terms(model, D, idx, config, clip, amp)
              L_val_term = float(config.value_coef) * terms["L_val"]
              L_ent_term = -float(config.entropy_coef) * terms["L_ent"]
              w = float(sl.stop - sl.start) / D.n
              sums["policy_loss"] += float(terms["L_pol"].item())
              sums["value_loss"] += float(terms["L_val"].item()) * w
              sums["entropy"] += float(terms["L_ent"].item()) * w
              for key, loss in (("policy", terms["L_pol"]), ("value", L_val_term), ("entropy", L_ent_term)):
                  loss.backward(retain_graph=(key != "entropy"))
                  with torch.no_grad():
                      off = 0
                      for p, sz in zip(params, sizes):
                          if p.grad is not None:
                              grads[key][off:off + sz] += p.grad.reshape(-1).to(torch.float64)
                          off += sz
                      model.zero_grad(set_to_none=True)
    finally:
        model.zero_grad(set_to_none=True)
        model.train(was_training)
    del D
    vecs = {**grads, "total": grads["policy"] + grads["value"] + grads["entropy"]}

    def _sub(mask: torch.Tensor) -> Dict[str, Any]:
        o: Dict[str, Any] = {"n_params": int(mask.sum().item())}
        for key in ("policy", "value", "entropy", "total"):
            o[f"norm_{key}"] = float(vecs[key][mask].norm().item())
        gp, gv = grads["policy"][mask], grads["value"][mask]
        denom = (gp.norm() * gv.norm()).item()
        o["cos_policy_value"] = float((gp @ gv).item() / denom) if denom > 0 else None
        o["value_share_of_total_norm"] = (o["norm_value"] / o["norm_total"]) if o["norm_total"] > 0 else None
        o["value_share_of_total_sqnorm"] = ((o["norm_value"] / o["norm_total"]) ** 2
                                            ) if o["norm_total"] > 0 else None
        o["policy_share_of_total_sqnorm"] = ((o["norm_policy"] / o["norm_total"]) ** 2
                                             ) if o["norm_total"] > 0 else None
        return o

    out: Dict[str, Any] = {"loss": sums, "value_coef": float(config.value_coef),
                           "entropy_coef": float(config.entropy_coef), "scopes": {}}
    pos = {n: (int(offs[i]), int(offs[i + 1])) for i, n in enumerate(names)}
    for scope in ("trunk", "policy", "all"):
        mask = torch.zeros(ntot, dtype=torch.bool, device=dev)
        for n in scopes[scope]:
            mask[pos[n][0]:pos[n][1]] = True
        out["scopes"][scope] = _sub(mask)
    return out


def _adam_like(model_copy: Any, optimizer: Any, config: PPOConfig) -> Tuple[Any, Dict[str, Any]]:
    """在模型副本上建一个**空状态**的 Adam，超参取自当前 optimizer（没有则取 config.lr 与 Adam 默认）。"""
    torch = _torch()
    pg = (optimizer.param_groups[0] if optimizer is not None and optimizer.param_groups else {})
    hyper = {"lr": float(pg.get("lr", config.lr)),
             "betas": [float(x) for x in pg.get("betas", (0.9, 0.999))],
             "eps": float(pg.get("eps", 1e-8)),
             "weight_decay": float(pg.get("weight_decay", 0.0)),
             "amsgrad": bool(pg.get("amsgrad", False))}
    opt = torch.optim.Adam(model_copy.parameters(), lr=hyper["lr"], betas=tuple(hyper["betas"]),
                           eps=hyper["eps"], weight_decay=hyper["weight_decay"],
                           amsgrad=hyper["amsgrad"])
    return opt, hyper


def policy_kl_between(model_pre: Any, model_new: Any, D: _DeviceBatch, idx: Any,
                      config: PPOConfig, amp: Any, chunk: int = 512) -> Dict[str, float]:
    """``model_new`` 相对 ``model_pre`` 与 record 的策略 KL（valid 加权），在 ``idx`` 上算。

    - ``approx_kl_vs_record``：``mean(old_logprob − logp_new)``，与 ``train_ppo`` 的 ``approx_kl`` 同式；
    - ``approx_kl_vs_pre``：``mean(logp_pre − logp_new)``，只含这一步自己造成的 KL；
    - ``k3_vs_pre``：``mean(exp(logp_new − logp_pre) − 1)``（非负的 k3 估计）；
    - ``exact_kl_vs_pre``：全分布 ``KL(π_pre ‖ π_new)``。
    """
    torch = _torch()
    idx = torch.as_tensor(idx)
    acc = {"approx_kl_vs_record": 0.0, "approx_kl_vs_pre": 0.0, "k3_vs_pre": 0.0, "exact_kl_vs_pre": 0.0}
    denom = 0.0
    with torch.no_grad():
        # 分块前向：整批一次前向会在 card embedding 上产生 [n, 16, d] 级别的大张量
        for a in range(0, int(idx.numel()), max(1, int(chunk))):
            sub = idx[a:a + int(chunk)]
            logp_pre, alp_pre, _ = _logp_alp(model_pre, D, sub, config, amp)
            logp_new, alp_new, _ = _logp_alp(model_new, D, sub, config, amp)
            valid = D.VALID[sub]
            m = D.M[sub]
            diff = torch.where(m, logp_pre - logp_new, torch.zeros_like(logp_pre))
            acc["approx_kl_vs_record"] += float(((D.OLP[sub] - alp_new) * valid).sum().item())
            acc["approx_kl_vs_pre"] += float(((alp_pre - alp_new) * valid).sum().item())
            acc["k3_vs_pre"] += float(((torch.exp(alp_new - alp_pre) - 1.0) * valid).sum().item())
            acc["exact_kl_vs_pre"] += float((((logp_pre.exp() * diff).sum(dim=-1)) * valid).sum().item())
            denom += float(valid.sum().item())
    return {k: (v / denom if denom > 0 else float("nan")) for k, v in acc.items()}


def _logp_alp(model: Any, D: _DeviceBatch, idx: Any, config: PPOConfig, amp: Any) -> Any:
    logp, _rank, _sv = _forward(model, D, idx, amp)
    return logp, logp.gather(1, D.A[idx].unsqueeze(1)).squeeze(1), None


def one_step_policy_kl(model: Any, batch: PPOBatch, config: PPOConfig, *,
                       optimizer: Any = None, device: Optional[Any] = None,
                       chunk: int = 512, n_reps: int = 8, seed: int = 0,
                       variants: Sequence[str] = ("train_like", "full_batch")) -> Dict[str, Any]:
    """一步 Adam（空状态、当前 lr）之后 batch 上的策略 KL：「只价值项」对「完整损失」。

    - ``train_like``：与训练的第一个 Adam 步同口径——随机取 ``minibatch × grad_accum`` 个样本
      （512 × 4 = 2048），切成 512 的微批，优势在**每个微批内**归一化，损失用 ``ppo_losses``
      本体；重复 ``n_reps`` 次给出分布。KL 在同一个有效 minibatch 上算（与日志里的逐步 KL 同口径）。
    - ``full_batch``：整批一步（优势整批归一化），KL 在整批上算；噪声小但批量比真实步大。

    这是近似：真实 optimizer 带着动量历史，这里的 Adam 从空状态起。
    """
    torch = _torch()
    dev = torch.device(device if device is not None else getattr(config, "device", "cpu"))
    _check_batch_supported(batch)
    D = _DeviceBatch(batch, dev)
    amp = _amp_ctx(config, dev)
    rng = np.random.default_rng(int(seed))
    mb = max(1, int(config.minibatch))
    accum = max(1, int(getattr(config, "grad_accum", 1)))
    eff = mb * accum
    out: Dict[str, Any] = {"note": "近似：Adam 从空状态起一步（真实 optimizer 有动量历史）",
                           "max_grad_norm": float(config.max_grad_norm),
                           "variants": {}}

    if "train_like" in variants:
        reps: Dict[str, List[Dict[str, float]]] = {"value": [], "full": []}
        gns: Dict[str, List[float]] = {"value": [], "full": []}
        adam_hyper: Dict[str, Any] = {}
        for _ in range(int(n_reps)):
            order = rng.permutation(D.n)
            sel = order[:min(eff, D.n)]
            micro = [(a, b) for a, b in ((j * mb, min((j + 1) * mb, sel.size))
                                         for j in range(accum)) if a < b]
            for mode in ("value", "full"):
                m2 = copy.deepcopy(model)
                m2.eval()
                opt, adam_hyper = _adam_like(m2, optimizer, config)
                opt.zero_grad(set_to_none=True)
                for a, b in micro:
                    sub = np.ascontiguousarray(sel[a:b])
                    with amp:
                        res = ppo_losses(m2, batch, config, indices=sub)
                    loss = (float(config.value_coef) * res["value_loss"]
                            if mode == "value" else res["total"]) / float(len(micro))
                    loss.backward()
                gn = float(torch.nn.utils.clip_grad_norm_(m2.parameters(), float(config.max_grad_norm)))
                opt.step()
                gns[mode].append(gn)
                reps[mode].append(policy_kl_between(model, m2, D, sel, config, amp))
                del m2
        agg: Dict[str, Any] = {"n_reps": int(n_reps), "eff_minibatch": int(min(eff, D.n)),
                               "micro": int(mb), "grad_accum": int(accum), "adam": adam_hyper}
        for mode in ("value", "full"):
            agg[mode] = {k: {**_mean_std([r[k] for r in reps[mode]]),
                             "min": float(np.min([r[k] for r in reps[mode]])),
                             "max": float(np.max([r[k] for r in reps[mode]]))}
                         for k in reps[mode][0]}
            agg[mode]["grad_norm_before_clip"] = {**_mean_std(gns[mode]),
                                                  "min": float(np.min(gns[mode])),
                                                  "max": float(np.max(gns[mode]))}
        agg["ratio_value_over_full"] = {
            k: (float(np.mean([r[k] for r in reps["value"]]) / np.mean([r[k] for r in reps["full"]]))
                if np.mean([r[k] for r in reps["full"]]) != 0 else None)
            for k in reps["value"][0]}
        out["variants"]["train_like"] = agg
    if "full_batch" in variants:
        block: Dict[str, Any] = {}
        for mode in ("value", "full"):
            m2 = copy.deepcopy(model)
            m2.eval()
            opt, hyper = _adam_like(m2, optimizer, config)
            opt.zero_grad(set_to_none=True)
            for sl in _chunks(D.n, chunk):
                idx = torch.arange(sl.start, sl.stop, device=dev)
                terms = _policy_terms(m2, D, idx, config, float(config.clip), amp)
                w = float(sl.stop - sl.start) / D.n
                loss = (float(config.value_coef) * terms["L_val"] * w if mode == "value" else
                        terms["L_pol"] + float(config.value_coef) * terms["L_val"] * w
                        - float(config.entropy_coef) * terms["L_ent"])
                loss.backward()
            gn = float(torch.nn.utils.clip_grad_norm_(m2.parameters(), float(config.max_grad_norm)))
            opt.step()
            all_idx = torch.arange(D.n, device=dev)
            block[mode] = {"adam": hyper, "grad_norm_before_clip": gn}
            block[mode].update(policy_kl_between(model, m2, D, all_idx, config, amp))
            del m2
        block["ratio_value_over_full"] = {
            k: (float(block["value"][k] / block["full"][k]) if block["full"][k] != 0 else None)
            for k in ("approx_kl_vs_record", "approx_kl_vs_pre", "k3_vs_pre", "exact_kl_vs_pre")}
        out["variants"]["full_batch"] = block
    del D
    return out


def _floor_stats(old: np.ndarray, logp_now: np.ndarray, value_now: np.ndarray,
                 values_rec: np.ndarray, valid: np.ndarray, clip: float) -> Dict[str, Any]:
    """record 与重算结果的逐样本比较（valid 加权；``old − logp_now`` 的均值即 ``approx_kl``）。"""
    diff = old - logp_now
    w = valid.astype(np.float64)
    n_v = max(float(w.sum()), 1.0)

    def _wmean(x: np.ndarray) -> float:
        return float((x * w).sum() / n_v)

    mean_d = _wmean(diff)
    ratio = np.exp(logp_now - old)
    return {
        "approx_kl_floor": mean_d,
        "approx_kl_floor_unweighted_all": float(diff.mean()),
        "diff_std_valid": float(np.sqrt(max(_wmean((diff - mean_d) ** 2), 0.0))),
        "diff_abs_mean_valid": _wmean(np.abs(diff)),
        "diff_abs_p95_valid": float(np.percentile(np.abs(diff[valid]), 95)) if valid.any() else None,
        "diff_abs_max_valid": float(np.abs(diff[valid]).max()) if valid.any() else None,
        "k3_floor": _wmean(np.exp(-diff) - 1.0),      # mean(exp(old − now) − 1)，可正可负
        "ratio_mean_valid": _wmean(ratio),
        "clip_frac_vs_record": _wmean((np.abs(ratio - 1.0) > float(clip)).astype(np.float64)),
        "value_absdiff_mean": float(np.abs(value_now - values_rec).mean()),
    }


def kl_floor(model: Any, batch: PPOBatch, config: PPOConfig, *, device: Optional[Any] = None,
             chunk: int = 512, forward_fn: Any = None, mb: Optional[int] = None,
             fp32_reference: bool = True) -> Dict[str, Any]:
    """用当前权重重算每条样本的 ``logp`` / 名次 CE / V，与 record 比较（数值地板 + 陈旧项）。

    - 主口径：给了 ``forward_fn``（trainer 的 ``train_forward.main``，即训练里 ``ppo_losses`` 走的
      编译前向）时，按训练相同的方式调用——固定 ``minibatch`` 形状、autocast、带 grad 调用（不回传）；
      没给时用 eager 前向（同样的 autocast 设置）。这是日志里第 0 步 ``approx_kl`` 的同口径量。
    - 参考口径（``fp32_reference``）：eager、不用 autocast、关掉 TF32 的全精度前向。actor 端就是
      这样算的 ``old_logprob``，所以这一路的差就是「与 actor 逐位一致」的程度。
    ``approx_kl_floor = mean_valid(old_logprob − logp_now)``：``lag = 0`` 时只是数值地板；
    ``lag ≥ 1`` 时还含「数据策略 vs 当前策略」的陈旧项。
    """
    torch = _torch()
    dev = torch.device(device if device is not None else getattr(config, "device", "cpu"))
    _check_batch_supported(batch)
    D = _DeviceBatch(batch, dev)
    was_training = model.training
    model.eval()

    def _pass(use_forward_fn: bool, fp32: bool) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        alps, ces, vals = [], [], []
        amp = _amp_ctx(config, dev, fp32)
        step = int(mb or config.minibatch) if use_forward_fn else int(chunk)
        with _matmul_precision(fp32):
            for sl in _chunks(D.n, step):
                idx = torch.arange(sl.start, sl.stop, device=dev)
                if use_forward_fn:
                    with torch.enable_grad(), amp:
                        out = forward_fn(D.X[idx], D.C[idx], D.M[idx])
                    logits, rank_logits, _sv = split_model_outputs(out)
                    logits, rank_logits = logits.float().detach(), rank_logits.float().detach()
                    logp = masked_log_softmax_torch(logits, D.M[idx])
                else:
                    with torch.no_grad(), amp:
                        logp, rank_logits, _sv = _forward(model, D, idx, amp)
                alp = logp.gather(1, D.A[idx].unsqueeze(1)).squeeze(1)
                ce = torch.nn.functional.cross_entropy(
                    rank_logits, (D.RANK[idx] - 1).clamp(0, N_RANKS - 1), reduction="none")
                alps.append(alp.detach().cpu().numpy())
                ces.append(ce.detach().cpu().numpy())
                vals.append(value_from_rank_logits_torch(rank_logits).detach().cpu().numpy())
        return (np.concatenate(alps).astype(np.float64), np.concatenate(ces).astype(np.float64),
                np.concatenate(vals).astype(np.float64))

    try:
        use_tf = forward_fn is not None
        logp_main, ce_main, val_main = _pass(use_tf, fp32=False)
        if fp32_reference:
            logp_ref, ce_ref, val_ref = _pass(False, fp32=True)
        else:
            logp_ref, ce_ref, val_ref = logp_main, ce_main, val_main
    finally:
        model.zero_grad(set_to_none=True)
        model.train(was_training)
    old = np.asarray(batch.old_logprobs, dtype=np.float64)
    valid = ~np.asarray(batch.forced, dtype=bool)
    values_rec = np.asarray(batch.values, dtype=np.float64)
    stats = _floor_stats(old, logp_main, val_main, values_rec, valid, config.clip)
    stats["rank_ce_mean"] = float(ce_main.mean())
    stats["forward_path"] = ("train_forward (compiled, fixed minibatch, autocast)"
                             if use_tf else "eager (autocast as config.amp)")
    out: Dict[str, Any] = {"stats": stats, "rank_ce": ce_main, "value_now": val_main,
                           "rank_ce_fp32": ce_ref, "value_now_fp32": val_ref}
    if fp32_reference:
        ref = _floor_stats(old, logp_ref, val_ref, values_rec, valid, config.clip)
        ref["rank_ce_mean"] = float(ce_ref.mean())
        ref["forward_path"] = "eager fp32 (no autocast, TF32 off) — 与 actor 同口径"
        out["stats_fp32_reference"] = ref
    del D
    return out


# ══════════════════════════════════════════════════════════════════════════
# 6. 总入口 / 报告
# ══════════════════════════════════════════════════════════════════════════

_SECTIONS = ("noise", "residual", "loss_grads", "step_kl", "floor")


def audit_batch(batch: PPOBatch, model: Any, config: PPOConfig, *, optimizer: Any = None,
                device: Optional[Any] = None, seed: int = 0, n_proj: int = 4096,
                proj_seeds: Sequence[int] = (0, 1, 2), n_splits: int = 200,
                b_list: Sequence[int] = DEFAULT_B_LIST, chunk: int = 512, step_reps: int = 8,
                step_variants: Sequence[str] = ("train_like", "full_batch"),
                record_version: Optional[int] = None, learner_version: Optional[int] = None,
                lag: Optional[int] = None, pipeline: Optional[bool] = None,
                notes: Optional[Dict[str, Any]] = None,
                sections: Sequence[str] = _SECTIONS, project: bool = True,
                grad_fp32: bool = True, train_forward: Any = None) -> Dict[str, Any]:
    """在一个 batch 上算全部诊断量，返回可 JSON 序列化的字典。

    对传入的 batch / 模型 / optimizer **只读**：不动参数、不建 optimizer 状态、不消耗全局 RNG
    （CPU/CUDA 的 RNG 状态在进出时复原）；模型上的 ``.grad`` 会被清空，``training`` 标志复原。

    数值口径：梯度两节（噪声尺度、损失项梯度）默认全精度（``grad_fp32``：不用 autocast、关 TF32），
    因为 ``‖g‖²`` 是两个相近的数相减；KL 地板与一步更新用训练自己的口径（``train_forward`` 是
    trainer 的编译前向，``step_kl`` 走 ``ppo_losses`` 本体）。
    """
    torch = _torch()
    dev = torch.device(device if device is not None else getattr(config, "device", "cpu"))
    was_training = model.training
    cpu_state = torch.get_rng_state()
    cuda_states = (torch.cuda.get_rng_state(dev) if dev.type == "cuda" else None)
    n = int(len(batch))
    valid_np = ~np.asarray(batch.forced, dtype=bool)
    games = np.unique(np.asarray(batch.game_ids, dtype=np.int64))
    result: Dict[str, Any] = {
        "schema": "hsbg.d1_audit.v1",
        "created": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "device": str(dev),
        "batch": {"samples": n, "valid_samples": int(valid_np.sum()),
                  "forced_samples": int((~valid_np).sum()), "games": int(games.size),
                  "episodes": int(np.unique(np.asarray(batch.episode_ids)).size),
                  "decisions_per_game_mean": float(n / max(games.size, 1)),
                  "turn_min": int(np.min(batch.turns)), "turn_max": int(np.max(batch.turns)),
                  "rank_hist": [int(x) for x in np.bincount(np.asarray(batch.ranks, dtype=np.int64),
                                                           minlength=N_RANKS + 1)[1:]]},
        "version": {"record_version": record_version, "learner_version": learner_version,
                    "lag": lag, "pipeline": pipeline,
                    "note": ("record 上没有权重版本号；版本取自整批的 collect meta（pool 的 "
                             "weights_version），lag = learner_version − record_version")},
        "config": {"lr": float(config.lr), "clip": float(config.clip), "value_coef": float(config.value_coef),
                   "entropy_coef": float(config.entropy_coef), "lam": float(config.lam),
                   "gamma": float(config.gamma), "minibatch": int(config.minibatch),
                   "grad_accum": int(getattr(config, "grad_accum", 1)),
                   "max_grad_norm": float(config.max_grad_norm), "amp": str(getattr(config, "amp", "off")),
                   "value_loss": str(config.value_loss)},
        "optimizer": ({"lr": float(optimizer.param_groups[0]["lr"]),
                       "betas": [float(x) for x in optimizer.param_groups[0]["betas"]],
                       "eps": float(optimizer.param_groups[0]["eps"]),
                       "state_len": int(len(optimizer.state_dict().get("state", {})))}
                      if optimizer is not None and optimizer.param_groups else None),
        "notes": dict(notes or {}),
        "numerics": {"grad_sections": ("fp32, TF32 off" if grad_fp32 else
                                       f"train numerics (amp={getattr(config, 'amp', 'off')})"),
                     "kl_floor_path": ("train_forward (compiled)" if (
                         train_forward is not None and getattr(train_forward, "active", False))
                         else f"eager (amp={getattr(config, 'amp', 'off')})"),
                     "step_kl": "ppo_losses 本体（训练口径）",
                     "matmul_precision_in_process": torch.get_float32_matmul_precision()},
        "timing_s": {},
    }
    rng = np.random.default_rng(int(seed))
    advn, adv_stats = normalize_advantages_whole_batch(batch.advantages, valid_np)
    result["adv_norm_whole_batch"] = adv_stats
    result["param_scopes"] = {k: len(v) for k, v in param_scopes(model).items()}
    floor_aux: Dict[str, Any] = {}
    t_all = time.time()
    try:
        model.eval()
        if "floor" in sections or "residual" in sections:
            t0 = time.time()
            use_tf = train_forward is not None and getattr(train_forward, "active", False)
            fl = kl_floor(model, batch, config, device=dev, chunk=chunk,
                          forward_fn=(train_forward.main if use_tf else None))
            # 名次 CE / V 用全精度参考口径（与 actor 同口径）
            floor_aux = {"rank_ce": fl["rank_ce_fp32"], "value_now": fl["value_now_fp32"]}
            result["kl_floor"] = fl["stats"]
            result["kl_floor_fp32_reference"] = fl.get("stats_fp32_reference")
            result["timing_s"]["floor"] = round(time.time() - t0, 2)
        if "residual" in sections:
            result["advantage_residual"] = advantage_residual(
                batch, floor_aux.get("rank_ce"), floor_aux.get("value_now"))
        if "noise" in sections:
            t0 = time.time()
            gr = per_game_gradients(model, batch, config, device=dev, chunk=chunk, n_proj=n_proj,
                                    proj_seeds=proj_seeds, project=project, fp32=grad_fp32)
            games_per_step = (float(min(int(config.minibatch) * int(getattr(config, "grad_accum", 1)), n))
                              / (float(valid_np.sum()) / max(games.size, 1)))
            result["grad_noise"] = _noise_section(gr, n_splits=n_splits, b_list=b_list, rng=rng,
                                                  games_per_step=games_per_step)
            result["timing_s"]["noise"] = round(time.time() - t0, 2)
        if "loss_grads" in sections:
            t0 = time.time()
            result["loss_grads"] = loss_term_gradients(model, batch, config, device=dev, chunk=chunk,
                                                       fp32=grad_fp32)
            result["timing_s"]["loss_grads"] = round(time.time() - t0, 2)
        if "step_kl" in sections:
            t0 = time.time()
            result["step_kl"] = one_step_policy_kl(
                model, batch, config, optimizer=optimizer, device=dev, chunk=int(config.minibatch),
                n_reps=step_reps, seed=int(seed) + 1, variants=step_variants)
            result["timing_s"]["step_kl"] = round(time.time() - t0, 2)
        if dev.type == "cuda":
            import gc  # noqa: PLC0415
            gc.collect()
            torch.cuda.empty_cache()      # 与 actor 共用一张卡：把各节的缓存还回去
    finally:
        model.zero_grad(set_to_none=True)
        model.train(was_training)
        torch.set_rng_state(cpu_state)
        if cuda_states is not None:
            torch.cuda.set_rng_state(cuda_states, dev)
    result["timing_s"]["total"] = round(time.time() - t_all, 2)
    return to_jsonable(result)


def _f(x: Any, nd: int = 4, scale: float = 1.0) -> str:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return "—"
    return f"{float(x) * scale:.{nd}f}"


def _sci(x: Any) -> str:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return "—"
    return f"{float(x):.3e}"


def render_markdown(res: Dict[str, Any]) -> str:
    """把 :func:`audit_batch` 的结果渲染成一份中文 Markdown 摘要。"""
    b = res["batch"]
    v = res["version"]
    L: List[str] = []
    L.append(f"# D1 度量审计 — `{res.get('tag', '')}`")
    L.append("")
    L.append(f"生成于 {res['created']}；设备 `{res['device']}`。口径见 `hsbg/az/train/d1_audit.py` 与 "
             "`docs/RL_FORMALIZATION.md` §8.4 / §17 S1。全部在 θ_old（当前 learner 权重）上计算，"
             "优势归一化用整批统计。")
    L.append("")
    L.append("## 0. 批次与版本")
    L.append("")
    L.append(f"- 样本 {b['samples']:,}（有效 {b['valid_samples']:,}，forced {b['forced_samples']:,}）；"
             f"局数 {b['games']}；每局 {b['decisions_per_game_mean']:.1f} 个决策；回合 {b['turn_min']}–{b['turn_max']}。")
    L.append(f"- record 版本 {v.get('record_version')}，learner 版本 {v.get('learner_version')}，"
             f"lag = {v.get('lag')}，pipeline = {v.get('pipeline')}。{v.get('note', '')}")
    L.append(f"- 名次直方图（1..8）：{b['rank_hist']}")
    num = res.get("numerics") or {}
    if num:
        L.append(f"- 数值口径：梯度两节 {num.get('grad_sections')}；KL 地板走 {num.get('kl_floor_path')}；"
                 f"一步更新走 {num.get('step_kl')}。")
    if res.get("optimizer"):
        o = res["optimizer"]
        L.append(f"- optimizer：lr = {o['lr']:.3e}，betas = {o['betas']}，eps = {o['eps']:.0e}，"
                 f"已有 {o['state_len']} 个参数的状态。")
    L.append("")

    gn = res.get("grad_noise")
    if gn:
        L.append("## 1. 梯度噪声尺度（按局）")
        L.append("")
        L.append(f"参数范围：trunk + 策略头，共 {gn['n_policy_params']:,} 个参数；每局梯度投影到 "
                 f"{gn['proj_dim_per_seed']:,} 个固定随机方向（SRHT，补零到 {gn['proj_pad_dim']:,} 维），"
                 f"{len(gn['proj_seeds'])} 个独立投影。"
                 + ("投影无损（向量比 k 短）。" if gn.get("proj_is_lossless") else ""))
        ex = gn.get("exact")
        s0 = gn["per_seed"][0]
        seeds = gn["per_seed"]
        ac = gn.get("across_seeds") or {}
        L.append("")
        L.append(f"数值口径：{res.get('numerics', {}).get('grad_sections', '?')}。")
        L.append("")
        L.append("| 量 | 值 | 说明 |")
        L.append("|---|---:|---|")
        if ex:
            L.append(f"| `tr(Σ_game)` | {_sci(ex['tr_sigma_game'])} | 精确：Σ‖G_g − ḡ‖²/(m−1)，无偏，不需要投影 |")
            L.append(f"| `‖ḡ‖²` | {_sci(ex['gbar_norm2'])} | 精确；E‖ḡ‖² = ‖g‖² + tr(Σ)/m |")
            L.append(f"| `‖g‖²`（**主估计**，精确量反解） | {_sci(ex['g_norm2_from_gbar'])} | "
                     f"‖ḡ‖² − tr(Σ)/m：两个精确累加的量相减，无投影误差 |")
        L.append(f"| `‖g‖²`（对半分组内积，投影版） | {_sci(s0['g_norm2_half_split']['mean'])} ± "
                 f"{_sci(s0['g_norm2_half_split'].get('se_of_mean'))} | {s0['g_norm2_half_split']['n_splits']} 次随机对半分，"
                 f"每半 {s0['g_norm2_half_split']['b_per_half']} 局；"
                 + (f"{len(seeds)} 个独立投影间的相对标准差 {_f(ac.get('g_norm2_half_split', {}).get('rel_std'), 3)}"
                    if ac else "未做多种子"))
        if ex and ex.get("b_simple") is not None:
            L.append(f"| `B_simple = tr(Σ)/‖g‖²`（**主估计**） | {_f(ex['b_simple'], 0)} 局 | 梯度噪声尺度 |")
        fit = s0.get("snr2_over_b_fit") or {}
        if fit.get("B_fit") is not None:
            per_seed_b = [round(x["snr2_over_b_fit"]["B_fit"]) if x["snr2_over_b_fit"].get("B_fit") else None
                          for x in seeds]
            L.append(f"| `B`（SNR²(b) = b/B 过原点拟合） | {_f(fit['B_fit'], 0)} 局 | R² = {_f(fit.get('r2'), 3)}；"
                     f"各投影 {per_seed_b} |")
        bc = s0["b_crit"]
        crit_txt = (_f(bc.get("b_crit"), 1) + " 局" if bc.get("b_crit") is not None else bc.get("range"))
        L.append(f"| **`B_crit`（SNR² = 1，曲线线性插值）** | **{crit_txt}** | "
                 f"对数插值 {_f(bc.get('b_crit_log_interp'), 1)}；只内插不外推 |")
        ss = s0.get("snr2_at_step_games") or {}
        if ex and ex.get("b_simple") and ss:
            L.append(f"| 训练步口径 | SNR² ≈ {_f(ss['b'] / ex['b_simple'], 4)} | "
                     f"一个 Adam 步 ≈ {ss['b']:.1f} 局 = {ss['b'] / max(ex['b_simple'], 1e-9):.4f}·B_simple |")
        L.append("")
        pr = s0["projection"]["norm_ratio_sq"]
        L.append(f"投影误差：逐局 `‖P_g‖²/‖G_g‖²` 均值 {_f(pr['mean'], 4)}、标准差 {_f(pr['std'], 4)}、"
                 f"范围 [{_f(pr['min'], 4)}, {_f(pr['max'], 4)}]；`‖P̄‖²/‖ḡ‖²` = "
                 f"{_f(s0['projection']['gbar_norm_ratio_sq'], 4)}；"
                 f"Σ_g G_g 与整批梯度的相对差 {gn['sum_consistency_rel_err']:.2e}，ḡ 与整批梯度/m 的相对差 "
                 f"{gn.get('gbar_vs_full_rel_err', float('nan')):.2e}。")
        if ac:
            L.append(f"独立投影之间的离散度（投影误差的经验估计）：`tr(Σ)` 相对标准差 "
                     f"{_f(ac['tr_sigma_game']['rel_std'], 3)}；`‖g‖²` 的对半分组内积估计对投影更敏感"
                     f"（‖g‖² 只有 ‖ḡ‖² 的几分之一，投影误差按 ‖ḡ‖² 计），所以主估计用上面的精确量反解。")
        L.append("")
        L.append("| b（局） | SNR² 均值 | 标准差 | 5%–95% | 理论值 b·‖g‖²/tr(Σ) |")
        L.append("|---:|---:|---:|---|---:|")
        for e in s0["snr2"]:
            theory = (e["b"] * s0["g_norm2_half_split"]["mean"] / s0["tr_sigma_game"]
                      if s0["tr_sigma_game"] else None)
            L.append(f"| {e['b']} | {_f(e['mean'], 3)} | {_f(e['std'], 3)} | "
                     f"{_f(e['p05'], 3)} – {_f(e['p95'], 3)} | {_f(theory, 3)} |")
        L.append("")

    ar = res.get("advantage_residual")
    if ar:
        L.append("## 2. 优势残差 `Var(u − V)/Var(u)`")
        L.append("")
        L.append(f"全体 `Var(u)` = {_f(ar['var_u_global'])}；`u = 1 − 2(r−1)/7`，V 取采集时 record 里的 "
                 f"value；`Var(Â)` 是归一化前的优势方差（全体 {_f(ar['var_adv_raw_all'], 4)}）。"
                 f"回合 0 的样本 {ar['turn_0_count']:,} 条并入 1–4 桶。")
        L.append("")
        L.append("| 回合桶 | 决策数 | 占比 | Var(u) | mean V | mean u | Var(u−V) | 桶内比值 | /全局 Var(u) | Var(Â) | 名次 CE |")
        L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        rows = [("全体", ar["all"])] + [(lb, ar[f"turn_{lb}"]) for lb in ar["turn_buckets"]]
        for label, s in rows:
            if not s.get("n"):
                L.append(f"| {label} | 0 | | | | | | | | | |")
                continue
            L.append(f"| {label} | {s['n']:,} | {_f(s['share_of_decisions'], 3)} | {_f(s['var_u'], 4)} | "
                     f"{_f(s['mean_v'], 4)} | {_f(s['mean_u'], 4)} | {_f(s['var_resid'], 4)} | "
                     f"**{_f(s['resid_ratio_within'], 3)}** | {_f(s['resid_ratio_vs_global_var_u'], 3)} | "
                     f"{_f(s['var_adv_raw'], 4)} | {_f(s.get('rank_ce'), 4)} |")
        L.append("")

    lg = res.get("loss_grads")
    if lg:
        L.append("## 3. 各损失项的梯度（整批）")
        L.append("")
        L.append(f"损失值：policy {_f(lg['loss']['policy_loss'], 5)}，value CE {_f(lg['loss']['value_loss'], 4)}"
                 f"（× value_coef {lg['value_coef']}），entropy {_f(lg['loss']['entropy'], 4)}"
                 f"（× −entropy_coef {lg['entropy_coef']}）。梯度范数如下（熵项按它在 total 里的符号）。")
        L.append("")
        L.append("| 范围 | 参数量 | ‖∇policy‖ | ‖∇value‖ | ‖∇entropy‖ | ‖∇total‖ | value 占 total 范数 | value 占 total 平方范数 | cos(policy, value) |")
        L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for scope in ("trunk", "policy", "all"):
            s = lg["scopes"][scope]
            L.append(f"| {scope} | {s['n_params']:,} | {_sci(s['norm_policy'])} | {_sci(s['norm_value'])} | "
                     f"{_sci(s['norm_entropy'])} | {_sci(s['norm_total'])} | {_f(s['value_share_of_total_norm'], 3)} | "
                     f"{_f(s['value_share_of_total_sqnorm'], 3)} | {_f(s['cos_policy_value'], 3)} |")
        L.append("")

    sk = res.get("step_kl")
    if sk:
        L.append("## 4. 一步 Adam 之后的策略 KL：只价值项 vs 完整损失")
        L.append("")
        L.append(f"{sk['note']}；梯度裁剪 {sk['max_grad_norm']}。")
        keys = (("approx_kl_vs_pre", "mean(logp_pre − logp_new)"),
                ("k3_vs_pre", "k3"),
                ("exact_kl_vs_pre", "全分布 KL(π_pre‖π_new)"),
                ("approx_kl_vs_record", "mean(old_logprob − logp_new)"))
        for name, blk in sk["variants"].items():
            L.append("")
            if name == "train_like":
                a = blk["adam"]
                L.append(f"**训练口径**（`train_like`）：有效 minibatch {blk['eff_minibatch']} = "
                         f"{blk['micro']} × {blk['grad_accum']}，优势按微批归一化，损失走 `ppo_losses` 本体；"
                         f"lr = {a['lr']:.2e}，{blk['n_reps']} 次重复。")
                L.append("")
                L.append("| KL 口径 | 只价值项（均值 ± sd，最小–最大） | 完整损失（均值 ± sd，最小–最大） | 比值 value/full |")
                L.append("|---|---|---|---:|")
                for k, desc in keys:
                    vv, ff = blk["value"][k], blk["full"][k]
                    L.append(f"| {desc} | {_f(vv['mean'], 5)} ± {_f(vv['std'], 5)}（{_f(vv['min'], 5)}–"
                             f"{_f(vv['max'], 5)}） | "
                             f"{_f(ff['mean'], 5)} ± {_f(ff['std'], 5)}（{_f(ff['min'], 5)}–"
                             f"{_f(ff['max'], 5)}） | "
                             f"{_f(blk['ratio_value_over_full'][k], 3)} |")
                gv = blk["value"]["grad_norm_before_clip"]
                gf = blk["full"]["grad_norm_before_clip"]
                L.append("")
                L.append(f"裁剪前梯度范数：只价值项 {_f(gv['mean'], 3)}（{_f(gv['min'], 3)}–{_f(gv['max'], 3)}），"
                         f"完整 {_f(gf['mean'], 3)}（{_f(gf['min'], 3)}–{_f(gf['max'], 3)}）。")
            else:
                L.append(f"**整批口径**（`full_batch`）：整批一步、优势整批归一化，KL 在整批上算；"
                         f"lr = {blk['value']['adam']['lr']:.2e}。")
                L.append("")
                L.append("| KL 口径 | 只价值项 | 完整损失 | 比值 value/full |")
                L.append("|---|---:|---:|---:|")
                for k, desc in keys:
                    L.append(f"| {desc} | {_f(blk['value'][k], 5)} | {_f(blk['full'][k], 5)} | "
                             f"{_f(blk['ratio_value_over_full'][k], 3)} |")
                L.append("")
                L.append(f"裁剪前梯度范数：只价值项 {_f(blk['value']['grad_norm_before_clip'], 3)}，"
                         f"完整 {_f(blk['full']['grad_norm_before_clip'], 3)}。")
        L.append("")

    kf = res.get("kl_floor")
    if kf:
        L.append("## 5. KL 的数值地板与数据陈旧")
        L.append("")
        interp = ("lag = 0：数据与当前权重同版，这一项只是数值地板（actor 与 learner 的前向路径不同）。"
                  if v.get("lag") == 0 else
                  (f"lag = {v.get('lag')}：这一项 = 数值地板 + 「数据策略 vs 当前策略」的陈旧项，"
                   "本文件无法把两者分开；与 lag = 0 的那份相减即得陈旧项。"
                   if v.get("lag") is not None else "lag 未知。"))
        num = res.get("numerics", {})
        ref = res.get("kl_floor_fp32_reference")
        L.append(f"- 主口径（训练自己的前向路径：{kf.get('forward_path', '?')}）："
                 f"`approx_kl_floor = mean_valid(old_logprob − logp_now)` = **{_f(kf['approx_kl_floor'], 5)}**"
                 f"（逐样本标准差 {_f(kf['diff_std_valid'], 5)}，|差| 均值 {_f(kf['diff_abs_mean_valid'], 5)}，"
                 f"p95 {_f(kf['diff_abs_p95_valid'], 5)}，最大 {_f(kf['diff_abs_max_valid'], 5)}）。")
        if ref:
            L.append(f"- 全精度参考（{ref.get('forward_path', '?')}）：`approx_kl_floor` = "
                     f"**{_f(ref['approx_kl_floor'], 6)}**，|差| 均值 {_f(ref['diff_abs_mean_valid'], 6)}。"
                     f"这是「与 actor 逐位一致」的程度；主口径与它之差就是 bf16 / 编译前向带来的地板。")
        L.append(f"- {interp}")
        L.append(f"- `ratio = exp(logp_now − old_logprob)` 的均值 {_f(kf['ratio_mean_valid'], 5)}；"
                 f"对 record 的 clip 比例 {_f(kf['clip_frac_vs_record'], 4)}；"
                 f"重算的 V 与 record 的 value 平均差 {_f(kf['value_absdiff_mean'], 4)}；"
                 f"当前权重的名次 CE {_f(kf['rank_ce_mean'], 4)}。")
        L.append("")
    if res.get("notes"):
        L.append("## 附注")
        L.append("")
        for k, val in res["notes"].items():
            L.append(f"- {k}：{val}")
        L.append("")
    L.append(f"耗时（秒）：{res.get('timing_s')}")
    L.append("")
    return "\n".join(L)


def write_reports(result: Dict[str, Any], out_dir: str, tag: str) -> Dict[str, str]:
    """写 ``out_dir/d1_<tag>.json`` 与 ``out_dir/D1_<tag>.md``；返回两个路径。"""
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, f"d1_{tag}.json")
    md_path = os.path.join(out_dir, f"D1_{tag}.md")
    tmp = json_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(to_jsonable(result), f, ensure_ascii=False, indent=1)
    os.replace(tmp, json_path)
    tmp_md = md_path + ".tmp"
    with open(tmp_md, "w", encoding="utf-8") as f:
        f.write(render_markdown(result))
    os.replace(tmp_md, md_path)
    return {"json": json_path, "md": md_path}


def print_summary(result: Dict[str, Any]) -> None:
    """训练日志里的一行式摘要。"""
    gn = result.get("grad_noise")
    ar = result.get("advantage_residual")
    lg = result.get("loss_grads")
    sk = result.get("step_kl")
    kf = result.get("kl_floor")
    parts: List[str] = []
    if gn and gn.get("exact"):
        s0 = gn["per_seed"][0]
        bc = s0["b_crit"]
        parts.append(f"B_crit={_f(bc.get('b_crit'), 1) if bc.get('b_crit') is not None else bc.get('range')}局 "
                     f"(B_simple={_f(s0.get('b_simple'), 1)}) trΣ={_sci(gn['exact']['tr_sigma_game'])} "
                     f"|g|²={_sci(s0['g_norm2_half_split']['mean'])}")
    if ar:
        parts.append("残差比 " + " ".join(
            "%s=%s" % (k, _f(ar[k].get("resid_ratio_within"), 3))
            for k in ("all", "turn_1-4", "turn_5-8", "turn_9-12", "turn_13+")))
    if lg:
        s = lg["scopes"]["trunk"]
        parts.append(f"trunk梯度 policy={_sci(s['norm_policy'])} value={_sci(s['norm_value'])} "
                     f"entropy={_sci(s['norm_entropy'])} value占比={_f(s['value_share_of_total_norm'], 3)} "
                     f"cos={_f(s['cos_policy_value'], 3)}")
    if sk and "train_like" in sk["variants"]:
        t = sk["variants"]["train_like"]
        parts.append("一步KL(train_like) 只价值=%.5f 完整=%.5f 比值=%.3f" % (
            t["value"]["approx_kl_vs_pre"]["mean"], t["full"]["approx_kl_vs_pre"]["mean"],
            t["ratio_value_over_full"]["approx_kl_vs_pre"] or float("nan")))
    if kf:
        parts.append(f"KL地板={_f(kf['approx_kl_floor'], 5)} (lag={result['version'].get('lag')})")
    print("[d1-audit] " + " | ".join(parts), flush=True)


def audit_and_write(batch: PPOBatch, model: Any, config: PPOConfig, *, out_dir: str, tag: str,
                    optimizer: Any = None, device: Optional[Any] = None, seed: int = 0,
                    n_proj: int = 4096, proj_seeds: Sequence[int] = (0, 1, 2), n_splits: int = 200,
                    step_reps: int = 8, record_version: Optional[int] = None,
                    learner_version: Optional[int] = None, lag: Optional[int] = None,
                    pipeline: Optional[bool] = None, notes: Optional[Dict[str, Any]] = None,
                    sections: Sequence[str] = _SECTIONS, grad_fp32: bool = True,
                    train_forward: Any = None) -> Dict[str, Any]:
    """:func:`audit_batch` + 落盘（JSON 与 Markdown）+ 打印摘要。"""
    res = audit_batch(batch, model, config, optimizer=optimizer, device=device, seed=seed,
                      n_proj=n_proj, proj_seeds=proj_seeds, n_splits=n_splits,
                      step_reps=step_reps, record_version=record_version,
                      learner_version=learner_version, lag=lag, pipeline=pipeline,
                      notes=notes, sections=sections, grad_fp32=grad_fp32,
                      train_forward=train_forward)
    res["tag"] = str(tag)
    paths = write_reports(res, out_dir, tag)
    res["paths"] = paths
    print_summary(res)
    print(f"[d1-audit] 写出 {paths['json']} 与 {paths['md']}", flush=True)
    return res


def render_summary(json_paths: Sequence[str]) -> str:
    """把多份审计 JSON（例如 pipeline 0/1 × iteration 0/1）汇成几张表（Markdown）。"""
    import re  # noqa: PLC0415

    rows = []
    for path in json_paths:
        with open(path, encoding="utf-8") as f:
            r = json.load(f)
        m = re.search(r"d1_(pipe\d_iter\d+)\.json$", os.path.basename(path))
        r["_name"] = m.group(1) if m else os.path.basename(path)
        rows.append(r)
    rows.sort(key=lambda r: r["_name"])
    L: List[str] = []
    L.append("# D1 度量审计 — 汇总")
    L.append("")
    L.append("每个数来自一份审计（`hsbg/az/train/d1_audit.py`，口径见各份 `D1_<tag>.md`）。"
             "梯度噪声尺度与损失项梯度用全精度算，KL 地板用训练自己的编译前向，一步更新走 `ppo_losses` 本体。")
    L.append("")
    L.append("## 1. 梯度噪声尺度（按局）")
    L.append("")
    L.append("| 审计 | lag | 局数 | tr(Σ_game) | ‖g‖²（反解） | B_simple（局） | SNR²(b) 拟合的 B（各投影范围） | SNR²(96) | 一个 Adam 步的 SNR² |")
    L.append("|---|---:|---:|---:|---:|---:|---|---:|---:|")
    for r in rows:
        gn, ex, s0 = r["grad_noise"], r["grad_noise"].get("exact") or {}, r["grad_noise"]["per_seed"][0]
        fits = [x["snr2_over_b_fit"]["B_fit"] for x in gn["per_seed"] if x["snr2_over_b_fit"].get("B_fit")]
        e96 = next((e for e in s0["snr2"] if e["b"] == 96), None)
        L.append(f"| `{r['_name']}` | {r['version'].get('lag')} | {gn['m_games']} | {_sci(ex.get('tr_sigma_game'))} | "
                 f"{_sci(ex.get('g_norm2_from_gbar'))} | {_f(ex.get('b_simple'), 0)} | "
                 f"{min(fits):.0f}–{max(fits):.0f} | "
                 + (f"{_f(e96['mean'], 3)} ± {_f(e96['std'], 3)} | " if e96 else "— | ")
                 + f"{_f((s0.get('snr2_at_step_games') or {}).get('from_half_split'), 4)} |")
    L.append("")
    L.append("B_crit（SNR² = 1）在每份审计里都超出曲线范围（> 96 局）。按 SNR²(b) = b/B 外推，"
             "B 就是上表的「B_simple」与「拟合的 B」：**上千局**；而一个 Adam 步只有约 9–10 局、"
             "一个 iteration 192 局。lag = 1 的那一份 ‖g‖² 里混进了离策略修正项，不能当作在线信噪比读。")
    L.append("")
    L.append("## 2. 优势残差 `Var(u − V)/Var(u)`（桶内口径；括号里是分母取全体 Var(u) 的口径）")
    L.append("")
    L.append("| 审计 | Var(u) | 全体 | 1–4 | 5–8 | 9–12 | 13+ | Var(Â) | 名次 CE |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        ar = r["advantage_residual"]
        cells = [f"{ar[k]['resid_ratio_within']:.3f}（{ar[k]['resid_ratio_vs_global_var_u']:.3f}）"
                 for k in ("all", "turn_1-4", "turn_5-8", "turn_9-12", "turn_13+")]
        L.append(f"| `{r['_name']}` | {ar['var_u_global']:.4f} | " + " | ".join(cells) +
                 f" | {ar['var_adv_raw_all']:.4f} | {ar['all'].get('rank_ce', float('nan')):.4f} |")
    L.append("")
    L.append("## 3. 各损失项在 trunk 上的梯度，以及只保留价值项时一步更新的策略 KL")
    L.append("")
    L.append("| 审计 | ‖∇policy‖ | ‖∇value‖ | ‖∇entropy‖ | value 占 total 范数 | cos(policy, value) | 一步 KL：只价值 / 完整（训练口径，全分布 KL） | 比值 | 整批口径比值 |")
    L.append("|---|---:|---:|---:|---:|---:|---|---:|---:|")
    for r in rows:
        o = r["loss_grads"]["scopes"]["trunk"]
        t = r["step_kl"]["variants"].get("train_like")
        fb = r["step_kl"]["variants"].get("full_batch")
        L.append(f"| `{r['_name']}` | {_sci(o['norm_policy'])} | {_sci(o['norm_value'])} | {_sci(o['norm_entropy'])} | "
                 f"{_f(o['value_share_of_total_norm'], 4)} | {_f(o['cos_policy_value'], 3)} | "
                 + (f"{t['value']['exact_kl_vs_pre']['mean']:.2e} / {t['full']['exact_kl_vs_pre']['mean']:.2e} | "
                    f"{_f(t['ratio_value_over_full']['exact_kl_vs_pre'], 3)} | " if t else "— | — | ")
                 + (f"{_f(fb['ratio_value_over_full']['exact_kl_vs_pre'], 3)} |" if fb else "— |"))
    L.append("")
    L.append("训练口径 = 一个有效步 2048 个样本（512×4，优势按微批归一化，8 次重复的均值）；"
             "整批口径 = 整批一步。Adam 都从空状态起、用当前学习率（近似：真实 optimizer 有动量历史）。")
    L.append("")
    L.append("## 4. KL 的数值地板与数据陈旧")
    L.append("")
    L.append("| 审计 | lag | approx_kl_floor（训练前向） | 全精度参考（与 actor 同口径） | ratio 均值 | clip 比例 |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for r in rows:
        kf, kr = r["kl_floor"], r.get("kl_floor_fp32_reference") or {}
        L.append(f"| `{r['_name']}` | {r['version'].get('lag')} | {kf['approx_kl_floor']:.6f} | "
                 f"{_sci(kr.get('approx_kl_floor'))} | {kf['ratio_mean_valid']:.5f} | {kf['clip_frac_vs_record']:.4f} |")
    L.append("")
    L.append("lag = 0 的行是纯数值地板；lag = 1 的行 = 地板 + 陈旧项，两者相减即「一次更新之后的陈旧 KL」。")
    L.append("")
    return "\n".join(L)


def _lag_field_main(a: Any) -> int:
    """``--lag-field``：加载几版权重与几个 batch，算平均梯度的两两余弦（见 :func:`lag_field`）。"""
    import re  # noqa: PLC0415

    def _pairs(spec: str) -> Dict[str, str]:
        return dict(x.split("=", 1) for x in str(spec).split(",") if x.strip())

    if not (a.lag_field and a.lag_batches and a.out):
        ap_error = "需要 --lag-field、--lag-batches 与 --out"
        raise SystemExit(ap_error)
    models = {k: load_checkpoint_(v, a.device) for k, v in _pairs(a.lag_field).items()}
    batches = {k: PPOBatch.load(v) for k, v in _pairs(a.lag_batches).items()}
    first = next(iter(batches.values()))
    cfg = PPOConfig(**dict((first.meta or {}).get("ppo_config") or {}))
    cfg.device = str(a.device)
    # 数据 → 采集它的权重：按名字约定 data_<权重名>_…；对不上的数据不做差分
    owners = {}
    for b in batches:
        if b.startswith("data_"):
            for m in sorted(models, key=len, reverse=True):
                if b[len("data_"):].startswith(m + "_"):
                    owners[b] = m
                    break
    res = lag_field(models, batches, cfg, device=a.device, owners=owners)
    text = render_lag_field(res)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text)
    js = re.sub(r"\.md$", ".json", a.out)
    with open(js, "w", encoding="utf-8") as f:
        json.dump(to_jsonable(res), f, ensure_ascii=False, indent=1)
    print(f"[d1-audit] lag-field 写出 {a.out} 与 {js}", flush=True)
    return 0


def load_checkpoint_(path: str, device: str) -> Any:
    from .model import load_checkpoint  # noqa: PLC0415

    model, _meta = load_checkpoint(path, device=device)
    model.eval()
    return model


def _build_offline(batch_path: str, checkpoint: str, device: str) -> Tuple[Any, Any, Any]:
    """离线入口：从 npz 建 batch，从 checkpoint 建模型，PPOConfig 取 batch.meta 里的训练配置。"""
    torch = _torch()
    from .model import load_checkpoint  # noqa: PLC0415

    batch = PPOBatch.load(batch_path)
    model, meta = load_checkpoint(checkpoint, device=device)
    cfg_dict = dict((batch.meta or {}).get("ppo_config") or {})
    cfg = PPOConfig(**{k: v for k, v in cfg_dict.items()}) if cfg_dict else PPOConfig()
    cfg.device = str(device)
    return batch, model, cfg


def main(argv: Optional[Sequence[str]] = None) -> int:
    """离线入口：审计一个存下来的 batch，或把多份审计 JSON 汇成一张表（``--summarize``）。"""
    ap = argparse.ArgumentParser(description="D1 度量审计（离线）")
    ap.add_argument("--batch", default="", help="PPO batch npz（训练入口 --d1-audit-save-batch 落盘的）")
    ap.add_argument("--checkpoint", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--tag", default="offline")
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--n-proj", type=int, default=4096)
    ap.add_argument("--proj-seeds", default="0,1,2")
    ap.add_argument("--n-splits", type=int, default=200)
    ap.add_argument("--step-reps", type=int, default=8)
    ap.add_argument("--sections", default=",".join(_SECTIONS))
    ap.add_argument("--lag", type=int, default=None)
    ap.add_argument("--summarize", default="",
                    help="逗号分隔的审计 JSON 路径：只把它们汇成一张表写到 --out（Markdown）并退出")
    ap.add_argument("--lag-field", default="",
                    help="逗号分隔的「名字=权重.pt」，配合 --lag-batches：算每个权重×数据的平均梯度的两两余弦，"
                         "结果写到 --out")
    ap.add_argument("--lag-batches", default="", help="逗号分隔的「名字=batch.npz」，配合 --lag-field")
    a = ap.parse_args(argv)
    if a.lag_field:
        return _lag_field_main(a)
    if a.summarize:
        paths = [x for x in str(a.summarize).split(",") if x.strip()]
        text = render_summary(paths)
        os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[d1-audit] 汇总写出 {a.out}（{len(paths)} 份）", flush=True)
        return 0
    if not (a.batch and a.checkpoint and a.out):
        ap.error("需要 --batch、--checkpoint 与 --out（或 --summarize）")
    from hsbg.az.train.ppo import build_train_forward  # noqa: PLC0415

    batch, model, cfg = _build_offline(a.batch, a.checkpoint, a.device)
    tf = build_train_forward(model, cfg) if int(getattr(cfg, "compile_train", 0) or 0) > 0 else None
    audit_and_write(batch, model, cfg, out_dir=a.out, tag=a.tag, optimizer=None,
                    device=a.device, seed=a.seed, n_proj=a.n_proj,
                    proj_seeds=[int(x) for x in a.proj_seeds.split(",")],
                    n_splits=a.n_splits, step_reps=a.step_reps, lag=a.lag,
                    sections=[s for s in a.sections.split(",") if s], train_forward=tf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
