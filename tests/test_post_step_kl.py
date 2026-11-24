"""步后 KL 诊断（``PPOConfig.post_step_kl_samples``；CPU、tiny 网络、合成 batch，不需要引擎）。

大批量 + 无流水线时，日志里逐步的 ``approx_kl`` 恒是数值地板（ratio 起点 = 1），看不到一步走了多远。
这个诊断在每次 ``optimizer.step()`` 之后算 ``k3 = mean(r − 1 − log r)``。默认 0 = 关闭，路径逐位不变。
"""

from __future__ import annotations

import copy
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

torch = pytest.importorskip("torch", reason="需要 torch")

from hsbg.az.train.model import build_net  # noqa: E402
from hsbg.az.train.ppo import PPOConfig, train_ppo  # noqa: E402
from tests.test_az_ppo import _batch_from_model  # noqa: E402


def _fresh(seed: int = 0):
    torch.manual_seed(seed)
    return build_net(16)


@pytest.fixture(scope="module")
def world():
    """行为策略 = 采集这批数据的模型（ratio 起点 = 1，与无流水线的真实链路相同）。每次训练用它的深拷贝。"""
    model0 = _fresh(7)
    batch = _batch_from_model(model0, n_games=8, decisions_per_seat=4)     # 8 局 × 8 席 × 4 = 256 个样本
    return model0, batch


def _cfg(**kw):
    base = dict(epochs=1, minibatch=16, seed=0, target_kl=10.0, value_loss="rank", pi_coef=0.0,
                grad_accum=16, device="cpu")           # grad_accum 16 × 16 = 256：整个 batch 只走一步
    base.update(kw)
    return PPOConfig(**base)


_TIMING = ("elapsed_s", "seconds", "samples_per_s")


def _strip(d):
    """去掉计时字段后比较（每次运行都不同）。"""
    if isinstance(d, dict):
        return {k: _strip(v) for k, v in d.items() if k not in _TIMING}
    if isinstance(d, list):
        return [_strip(v) for v in d]
    return d


def test_off_by_default_and_bit_identical(world):
    model0, batch = world
    a = train_ppo(copy.deepcopy(model0), batch, _cfg())
    b = train_ppo(copy.deepcopy(model0), batch, _cfg(post_step_kl_samples=0))
    assert _strip(a) == _strip(b)
    assert "post_step_kl" not in a["epochs"][0]
    assert PPOConfig().post_step_kl_samples == 0


def test_post_step_kl_is_nonnegative_zero_at_lr0_and_grows_with_lr(world):
    model0, batch = world
    a = train_ppo(copy.deepcopy(model0), batch, _cfg(lr=1e-3, post_step_kl_samples=64))
    rec = a["epochs"][0]
    assert a["updates"] == 1 and rec["steps"] == 1
    assert np.isfinite(rec["post_step_kl"]) and rec["post_step_kl"] > 1e-8
    # 学习率 0：参数不动，π_new = π_采集，k3 精确为 0
    z = train_ppo(copy.deepcopy(model0), batch, _cfg(lr=0.0, post_step_kl_samples=64))
    assert abs(z["epochs"][0]["post_step_kl"]) < 1e-7        # float32 的舍入量级；数学上是 0
    # 学习率小 10 倍，KL 小得多（小步时约与学习率的平方成正比）
    s = train_ppo(copy.deepcopy(model0), batch, _cfg(lr=1e-4, post_step_kl_samples=64))
    assert rec["post_step_kl"] > 20.0 * s["epochs"][0]["post_step_kl"] > 0.0
    # 开着诊断不改变更新本身：训练后的参数逐位相同
    m1, m2 = copy.deepcopy(model0), copy.deepcopy(model0)
    train_ppo(m1, batch, _cfg(lr=1e-3))
    train_ppo(m2, batch, _cfg(lr=1e-3, post_step_kl_samples=64))
    assert all(torch.equal(p, q) for p, q in zip(m1.parameters(), m2.parameters()))


def test_every_step_gets_its_own_value(world):
    model0, batch = world
    seen: list = []
    a = train_ppo(copy.deepcopy(model0), batch, _cfg(lr=1e-3, post_step_kl_samples=16, grad_accum=1),
                  on_step=seen.append)
    assert a["updates"] == 16 and a["epochs"][0]["steps"] == 16 and len(seen) == 16
    # 16 步各算一次，记录里是均值：有限、为正
    assert np.isfinite(a["epochs"][0]["post_step_kl"]) and a["epochs"][0]["post_step_kl"] > 0.0
    # on_step 回调发生在 optimizer.step() 之前，不带这个键
    assert all("post_step_kl" not in rec for rec in seen)
    # 请求的样本数超过一步的样本数时用整步的样本，不越界
    b = train_ppo(copy.deepcopy(model0), batch, _cfg(lr=1e-3, post_step_kl_samples=10 ** 6))
    assert np.isfinite(b["epochs"][0]["post_step_kl"]) and b["epochs"][0]["post_step_kl"] > 0.0


def test_forced_samples_are_excluded(world):
    """守卫强制 EndTurn 的样本 record 的 logprob 记作 0：不排除的话在没动过的模型上就能量出很大的「KL」。"""
    model0, batch = world
    assert not bool(np.asarray(batch.forced).any())
    probe = copy.deepcopy(batch)
    forced = np.zeros(len(probe), dtype=bool)
    forced[: len(forced) // 2] = True                    # 一半样本标成强制，logprob 记作 0
    probe.forced = forced
    probe.old_logprobs = np.where(forced, 0.0, probe.old_logprobs).astype(np.float32)
    model = copy.deepcopy(model0)                        # 没有动过的模型
    bad = train_ppo(model, probe, _cfg(lr=0.0, post_step_kl_samples=len(probe)))
    assert abs(bad["epochs"][0]["post_step_kl"]) < 1e-7  # 仍然约等于 0
    # 对照：不排除的话这些样本会贡献约 −log π(EndTurn)
    logp0 = float(np.log(np.clip(np.exp(np.asarray(batch.old_logprobs, dtype=np.float64)), 1e-300, None)).min())
    assert logp0 < -1.0
