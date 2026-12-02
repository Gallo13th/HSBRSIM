#!/usr/bin/env python3
"""特权 critic 的离线检验（``docs/RL_FORMALIZATION.md`` §17 的 S3）。

问题：critic 用全量信息（对手真实战团等）能把 ``Var(u − V)`` 降多少？决定第 5 期做哪种 critic。

数据：``scripts/collect_priv_log.py`` 落盘的日志里**带特权观测的那些局**。三个 critic 都在同一个
决策集合上比较（观测紧凑特征相同的行），目标是 8 类名次，``V = Σ_r p_r·u(r)``、``u = 1 − 2(r−1)/7``：

两个 critic 家族，各有三种输入：

- **compact**（任务书指定的口径）：观测用紧凑特征（``priv_features.obs_compact``）。
  (a) ``a_obs`` 仅观测；(b) ``b_obs_priv`` 观测 + 特权紧凑特征（``priv_features.priv_compact``）；
  (c) ``c_obs_deepsets`` 观测 + 对手真实随从的 DeepSets（每个随从 32 维过一个小 MLP，再对槽位、
  对对手做 sum/max 池化）+ 手牌池化。
- **trunk**：观测用 SOTA 主干（冻结）的 global token，其余同上（``a_trunk`` / ``b_trunk`` / ``c_trunk``）。
  紧凑特征只是观测的一小部分，SOTA 的 critic 能从整份观测里学到更多；这一族回答的是
  「在现役表示之上，特权信息还剩多少增量」。

全部都是「特征 → MLP(3×512) → 8」，同样的训练预算（Adam、按验证 CE 早停）。另有两个不用训练的参照：
常数预测（训练集名次分布）与 SOTA 自己的 ``rank_head``（在日志的观测上前向）。

划分按局 80/20；报告验证集上的 CE、``Var(u − V)/Var(u)``（全体与回合桶）、(b)/(a) 与 (c)/(a) 的
残差方差比，以及按局重采样的 bootstrap 区间。判据（S3）：比值 ≤ 0.85（全体）且 ≤ 0.70（回合 ≥ 9），
CE 至少低 0.05 nats。

用法::

    python scripts/priv_critic_offline.py --log-dir runs/_priv_log,runs/_priv_log_x3 --device cuda:7
    python scripts/priv_critic_offline.py --log-dir runs/_priv_log_intended --splits 3
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hsbg.az.train.common import N_RANKS, RANK_UTILITY, to_jsonable  # noqa: E402
from hsbg.az.train import priv_features as PF  # noqa: E402
from hsbg.env import obs_std as O  # noqa: E402
from scripts.collect_priv_log import load_shards  # noqa: E402

__all__ = [
    "TURN_BUCKETS", "CRITICS", "FAMILIES", "ALL_CRITICS", "split_by_games", "SuffStats",
    "evaluate_arrays", "MLPCritic", "DeepSetsCritic", "train_critic", "build_dataset",
    "merge_datasets", "sota_forward", "run_offline", "ridge_r2", "linear_probe", "render_probe",
]

#: 回合桶（标签, 下界, 上界）；回合 0 并入 1–4。另给「≥ 9」的合并桶（判据用）
TURN_BUCKETS: Tuple[Tuple[str, int, int], ...] = (("1-4", 1, 4), ("5-8", 5, 8),
                                                  ("9-12", 9, 12), ("13+", 13, 10 ** 9))
CRITICS = ("a_obs", "b_obs_priv", "c_obs_deepsets")
REFERENCES = ("const", "sota_rank_head")
_U64 = RANK_UTILITY.astype(np.float64)


def _torch():
    import torch  # noqa: PLC0415
    return torch


# ══════════════════════════════════════════════════════════════════════════
# 1. 划分与指标
# ══════════════════════════════════════════════════════════════════════════

def split_by_games(game_ids: Any, *, valid_frac: float = 0.2, seed: int = 0) -> Dict[str, np.ndarray]:
    """按局划分：局号去重后随机抽 ``valid_frac`` 做验证集。同一局的所有决策只落在一侧。"""
    games = np.unique(np.asarray(game_ids, dtype=np.int64))
    if games.size < 2:
        raise ValueError("至少需要 2 局才能划分")
    rng = np.random.default_rng(int(seed))
    perm = rng.permutation(games)
    n_valid = int(round(float(valid_frac) * games.size))
    n_valid = min(max(n_valid, 1), games.size - 1)
    return {"train_games": np.sort(perm[n_valid:]), "valid_games": np.sort(perm[:n_valid])}


def bucket_masks(turns: Any) -> Dict[str, np.ndarray]:
    t = np.asarray(turns, dtype=np.int64)
    out: Dict[str, np.ndarray] = {"all": np.ones(t.size, dtype=bool)}
    for i, (label, lo, hi) in enumerate(TURN_BUCKETS):
        out[label] = (t <= hi) if i == 0 else ((t >= lo) & (t <= hi))
    out["ge9"] = t >= 9
    out["ge8"] = t >= 8
    return out


def utility_from_ranks(ranks: Any) -> np.ndarray:
    return _U64[np.asarray(ranks, dtype=np.int64) - 1]


def evaluate_arrays(ce: np.ndarray, u: np.ndarray, resid: np.ndarray, turns: Any) -> Dict[str, Any]:
    """逐样本的 CE / u / (u − V) → 全体与各回合桶的 CE、残差方差、比值。"""
    out: Dict[str, Any] = {}
    for label, mask in bucket_masks(turns).items():
        if not mask.any():
            out[label] = {"n": 0}
            continue
        var_u = float(np.var(u[mask]))
        var_e = float(np.var(resid[mask]))
        out[label] = {"n": int(mask.sum()), "ce": float(ce[mask].mean()),
                      "var_u": var_u, "var_resid": var_e,
                      "resid_ratio": (var_e / var_u) if var_u > 0 else None}
    return out


class SuffStats:
    """按局的充分统计量，让「按局重采样」的 bootstrap 只需对局求和。

    每个桶记 ``(n, Σce, Σe, Σe², Σu, Σu²)``，e = u − V；``eval(weights)`` 给出按局的权重
    （重采样的重数）下的指标，与 :func:`evaluate_arrays` 在同一子集上逐项相等。
    """

    def __init__(self, ce: np.ndarray, u: np.ndarray, v: np.ndarray, turns: Any, game_row: np.ndarray,
                 n_games: int) -> None:
        e = u - v
        self.masks = bucket_masks(turns)
        self.labels = list(self.masks)
        self.n_games = int(n_games)
        self.S: Dict[str, np.ndarray] = {}
        for label, mask in self.masks.items():
            cols = np.stack([np.ones(ce.size), ce, e, e * e, u, u * u], axis=1)
            acc = np.zeros((self.n_games, 6), dtype=np.float64)
            np.add.at(acc, game_row[mask], cols[mask])
            self.S[label] = acc

    def eval(self, weights: Optional[np.ndarray] = None) -> Dict[str, Any]:
        w = (np.ones(self.n_games) if weights is None else np.asarray(weights, dtype=np.float64))
        out: Dict[str, Any] = {}
        for label in self.labels:
            n, ce, e, e2, u, u2 = (w @ self.S[label])          # 每局一行 [n, Σce, Σe, Σe², Σu, Σu²]
            if n <= 0:
                out[label] = {"n": 0}
                continue
            var_e = float(e2 / n - (e / n) ** 2)
            var_u = float(u2 / n - (u / n) ** 2)
            out[label] = {"n": float(n), "ce": float(ce / n), "var_u": var_u, "var_resid": var_e,
                          "resid_ratio": (var_e / var_u) if var_u > 0 else None}
        return out


# ══════════════════════════════════════════════════════════════════════════
# 2. 模型与训练
# ══════════════════════════════════════════════════════════════════════════

def _mlp(d_in: int, hidden: int, layers: int, dropout: float = 0.0) -> Any:
    torch = _torch()
    nn = torch.nn
    blocks: List[Any] = []
    d = int(d_in)
    for _ in range(int(layers)):
        blocks += [nn.Linear(d, int(hidden)), nn.ReLU()]
        if dropout > 0:
            blocks.append(nn.Dropout(float(dropout)))
        d = int(hidden)
    blocks.append(nn.Linear(d, N_RANKS))
    return nn.Sequential(*blocks)


def MLPCritic(d_in: int, hidden: int = 512, layers: int = 3, dropout: float = 0.0) -> Any:
    """特征 → MLP(3×512) → 8 类名次 logits。"""
    return _mlp(d_in, hidden, layers, dropout)


def DeepSetsCritic(d_obs: int, hidden: int = 512, layers: int = 3, enc: int = 64,
                   dropout: float = 0.0) -> Any:
    """观测紧凑特征 + DeepSets（对手真实随从 32 维、手牌 41 维）→ MLP → 8。

    对槽位、对对手都做 sum + max 池化（置换不变）；不存在的槽位置零后再池化。
    """
    torch = _torch()
    nn = torch.nn

    class _Net(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.minion_enc = nn.Sequential(nn.Linear(O.MINION_F, enc), nn.ReLU(),
                                            nn.Linear(enc, enc), nn.ReLU())
            self.hand_enc = nn.Sequential(nn.Linear(O.ITEM_F, enc), nn.ReLU(),
                                          nn.Linear(enc, enc), nn.ReLU())
            self.head = _mlp(d_obs + 8 * enc, hidden, layers, dropout)   # 2 组输入 × (sum, max) × 2enc

        def forward(self, xa: Any, minions: Any, mpresent: Any, hands: Any, hpresent: Any) -> Any:
            h = self.minion_enc(minions) * mpresent.unsqueeze(-1).to(minions.dtype)
            per_opp = torch.cat([h.sum(dim=2), h.max(dim=2).values], dim=-1)
            hh = self.hand_enc(hands) * hpresent.unsqueeze(-1).to(hands.dtype)
            cnt = hpresent.sum(dim=2, keepdim=True).clamp_min(1.0).to(hands.dtype)
            per_opp_h = torch.cat([hh.sum(dim=2) / cnt, hh.max(dim=2).values], dim=-1)
            agg = torch.cat([per_opp.sum(dim=1), per_opp.max(dim=1).values,
                             per_opp_h.sum(dim=1), per_opp_h.max(dim=1).values], dim=-1)
            return self.head(torch.cat([xa, agg], dim=-1))

    return _Net()


def train_critic(module: Any, forward: Callable[[Any], Any], y: Any, train_idx: Any, valid_idx: Any, *,
                 seed: int = 0, device: str = "cpu", max_epochs: int = 200, patience: int = 15,
                 lr: float = 1e-3, batch: int = 1024, weight_decay: float = 1e-5,
                 evals_per_epoch: int = 4, grad_clip: Optional[float] = 1.0
                 ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Adam + 按验证 CE 早停。``forward(idx)`` 对一批行下标返回 logits；返回 ``(最佳参数, 历史)``。

    只在训练集上更新；验证集只用来选早停点。每 epoch 验证 ``evals_per_epoch`` 次（标签是按局共享的，
    网络几个 epoch 就能把 240 局背下来，所以早停要比 epoch 细）。``patience`` 按验证次数计。
    """
    torch = _torch()
    module.to(device)
    if str(os.environ.get("OMP_NUM_THREADS", "")):
        torch.set_num_threads(max(1, int(os.environ["OMP_NUM_THREADS"])))   # 小 MLP 不需要多线程；别抢 actor 的 CPU
    torch.manual_seed(int(seed))
    opt = torch.optim.Adam(module.parameters(), lr=float(lr), weight_decay=float(weight_decay))
    y_t = torch.as_tensor(np.asarray(y, dtype=np.int64), device=device)
    tr = np.asarray(train_idx, dtype=np.int64)
    va = torch.as_tensor(np.asarray(valid_idx, dtype=np.int64), device=device)
    rng = np.random.default_rng(int(seed))
    best = (float("inf"), None, -1)
    history: List[Dict[str, float]] = []
    n_eval = 0

    def _eval(idx: Any) -> float:
        module.eval()
        tot, cnt = 0.0, 0
        with torch.no_grad():
            for a in range(0, int(idx.numel()), int(batch)):
                sub = idx[a:a + int(batch)]
                loss = torch.nn.functional.cross_entropy(forward(sub), y_t[sub], reduction="sum")
                tot += float(loss.item())
                cnt += int(sub.numel())
        return tot / max(cnt, 1)

    spe = max(1, int(evals_per_epoch))
    for _ in range(int(max_epochs) * spe):
        module.train()
        order = rng.permutation(tr)
        if spe > 1:                                    # 每段走训练集的 1/spe
            order = order[: max(int(batch), (order.size + spe - 1) // spe)]
        for a in range(0, order.size, int(batch)):
            sub = torch.as_tensor(order[a:a + int(batch)], device=device)
            opt.zero_grad(set_to_none=True)
            loss = torch.nn.functional.cross_entropy(forward(sub), y_t[sub])
            loss.backward()
            if grad_clip:
                torch.nn.utils.clip_grad_norm_(module.parameters(), float(grad_clip))
            opt.step()
        n_eval += 1
        va_ce = _eval(va)
        history.append({"eval": n_eval, "epoch": round(n_eval / spe, 3), "valid_ce": va_ce})
        if va_ce < best[0] - 1e-6:
            best = (va_ce, {k: v.detach().clone() for k, v in module.state_dict().items()}, n_eval)
        elif n_eval - best[2] >= int(patience):
            break
    if best[1] is not None:
        module.load_state_dict(best[1])
    module.eval()
    return best[1], {"best_eval": int(best[2]), "best_epoch": round(best[2] / spe, 2),
                     "best_valid_ce": float(best[0]), "evals_run": len(history), "history": history}


def predict_log_probs(forward: Callable[[Any], Any], n: int, *, device: str, batch: int = 2048) -> np.ndarray:
    torch = _torch()
    out = []
    with torch.no_grad():
        for a in range(0, int(n), int(batch)):
            sub = torch.as_tensor(np.arange(a, min(a + int(batch), n)), device=device)
            out.append(torch.log_softmax(forward(sub).float(), dim=-1).cpu().numpy())
    return np.concatenate(out, axis=0).astype(np.float64)


# ══════════════════════════════════════════════════════════════════════════
# 3. 数据
# ══════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════
# 3. 数据
# ══════════════════════════════════════════════════════════════════════════

class Standardizer:
    """按训练集的均值/标准差标准化；``fit_mask`` 给定时只在掩码为真的元素上估统计量。"""

    def fit(self, x: np.ndarray, mask: Optional[np.ndarray] = None) -> "Standardizer":
        sel = x if mask is None else x[mask]
        self.mean = sel.mean(axis=0).astype(np.float32)
        self.std = np.maximum(sel.std(axis=0), 1e-6).astype(np.float32)
        return self

    def __call__(self, x: np.ndarray) -> np.ndarray:
        return ((x.astype(np.float32) - self.mean) / self.std).astype(np.float32)


#: 两个 critic 家族：compact = 观测**紧凑特征**；trunk = SOTA 主干（冻结）的 global token。
#: 每个家族里 a = 仅观测、b = 观测 + 特权紧凑特征、c = 观测 + DeepSets。S3 的比值在家族内部算。
FAMILIES: Dict[str, Tuple[str, str, str]] = {
    "compact": ("a_obs", "b_obs_priv", "c_obs_deepsets"),
    "trunk": ("a_trunk", "b_trunk", "c_trunk"),
}
COMPACT_CRITICS: Tuple[str, ...] = FAMILIES["compact"]
TRUNK_CRITICS: Tuple[str, ...] = FAMILIES["trunk"]
ALL_CRITICS: Tuple[str, ...] = COMPACT_CRITICS + TRUNK_CRITICS
REFERENCES = ("const", "sota_rank_head")


def family_of(name: str) -> Optional[str]:
    for fam, names in FAMILIES.items():
        if name in names:
            return fam
    return None


def build_dataset(log_dir: str, *, with_priv: bool = True) -> Dict[str, Any]:
    """读一个日志目录并算特征。``with_priv=True``：只取带特权观测的局（critic 共用的集合）。"""
    d = load_shards(log_dir)
    rows = d["prow"].astype(np.int64) if with_priv else np.arange(d["feat"].shape[0], dtype=np.int64)
    rank_of_game = {int(g["gi"]): int(g["rank"]) for g in d["games"]}
    game = d["game"][rows].astype(np.int64)
    ranks = np.asarray([rank_of_game[int(g)] for g in game], dtype=np.int64)
    feat = d["feat"][rows]
    out: Dict[str, Any] = {
        "n": int(rows.size), "game": game, "ranks": ranks, "turn": d["turn"][rows].astype(np.int64),
        "u": utility_from_ranks(ranks),
        "obs": PF.obs_compact(feat),
        "value_logged": d["value"][rows].astype(np.float64),
        "forced": d["forced"][rows], "feat_rows": rows, "shards": d["shards"], "log_dir": log_dir,
        "n_games": int(np.unique(game).size),
        "raw": d,                    # 原始分片（SOTA 参照的前向要用 fp32 的 features/cards/mask）
    }
    if with_priv:
        pf = d["pf"]
        out["priv"] = PF.priv_compact(pf, feat)
        minions, mpresent = PF.priv_minions(pf)
        hands, hpresent = PF.priv_hands(pf)
        out["minions"] = minions.astype(np.float32)
        out["mpresent"] = mpresent
        out["hands"] = hands.astype(np.float32)
        out["hpresent"] = hpresent
    return out


def merge_datasets(parts: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """把几个日志目录的数据集拼起来。局号按目录偏移（不同目录的局不撞号），并记住每个目录的原始分片。"""
    parts = list(parts)
    if len(parts) == 1:
        out = dict(parts[0])
        out["parts"] = [(0, parts[0]["raw"], parts[0]["feat_rows"])]
        return out
    keys2d = [k for k in ("obs", "priv", "minions", "hands", "mpresent", "hpresent", "trunk")
              if all(k in x for x in parts)]
    keys1d = [k for k in ("ranks", "turn", "u", "value_logged", "forced", "feat_rows")]
    out: Dict[str, Any] = {k: np.concatenate([x[k] for x in parts], axis=0) for k in keys2d + keys1d}
    out["game"] = np.concatenate([x["game"].astype(np.int64) + i * 10 ** 7 for i, x in enumerate(parts)])
    out["n"] = int(sum(x["n"] for x in parts))
    out["n_games"] = int(np.unique(out["game"]).size)
    out["shards"] = [s for x in parts for s in x["shards"]]
    out["log_dirs"] = [x["log_dir"] for x in parts]
    off, pp = 0, []
    for x in parts:
        pp.append((off, x["raw"], x["feat_rows"]))
        off += x["n"]
    out["parts"] = pp
    return out


def load_sota(checkpoint: str, device: str) -> Any:
    from hsbg.az.train.model import load_checkpoint  # noqa: PLC0415

    model, _meta = load_checkpoint(checkpoint, device=device)
    model.eval()
    return model


def sota_forward(sota_model: Any, raw: Dict[str, Any], rows: np.ndarray, *, device: str,
                 batch: int = 1024) -> Dict[str, np.ndarray]:
    """SOTA 网络在日志观测上的一次前向（全精度 eager）：名次 log-softmax、V、主干 global token。"""
    torch = _torch()
    lp, vv, gg = [], [], []
    with torch.no_grad():
        for a in range(0, rows.size, int(batch)):
            sel = rows[a:a + int(batch)]
            x = torch.from_numpy(raw["feat"][sel]).to(device)
            c = torch.from_numpy(raw["card"][sel].astype(np.int64)).to(device)
            m = torch.from_numpy(raw["mask"][sel].astype(bool)).to(device)
            g = sota_model.forward_global(x, c, m)                   # trunk 输出的 global token
            logits = sota_model.rank_head(g).float()
            p = torch.log_softmax(logits, dim=-1)
            lp.append(p.cpu().numpy())
            vv.append((p.exp().double() @ torch.as_tensor(_U64, device=device)).cpu().numpy())
            gg.append(g.float().cpu().numpy())
    return {"rank_logp": np.concatenate(lp).astype(np.float64),
            "value": np.concatenate(vv).astype(np.float64),
            "trunk": np.concatenate(gg).astype(np.float32)}


def sota_reference(checkpoint: str, d: Dict[str, Any], *, device: str, batch: int = 1024,
                   raw: Optional[Dict[str, Any]] = None) -> Tuple[np.ndarray, np.ndarray]:
    """SOTA 自己的 ``rank_head`` 在日志观测上的 log-softmax 与 V。"""
    model = load_sota(checkpoint, device)
    res = sota_forward(model, raw if raw is not None else d["raw"], d["feat_rows"], device=device, batch=batch)
    return res["rank_logp"], res["value"]


# ══════════════════════════════════════════════════════════════════════════
# 4. 主流程
# ══════════════════════════════════════════════════════════════════════════

def _critic_log_probs(name: str, d: Dict[str, Any], tr: np.ndarray, va: np.ndarray, *, device: str,
                      seed: int, hidden: int, layers: int, dropout: float = 0.0, enc: int = 64,
                      **train_kw: Any) -> Tuple[np.ndarray, Dict[str, Any]]:
    """训练一个 critic 并返回全体样本上的 log-softmax（长度 n）与训练记录。

    ``a_*``：仅观测；``b_*``：观测 + 特权紧凑特征；``c_*``：观测 + DeepSets（随从 32 维、手牌 41 维）。
    观测是 ``*_obs_*`` 的紧凑特征，或 ``*_trunk`` 的 SOTA 主干 global token（冻结，离线抽好）。
    """
    torch = _torch()
    fam = family_of(name)
    if fam is None:
        raise KeyError(name)
    base = d["trunk"] if fam == "trunk" else d["obs"]
    kind = name[0]
    if kind == "c":
        st_o = Standardizer().fit(base[tr])
        st_m = Standardizer().fit(d["minions"][tr], d["mpresent"][tr])
        st_h = Standardizer().fit(d["hands"][tr], d["hpresent"][tr])
        Mn = st_m(d["minions"]) * d["mpresent"][..., None]
        Hd = st_h(d["hands"]) * d["hpresent"][..., None]
        Xt = torch.from_numpy(st_o(base)).to(device)
        Mt = torch.from_numpy(Mn).to(device)
        Mp = torch.from_numpy(d["mpresent"]).to(device)
        Ht = torch.from_numpy(Hd).to(device)
        Hp = torch.from_numpy(d["hpresent"]).to(device)
        model = DeepSetsCritic(base.shape[1], hidden, layers, enc, dropout)
        fwd = lambda idx: model(Xt[idx], Mt[idx], Mp[idx], Ht[idx], Hp[idx])  # noqa: E731
    else:
        X = np.concatenate([base, d["priv"]], axis=1) if kind == "b" else base
        Xt = torch.from_numpy(Standardizer().fit(X[tr])(X)).to(device)
        model = MLPCritic(X.shape[1], hidden, layers, dropout)
        fwd = lambda idx: model(Xt[idx])  # noqa: E731
    state, info = train_critic(model, fwd, d["ranks"] - 1, tr, va, seed=seed, device=device, **train_kw)
    model.load_state_dict(state)
    info["n_features"] = int(base.shape[1] + (d["priv"].shape[1] if kind == "b" else 0))
    with torch.no_grad():
        lp = predict_log_probs(fwd, d["n"], device=device)
    return lp, info


def _percentile_ci(samples: np.ndarray, lo: float = 2.5, hi: float = 97.5) -> List[float]:
    s = np.asarray(samples, dtype=np.float64)
    s = s[np.isfinite(s)]
    return [float(np.percentile(s, lo)), float(np.percentile(s, hi))] if s.size else [float("nan")] * 2


def _games_index(d: Dict[str, Any], seed: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    sp = split_by_games(d["game"], valid_frac=0.2, seed=seed)
    return (np.flatnonzero(np.isin(d["game"], sp["train_games"])),
            np.flatnonzero(np.isin(d["game"], sp["valid_games"])), sp["train_games"], sp["valid_games"])


def run_split(d: Dict[str, Any], *, seed: int, device: str, critics: Sequence[str] = ALL_CRITICS,
              train_kw: Optional[Dict[str, Any]] = None, boot: int = 2000,
              references: Optional[Dict[str, np.ndarray]] = None,
              lp_const: Optional[np.ndarray] = None) -> Dict[str, Any]:
    """一次按局 80/20 划分下的完整比较（训练 critic、算指标、按局 bootstrap）。

    ``references`` / ``lp_const``：参照预测器的全体样本 log-softmax（常数预测取**训练集**名次分布，
    所以按划分给）。没给时常数预测在这里按训练集现算。
    """
    train_kw = dict(train_kw or {})
    tr, va, train_games, valid_games = _games_index(d, seed)
    games = np.unique(d["game"])
    g_index = {int(g): i for i, g in enumerate(games)}
    game_row = np.asarray([g_index[int(g)] for g in d["game"]], dtype=np.int64)
    out: Dict[str, Any] = {"seed": int(seed), "n_train": int(tr.size), "n_valid": int(va.size),
                           "train_games": int(train_games.size), "valid_games": int(valid_games.size),
                           "critics": {}}
    logp: Dict[str, np.ndarray] = {}
    infos: Dict[str, Any] = {}
    for name in critics:
        t0 = time.time()
        lp, info = _critic_log_probs(name, d, tr, va, device=device, seed=seed, **train_kw)
        logp[name] = lp
        infos[name] = dict(info, seconds=round(time.time() - t0, 1))
    if lp_const is None:
        hist = np.bincount(d["ranks"][tr] - 1, minlength=N_RANKS).astype(np.float64) + 1e-9
        lp_const = np.tile(np.log(hist / hist.sum())[None, :], (d["n"], 1))
    logp["const"] = lp_const
    if references:
        logp.update(references)
    stats: Dict[str, SuffStats] = {}
    for name, lp in logp.items():
        p = np.exp(lp)
        v = p @ _U64
        ce = -lp[np.arange(d["n"]), d["ranks"] - 1]
        full = evaluate_arrays(ce[va], d["u"][va], (d["u"] - v)[va], d["turn"][va])
        out["critics"][name] = {"valid": full, "train_ce": float(ce[tr].mean())}
        stats[name] = SuffStats(ce[va], d["u"][va], v[va], d["turn"][va], game_row[va], games.size)
    for name in critics:
        out["critics"][name]["fit"] = infos[name]
    # ── bootstrap（按验证局的重数）：所有预测器在同一次重采样上配对比较 ──
    va_g = valid_games
    g_pos = np.searchsorted(games, va_g)
    rng = np.random.default_rng(int(seed) + 99)
    keys = ("all", "ge9", "9-12", "13+", "5-8", "1-4")
    bases = [names[0] for names in FAMILIES.values() if names[0] in stats]
    refs_for_compare = bases + [r for r in ("sota_rank_head",) if r in stats]
    samples: Dict[str, List[float]] = {}
    for _ in range(int(boot)):
        pick = rng.integers(0, va_g.size, va_g.size)
        w = np.zeros(games.size, dtype=np.float64)
        np.add.at(w, g_pos[pick], 1.0)
        ev = {name: stats[name].eval(w) for name in stats}
        for name in stats:
            for k in keys:
                if ev[name][k].get("n", 0) <= 0:
                    continue
                samples.setdefault(f"{name}.ce.{k}", []).append(ev[name][k]["ce"])
                if ev[name][k]["resid_ratio"] is not None:      # 桶内 Var(u) = 0 时没有定义
                    samples.setdefault(f"{name}.ratio.{k}", []).append(ev[name][k]["resid_ratio"])
        for ref in refs_for_compare:
            for name in stats:
                if name == ref:
                    continue
                for k in keys:
                    a_r, x_r = ev[ref][k].get("resid_ratio"), ev[name][k].get("resid_ratio")
                    if a_r and x_r is not None:
                        samples.setdefault(f"{name}_over_{ref}.{k}", []).append(x_r / a_r)
                    a_c, x_c = ev[ref][k].get("ce"), ev[name][k].get("ce")
                    if a_c is not None and x_c is not None:
                        samples.setdefault(f"{name}_minus_{ref}_ce.{k}", []).append(x_c - a_c)
    out["bootstrap"] = {k: {"ci95": _percentile_ci(np.asarray(v)), "mean": float(np.mean(v)),
                            "n": len(v)} for k, v in samples.items()}
    return out


def _ratio(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return (float(a) / float(b)) if (a is not None and b not in (None, 0)) else None


def _verdict(point: Optional[float], ci: Optional[List[float]], thresh: float) -> str:
    """点估计与 95% 区间相对阈值的位置：``pass`` / ``fail`` / ``unclear``。

    三个判据都是「区间上端 ≤ 阈值」：残差方差比 ≤ 0.85 / 0.70，ΔCE ≤ −0.05（CE 越低越好）。
    区间完全落在阈值一侧才判「达到 / 未达到」，跨过阈值记 ``unclear``。
    """
    if point is None or not ci or not all(np.isfinite(ci)):
        return "n/a"
    if ci[1] <= thresh:
        return "pass"
    if ci[0] > thresh:
        return "fail"
    return "unclear"


def summarize(res: Dict[str, Any], *, ce_margin: float = 0.05, r_all: float = 0.85,
              r_ge9: float = 0.70) -> Dict[str, Any]:
    """把一次（或多次）划分的结果汇总成判据结论：每个家族里的 (b)、(c) 相对各自的 (a)。"""
    out: Dict[str, Any] = {"criteria": {"resid_ratio_all_max": r_all, "resid_ratio_ge9_max": r_ge9,
                                        "ce_minus_a_max": -ce_margin}, "per_critic": {}}
    base_split = res["per_split"][0]
    b = base_split["bootstrap"]
    sota = base_split["critics"].get("sota_rank_head")
    for name in base_split["critics"]:
        fam = family_of(name)
        if fam is None or FAMILIES[fam][0] == name:
            continue
        a_name = FAMILIES[fam][0]
        me, a = base_split["critics"][name]["valid"], base_split["critics"][a_name]["valid"]
        p_all = _ratio(me["all"]["resid_ratio"], a["all"]["resid_ratio"])
        p_ge9 = _ratio(me["ge9"]["resid_ratio"], a["ge9"]["resid_ratio"])
        d_ce = me["all"]["ce"] - a["all"]["ce"]
        ci_all, ci_ge9 = b.get(f"{name}_over_{a_name}.all"), b.get(f"{name}_over_{a_name}.ge9")
        ci_ce = b.get(f"{name}_minus_{a_name}_ce.all")
        v_all = _verdict(p_all, ci_all["ci95"] if ci_all else None, r_all)
        v_ge9 = _verdict(p_ge9, ci_ge9["ci95"] if ci_ge9 else None, r_ge9)
        v_ce = _verdict(d_ce, ci_ce["ci95"] if ci_ce else None, -ce_margin)
        out["per_critic"][name] = {
            "base": a_name, "family": fam,
            "resid_ratio_all": p_all, "resid_ratio_all_ci95": ci_all["ci95"] if ci_all else None,
            "resid_ratio_ge9": p_ge9, "resid_ratio_ge9_ci95": ci_ge9["ci95"] if ci_ge9 else None,
            "ce_minus_a": d_ce, "ce_minus_a_ci95": ci_ce["ci95"] if ci_ce else None,
            "verdict_all": v_all, "verdict_ge9": v_ge9, "verdict_ce": v_ce,
            "passes_S3": bool(v_all == "pass" and v_ge9 == "pass" and v_ce == "pass"),
            "multi_split": (res.get("multi_split") or {}).get(name),
        }
    for name in base_split["critics"]:
        me = base_split["critics"][name]["valid"]
        out["per_critic"].setdefault(name, {}).update({
            "resid_ratio_vs_sota_all": _ratio(me["all"]["resid_ratio"], sota["valid"]["all"]["resid_ratio"]) if sota else None,
            "resid_ratio_vs_sota_ge9": _ratio(me["ge9"]["resid_ratio"], sota["valid"]["ge9"]["resid_ratio"]) if sota else None,
            "resid_ratio_vs_sota_all_ci95": b.get(f"{name}_over_sota_rank_head.all", {}).get("ci95"),
            "resid_ratio_vs_sota_ge9_ci95": b.get(f"{name}_over_sota_rank_head.ge9", {}).get("ci95"),
            "ce_minus_sota": (me["all"]["ce"] - sota["valid"]["all"]["ce"]) if sota else None,
            "ce_minus_sota_ci95": b.get(f"{name}_minus_sota_rank_head_ce.all", {}).get("ci95"),
        })
    return out


def world_label(world: Dict[str, Any]) -> Tuple[str, str]:
    mode = str((world or {}).get("frozen_mode", "as_trained"))
    if mode == "intended":
        return ("intended", "冻结席用自己的权重前向、每局 reset（「2 席冻结网络」的设计本意）")
    return ("as-trained", "冻结席按基线训练的**实际**行为：权重是 learner 的；且策略对象不 reset、回合计数跨局累加，"
                          "每个 worker 只有最初几局正常打法，之后每个决策都被强制 EndTurn（2 席空壳）。"
                          "这是基线训练 iter 1 起数据的真实分布")


def render_report(res: Dict[str, Any]) -> str:
    c = res["config"]
    base = res["per_split"][0]
    summ = res["summary"]
    L: List[str] = []
    L.append(f"# 特权 critic 的离线检验 — {res['log_dir']}")
    L.append("")
    L.append(f"生成于 {res['created']}。数据：{res['n_decisions']:,} 个决策 / {res['n_games']} 局（全部带特权观测），"
             f"learner = `{res['checkpoint']}`（sha256 `{res['checkpoint_sha256'][:12]}…`）。")
    L.append(f"对手世界（{res['world_label']}）：{res['world_note']}。")
    L.append(f"划分：按局 80/20（seed {base['seed']}；训练 {base['train_games']} 局 / {base['n_train']:,} 决策，"
             f"验证 {base['valid_games']} 局 / {base['n_valid']:,} 决策）。同一组行、同样的训练预算"
             f"（Adam lr {c['lr']:g}、weight decay {c['weight_decay']:g}、dropout {c['dropout']}、batch {c['batch']}、"
             f"每 epoch 验证 {c['evals_per_epoch']} 次、最多 {c['max_epochs']} epoch、patience {c['patience']} 次验证）。"
             f"bootstrap：按验证局重采样 {c['boot']} 次，95% 百分位区间。")
    L.append("")
    L.append("两个 critic 家族：**compact** 用观测的紧凑特征；**trunk** 用 SOTA 主干（冻结）的 global token 作观测表示。"
             "每个家族里 a = 仅观测、b = 观测 + 特权紧凑特征、c = 观测 + DeepSets（对手真实随从 32 维、手牌 41 维）。")
    L.append("")

    def g(v: Dict[str, Any], k: str, f: str = "resid_ratio") -> str:
        return f"{v[k][f]:.3f}" if v.get(k, {}).get(f) is not None else "—"

    L.append("## 1. 验证集上的对比")
    L.append("")
    L.append("| 预测器 | CE | 残差比（/全体 Var(u)） | 桶内残差比 1–4 | 5–8 | 9–12 | 13+ | ≥9 | 早停 epoch |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    order = list(REFERENCES) + list(ALL_CRITICS)
    for name in order:
        if name not in base["critics"]:
            continue
        v = base["critics"][name]["valid"]
        ep = base["critics"][name].get("fit", {}).get("best_epoch", "—")
        L.append(f"| {name} | {v['all']['ce']:.4f} | {g(v, 'all')} | {g(v, '1-4')} | {g(v, '5-8')} | "
                 f"{g(v, '9-12')} | {g(v, '13+')} | {g(v, 'ge9')} | {ep} |")
    L.append("")
    v = base["critics"]["sota_rank_head"]["valid"]
    L.append("残差比 = Var(u − V)/Var(u)，按决策等权；「/全体 Var(u)」的分母是验证集全体的 Var(u)，"
             "各桶那一列的分母是桶内的 Var(u)。")
    L.append(f"全体 Var(u) = {v['all']['var_u']:.4f}；桶内 Var(u)：1–4 {v['1-4']['var_u']:.4f}、5–8 {v['5-8']['var_u']:.4f}、"
             f"9–12 {v['9-12']['var_u']:.4f}、13+ {v['13+']['var_u']:.4f}。回合 0 并入 1–4 桶。")
    L.append("")
    L.append("## 2. 相对各自 (a) 的残差方差比与 S3 判据")
    L.append("")
    L.append(f"判据：全体 ≤ {summ['criteria']['resid_ratio_all_max']}，回合 ≥ 9 ≤ "
             f"{summ['criteria']['resid_ratio_ge9_max']}，CE 至少低 {-summ['criteria']['ce_minus_a_max']} nats。"
             "区间完全落在阈值一侧才判「达到 / 未达到」，跨过阈值记 unclear。")
    L.append("")

    def fmt(x: Any, ci: Any, nd: int = 3) -> str:
        if x is None:
            return "—"
        return f"{x:.{nd}f} [{ci[0]:.{nd}f}, {ci[1]:.{nd}f}]" if ci else f"{x:.{nd}f}"

    L.append("| 家族 | critic | 全体比值 [95% CI] | ≥9 比值 [95% CI] | ΔCE vs (a) [95% CI] | 全体 | ≥9 | CE | S3 判据 |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for fam in FAMILIES:
        for name in FAMILIES[fam][1:]:
            s_ = summ["per_critic"].get(name)
            if not s_:
                continue
            L.append(f"| {fam} | {name} | {fmt(s_['resid_ratio_all'], s_['resid_ratio_all_ci95'])} | "
                     f"{fmt(s_['resid_ratio_ge9'], s_['resid_ratio_ge9_ci95'])} | "
                     f"{fmt(s_['ce_minus_a'], s_['ce_minus_a_ci95'])} | {s_['verdict_all']} | {s_['verdict_ge9']} | "
                     f"{s_['verdict_ce']} | **{'达到' if s_['passes_S3'] else '未达到'}** |")
    if res.get("multi_split"):
        L.append("")
        L.append(f"换划分的稳健性（{c['splits']} 个 seed；均值 ± 标准差）：")
        for name, m in res["multi_split"].items():
            L.append(f"- {name}：全体比值 {m['resid_ratio_all']['mean']:.3f} ± {m['resid_ratio_all']['std']:.3f}，"
                     f"≥9 比值 {m['resid_ratio_ge9']['mean']:.3f} ± {m['resid_ratio_ge9']['std']:.3f}，"
                     f"ΔCE {m['ce_minus_a']['mean']:+.3f} ± {m['ce_minus_a']['std']:.3f}")
    L.append("")
    L.append("### 与 SOTA 自己的 `rank_head`（现役 critic，仅观测）的对比")
    L.append("")
    L.append("| 预测器 | 残差比 / SOTA [95% CI] | ≥9 残差比 / SOTA [95% CI] | ΔCE vs SOTA [95% CI] |")
    L.append("|---|---|---|---|")
    for name in ALL_CRITICS:
        if name not in summ["per_critic"] or name.startswith("a"):
            continue
        s_ = summ["per_critic"][name]
        L.append(f"| {name} | {fmt(s_.get('resid_ratio_vs_sota_all'), s_.get('resid_ratio_vs_sota_all_ci95'))} | "
                 f"{fmt(s_.get('resid_ratio_vs_sota_ge9'), s_.get('resid_ratio_vs_sota_ge9_ci95'))} | "
                 f"{fmt(s_.get('ce_minus_sota'), s_.get('ce_minus_sota_ci95'))} |")
    for name in ALL_CRITICS:
        if name.startswith("a") and name in summ["per_critic"]:
            s_ = summ["per_critic"][name]
            L.append(f"| {name} | {fmt(s_.get('resid_ratio_vs_sota_all'), s_.get('resid_ratio_vs_sota_all_ci95'))} | "
                     f"{fmt(s_.get('resid_ratio_vs_sota_ge9'), s_.get('resid_ratio_vs_sota_ge9_ci95'))} | "
                     f"{fmt(s_.get('ce_minus_sota'), s_.get('ce_minus_sota_ci95'))} |")
    ctx = res.get("context_full_set")
    if ctx:
        L.append("")
        L.append(f"## 3. 对照：所有局（含没有特权观测的局）上的常数 / SOTA，80/20，验证 {ctx['valid_games']} 局")
        L.append("")
        L.append("| 预测器 | CE | 全体残差比 | ≥9 残差比 |")
        L.append("|---|---:|---:|---:|")
        for name, cc in ctx["critics"].items():
            vv = cc["valid"]
            L.append(f"| {name} | {vv['all']['ce']:.4f} | {vv['all']['resid_ratio']:.3f} | {vv['ge9']['resid_ratio']:.3f} |")
        L.append("")
        L.append("这一节只用不需要特权特征的预测器，数据集是日志里的全部局"
                 f"（{ctx['n_decisions']:,} 个决策 / {ctx['n_games']} 局）；上面两节只用了带特权观测的局。")
    L.append("")
    L.append("## 4. 备注")
    L.append("")
    L.append(f"- 特征维度：观测紧凑 {res['feature_dims']['obs']}；特权紧凑 {res['feature_dims']['priv']}；"
             f"SOTA 主干 global token {res['feature_dims'].get('trunk')}；"
             f"DeepSets 的输入是每个对手 {O.N_BOARD}×{O.MINION_F} 的随从与 {O.N_HAND}×{O.ITEM_F} 的手牌。")
    L.append("- SOTA 参照是它自己的 `rank_head`（与 actor 共享主干，由 PPO 的价值项训练），在日志的观测上前向；"
             "常数预测取训练集的名次分布。")
    L.append("- 标签按局共享（一局的所有决策同名次）：训练集只有「局数」个独立标签，网络几个 epoch 就能背下来，"
             "所以早停比 epoch 细、并带 weight decay / dropout / 梯度裁剪。")
    L.append("- 残差比 = Var(u − V)/Var(u)；u = 1 − 2(r−1)/7。")
    L.append("")
    return "\n".join(L)


def run_offline(log_dir: str, *, checkpoint: str, device: str, splits: int = 1, boot: int = 2000,
                hidden: int = 512, layers: int = 3, max_epochs: int = 40, patience: int = 12,
                lr: float = 3e-4, batch: int = 1024, weight_decay: float = 1e-4, dropout: float = 0.2,
                evals_per_epoch: int = 4, grad_clip: float = 1.0, enc: int = 64,
                critics: Sequence[str] = ALL_CRITICS, context_full_set: bool = True,
                out_md: Optional[str] = None, out_json: Optional[str] = None) -> Dict[str, Any]:
    """完整流程：读日志 → 训练 critic → 参照 → bootstrap → 报告。返回结果字典（已落盘）。

    ``log_dir`` 可以是逗号分隔的多个日志目录（局号按目录偏移后合并）。
    """
    t0 = time.time()
    log_dirs = [x for x in str(log_dir).split(",") if x.strip()]
    manifest = {}
    for ld in log_dirs:
        mp = os.path.join(ld, "manifest.json")
        if os.path.isfile(mp):
            manifest = json.load(open(mp, encoding="utf-8"))
            break
    print(f"[priv-offline] 读日志 {log_dirs}", flush=True)
    parts = [build_dataset(ld, with_priv=True) for ld in log_dirs]
    sota_model = load_sota(checkpoint, device)
    refs_rank, refs_val = [], []
    for x in parts:
        print(f"[priv-offline] {x['log_dir']}: 决策 {x['n']:,} / 局 {x['n_games']}；SOTA 前向", flush=True)
        sf = sota_forward(sota_model, x["raw"], x["feat_rows"], device=device)
        x["trunk"] = sf["trunk"]
        refs_rank.append(sf["rank_logp"])
        refs_val.append(sf["value"])
    lp_sota = np.concatenate(refs_rank)
    d = merge_datasets(parts)
    print(f"[priv-offline] 合计决策 {d['n']:,} / 局 {d['n_games']}；观测特征 {d['obs'].shape[1]} 维，"
          f"特权特征 {d['priv'].shape[1]} 维，主干 {d['trunk'].shape[1]} 维", flush=True)
    tr_kw = dict(hidden=hidden, layers=layers, max_epochs=max_epochs, patience=patience, lr=lr, batch=batch,
                 weight_decay=weight_decay, dropout=dropout, evals_per_epoch=evals_per_epoch,
                 grad_clip=grad_clip, enc=enc)
    per_split: List[Dict[str, Any]] = []
    multi: Dict[str, Dict[str, List[float]]] = {}
    for seed in range(int(splits)):
        _tr, _va, tr_g, va_g = _games_index(d, seed)
        print(f"[priv-offline] 划分 seed={seed}：训练 {tr_g.size} 局 / 验证 {va_g.size} 局", flush=True)
        rs = run_split(d, seed=seed, device=device, critics=critics, train_kw=tr_kw, boot=boot,
                       references={"sota_rank_head": lp_sota})
        for name in critics:
            if family_of(name) is None or FAMILIES[family_of(name)][0] == name:
                continue
            a_name = FAMILIES[family_of(name)][0]
            a, x_ = rs["critics"][a_name]["valid"], rs["critics"][name]["valid"]
            m = multi.setdefault(name, {"resid_ratio_all": [], "resid_ratio_ge9": [], "ce_minus_a": []})
            for k, key in (("resid_ratio_all", "all"), ("resid_ratio_ge9", "ge9")):
                r = _ratio(x_[key]["resid_ratio"], a[key]["resid_ratio"])
                if r is not None:
                    m[k].append(r)
            m["ce_minus_a"].append(x_["all"]["ce"] - a["all"]["ce"])
        per_split.append(rs)
    multi_out = {k: {kk: {"mean": float(np.mean(vv)), "std": float(np.std(vv, ddof=1)) if len(vv) > 1 else 0.0,
                          "values": vv} for kk, vv in v.items()} for k, v in multi.items()}
    world = manifest.get("world", {}) or {}
    wl, wnote = world_label(world)
    result: Dict[str, Any] = {
        "schema": "hsbg.priv_critic_offline.v1",
        "created": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "log_dir": ",".join(log_dirs), "checkpoint": checkpoint,
        "checkpoint_sha256": (manifest.get("weights", {}).get("checkpoint", {}).get("sha256")
                              or _sha256(checkpoint)),
        "n_decisions": d["n"], "n_games": d["n_games"],
        "world": world, "world_label": wl, "world_note": wnote,
        "config": dict(splits=int(splits), boot=int(boot), **tr_kw),
        "feature_dims": {"obs": int(d["obs"].shape[1]), "priv": int(d["priv"].shape[1]),
                         "trunk": int(d["trunk"].shape[1])},
        "per_split": per_split,
        "multi_split": multi_out,
        "elapsed_s": round(time.time() - t0, 1),
    }
    result["summary"] = summarize(result)
    md_path = out_md or os.path.join(log_dirs[0], "OFFLINE_REPORT.md")
    js_path = out_json or os.path.join(log_dirs[0], "OFFLINE_REPORT.json")

    def _write() -> None:
        text = render_report(result)
        with open(js_path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(to_jsonable(result), f, ensure_ascii=False, indent=1)
        os.replace(js_path + ".tmp", js_path)
        with open(md_path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(md_path + ".tmp", md_path)

    _write()                           # 主结果先落盘；下面的对照是附加信息
    if context_full_set:
        print("[priv-offline] 对照：全部局上的常数 / SOTA", flush=True)
        full_parts = [build_dataset(ld, with_priv=False) for ld in log_dirs]
        lp_c, lp_s = [], []
        for x in full_parts:
            lp_c.append(np.tile(np.log(np.ones(N_RANKS) / N_RANKS)[None, :], (x["n"], 1)))
            lp_s.append(sota_forward(sota_model, x["raw"], x["feat_rows"], device=device)["rank_logp"])
        dfull = merge_datasets(full_parts)
        _tr, va, _tg, vg = _games_index(dfull, 0)
        tr = np.flatnonzero(np.isin(dfull["game"], split_by_games(dfull["game"], seed=0)["train_games"]))
        hist = np.bincount(dfull["ranks"][tr] - 1, minlength=N_RANKS).astype(np.float64) + 1e-9
        lp_const = np.concatenate([np.tile(np.log(hist / hist.sum())[None, :], (x["n"], 1)) for x in full_parts])
        ctx: Dict[str, Any] = {"valid_games": int(vg.size), "critics": {}}
        for name, lp in (("const", lp_const), ("sota_rank_head", np.concatenate(lp_s))):
            v = np.exp(lp) @ _U64
            ce = -lp[np.arange(dfull["n"]), dfull["ranks"] - 1]
            ctx["critics"][name] = {"valid": evaluate_arrays(ce[va], dfull["u"][va], (dfull["u"] - v)[va],
                                                             dfull["turn"][va])}
        ctx["n_decisions"] = dfull["n"]
        ctx["n_games"] = dfull["n_games"]
        result["context_full_set"] = ctx
        result["elapsed_s"] = round(time.time() - t0, 1)
        _write()
    print(f"[priv-offline] 写出 {md_path} 与 {js_path}（{result['elapsed_s']}s）", flush=True)
    return result


def ridge_r2(x_tr: np.ndarray, y_tr: np.ndarray, x_va: np.ndarray, y_va: np.ndarray,
              lam: float) -> float:
    """岭回归（训练集标准化、截距不正则）在验证集上的 R²。``lam`` 作用在相关尺度的 Gram 矩阵上。"""
    mu = x_tr.mean(axis=0)
    sd = np.maximum(x_tr.std(axis=0), 1e-6)
    a = np.concatenate([np.ones((x_tr.shape[0], 1)), (x_tr - mu) / sd], axis=1)
    b = np.concatenate([np.ones((x_va.shape[0], 1)), (x_va - mu) / sd], axis=1)
    ym = float(y_tr.mean())
    n = float(a.shape[0])
    gram = (a.T @ a) / n
    rhs = (a.T @ (y_tr - ym)) / n
    reg = float(lam) * np.eye(gram.shape[0])
    reg[0, 0] = 0.0
    w = np.linalg.solve(gram + reg, rhs)
    pred = b @ w + ym
    return float(1.0 - ((y_va - pred) ** 2).sum() / max(((y_va - y_va.mean()) ** 2).sum(), 1e-300))


def linear_probe(d: Dict[str, Any], v_sota: np.ndarray, *, seed: int = 0,
                 lams: Sequence[float] = (1e-3, 1e-2, 1e-1, 1.0)) -> Dict[str, Any]:
    """线性探针：若干特征集对 ``u`` 与「SOTA critic 的残差」``u − V_sota`` 的验证 R²（岭回归，按局划分）。

    MLP 几个 epoch 就开始记局，线性探针没有这个问题：它回答的是「特权特征里有没有**线性可取**的增量信息」。
    """
    tr, va, _, _ = _games_index(d, seed)
    sets = {
        "obs": d["obs"],
        "obs+priv": np.concatenate([d["obs"], d["priv"]], axis=1),
        "trunk": d["trunk"],
        "trunk+obs": np.concatenate([d["trunk"], d["obs"]], axis=1),
        "trunk+priv": np.concatenate([d["trunk"], d["priv"]], axis=1),
    }
    targets = {"u": d["u"], "u_minus_V_sota": d["u"] - v_sota}
    out: Dict[str, Any] = {"seed": int(seed), "n_train": int(tr.size), "n_valid": int(va.size), "lams": list(lams),
                           "r2": {}}
    for tname, y in targets.items():
        out["r2"][tname] = {}
        for sname, X in sets.items():
            r2s = [ridge_r2(X[tr], y[tr], X[va], y[va], lam) for lam in lams]
            out["r2"][tname][sname] = {"best": max(r2s), "best_lam": float(lams[int(np.argmax(r2s))]),
                                       "all": r2s, "n_features": int(X.shape[1])}
    return out


def render_probe(pr: Dict[str, Any]) -> str:
    L: List[str] = []
    L.append("# 线性探针：特权特征有没有线性可取的增量信息")
    L.append("")
    L.append(f"按局 80/20（seed {pr['seed']}；训练 {pr['n_train']:,} 决策，验证 {pr['n_valid']:,} 决策）；"
             f"岭回归，λ 从 {pr['lams']} 里取验证 R² 最高者（每个特征集各自取，口径相同）。R² 是验证集上相对常数预测的解释比例。")
    L.append("")
    L.append("| 目标 | 特征集 | 维度 | 验证 R² | λ |")
    L.append("|---|---|---:|---:|---:|")
    for tname, sets in pr["r2"].items():
        for sname, r in sets.items():
            L.append(f"| {tname} | {sname} | {r['n_features']} | {r['best']:.4f} | {r['best_lam']:g} |")
    L.append("")
    L.append("读法：同一目标下 `trunk+priv` 比 `trunk`、`obs+priv` 比 `obs` 高出多少，就是特权紧凑特征在线性口径下的增量；"
             "`u_minus_V_sota` 这一行直接问的是「在现役 critic 之后还剩多少可以被特权特征解释」。")
    L.append("")
    return "\n".join(L)


def _probe_main(a: Any, ckpt: str) -> Dict[str, Any]:
    """``--probe-only``：读日志、抽 SOTA 的主干特征与 V，跑 :func:`linear_probe` 并落盘。"""
    log_dirs = [x for x in str(a.log_dir).split(",") if x.strip()]
    parts = [build_dataset(ld, with_priv=True) for ld in log_dirs]
    sota_model = load_sota(ckpt, a.device)
    vals = []
    for x in parts:
        sf = sota_forward(sota_model, x["raw"], x["feat_rows"], device=a.device)
        x["trunk"] = sf["trunk"]
        vals.append(sf["value"])
        print(f"[priv-offline] {x['log_dir']}: 决策 {x['n']:,} / 局 {x['n_games']}", flush=True)
    d = merge_datasets(parts)
    pr = linear_probe(d, np.concatenate(vals), seed=0)
    md = os.path.join(log_dirs[0], "LINEAR_PROBE.md")
    js = os.path.join(log_dirs[0], "LINEAR_PROBE.json")
    with open(js, "w", encoding="utf-8") as f:
        json.dump(to_jsonable(pr), f, ensure_ascii=False, indent=1)
    with open(md, "w", encoding="utf-8") as f:
        f.write(render_probe(pr))
    print(f"[priv-offline] 线性探针写出 {md} 与 {js}", flush=True)
    return pr


def _sha256(path: str) -> str:
    import hashlib  # noqa: PLC0415

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log-dir", default=os.path.join(ROOT, "runs", "_priv_log"),
                    help="日志目录；逗号分隔多个时合并（局号按目录偏移）")
    ap.add_argument("--checkpoint", default="",
                    help="SOTA 权重（参照与 trunk 特征用）；默认取日志 manifest 里记录的 checkpoint")
    ap.add_argument("--device", default="cuda:7")
    ap.add_argument("--splits", type=int, default=1, help="按局划分的 seed 个数（主结果 = seed 0）")
    ap.add_argument("--boot", type=int, default=2000, help="按局 bootstrap 次数")
    ap.add_argument("--critics", default=",".join(ALL_CRITICS), help="逗号分隔；默认两个家族全跑")
    ap.add_argument("--hidden", type=int, default=512)
    ap.add_argument("--enc", type=int, default=64, help="DeepSets 的编码宽度")
    ap.add_argument("--max-epochs", type=int, default=40)
    ap.add_argument("--patience", type=int, default=12, help="早停 patience（按验证次数计）")
    ap.add_argument("--evals-per-epoch", type=int, default=4)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--dropout", type=float, default=0.2)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--batch", type=int, default=1024)
    ap.add_argument("--no-context", action="store_true", help="不跑「全部局」的常数 / SOTA 对照")
    ap.add_argument("--out-md", default="", help="Markdown 报告路径（默认第一个 LOG_DIR/OFFLINE_REPORT.md）")
    ap.add_argument("--out-json", default="", help="JSON 结果路径（默认第一个 LOG_DIR/OFFLINE_REPORT.json）")
    ap.add_argument("--probe-only", action="store_true",
                    help="只跑线性探针（岭回归），结果写第一个 LOG_DIR/LINEAR_PROBE.md 与 .json")
    a = ap.parse_args(argv)
    manifest = os.path.join(a.log_dir.split(",")[0], "manifest.json")
    ckpt = a.checkpoint
    if not ckpt:
        m = json.load(open(manifest, encoding="utf-8"))
        ckpt = os.path.join(ROOT, m["weights"]["checkpoint"]["path"])
    if a.probe_only:
        _probe_main(a, ckpt)
        return 0
    run_offline(a.log_dir, checkpoint=ckpt, device=a.device, splits=a.splits, boot=a.boot,
                hidden=a.hidden, enc=a.enc, max_epochs=a.max_epochs, patience=a.patience, lr=a.lr,
                batch=a.batch, weight_decay=a.weight_decay, dropout=a.dropout,
                evals_per_epoch=a.evals_per_epoch, grad_clip=a.grad_clip,
                critics=[x for x in a.critics.split(",") if x],
                context_full_set=(not a.no_context), out_md=(a.out_md or None),
                out_json=(a.out_json or None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
