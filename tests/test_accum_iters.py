"""跨 iteration 的梯度累积（``--accum-iters``，D-20261124-26）。

默认 1：路径与之前逐位一致（stats 里没有新键，config 回显里也没有 ``accum_iters``）。
K > 1：前 K−1 个 iteration 权重逐位不变、没有步后 KL、调度器不动；第 K 个 iteration 走一步，
等于「K 个批次各自的整批梯度取平均 → 裁剪 → 一步 Adam」。
"""

import copy
import dataclasses
import os
import subprocess
import sys

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from hsbg.az.train.common import N_ACTIONS, N_RANKS, OBS_CARDS, OBS_FLOATS  # noqa: E402
from hsbg.az.train.model import build_net  # noqa: E402
from hsbg.az.train.ppo import (PPOConfig, build_batch_from_records, masked_log_softmax_torch,  # noqa: E402
                               train_ppo, value_from_rank_logits_np)
from hsbg.az.train.ppo_trainer import PPOTrainer  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _model():
    torch.manual_seed(0)
    return build_net(hidden=16, arch="tiny")


def _batches(model, seeds=(1, 2, 3), n_games=2, n_dec=2):
    """用**起点模型**自己的 masked softmax 生成动作 / old_logprob / value（ratio 的起点是 1）。"""
    out = []
    for seed in seeds:
        rng = np.random.default_rng(seed)
        recs = []
        for g in range(n_games):
            rank = int(rng.integers(1, N_RANKS + 1))
            for t in range(n_dec):
                mask = np.zeros(N_ACTIONS, dtype=bool)
                legal = rng.choice(N_ACTIONS, size=5, replace=False)
                mask[legal] = True
                f = rng.normal(size=OBS_FLOATS).astype(np.float32)
                c = np.zeros(OBS_CARDS, dtype=np.int32)
                with torch.no_grad():
                    logits, rank_logits = model(torch.from_numpy(f[None]), torch.from_numpy(c.astype(np.int64)[None]))
                logp = masked_log_softmax_torch(logits.float(), torch.from_numpy(mask[None])).numpy()[0]
                probs = np.exp(logp)
                action = int(rng.choice(N_ACTIONS, p=probs / probs.sum()))
                recs.append({"features": f, "cards": c, "mask": mask, "action": action,
                             "old_logprob": float(logp[action]),
                             "value": float(value_from_rank_logits_np(rank_logits.numpy())[0]),
                             "rank": rank, "seat": 0, "game_id": g, "turn": t})
        out.append(build_batch_from_records(recs, gamma=1.0, lam=0.95))
    return out


def _same(a, b, *, exact):
    pa, pb = list(a.parameters()), list(b.parameters())
    assert len(pa) == len(pb)
    for x, y in zip(pa, pb):
        if exact:
            assert torch.equal(x, y)
        else:
            assert torch.allclose(x, y, rtol=1e-5, atol=1e-7)


def test_accum_one_is_the_plain_path():
    model = _model()
    cfg = PPOConfig(lr=1e-3, epochs=1, minibatch=8, entropy_coef=0.0, log_every=0, device="cpu",
                    post_step_kl_samples=16)
    batches = _batches(model)
    ref = copy.deepcopy(model)
    opt = torch.optim.Adam(ref.parameters(), lr=cfg.lr)
    rng = np.random.default_rng(cfg.seed)
    for b in batches:
        st = train_ppo(ref, b, cfg, optimizer=opt, rng=rng)
        assert "optimizer_stepped" not in st and "deferred_updates" not in st
        assert "accum_iters" not in st["config"] and "post_step_kl" in st["epochs"][0]
    tr = PPOTrainer(copy.deepcopy(model), cfg, lr_min_ratio=1.0, max_updates=10)      # 学习率不退火：与裸 Adam 逐位比
    assert tr.accum_iters == 1 and tr._step_opt is None
    for b in batches:
        st = tr.update(b)
        assert "optimizer_stepped" not in st and "accum_iters" not in st["config"]
        assert "post_step_kl" in st["epochs"][0]
    assert int(tr.scheduler.last_epoch) == 3
    _same(ref, tr.model, exact=True)


def test_accum_three_defers_two_and_equals_one_step_on_the_mean_gradient():
    model = _model()
    cfg = PPOConfig(lr=1e-3, epochs=1, minibatch=64, entropy_coef=0.0, log_every=0, device="cpu",
                    post_step_kl_samples=16, accum_iters=3)
    batches = _batches(model)
    tr = PPOTrainer(copy.deepcopy(model), cfg, lr_min_ratio=0.5, max_updates=10)
    assert tr.accum_iters == 3 and tr._step_opt is not None and tr._step_opt.optimizer is tr.optimizer
    start = copy.deepcopy(tr.model)
    st1, st2 = tr.update(batches[0]), tr.update(batches[1])
    for st in (st1, st2):
        assert st["optimizer_stepped"] is False and st["deferred_updates"] == 1
        assert "post_step_kl" not in st["epochs"][0] and st["epochs"][0]["stepped"] is False
        assert st["config"]["accum_iters"] == 3
    _same(start, tr.model, exact=True)                       # 被推迟的 iteration：权重逐位不变
    assert int(tr.scheduler.last_epoch) == 0                 # 调度器只按真实的步推进
    assert all(p.grad is None for p in tr.model.parameters())
    st3 = tr.update(batches[2])
    assert st3["optimizer_stepped"] is True and st3["deferred_updates"] == 0
    assert "post_step_kl" in st3["epochs"][0] and st3["epochs"][0]["stepped"] is True
    assert int(tr.scheduler.last_epoch) == 1 and tr._step_opt.n == 0 and tr._step_opt._buf == []
    # 参考：三个批次各自的整批梯度（lr=0、不裁剪，读 .grad）取平均 → 裁剪 → 一步 Adam
    ref = copy.deepcopy(start)
    cfg0 = dataclasses.replace(cfg, lr=0.0, accum_iters=1, max_grad_norm=1e9)
    rng = np.random.default_rng(cfg.seed)
    grads = []
    for b in batches:
        train_ppo(ref, b, cfg0, optimizer=torch.optim.Adam(ref.parameters(), lr=0.0), rng=rng)
        grads.append([None if p.grad is None else p.grad.detach().clone() for p in ref.parameters()])
    with torch.no_grad():
        for p, gs in zip(ref.parameters(), zip(*grads)):
            have = [g for g in gs if g is not None]
            p.grad = None if not have else torch.stack(have).sum(0) / float(len(have))
    assert float(torch.nn.utils.clip_grad_norm_(list(ref.parameters()), cfg.max_grad_norm)) > 0
    torch.optim.Adam(ref.parameters(), lr=cfg.lr).step()
    _same(ref, tr.model, exact=False)
    # 各批次自己的梯度范数远超过裁剪的 0.5：累积时裁剪的是平均之后的梯度，不是各批先裁再平均
    for g in grads:
        assert float(torch.sqrt(sum((x ** 2).sum() for x in g if x is not None))) > 1.0
    # 再来一组（用**现在的**策略重新采的批次：ratio 的起点回到 1）：又是两步推迟、第三步才动
    fresh = _batches(tr.model, seeds=(4, 5, 6))
    st4, st5, st6 = tr.update(fresh[0]), tr.update(fresh[1]), tr.update(fresh[2])
    assert [st["optimizer_stepped"] for st in (st4, st5, st6)] == [False, False, True]
    assert int(tr.scheduler.last_epoch) == 2


def test_deferred_step_scales_with_mean_and_keeps_clipping():
    """缓冲里是各批次梯度的和，走步前除以批数；裁剪作用在平均之后的梯度上。"""
    from hsbg.az.train.ppo import DeferredAdamStep
    p = torch.nn.Parameter(torch.ones(3))
    p2 = torch.nn.Parameter(torch.ones(2))
    opt = torch.optim.Adam([p, p2], lr=1.0)
    d = DeferredAdamStep(opt, 2)
    p.grad, p2.grad = torch.tensor([1.0, 3.0, 5.0]), None
    assert d.defer_step([p, p2], max_grad_norm=1e9) is False and p.grad is None and p2.grad is None
    p.grad = torch.tensor([3.0, 1.0, 5.0])
    seen = {}
    orig = torch.nn.utils.clip_grad_norm_
    torch.nn.utils.clip_grad_norm_ = lambda params, max_norm, **kw: seen.setdefault("g", [None if x.grad is None else x.grad.clone() for x in params]) and 0.0
    try:
        assert d.defer_step([p, p2], max_grad_norm=0.5) is True
    finally:
        torch.nn.utils.clip_grad_norm_ = orig
    assert torch.equal(seen["g"][0], torch.tensor([2.0, 2.0, 5.0])) and seen["g"][1] is None   # 平均
    assert d.n == 0 and d._buf == []
    assert d.param_groups is opt.param_groups and d.state_dict() is not None


def test_training_entry_exposes_the_flag():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "train_entity_sync.py"), "--help"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "--accum-iters" in r.stdout and "--resume-schedule-updates" in r.stdout and "--resume-lr" in r.stdout


def test_reschedule_changes_only_the_anneal_length():
    """续训时拉长退火（``--resume-schedule-updates``，D-20261128-01）：基准学习率、已走的步数、Adam 的状态不变；
    不调用时从 trainer.pt 恢复的块沿用旧调度。"""
    import tempfile
    from hsbg.az.train.ppo_trainer import PPOTrainer
    model = _model()
    cfg = PPOConfig(lr=1e-5, epochs=1, minibatch=64, entropy_coef=0.0, log_every=0, device="cpu",
                    post_step_kl_samples=16, accum_iters=3)
    tr = PPOTrainer(model, cfg, lr_min_ratio=0.5, max_updates=135)
    batches = _batches(model, seeds=tuple(range(1, 13)))
    for i in range(0, 9, 3):
        tr.update(batches[i]); tr.update(batches[i + 1]); st = tr.update(batches[i + 2])
        assert st["optimizer_stepped"] is True
    assert int(tr.scheduler.last_epoch) == 3
    lr0 = float(tr.optimizer.param_groups[0]["lr"])
    assert abs(lr0 - 1e-5 * (1.0 - 0.5 * 3.0 / 135.0)) < 1e-12
    opt_state = {k: {kk: (vv.clone() if hasattr(vv, "clone") else vv) for kk, vv in v.items()}
                 for k, v in tr.optimizer.state_dict()["state"].items()}
    info = tr.reschedule(435)
    assert info == {"max_updates": 435, "last_epoch": 3, "base_lr": 1e-5, "lr_before": lr0,
                    "lr_after": 1e-5 * (1.0 - 0.5 * 3.0 / 435.0)}
    assert float(tr.optimizer.param_groups[0]["lr"]) == info["lr_after"]
    assert tr.scheduler.base_lrs == [1e-5] and int(tr.scheduler.last_epoch) == 3
    for k, v in tr.optimizer.state_dict()["state"].items():                            # Adam 的状态没动
        for kk, vv in v.items():
            assert torch.equal(vv, opt_state[k][kk]) if hasattr(vv, "clone") else vv == opt_state[k][kk]
    tr.update(batches[0]); tr.update(batches[1])                                      # 被推迟的步不推进调度器
    assert int(tr.scheduler.last_epoch) == 3
    st = tr.update(batches[2])
    assert int(tr.scheduler.last_epoch) == 4 and st["optimizer_stepped"] is True
    assert abs(st["lr"] - 1e-5 * (1.0 - 0.5 * 4.0 / 435.0)) < 1e-12
    with tempfile.TemporaryDirectory() as d:
        path = tr.save(os.path.join(d, "trainer.pt"))
        tr3 = PPOTrainer.load(_model(), path, config=cfg, device="cpu")               # 默认：沿用存下来的调度
        assert tr3.max_updates == 435 and int(tr3.scheduler.last_epoch) == 4
        assert float(tr3.optimizer.param_groups[0]["lr"]) == float(tr.optimizer.param_groups[0]["lr"])
        assert PPOTrainer.load(_model(), path, config=cfg, device="cpu").reschedule(870)["lr_after"] > st["lr"]


def test_reschedule_can_override_the_base_lr_on_resume():
    """续训时换基准学习率（``--resume-lr``，D-20261128-02）：``--lr`` 在带着 trainer 状态续训时不生效——优化器里存着
    原来的基准（第一次起学习率 ×3 的臂时 ``--lr 3e-5`` 被静默忽略，起出来的是续跑的副本）。``reschedule(base_lr=…)``
    换掉基准，已走的步数、退火的形状、Adam 的状态不变；不带 ``max_updates`` 时沿用存下来的调度。"""
    import tempfile
    from hsbg.az.train.ppo_trainer import PPOTrainer
    model = _model()
    cfg = PPOConfig(lr=1e-5, epochs=1, minibatch=64, entropy_coef=0.0, log_every=0, device="cpu",
                    post_step_kl_samples=16, accum_iters=3)
    tr = PPOTrainer(model, cfg, lr_min_ratio=0.5, max_updates=135)
    batches = _batches(model, seeds=tuple(range(1, 15)))
    for i in range(0, 9, 3):                             # 3 个真实的步（D-26 跑满 60M 时的样子：138 步、lr 退到一半）
        tr.update(batches[i]); tr.update(batches[i + 1]); tr.update(batches[i + 2])
    before_state = copy.deepcopy(tr.optimizer.state_dict()["state"])
    with tempfile.TemporaryDirectory() as d:
        path = tr.save(os.path.join(d, "trainer.pt"))
        fresh = PPOTrainer(model, cfg, lr_min_ratio=0.5, max_updates=135)               # 模拟 --lr 3e-5 的新进程：
        fresh.optimizer.param_groups[0]["lr"] = 3e-5                                    # optimizer.load_state_dict 会把
        fresh.load_state_dict(tr.state_dict())                                          # 存下来的 lr 与 initial_lr 盖回去
        assert float(fresh.optimizer.param_groups[0]["lr"]) == float(tr.optimizer.param_groups[0]["lr"]) < 1e-5
        info = fresh.reschedule(435, base_lr=3e-5)                                      # --resume-schedule-updates 435 --resume-lr 3e-5
        want = 3e-5 * (1.0 - 0.5 * 3.0 / 435.0)
        assert info["base_lr"] == 3e-5 and info["max_updates"] == 435 and info["last_epoch"] == 3
        assert abs(info["lr_after"] - want) < 1e-15 and info["lr_before"] == float(tr.optimizer.param_groups[0]["lr"])
        assert fresh.scheduler.base_lrs == [3e-5] and float(fresh.optimizer.param_groups[0]["initial_lr"]) == 3e-5
        assert int(fresh.scheduler.last_epoch) == 3
        for k, v in fresh.optimizer.state_dict()["state"].items():                       # Adam 的状态没动
            for kk, vv in v.items():
                assert torch.equal(vv, before_state[k][kk]) if hasattr(vv, "clone") else vv == before_state[k][kk]
        path2 = fresh.save(os.path.join(d, "trainer2.pt"))
        again = PPOTrainer.load(_model(), path2, config=cfg, device="cpu")               # 存下来再读回：新基准跟着走
        assert abs(float(again.optimizer.param_groups[0]["lr"]) - want) < 1e-15 and again.scheduler.base_lrs == [3e-5]
        info2 = again.reschedule(base_lr=3e-5)                                          # 只给 base_lr：调度沿用 435
        assert info2["max_updates"] == 435 and abs(info2["lr_after"] - want) < 1e-15
        again.update(batches[9]); again.update(batches[10])
        st = again.update(batches[11])
        assert st["optimizer_stepped"] is True and abs(st["lr"] - 3e-5 * (1.0 - 0.5 * 4.0 / 435.0)) < 1e-15
        with pytest.raises(ValueError):
            again.reschedule(base_lr=0.0)
        # 只换基准、不换退火长度：沿用存下来的 135
        only_lr = PPOTrainer.load(_model(), path, config=cfg, device="cpu").reschedule(base_lr=3e-5)
        assert only_lr["max_updates"] == 135 and abs(only_lr["lr_after"] - 3e-5 * (1.0 - 0.5 * 3.0 / 135.0)) < 1e-15

