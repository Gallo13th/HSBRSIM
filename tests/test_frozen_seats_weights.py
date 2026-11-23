"""冻结席位的权重来源（``docs/DECISIONS.md`` D-20261124-01）。

基线里 ``--frozen-seats 2 --frozen-opponent <ckpt>`` 的席位原先接到包着 **learner 模型**的共享评估器上，
``--fast-act 1`` 时动作来自 learner 的当前权重，并不是传入的 checkpoint。这里钉住两件事：

1. 默认（``frozen_seats_use_checkpoint=0``）保持 as-trained 的镜像行为，基线清单的命令原样复现；
2. ``frozen_seats_use_checkpoint=1`` 时席位真正由传入的权重驱动，且不随 learner 权重变化。
"""

from __future__ import annotations

import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

pytest.importorskip("hsbg_engine", reason="hsbg_engine 未安装（cd rust && pip install -e .）")
torch = pytest.importorskip("torch", reason="需要 torch")

import hsbg_engine as E  # noqa: E402
from hsbg.az.train.batch_eval import BatchLeafServer, BatchPPOEvaluator  # noqa: E402
from hsbg.az.train.common import mask_from_bytes, obs_arrays  # noqa: E402
from hsbg.az.train.model import build_net, save_checkpoint  # noqa: E402
from hsbg.az.train.ppo import CollectConfig, PPOEvaluator  # noqa: E402
from hsbg.az.train.process_pool import build_frozen_policies  # noqa: E402


def _recruit_state(seed: int = 7) -> "E.Game":
    """过了英雄选择、轮到 0 号座位在招募阶段行动的局面。"""
    g = E.Game(seed=int(seed))
    while not g.is_over() and int(g.turn) == 0:
        for p in range(g.num_players):
            if g.needs_action(p):
                g.step(p, int(g.bot_action(p)))
    assert g.needs_action(0) and int(g.turn) >= 1
    return g


def _logp_under(model, game, action: int) -> float:
    f, c = obs_arrays(game.observe(0))
    mask = mask_from_bytes(game.legal_mask(0))
    prior, _v = PPOEvaluator(model, device="cpu")(f, c, mask, 0)
    prior = np.asarray(prior, dtype=np.float64).reshape(-1)
    return float(np.log(max(prior[int(action)], 1e-300)))


def _decide_logp(pol, game) -> int:
    pol.reset()
    pol.decide(game, 0)
    return int(pol.records[-1]["action"])


@pytest.fixture()
def models(tmp_path):
    torch.manual_seed(0)
    frozen = build_net(arch="tiny")
    learner = build_net(arch="tiny")
    # 让 learner 与冻结权重明显不同，避免两者在某个动作上碰巧给出相近的 log-prob
    with torch.no_grad():
        for p in learner.parameters():
            p.add_(torch.randn_like(p) * 0.5)
    path = str(tmp_path / "frozen.pt")
    save_checkpoint(frozen, path, meta={"arch": "tiny"})
    return path, learner


def test_default_keeps_as_trained_mirror_behaviour():
    assert CollectConfig().frozen_seats_use_checkpoint == 0


def test_mirror_mode_follows_learner_weights(models):
    path, learner = models
    cfg = CollectConfig(temperature=1.0, behavior="net")
    eval_l = BatchPPOEvaluator(BatchLeafServer(learner, device="cpu"))
    pol = build_frozen_policies([path], cfg, device="cpu", learner_evaluator=eval_l, seed=11)[0]
    g = _recruit_state()
    a = _decide_logp(pol, g)
    lp = float(pol.records[-1]["old_logprob"])
    assert abs(lp - _logp_under(learner, g, a)) < 1e-4


def test_checkpoint_mode_uses_the_checkpoint_not_the_learner(models):
    path, learner = models
    cfg = CollectConfig(temperature=1.0, behavior="net")
    cfg.frozen_seats_use_checkpoint = 1
    eval_l = BatchPPOEvaluator(BatchLeafServer(learner, device="cpu"))
    pol = build_frozen_policies([path], cfg, device="cpu", learner_evaluator=eval_l, seed=11)[0]
    g = _recruit_state()
    a = _decide_logp(pol, g)
    lp = float(pol.records[-1]["old_logprob"])
    assert abs(lp - _logp_under(pol.model, g, a)) < 1e-4
    assert abs(lp - _logp_under(learner, g, a)) > 0.05


def test_checkpoint_mode_is_independent_of_learner_weight_changes(models):
    path, learner = models
    cfg = CollectConfig(temperature=1.0, behavior="net")
    cfg.frozen_seats_use_checkpoint = 1
    eval_l = BatchPPOEvaluator(BatchLeafServer(learner, device="cpu"))
    pol = build_frozen_policies([path], cfg, device="cpu", learner_evaluator=eval_l, seed=11)[0]
    g = _recruit_state()
    # 流水线重载权重是 in-place 改 learner 模型；冻结席的评估器包的是另一个模型对象
    with torch.no_grad():
        for p in learner.parameters():
            p.add_(1.0)
    a = _decide_logp(pol, g)
    lp = float(pol.records[-1]["old_logprob"])
    assert abs(lp - _logp_under(pol.model, g, a)) < 1e-4
    assert pol.eval_fn is not eval_l
