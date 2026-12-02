"""价值头流回 trunk 的梯度比例 ``value_trunk_grad``（D-20261124-26）：只改反向，默认逐位不变。

背景：trunk 上价值项的梯度是策略项的两万倍以上（0.0% 的 trunk 参数由策略主导），策略实际上只能通过
最后的线性头学习。``value_trunk_grad=s`` 让价值头的梯度传回 trunk 时乘 ``s``；``s=1`` 是现状。
"""

import os
import subprocess
import sys

import numpy as np
from hsbg.az.train.common import OBS_CARDS, OBS_FLOATS  # noqa: E402
import pytest

torch = pytest.importorskip("torch")

from hsbg.az.train.entity_model import N_ACTIONS, TEXT_DIM, CardTables, build_entity_net  # noqa: E402
from hsbg.az.train.model import build_net  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEAD_PREFIXES = ("rank_head", "value_head")


def _tables(n=64):
    static = np.zeros((n, 56), np.float32)
    text = np.zeros((n, TEXT_DIM), np.float32)
    return CardTables(static=static, text=text, n_cards=n)


def _entity():
    torch.manual_seed(7)
    net = build_entity_net(d_model=32, n_layers=2, n_heads=4, dim_ff=64, card_dim=8, tables=_tables())
    return net.eval()                              # 训练时也是 eval（dropout 关）：两次前向才逐位相同


def _tiny():
    torch.manual_seed(7)
    return build_net(hidden=32, arch="tiny").eval()


def _inputs(b=4, entity=True):
    g = torch.Generator().manual_seed(11)
    f = torch.randn(b, OBS_FLOATS, generator=g)
    c = torch.zeros(b, 124, dtype=torch.long)
    c[:, 0] = 1
    if entity:
        m = torch.zeros(b, N_ACTIONS, dtype=torch.bool)
        m[:, 0] = True
        m[:, 8:16] = True
        m[:, 196:245] = True
        return f, c, m
    return f, c, None


def _run(net, which, entity=True):
    """一次前向 + 反向。``which='value'``：名次头的 CE；``'policy'``：合法位上的策略交叉熵。"""
    f, c, m = _inputs(entity=entity)
    out = net(f, c, m) if entity else net(f, c)
    logits, rank = out[0], out[1]
    net.zero_grad(set_to_none=True)
    if which == "value":
        loss = torch.nn.functional.cross_entropy(rank, torch.arange(f.shape[0]) * 2 % 8)
    else:
        logp = torch.log_softmax(logits.float(), dim=-1)
        idx = torch.tensor([0, 8, 9, 196])
        loss = -logp[torch.arange(f.shape[0]), idx].mean()
    loss.backward()
    grads = {n: (None if p.grad is None else p.grad.detach().clone()) for n, p in net.named_parameters()}
    return grads, logits.detach().clone(), rank.detach().clone()


def _trunk_names(grads):
    return [n for n in grads if not n.startswith(HEAD_PREFIXES)]


@pytest.mark.parametrize("make,entity", [(_entity, True), (_tiny, False)])
def test_forward_is_bit_identical_for_any_scale_and_attribute_is_not_a_parameter(make, entity):
    net = make()
    assert net.value_trunk_grad == 1.0 and "value_trunk_grad" not in net.state_dict()
    _g, logits1, rank1 = _run(net, "value", entity)
    for s in (0.0, 0.37, 1.0):
        net.value_trunk_grad = s
        _g, logits2, rank2 = _run(net, "value", entity)
        assert torch.equal(logits1, logits2) and torch.equal(rank1, rank2)      # 只改反向


@pytest.mark.parametrize("make,entity", [(_entity, True), (_tiny, False)])
def test_default_value_gradient_reaches_the_trunk(make, entity):
    net = make()
    grads, _l, _r = _run(net, "value", entity)
    assert grads["rank_head.weight"] is not None and float(grads["rank_head.weight"].abs().sum()) > 0
    got = [n for n in _trunk_names(grads) if grads[n] is not None and float(grads[n].abs().sum()) > 0]
    assert got, "默认（1.0）价值项的梯度应当到达 trunk"
    assert any(n.startswith("trunk.") for n in got)


@pytest.mark.parametrize("make,entity", [(_entity, True), (_tiny, False)])
def test_scale_zero_cuts_only_the_value_path_into_the_trunk(make, entity):
    net = make()
    base, _l, _r = _run(net, "value", entity)
    base_pol, _lp, _rp = _run(net, "policy", entity)
    net.value_trunk_grad = 0.0
    cut, _l2, _r2 = _run(net, "value", entity)
    cut_pol, _lp2, _rp2 = _run(net, "policy", entity)
    # 价值项：头自己的梯度不变，流回 trunk 的梯度全部为 0
    assert torch.equal(cut["rank_head.weight"], base["rank_head.weight"])
    for n in _trunk_names(base):
        assert cut[n] is None or float(cut[n].abs().sum()) == 0.0, n
    # 策略项：整条路径（头与 trunk）不受影响
    assert set(cut_pol) == set(base_pol)
    for n in base_pol:
        if base_pol[n] is None:
            assert cut_pol[n] is None
        else:
            assert torch.allclose(cut_pol[n], base_pol[n], rtol=0, atol=0), n


@pytest.mark.parametrize("make,entity", [(_entity, True), (_tiny, False)])
def test_scale_multiplies_the_value_gradient_into_the_trunk(make, entity):
    net = make()
    base, _l, _r = _run(net, "value", entity)
    net.value_trunk_grad = 0.37
    scaled, _l2, _r2 = _run(net, "value", entity)
    assert torch.allclose(scaled["rank_head.weight"], base["rank_head.weight"], rtol=1e-5, atol=1e-7)
    checked = 0
    for n in _trunk_names(base):
        if base[n] is None:
            assert scaled[n] is None
            continue
        assert torch.allclose(scaled[n], 0.37 * base[n], rtol=1e-4, atol=1e-8), n
        checked += 1
    assert checked > 0


def test_training_entry_exposes_the_flag():
    py = sys.executable
    r = subprocess.run([py, os.path.join(ROOT, "scripts", "train_entity_sync.py"), "--help"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "--value-trunk-grad" in r.stdout
