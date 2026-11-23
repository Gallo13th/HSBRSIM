"""``hsbg.az.train.d1_audit``（D1 度量审计）单测：CPU、tiny 网络，不依赖引擎。

覆盖：
1. 参数范围（策略 / critic / 辅助头；trunk）；
2. SRHT 投影：Walsh–Hadamard 正确、范数与内积保持、短向量无损；
3. 逐局梯度的定义：``Σ_g G_g`` 等于整批梯度，且与「逐样本反传 ℓ_i/N 再按局求和」的朴素算法一致；
   forced 样本权重为 0；
4. ``tr(Σ_game)`` 在样本彼此独立（合成高斯梯度）时估计正确；
5. ``SNR²(b)`` 随 b 线性、临界批量插值正确、对半分组内积无偏；
6. 优势残差的回合桶与比值；各损失项梯度之和等于 total 的梯度；KL 地板；
7. 关闭审计（或审计之后）``train_ppo`` 的结果逐位不变；入口参数默认关闭。
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys

import numpy as np
import pytest

from hsbg.az.train.common import N_ACTIONS, N_PLAYERS, OBS_CARDS, OBS_FLOATS
from hsbg.az.train.ppo import (PPOBatch, PPOConfig, build_batch_from_records,
                               masked_probs_np, train_ppo, value_from_rank_logits_np)
from hsbg.az.train import d1_audit as A

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _torch():
    return pytest.importorskip("torch")


def _random_mask(rng: np.random.Generator) -> np.ndarray:
    mask = np.zeros(N_ACTIONS, dtype=bool)
    mask[rng.choice(N_ACTIONS, size=int(rng.integers(2, 8)), replace=False)] = True
    return mask


def _synthetic_batch(model, *, seed: int = 7, n_games: int = 6, decisions_per_seat: int = 2,
                     forced_every: int = 5, lam: float = 0.95) -> PPOBatch:
    """用**当前模型**自己的 masked softmax 生成动作/old_logprob（ratio 起点 = 1），带 forced 样本。"""
    torch = _torch()
    rng = np.random.default_rng(seed)
    records = []
    model.eval()
    for g in range(n_games):
        for seat in range(N_PLAYERS):
            rank = int((g * 3 + seat) % N_PLAYERS) + 1
            for t in range(decisions_per_seat):
                features = rng.normal(size=OBS_FLOATS).astype(np.float32)
                cards = rng.integers(0, 4000, size=OBS_CARDS).astype(np.int32)
                mask = _random_mask(rng)
                with torch.no_grad():
                    out = model(torch.from_numpy(features[None]),
                                torch.from_numpy(cards.astype(np.int64)[None]))
                probs = masked_probs_np(out[0].numpy()[0], mask)
                probs = probs / max(float(probs.sum()), 1e-12)
                action = int(rng.choice(N_ACTIONS, p=probs))
                records.append({
                    "features": features, "cards": cards, "mask": mask, "action": action,
                    "old_logprob": float(np.log(max(float(probs[action]), 1e-12))),
                    "value": float(value_from_rank_logits_np(out[1].numpy()[0])[0]),
                    "target_pi": None, "rank": rank, "seat": seat, "game_id": g, "turn": t,
                    "forced": bool(forced_every > 0 and (g + seat + t) % forced_every == 0),
                })
    return build_batch_from_records(records, gamma=1.0, lam=lam, step_penalty=1e-3)


def _tiny_cfg(**kw) -> PPOConfig:
    base = dict(device="cpu", value_loss="rank", pi_coef=0.0, minibatch=16, grad_accum=2,
                lr=1e-3, entropy_coef=0.01, value_coef=0.5)
    base.update(kw)
    return PPOConfig(**base)


@pytest.fixture()
def tiny():
    torch = _torch()
    from hsbg.az.train.model import build_net

    torch.manual_seed(0)
    model = build_net(16)
    return model, _synthetic_batch(model)


# ── 1. 参数范围 ──────────────────────────────────────────────────────────
def test_param_scopes_split_policy_critic_and_aux_heads():
    torch = _torch()
    from hsbg.az.train.model import build_net

    model = build_net(16, seq_head=True)
    sc = A.param_scopes(model)
    assert "rank_head.weight" in sc["critic"] and "rank_head.weight" not in sc["policy"]
    assert "rank_head.weight" in sc["all"]
    # 辅助头不属于任何范围（基线的损失不碰它们）
    assert "seq_head.weight" not in sc["policy"] and "seq_head.weight" not in sc["all"]
    assert "seq_head.weight" not in sc["trunk"]
    # tiny：norm + trunk 是共用主干，policy_head 是策略头
    assert "policy_head.weight" in sc["policy"] and "policy_head.weight" not in sc["trunk"]
    assert {"norm.weight", "trunk.0.weight", "trunk.2.weight"} <= set(sc["trunk"])
    assert sc["policy"] == sc["trunk"] + ["policy_head.weight", "policy_head.bias"]
    n_all = sum(p.numel() for p in model.parameters())
    assert sum(dict(model.named_parameters())[n].numel() for n in sc["all"]) \
        == n_all - sum(p.numel() for p in model.seq_head.parameters())


def test_param_scopes_entity_heads():
    pytest.importorskip("hsbg_engine")
    torch = _torch()
    from hsbg.az.train.model import build_net

    model = build_net(arch="entity", d_model=32, n_layers=2, n_heads=4)
    sc = A.param_scopes(model)
    tops = {n.split(".")[0] for n in sc["trunk"]}
    assert "trunk" in tops and "card_id" in tops and "global_proj" in tops
    # 策略头不在 trunk 里；critic 头不在 policy 里
    for head in ("scalar_head", "q_buy", "q_board", "move_bias", "pos_play"):
        assert head not in tops and any(n == head or n.startswith(head + ".")
                                         for n in sc["policy"]), head
    assert all(n.startswith(("rank_head.", "value_head.")) for n in sc["critic"])
    assert not any(n.startswith("rank_head.") for n in sc["policy"])


# ── 2. 投影 ──────────────────────────────────────────────────────────────
def test_fwht_matches_explicit_hadamard_matrix():
    torch = _torch()
    n = 16
    x = torch.randn(3, n)
    H = torch.tensor([[(-1) ** bin(i & j).count("1") for j in range(n)] for i in range(n)],
                     dtype=torch.float32)
    for row in x:                       # fwht_inplace 处理的是一维向量（整条扁平梯度）
        y = row.clone()
        A.fwht_inplace(y)
        assert torch.allclose(y, H @ row, atol=1e-4)
    with pytest.raises(ValueError):
        A.fwht_inplace(torch.zeros(12))


def test_srht_projection_preserves_norms_and_inner_products():
    torch = _torch()
    torch.manual_seed(0)
    n, k = 5000, 4096
    pr = A.SRHTProjector(n, k, seed=3, device="cpu")
    assert pr.npad == 8192 and pr.k == k
    worst_norm, worst_ip = 0.0, 0.0
    for _ in range(12):
        x, y = torch.randn(n), torch.randn(n)
        px, py = pr(x), pr(y)
        worst_norm = max(worst_norm, abs(float((px * px).sum() / (x * x).sum()) - 1.0),
                         abs(float((py * py).sum() / (y * y).sum()) - 1.0))
        # 内积的投影误差量级是 ‖x‖‖y‖/√k（k=4096 时 1.6%）；两个独立向量几乎正交，
        # 所以用相对 ‖x‖‖y‖ 的绝对误差来检验，而不是相对内积本身
        worst_ip = max(worst_ip, abs(float((px * py).sum() - (x * y).sum()))
                       / float(x.norm() * y.norm()))
    assert worst_norm < 0.10            # 1σ = √(2/k) ≈ 2.2%
    assert worst_ip < 0.10              # 1σ = 1/√k ≈ 1.6%
    # 两次调用结果相同（方向固定、与数据无关）
    x = torch.randn(n)
    assert torch.equal(pr(x), pr(x))
    # 不同的种子给出不同的方向
    pr2 = A.SRHTProjector(n, k, seed=4, device="cpu")
    assert not torch.allclose(pr(x), pr2(x))


def test_srht_projection_is_lossless_when_vector_is_shorter_than_k():
    torch = _torch()
    torch.manual_seed(0)
    n = 300
    pr = A.SRHTProjector(n, 4096, seed=0, device="cpu")   # npad = 512 < k：取全部行
    assert pr.k == 512
    x, y = torch.randn(n), torch.randn(n)
    px, py = pr(x), pr(y)
    assert float((px * px).sum()) == pytest.approx(float((x * x).sum()), rel=1e-4)
    assert float((px * py).sum()) == pytest.approx(float((x * y).sum()), abs=1e-4)


# ── 3. 逐局梯度的定义 ─────────────────────────────────────────────────────
def _naive_game_gradients(model, batch: PPOBatch, cfg: PPOConfig) -> np.ndarray:
    """参考实现：逐样本反传 ℓ_i/N（forced 权重 0），再按局求和。不经过被测代码的求和路径。"""
    torch = _torch()
    names = A.param_scopes(model)["policy"]
    params = [dict(model.named_parameters())[n] for n in names]
    advn, _ = A.normalize_advantages_whole_batch(batch.advantages, ~batch.forced)
    n_valid = int((~batch.forced).sum())
    D = A._DeviceBatch(batch, "cpu")
    m = int(np.unique(batch.game_ids).size)
    G = np.zeros((m, sum(p.numel() for p in params)), dtype=np.float64)
    for i in range(len(batch)):
        model.zero_grad(set_to_none=True)
        logp, _rank, _sv = A._forward(model, D, torch.arange(i, i + 1),
                                      __import__("contextlib").nullcontext())
        alp = logp.gather(1, torch.tensor([[int(batch.actions[i])]])).squeeze(1)
        ratio = torch.exp(alp - torch.tensor([float(batch.old_logprobs[i])]))
        a = torch.tensor([advn[i]])
        eps = float(cfg.clip)
        per = -torch.minimum(ratio * a, torch.clamp(ratio, 1 - eps, 1 + eps) * a)
        w = 0.0 if bool(batch.forced[i]) else 1.0
        (per[0] * w / n_valid).backward()
        off = 0
        for p in params:
            if p.grad is not None:
                G[int(batch.game_ids[i]), off:off + p.numel()] += p.grad.reshape(-1).numpy()
            off += p.numel()
    model.zero_grad(set_to_none=True)
    return G


def test_game_gradients_match_naive_per_sample_and_full_batch(tiny):
    model, batch = tiny
    cfg = _tiny_cfg()
    gr = A.per_game_gradients(model, batch, cfg, project=False)
    G = gr["P"][0]
    ref = _naive_game_gradients(model, batch, cfg)
    assert G.shape == ref.shape and G.shape[0] == np.unique(batch.game_ids).size
    # 与朴素实现一致
    assert np.linalg.norm(G - ref) / np.linalg.norm(ref) < 1e-4
    # Σ_g G_g = 整批梯度；ḡ = G_full / m
    assert np.linalg.norm(G.sum(axis=0) - gr["G_full"]) / np.linalg.norm(gr["G_full"]) < 1e-4
    assert np.linalg.norm(gr["gbar"] * G.shape[0] - gr["G_full"]) / np.linalg.norm(gr["G_full"]) < 1e-4
    # 精确的逐局范数
    assert np.allclose((G * G).sum(axis=1), gr["norm2"])
    # 审计之后：参数没变、没有残留梯度
    assert all(p.grad is None for p in model.parameters())


def test_game_gradients_give_forced_samples_zero_weight(tiny):
    model, batch = tiny
    assert int(batch.forced.sum()) > 0
    cfg = _tiny_cfg()
    g0 = A.per_game_gradients(model, batch, cfg, project=False)["G_full"]
    # 把 forced 样本的动作换成另一个合法动作：梯度必须不变
    actions = batch.actions.copy()
    legal_all = np.flatnonzero(batch.masks.any(axis=1))
    assert legal_all.size
    for i in np.flatnonzero(batch.forced):
        legal = np.flatnonzero(batch.masks[i])
        actions[i] = int(legal[-1]) if int(legal[-1]) != int(actions[i]) else int(legal[0])
    fields = ["features", "cards", "masks", "actions", "old_logprobs", "values", "rewards",
              "dones", "advantages", "returns", "seats", "game_ids", "ranks", "turns",
              "target_pi", "has_pi", "episode_ids"]
    other = PPOBatch(**{k: (actions if k == "actions" else copy.deepcopy(getattr(batch, k)))
                        for k in fields}, forced=batch.forced.copy(), meta=dict(batch.meta))
    g1 = A.per_game_gradients(model, other, cfg, project=False)["G_full"]
    assert np.array_equal(g0, g1)


def test_projected_game_gradients_keep_norms_and_mean(tiny):
    model, batch = tiny
    cfg = _tiny_cfg()
    exact = A.per_game_gradients(model, batch, cfg, project=False)
    proj = A.per_game_gradients(model, batch, cfg, n_proj=2048, proj_seeds=(0, 1))
    assert proj["P"].shape[0] == 2 and proj["P"].shape[2] == proj["k"]
    # 精确量（范数、ḡ、整批梯度）不随投影改变
    assert np.allclose(proj["norm2"], exact["norm2"])
    assert np.allclose(proj["gbar"], exact["gbar"]) and np.allclose(proj["G_full"], exact["G_full"])
    # 投影后的逐局范数在真实范数的 ±25% 内（1σ = 2.2%，6 局）
    ratio = (proj["P"][0] ** 2).sum(axis=1) / exact["norm2"]
    assert np.all(np.abs(ratio - 1.0) < 0.25), ratio
    # 投影后的逐局梯度之和 ≈ 整批梯度的投影
    mean_proj = proj["P"][0].mean(axis=0)
    exact_norm = float(np.sqrt(exact["gbar"] @ exact["gbar"]))
    # ḡ 的投影范数在真实范数的 ±25% 内（1σ = 1.1%）
    assert abs(float(np.sqrt((mean_proj ** 2).sum())) / exact_norm - 1.0) < 0.25


# ── 4./5. 噪声估计量（合成梯度） ─────────────────────────────────────────
def _gaussian_game_gradients(seed: int = 0, m: int = 96, d: int = 400, sigma: float = 1.0,
                              b_simple: float = 20.0) -> np.ndarray:
    """m 局、d 维；tr(Σ) = d·σ²，‖g‖² 取得使 B_simple = tr(Σ)/‖g‖² = b_simple。"""
    rng = np.random.default_rng(seed)
    mu = rng.normal(size=d)
    mu *= np.sqrt(d * sigma ** 2 / b_simple / (mu @ mu))
    return mu[None, :] + sigma * rng.normal(size=(m, d))


def test_tr_sigma_unbiased_for_independent_gaussian_gradients():
    d, sigma, m = 300, 0.7, 64
    rel = []
    for seed in range(6):
        st = A.noise_stats_exact(_gaussian_game_gradients(seed, m=m, d=d, sigma=sigma))
        rel.append(st["tr_sigma_game"] / (d * sigma ** 2) - 1.0)
    assert abs(np.mean(rel)) < 0.08            # 单次估计的相对标准差 ≈ √(2/(m−1)) ≈ 5.6%
    # 任务书里的 m/(m−1)·Σ_g 写法多一个因子 m：不是无偏的（合成高斯上给出 m·d·σ²）
    G1 = _gaussian_game_gradients(0, m=m, d=d, sigma=sigma)
    biased = m / (m - 1) * float(((G1 - G1.mean(0)) ** 2).sum())
    assert biased / (d * sigma ** 2) == pytest.approx(m, rel=0.1)
    # 有偏的 m=1 直接给出 None，而不是除零
    assert A.noise_stats_exact(np.ones((1, 4)))["tr_sigma_game"] is None
    # E‖ḡ‖² = ‖g‖² + tr(Σ)/m
    G = _gaussian_game_gradients(11, m=48, d=d, sigma=sigma)
    st = A.noise_stats_exact(G)
    assert st["gbar_norm2"] == pytest.approx(float((G.mean(0) @ G.mean(0))), rel=1e-9)
    assert st["tr_sigma_game"] > 0


def test_snr2_curve_is_linear_in_b_and_locates_b_crit():
    b_true = 20.0
    G = _gaussian_game_gradients(3, m=192, d=1000, b_simple=b_true)   # 与 D1 相同：192 局
    bs = [1, 2, 4, 8, 16, 32, 48, 64, 96]
    curve = A.snr2_curve(G, bs, n_splits=40)
    means = [float(np.mean(curve[b])) for b in bs]
    # SNR²(b) ≈ b / B_simple
    for b, y in zip(bs, means):
        assert y == pytest.approx(b / b_true, rel=0.25), (b, y)
    # 线性：过原点的最小二乘 R² 接近 1
    slope = float(np.dot(bs, means) / np.dot(bs, bs))
    resid = np.array(means) - slope * np.array(bs)
    assert 1.0 - float((resid ** 2).sum()) / float((np.array(means) ** 2).sum()) > 0.98
    crit = A.interpolate_b_crit(bs, means)
    assert crit["range"] == "in range" and crit["b_crit"] == pytest.approx(b_true, rel=0.2)
    assert crit["bracket"] == [16, 32]
    # 单调性：均值随 b 上升
    assert all(y0 < y1 for y0, y1 in zip(means, means[1:]))


def test_interpolate_b_crit_out_of_range_labels():
    assert A.interpolate_b_crit([1, 2, 4], [1.5, 3.0, 6.0])["range"] == "< 1"
    assert A.interpolate_b_crit([1, 2, 4], [0.1, 0.2, 0.4])["range"] == "> 4"
    mid = A.interpolate_b_crit([1, 2, 4, 8], [0.2, 0.4, 0.8, 1.6])
    assert mid["b_crit"] == pytest.approx(5.0) and mid["range"] == "in range"


def test_half_split_inner_products_are_unbiased_for_g_norm2():
    b_true = 20.0
    G = _gaussian_game_gradients(5, m=96, d=3000, b_simple=b_true)
    # ‖g‖² 的真值：由构造 tr(Σ)/B_simple（tr(Σ) 用精确估计，误差 ≪ 这里的容差）
    true_g2 = A.noise_stats_exact(G)["tr_sigma_game"] / b_true
    hs = A.half_split_inner_products(G, n_splits=200)
    assert hs["ip"].size == 200 and hs["b"] == 48
    assert float(hs["ip"].mean()) == pytest.approx(true_g2, rel=0.15)
    assert float(hs["ip"].std(ddof=1) / np.sqrt(200)) < 0.15 * true_g2
    with pytest.raises(ValueError):
        A.half_split_inner_products(G[:2], n_splits=4)


# ── 6. 优势残差 / 损失项梯度 / KL 地板 ────────────────────────────────────
def test_advantage_residual_buckets_and_ratios(tiny):
    _torch()
    from hsbg.az.train.common import utility_from_rank

    model, batch = tiny
    # 让前一半样本 V = u（残差 0），后一半 V = 0（残差 = u）
    n = len(batch)
    u_all = utility_from_rank(batch.ranks).astype(np.float32)
    values = np.zeros(n, dtype=np.float32)
    first = np.zeros(n, dtype=bool)
    first[np.argsort(batch.turns, kind="stable")[: n // 2]] = True
    values[first] = u_all[first]
    fields = ["features", "cards", "masks", "actions", "old_logprobs", "rewards", "dones",
              "advantages", "returns", "seats", "game_ids", "ranks", "turns", "target_pi",
              "has_pi", "episode_ids"]
    b2 = PPOBatch(**{k: getattr(batch, k).copy() for k in fields}, values=values,
                  forced=batch.forced.copy(), meta=dict(batch.meta))
    assert b2.validate() == []
    ar = A.advantage_residual(b2)
    assert ar["all"]["n"] == n and abs(ar["all"]["resid_ratio_within"] - 0.5) < 0.1
    assert all(ar[f"turn_{lb}"]["n"] == 0 for lb in ("5-8", "9-12", "13+"))   # 空桶只报 n=0
    for label in ar["turn_buckets"]:
        s = ar[f"turn_{label}"]
        if not s["n"]:
            continue
        assert s["resid_ratio_within"] == pytest.approx(s["var_resid"] / s["var_u"])
        assert s["resid_ratio_vs_global_var_u"] == pytest.approx(s["var_resid"] / ar["var_u_global"])
    assert ar["var_u_global"] == pytest.approx(float(np.var(u_all.astype(np.float64))))
    assert ar["turn_0_count"] == int((batch.turns == 0).sum())
    assert ar["turn_1-4"]["n"] == n            # 回合 0 与 1 都落在 1–4 桶
    assert "var_adv_raw" in ar["all"]


def test_loss_term_gradients_sum_to_total_gradient(tiny):
    torch = _torch()
    model, batch = tiny
    cfg = _tiny_cfg()
    out = A.loss_term_gradients(model, batch, cfg)
    params_before = [p.detach().clone() for p in model.parameters()]
    for scope in ("trunk", "policy", "all"):
        s = out["scopes"][scope]
        for k in ("norm_policy", "norm_value", "norm_entropy", "norm_total"):
            assert np.isfinite(s[k]) and s[k] >= 0
        # ‖a + b + c‖ ≤ ‖a‖ + ‖b‖ + ‖c‖，且 total 不小于 |‖value‖ − 其余| 这类下界
        assert s["norm_total"] <= s["norm_policy"] + s["norm_value"] + s["norm_entropy"] + 1e-6
        assert -1.0 - 1e-6 <= s["cos_policy_value"] <= 1.0 + 1e-6
        assert s["value_share_of_total_sqnorm"] == pytest.approx(
            (s["norm_value"] / s["norm_total"]) ** 2, rel=1e-6)
    assert out["scopes"]["trunk"]["n_params"] < out["scopes"]["all"]["n_params"]
    # 直接对 total 反传，与「三项之和」一致
    names = A.param_scopes(model)["all"]
    named = dict(model.named_parameters())
    params = [named[k] for k in names]
    D = A._DeviceBatch(batch, torch.device("cpu"))
    model.eval()
    model.zero_grad(set_to_none=True)
    terms = A._policy_terms(model, D, torch.arange(len(batch)), cfg, float(cfg.clip),
                            __import__("contextlib").nullcontext())
    total = terms["L_pol"] + float(cfg.value_coef) * terms["L_val"] - float(cfg.entropy_coef) * terms["L_ent"]
    total.backward()
    direct = torch.cat([p.grad.reshape(-1) for p in params]).double()
    assert float(direct.norm()) == pytest.approx(out["scopes"]["all"]["norm_total"], rel=1e-4)
    model.zero_grad(set_to_none=True)
    for p, q in zip(model.parameters(), params_before):
        assert torch.equal(p.detach(), q)


def test_kl_floor_is_zero_on_same_forward_path_and_positive_after_drift(tiny):
    torch = _torch()
    model, batch = tiny
    cfg = _tiny_cfg()
    fl = A.kl_floor(model, batch, cfg)
    assert abs(fl["stats"]["approx_kl_floor"]) < 1e-5
    assert fl["stats"]["ratio_mean_valid"] == pytest.approx(1.0, abs=1e-4)
    assert fl["stats"]["value_absdiff_mean"] < 1e-5
    assert fl["rank_ce"].shape == (len(batch),) and fl["value_now"].shape == (len(batch),)
    with torch.no_grad():
        for p in model.parameters():
            p.add_(torch.randn_like(p) * 0.05)
    fl2 = A.kl_floor(model, batch, cfg)
    assert fl2["stats"]["approx_kl_floor"] > 1e-3
    assert fl2["stats"]["value_absdiff_mean"] > 1e-3


def test_one_step_kl_reports_both_variants(tiny):
    torch = _torch()
    model, batch = tiny
    cfg = _tiny_cfg(lr=1e-4)
    params_before = [p.detach().clone() for p in model.parameters()]
    opt = torch.optim.Adam(model.parameters(), lr=1e-4)
    opt.step()   # 给 optimizer 一点状态：审计不能动它
    state_len = len(opt.state_dict()["state"])
    res = A.one_step_policy_kl(model, batch, cfg, optimizer=opt, n_reps=2, seed=0)
    for variant in ("train_like", "full_batch"):
        blk = res["variants"][variant]
        for mode in ("value", "full"):
            for k in ("approx_kl_vs_record", "approx_kl_vs_pre", "k3_vs_pre", "exact_kl_vs_pre"):
                assert np.isfinite(blk[mode][k] if variant == "full_batch" else blk[mode][k]["mean"])
        assert blk["ratio_value_over_full"]["approx_kl_vs_pre"] is not None
    assert res["variants"]["train_like"]["adam"]["lr"] == 1e-4
    # 模型与外部 optimizer 都没被动
    assert len(opt.state_dict()["state"]) == state_len
    for p, q in zip(model.parameters(), params_before):
        assert torch.equal(p.detach(), q)
    assert all(p.grad is None for p in model.parameters())


# ── 7. 逐位不变 / 报告 / 入口 ─────────────────────────────────────────────
def test_audit_leaves_train_ppo_result_bitwise_identical(tiny):
    torch = _torch()
    model, batch = tiny
    cfg = _tiny_cfg(epochs=1)
    ref = copy.deepcopy(model)
    stats_ref = train_ppo(ref, batch, cfg, rng=np.random.default_rng(3))
    params_ref = [p.detach().clone() for p in ref.parameters()]
    rng_state = torch.get_rng_state().clone()
    params_before = [p.detach().clone() for p in model.parameters()]
    res = A.audit_batch(batch, model, cfg, optimizer=torch.optim.Adam(model.parameters(), lr=1e-3),
                        seed=0, n_proj=1024, proj_seeds=(0,), n_splits=20, step_reps=2,
                        record_version=0, learner_version=0, lag=0)
    # 审计只读：参数、全局 RNG 不变；没有残留梯度
    for p, q in zip(model.parameters(), params_before):
        assert torch.equal(p.detach(), q)
    assert torch.equal(torch.get_rng_state(), rng_state)
    assert all(p.grad is None for p in model.parameters())
    assert not model.training
    assert res["grad_noise"]["exact"]["tr_sigma_game"] > 0
    assert res["grad_noise"]["gbar_vs_full_rel_err"] < 1e-4
    assert res["kl_floor"]["approx_kl_floor"] == pytest.approx(0.0, abs=1e-5)
    assert res["version"]["lag"] == 0
    # 之后训练：与没有审计时逐位相同
    stats = train_ppo(model, batch, cfg, rng=np.random.default_rng(3))
    for p, q in zip(model.parameters(), params_ref):
        assert torch.equal(p.detach(), q)
    strip = lambda rec: {k: v for k, v in rec.items() if k != "elapsed_s"}  # noqa: E731
    assert [strip(r) for r in stats["epochs"]] == [strip(r) for r in stats_ref["epochs"]]
    assert stats["updates"] == stats_ref["updates"]
    assert stats["samples"] == stats_ref["samples"]


def test_audit_rejects_unsupported_batches(tiny):
    model, batch = tiny
    bad = copy.deepcopy(batch)
    bad.has_pi = np.ones(len(bad), dtype=bool)
    with pytest.raises(NotImplementedError):
        A.audit_batch(bad, model, _tiny_cfg(), sections=("noise",))


def test_audit_and_write_produces_json_and_markdown(tiny, tmp_path):
    model, batch = tiny
    res = A.audit_and_write(batch, model, _tiny_cfg(lr=1e-4), out_dir=str(tmp_path), tag="t0",
                            seed=1, n_proj=1024, proj_seeds=(0, 1), n_splits=10, step_reps=2,
                            record_version=0, learner_version=1, lag=1, pipeline=True,
                            notes={"note": "unit"})
    js = json.load(open(os.path.join(str(tmp_path), "d1_t0.json"), encoding="utf-8"))
    assert js["schema"] == "hsbg.d1_audit.v1" and js["tag"] == "t0"
    assert js["version"]["lag"] == 1 and js["notes"] == {"note": "unit"}
    assert set(js["grad_noise"]["per_seed"][0]) >= {"b_crit", "snr2", "g_norm2_half_split"}
    assert "across_seeds" in js["grad_noise"]            # 两个独立投影 → 投影误差的经验估计
    md = open(os.path.join(str(tmp_path), "D1_t0.md"), encoding="utf-8").read()
    for title in ("## 1. 梯度噪声尺度", "## 2. 优势残差", "## 3. 各损失项的梯度",
                  "## 4. 一步 Adam", "## 5. KL 的数值地板"):
        assert title in md
    assert "B_crit" in md and "unit" in md


def test_offline_cli_runs(tiny, tmp_path):
    model, batch = tiny
    pytest.importorskip("hsbg_engine")       # load_checkpoint 需要卡表
    torch = _torch()
    from hsbg.az.train.model import save_checkpoint

    ckpt = os.path.join(str(tmp_path), "m.pt")
    save_checkpoint(model, ckpt, meta={"hidden": 16})
    bmeta = dict(batch.meta)
    from dataclasses import asdict
    bmeta["ppo_config"] = json.loads(json.dumps(A.to_jsonable(asdict(_tiny_cfg(lr=1e-4)))))
    fields = ["features", "cards", "masks", "actions", "old_logprobs", "values", "rewards",
              "dones", "advantages", "returns", "seats", "game_ids", "ranks", "turns",
              "target_pi", "has_pi", "episode_ids"]
    PPOBatch(**{k: getattr(batch, k) for k in fields}, forced=batch.forced.copy(), meta=bmeta
             ).save(os.path.join(str(tmp_path), "b.npz"))
    out = str(tmp_path / "o")
    rc = A.main(["--batch", os.path.join(str(tmp_path), "b.npz"), "--checkpoint", ckpt,
                 "--out", out, "--tag", "cli", "--device", "cpu", "--n-proj", "512",
                 "--n-splits", "6", "--step-reps", "1"])
    assert rc == 0 and os.path.isfile(os.path.join(out, "d1_cli.json"))
    js = json.load(open(os.path.join(out, "d1_cli.json"), encoding="utf-8"))
    assert js["kl_floor"]["approx_kl_floor"] == pytest.approx(0.0, abs=1e-4)   # 同一前向路径


def test_entry_script_d1_audit_is_off_by_default():
    proc = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "train_entity_sync.py"),
                           "--help"], cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-2000:]
    for flag in ("--d1-audit ", "--d1-audit-iters", "--d1-audit-exit"):
        assert flag in proc.stdout, flag
    # argparse 默认值：目录为空（= 关闭）、exit = 0
    src = open(os.path.join(ROOT, "scripts", "train_entity_sync.py"), encoding="utf-8").read()
    assert 'ap.add_argument("--d1-audit", default="",' in src
    assert 'ap.add_argument("--d1-audit-exit", type=int, default=0' in src
    assert 'if _d1_dir and i in _d1_iters:' in src


# ── 8. lag = 1 的首步梯度方向（batch_mean_gradient / lag_field） ───────────
def test_batch_mean_gradient_equals_mean_of_game_gradients(tiny):
    model, batch = tiny
    cfg = _tiny_cfg()
    gr = A.per_game_gradients(model, batch, cfg, project=False)
    g = A.batch_mean_gradient(model, batch, cfg)
    m = np.unique(batch.game_ids).size
    assert g.shape == (gr["ntot"],)
    assert np.allclose(g, gr["G_full"] / m, rtol=1e-4, atol=1e-10)
    assert all(p.grad is None for p in model.parameters()) and not model.training


def test_lag_field_cosines_and_cli(tiny, tmp_path):
    torch = _torch()
    from dataclasses import asdict

    from hsbg.az.train.model import save_checkpoint

    model, batch = tiny
    cfg = _tiny_cfg(lr=1e-4)
    m0 = copy.deepcopy(model)
    m1 = copy.deepcopy(model)
    with torch.no_grad():
        for p in m1.parameters():
            p.add_(torch.randn_like(p) * 0.05)
    res = A.lag_field({"th0": m0, "th1": m1}, {"b0": batch, "b1": batch}, cfg, device="cpu")
    assert res["models"] == ["th0", "th1"] and res["batches"] == ["b0", "b1"]
    assert res["cos"][("th0", "b0", "th0", "b0")] == pytest.approx(1.0, abs=1e-9)
    assert res["cos"][("th0", "b0", "th1", "b1")] == pytest.approx(res["cos"][("th1", "b1", "th0", "b0")], abs=1e-12)
    assert res["cos"][("th0", "b0", "th0", "b1")] == pytest.approx(1.0, abs=1e-6)     # 同权重同数据
    assert all(0 < v < 1 for v in res["norm"].values())
    md = A.render_lag_field(res, {"note": "unit"})
    assert "余弦" in md and "note：unit" in md and "th0 ← b0" in md
    # 差分：Δ(θ, b) = ḡ(θ, b) − ḡ(采集权重, b)；对称；与「同一批在两个权重上的梯度之差」逐元素相等
    res2 = A.lag_field({"th0": m0, "th1": m1}, {"b0": batch, "b1": batch}, cfg, device="cpu",
                       owners={"b0": "th0", "b1": "th1"})
    assert set(res2["delta_norm"]) == {"th1|b0", "th0|b1"} and res2["owners"] == {"b0": "th0", "b1": "th1"}
    assert res2["delta_cos"]["th1|b0|th0|b1"] == pytest.approx(res2["delta_cos"]["th0|b1|th1|b0"], abs=1e-12)
    # 同一批数据、位移相反 ⇒ 差分应反号（余弦 ≈ −1）
    assert res2["delta_cos"]["th1|b0|th0|b1"] == pytest.approx(-1.0, abs=1e-6)
    assert all(np.isfinite(v) for v in res2["delta_cos_with_dtheta"].values())
    # 位移反号、差分也反号 ⇒ 两者与各自位移的余弦相同
    assert res2["delta_cos_with_dtheta"]["th1|b0"] == pytest.approx(
        res2["delta_cos_with_dtheta"]["th0|b1"], abs=1e-9)
    md2 = A.render_lag_field(res2)
    assert "差分" in md2 and "θ(th0) − θ(th1)" in md2
    # CLI：从落盘的权重与 batch 复算
    for name, m in (("th0", m0), ("th1", m1)):
        save_checkpoint(m, os.path.join(str(tmp_path), f"{name}.pt"), meta={"hidden": 16})
    bmeta = dict(batch.meta)
    bmeta["ppo_config"] = json.loads(json.dumps(A.to_jsonable(asdict(cfg))))
    fields = ["features", "cards", "masks", "actions", "old_logprobs", "values", "rewards",
              "dones", "advantages", "returns", "seats", "game_ids", "ranks", "turns",
              "target_pi", "has_pi", "episode_ids"]
    PPOBatch(**{k: getattr(batch, k) for k in fields}, forced=batch.forced.copy(), meta=bmeta
             ).save(os.path.join(str(tmp_path), "b.npz"))
    out = os.path.join(str(tmp_path), "o", "lf.md")
    rc = A.main(["--lag-field", f"th0={tmp_path}/th0.pt,th1={tmp_path}/th1.pt",
                 "--lag-batches", f"data_th0_b0={tmp_path}/b.npz,data_th1_b1={tmp_path}/b.npz",
                 "--out", out, "--device", "cpu"])
    assert rc == 0 and os.path.isfile(out) and os.path.isfile(out[:-3] + ".json")
    js = json.load(open(out[:-3] + ".json", encoding="utf-8"))
    key = "('th0', 'data_th0_b0', 'th1', 'data_th1_b1')"
    assert abs(js["cos"][key] - res["cos"][("th0", "b0", "th1", "b1")]) < 2e-3
    # 数据名 data_<权重名>_… 被认成「该权重采的」：两种角色互换的差分都在
    assert js["owners"] == {"data_th0_b0": "th0", "data_th1_b1": "th1"}
    assert set(js["delta_norm"]) == {"th1|data_th0_b0", "th0|data_th1_b1"}
    assert "差分" in open(out, encoding="utf-8").read()
