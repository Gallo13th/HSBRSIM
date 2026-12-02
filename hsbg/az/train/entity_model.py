"""AutoTavern-style entity transformer for the 3317/124 observation (layout v2).

参考 arXiv:2610.33845（TavernAgent）的可迁移设计：
- 己方随从(7)/手牌(10)/酒馆(8)/待选(16)/对手(7) 都是 token（+1 global），最多 49 个；
- 卡牌表示 = identity embedding + 静态特征投影 + 规则文本 embedding（字符 n-gram 哈希近似）；
- 牌面附件/全局状态汇入对应 token / global token；
- Transformer trunk（默认 d=384, 8 层, 8 头，本实现实测 14.8M 参数；18M 需单独 ablation）；
- **pointer head** 组合 245 个 masked action logits（Buy/Sell/Activate/Choose/Play/
  Magnetize/Move 用 token 点积 + 位置/类型 embedding；标量动作来自 global）；
- 输出 policy、rank（placement）与 value（可作辅助）；输入做 symmetric log 压缩。

本模块不修改 obs 布局；只读取 `hsbg.env.obs_std` 的固定 slice。torch 惰性导入。
"""

from __future__ import annotations

import hashlib
import json
import math
import warnings
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import numpy as np

from hsbg.env import obs_std as O
from .card_index_map import resolve_card_table_path
from .common import N_ACTIONS, N_PLAYERS, OBS_CARDS, OBS_FLOATS, RANK_UTILITY

# 由 obs_std 导出的固定形状
N_BOARD = O.N_BOARD
N_HAND = O.N_HAND
N_SHOP = O.N_SHOP
N_CHOICE = O.N_CHOICE
N_OPP = O.N_OPP
MINION_F = O.MINION_F
ITEM_F = O.ITEM_F
GLOBAL_F = O.GLOBAL_F
OPP_F = O.OPP_F
TEXT_DIM = 64
# card_static() 列数：layout v2（37.2）关键词位 13 → 67；layout v1（37.0.2）是 12 → 66。
# 实际投影宽度用 tables.static.shape[1] 自适应；此常量只作文档/断言基线。
CARD_STATIC_DIM = 10 + 5 + 11 + 11 + 13 + 11 + 1 + 4 + 1

# 动作段（与 common.ACTION_SEGMENTS 一致）
SEG = {
    "end_turn": (0, 0), "refresh": (1, 1), "freeze": (2, 2), "upgrade": (3, 3),
    "hero_power": (4, 5), "dark_gift": (6, 6), "cancel": (7, 7),
    "buy": (8, 15), "sell": (16, 22), "activate": (23, 29), "choose": (30, 45),
    "play": (46, 125), "magnetize": (126, 195), "move": (196, 244),
}

#: 有向 Move 投影的初始化缩放：新头默认随机初始化会让方向项达 ~9 nats
#: （实测 8.8），直接把策略推成「92% 换位、mean rank 7.6」。乘 0.25 后方向项
#: 约 0.55 nats：仍 >1e-2（可学习、非对称），但初始策略接近原 checkpoint。
MOVE_SPLIT_INIT_GAIN = 0.25


def _scale_move_projection(linear: Any, gain: float = MOVE_SPLIT_INIT_GAIN) -> None:
    """把新建的 ``Linear`` 权重/偏置整体乘以 ``gain``（原地、无梯度）。"""
    torch = _torch()
    with torch.no_grad():
        linear.weight.mul_(float(gain))
        if linear.bias is not None:
            linear.bias.mul_(float(gain))


def _torch():
    try:
        import torch
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("torch 不可用：entity model 需要 torch") from exc
    return torch


def _hash_text(text: str, dim: int = TEXT_DIM) -> np.ndarray:
    """字符 3-gram hashing（确定性、无外部模型）；用于规则文本的近似 embedding。"""
    v = np.zeros(dim, dtype=np.float32)
    t = (text or "").lower()
    for i in range(max(0, len(t) - 2)):
        h = hashlib.blake2b(t[i:i + 3].encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if h[4] & 1 else -1.0
        v[idx] += sign
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


@dataclass
class CardTables:
    """与卡牌 embedding 下标对齐的静态表（row 0 = 空槽）。"""
    static: np.ndarray       # [N, CARD_STATIC_DIM] f32
    text: np.ndarray         # [N, TEXT_DIM] f32
    n_cards: int
    #: 卡表来源（37.2 表 / 37.0.0 回退 / 显式路径）；只作记录，不参与前向。
    source_path: str = ""
    source_version: str = ""


def load_card_tables(engine=None, data_path: Optional[str] = None) -> CardTables:
    """构建卡牌静态特征 + 文本哈希表。

    卡表路径集中由 :mod:`hsbg.az.train.card_index_map` 解析：
    默认 ``data/p2_372/cards_372.json``（37.2）；若尚未由 data-372 交付，会**显式告警**
    并回退 ``data/p2/cards_37.json``（37.0.0）。也可用 ``data_path`` 或环境变量
    ``HSBRSIM_CARD_TABLE`` 显式指定（不存在直接 ``FileNotFoundError``）。
    """
    if engine is None:
        import hsbg_engine as engine  # type: ignore
    ncols, raw = engine.card_static()
    if int(ncols) not in (66, CARD_STATIC_DIM):
        warnings.warn(
            f"[card-static] 引擎 card_static 列数 {ncols} 不在预期 {{66, {CARD_STATIC_DIM}}}："
            f"66=layout v1（12 kw），{CARD_STATIC_DIM}=layout v2（13 kw）；"
            f"模型投影按实际 shape 自适应，但需确认引擎 cards.rs 已按 Kw::NAMES 迭代。",
            RuntimeWarning, stacklevel=2)
    static = np.frombuffer(raw, dtype="<f4").reshape(-1, int(ncols)).copy()
    n = static.shape[0]
    text = np.zeros((n, TEXT_DIM), dtype=np.float32)
    path, source = resolve_card_table_path(data_path)
    try:
        with open(path, encoding="utf-8") as fh:
            cards = json.load(fh)["cards"]
    except Exception as exc:  # noqa: BLE001 - 卡表坏了必须响亮失败
        raise ValueError(f"卡表无法解析: {path}（{source}）: {exc}") from exc
    if n != len(cards) + 1:
        warnings.warn(
            f"[card-table] 引擎 N_CARDS={n} 与卡表 {path} 条数 {len(cards)} 不一致"
            f"（{source}）：通常表示引擎数据尚未升到 37.2 或卡表未落地；"
            f"按 id 取 text 只覆盖交集。", RuntimeWarning, stacklevel=2)
    by_id = {c["id"]: c for c in cards if isinstance(c, dict) and c.get("id")}
    for idx in range(1, n):
        cid = engine.card_info(idx)[0]
        c = by_id.get(cid)
        if c:
            text[idx] = _hash_text(c.get("text") or "")
    return CardTables(static=static.astype(np.float32), text=text, n_cards=n,
                      source_path=path, source_version=source)


def build_entity_net(*, d_model: int = 384, n_layers: int = 8, n_heads: int = 8,
                     dim_ff: Optional[int] = None, dropout: float = 0.1,
                     card_dim: int = 48, tables: Optional[CardTables] = None,
                     n_extra_tokens: int = 0, pos_size: int = 16,
                     arch: str = "entity", seq_head: bool = False,
                     bc_card_head: bool = False,
                     bc_card_dim: Optional[int] = None,
                     move_head_split: bool = False,
                     strength_head: bool = False,
                     process_head: bool = False):
    """构造 EntityAZNet（torch 模块）。

    ``seq_head=True`` 时在 global token 上加一个 245 维的「动作序列辅助头」
    （``forward_aux()`` 返回其 logits；见 ``docs/_history/ACTION_SEQUENCE_AUX.md``）。
    默认 False：不构建，参数量/前向/checkpoint 与之前完全一致。

    ``bc_card_head=True`` 时在 global token 上加「卡牌身份头」（3983 类，分层 BC）；
    默认 False：不构建（``bc_coef=0`` 逐位等价）。

    ``strength_head=True`` 时在 global token 上加「场面强度辅助头」
    （``Linear(d, 2)``：t+3 战团 log1p 强度回归 + tier+1 二分类；见
    ``docs/_history/BOARD_PROBLEMS.md``）。**默认 False**：不创建参数，前向/state_dict 与旧版
    逐位一致（``strength_aux_coef=0`` 逐位等价）。

    ``move_head_split=True`` 时把 Move 段（196..244）的对称点积
    ``hb_i · hb_j`` 换成两个独立投影 ``move_from(hb_i) · move_to(hb_j)``，
    使 ``logit(i→j) - logit(j→i)`` 不再只由 ``move_bias`` 的反对称部分决定
    （见 ``docs/_history/POSITION_ACTION_AUDIT.md`` §6）。默认 False：不创建新参数，
    前向与旧 checkpoint 逐位一致。
    """
    torch = _torch()
    nn = torch.nn
    d = int(d_model)
    n_heads = int(n_heads)
    dim_ff = int(dim_ff or 4 * d)
    if bc_card_head and bc_card_dim is None:
        from .bc_aux import bc_card_head_size
        bc_card_dim = int(bc_card_head_size())
    card_head_dim = int(bc_card_dim or 0)
    tables = tables or load_card_tables()
    n_cards = int(tables.n_cards)
    model_arch = str(arch)
    static_t = torch.from_numpy(tables.static.copy())
    text_t = torch.from_numpy(tables.text.copy())

    # 固定 slice（来自 obs_std）
    S = {
        "global": O.SLICE_GLOBAL, "quests": O.SLICE_QUESTS, "pending": O.SLICE_PENDING,
        "board": O.SLICE_BOARD, "hand": O.SLICE_HAND, "shop": O.SLICE_SHOP,
        "choices": O.SLICE_CHOICES, "opponents": O.SLICE_OPPONENTS,
        "opp_boards": O.SLICE_OPP_BOARDS,
    }
    C = {
        "powers": O.SLICE_CARD_POWERS, "deity": O.SLICE_CARD_DEITY,
        "board": O.SLICE_CARD_BOARD, "hand": O.SLICE_CARD_HAND,
        "shop": O.SLICE_CARD_SHOP, "choices": O.SLICE_CARD_CHOICES,
        "trinkets": O.SLICE_CARD_TRINKETS, "opp_heroes": O.SLICE_CARD_OPP_HEROES,
        "opp_boards": O.SLICE_CARD_OPP_BOARDS,
    }

    class EntityAZNet(nn.Module):
        uses_cards = True
        arch = model_arch

        def __init__(self):
            super().__init__()
            self.d_model = d
            self.n_cards = n_cards
            self.register_buffer("card_static", static_t)
            self.register_buffer("card_text", text_t)
            self.card_id = nn.Embedding(n_cards, card_dim, padding_idx=0)
            self.card_static_proj = nn.Linear(int(tables.static.shape[1]), card_dim)
            self.card_text_proj = nn.Linear(TEXT_DIM, card_dim)
            self.card_to_d = nn.Linear(card_dim, d)
            self.n_extra = int(n_extra_tokens)
            self.type_emb = nn.Embedding(7 if self.n_extra else 6, d)
            self.pos_emb = nn.Embedding(int(pos_size), d)
            self.extra_proj = (nn.Linear(GLOBAL_F + 1, d) if self.n_extra else None)
            self.global_proj = nn.Linear(GLOBAL_F + 3 * O.QUEST_F + O.PENDING_KINDS, d)
            self.minion_proj = nn.Linear(MINION_F, d)
            self.item_proj = nn.Linear(ITEM_F, d)
            self.opp_proj = nn.Linear(OPP_F + 2 * MINION_F, d)
            self.drop = nn.Dropout(float(dropout))
            layer = nn.TransformerEncoderLayer(
                d_model=d, nhead=n_heads, dim_feedforward=dim_ff,
                dropout=float(dropout), activation="gelu", batch_first=True,
                norm_first=True)
            self.trunk = nn.TransformerEncoder(layer, num_layers=int(n_layers))
            # 标量动作 0..7（EndTurn/Refresh/Freeze/Upgrade/HeroPower0/1/DarkGift/Cancel）
            self.scalar_head = nn.Linear(d, 8)
            # pointer 查询/位置
            self.q_buy = nn.Linear(d, d)
            self.q_board = nn.Linear(d, d)
            self.buy_bias = nn.Parameter(torch.zeros(N_SHOP))
            self.sell_bias = nn.Parameter(torch.zeros(N_BOARD))
            self.activate_bias = nn.Parameter(torch.zeros(N_BOARD))
            self.choose_bias = nn.Parameter(torch.zeros(N_CHOICE))
            self.play_bias = nn.Parameter(torch.zeros(N_HAND, 8))
            self.magnetize_bias = nn.Parameter(torch.zeros(N_HAND, N_BOARD))
            self.move_bias = nn.Parameter(torch.zeros(N_BOARD, N_BOARD))
            # 有向 Move 头（可选）：默认 None = 不构建，state_dict/前向与旧版逐位一致
            self.move_head_split = bool(move_head_split)
            if self.move_head_split:
                self.move_from = nn.Linear(d, d)   # 源位置 query
                self.move_to = nn.Linear(d, d)     # 目标位置 key
                _scale_move_projection(self.move_from)
                _scale_move_projection(self.move_to)
            else:
                self.move_from = None
                self.move_to = None
            self.pos_play = nn.Parameter(torch.zeros(8, d))
            self.pointer_scale = 1.0 / math.sqrt(float(d))
            self.rank_head = nn.Linear(d, N_PLAYERS)
            self.value_head = nn.Linear(d, 1)
            # 价值头的梯度流回 trunk 的比例（D-20261124-26）。1.0 = 现状；< 1 把 trunk 的更新方向让给策略项。
            # 只改反向：前向的 logits / rank / value 逐位不变。不是参数，不进 state_dict。
            self.value_trunk_grad = 1.0
            # 动作序列辅助头（turn 内动作 multi-hot）：默认 None = 不构建、不计算
            self.seq_head = nn.Linear(d, N_ACTIONS) if seq_head else None
            # 卡牌身份头（分层 BC）：默认 None = 不构建、参数/checkpoint 不变
            self.card_head = (nn.Linear(d, int(card_head_dim))
                              if bc_card_head else None)
            if self.card_head is not None:
                # 零初始化 = 初始均匀先验：card CE 起点 = ln(3983)，梯度稳定
                nn.init.zeros_(self.card_head.weight)
                nn.init.zeros_(self.card_head.bias)
            self.bc_card_dim = int(card_head_dim) if bc_card_head else 0
            # 场面强度辅助头（可选）：[log1p(t+3 战团总身材) z-score, tier+1 logit]。
            # 默认 None = 不构建、前向/checkpoint 与旧版逐位一致。
            self.strength_head = nn.Linear(d, 2) if strength_head else None
            if self.strength_head is not None:
                # **不用**零初始化：零权重会让辅助损失对 trunk 的梯度恒为 0
                # （dL/dg = Wᵀ·dL/dpred = 0），40–60 iter 的小系数实验里等于没接。
                # 用 nn.Linear 默认初始化（预测尺度 O(1)，tier 先验 ≈0.5），
                # 梯度乘 strength_aux_coef 后进入 trunk。
                self.strength_norm = {"mean": 0.0, "std": 1.0}
            # 过程价值辅助头（可选）：3 维 [log1p(酒馆永久 buff), log1p(施法数),
            # log1p(consume 数)]。默认 None = 不构建、前向/checkpoint 与旧版逐位一致。
            self.process_head = nn.Linear(d, 3) if process_head else None

        def _card_repr(self, idx):
            # idx [B, ...] long; 返回 [B, ..., d]
            i = idx.clamp(0, self.n_cards - 1)
            emb = self.card_id(i) + self.card_static_proj(self.card_static[i]) \
                + self.card_text_proj(self.card_text[i])
            return self.card_to_d(emb)

        def forward(self, features, cards, mask=None):
            logits, rank, value, _g = self._forward_impl(features, cards, mask)
            return logits, rank, value

        def forward_aux(self, features, cards, mask=None):
            """``(logits, rank, value, seq_logits|None)``：只在训练损失里取 seq logits。

            ``seq_head`` 未构建时最后一项为 None（默认关闭 = 全程不调用本方法）。
            """
            logits, rank, value, g = self._forward_impl(features, cards, mask)
            seq = None if self.seq_head is None else self.seq_head(g)
            return logits, rank, value, seq

        def forward_bc(self, features, cards, mask=None):
            """分层 BC 用的一次前向：``(policy_logits, card_logits|None)``。

            只在 ``bc_coef>0`` 的 BC 分支调用；``card_head`` 未构建时第二项为 None。
            """
            logits, _rank, _value, g = self._forward_impl(features, cards, mask)
            card = None if self.card_head is None else self.card_head(g)
            return logits, card

        def forward_global(self, features, cards, mask=None):
            """trunk 的 global token ``g``（``[B, d]``）；只给「离线拟合辅助头」用。"""
            _l, _r, _v, g = self._forward_impl(features, cards, mask)
            return g

        def forward_problem(self, features, cards, mask=None):
            """场面题一次前向：``(policy_logits, strength_pred[N,2])``。

            只在 ``problem_bc_coef>0`` 或 ``strength_aux_coef>0`` 时调用；
            ``strength_head`` 未构建时第二项为 ``None``（默认路径不调用本方法）。
            """
            logits, _rank, _value, g = self._forward_impl(features, cards, mask)
            pred = None if self.strength_head is None else self.strength_head(g)
            return logits, pred

        def forward_ceiling(self, features, cards, mask=None):
            """终局强度（上限）一次前向：``(policy_logits, ceiling_pred[B,1])``。

            只在 ``ceiling_aux_coef>0`` 时调用；``ceiling_head`` 未 attach 时第二项为
            ``None``。**不改变** ``forward()`` 的策略/价值输出（同一 trunk，独立头）。
            """
            logits, _rank, _value, g = self._forward_impl(features, cards, mask)
            head = getattr(self, "ceiling_head", None)
            pred = None if head is None else head(g)
            return logits, pred

        def forward_process(self, features, cards, mask=None):
            """过程价值一次前向：``(policy_logits, process_pred[N,3])``。

            只在 ``process_value_coef>0`` 时调用；``process_head`` 未构建时第二项为
            ``None``。**不改变** ``forward()`` 的策略/价值输出（同一 trunk，独立头）。
            """
            logits, _rank, _value, g = self._forward_impl(features, cards, mask)
            pred = None if self.process_head is None else self.process_head(g)
            return logits, pred

        def forward_comp(self, features, cards, mask=None):
            """B15 阶段2 阵容完成度辅助头：``(policy_logits, comp_pred[B,4])``。

            只在 ``comp_aux_coef>0`` 时调用；``comp_head`` 未 attach 时第二项为 None。
            输出顺序：keep3 / benefit_ok / amp / growth，不改变策略/价值头。
            """
            logits, _rank, _value, g = self._forward_impl(features, cards, mask)
            head = getattr(self, "comp_head", None)
            pred = None if head is None else head(g)
            return logits, pred

        def _forward_impl(self, features, cards, mask=None):
            B = features.shape[0]
            dev = features.device
            x = features.float()
            # symmetric log 压缩（AutoTavern 设计）
            x = torch.sign(x) * torch.log1p(torch.abs(x))
            c = cards.long().clamp(0, self.n_cards - 1)

            def flat(name, shape):
                return x[:, S[name]].reshape(B, *shape)

            board = flat("board", (N_BOARD, MINION_F))
            hand = flat("hand", (N_HAND, ITEM_F))
            shop = flat("shop", (N_SHOP, ITEM_F))
            choices = flat("choices", (N_CHOICE, ITEM_F))
            opp = flat("opponents", (N_OPP, OPP_F))
            ob = flat("opp_boards", (N_OPP, N_BOARD, MINION_F))
            glob = torch.cat([x[:, S["global"]], x[:, S["quests"]],
                              x[:, S["pending"]]], dim=-1)

            # global token + 英雄/技能/饰品/秘密卡牌表示（直接加和到 global）
            g = self.global_proj(glob)
            g = g + self._card_repr(c[:, C["powers"]]).sum(dim=1)
            g = g + self._card_repr(c[:, C["deity"]]).sum(dim=1)
            g = g + self._card_repr(c[:, C["trinkets"]]).sum(dim=1)

            def card_of(name, shape):
                return self._card_repr(c[:, C[name]].reshape(B, *shape))

            tok = []
            tok.append((g + self.pos_emb(torch.zeros(B, dtype=torch.long, device=dev))
                        + self.type_emb(torch.zeros(B, dtype=torch.long, device=dev))).unsqueeze(1))
            # board 7
            b = self.minion_proj(board) + card_of("board", (N_BOARD,))
            b = b + self.type_emb(torch.ones(B, N_BOARD, dtype=torch.long, device=dev)) \
                + self.pos_emb(torch.arange(N_BOARD, device=dev).view(1, -1))
            tok.append(b)
            # hand 10
            hnd = self.item_proj(hand) + card_of("hand", (N_HAND,))
            hnd = hnd + self.type_emb(torch.full((B, N_HAND), 2, dtype=torch.long, device=dev)) \
                + self.pos_emb(torch.arange(N_HAND, device=dev).view(1, -1))
            tok.append(hnd)
            # shop 8
            sh = self.item_proj(shop) + card_of("shop", (N_SHOP,))
            sh = sh + self.type_emb(torch.full((B, N_SHOP), 3, dtype=torch.long, device=dev)) \
                + self.pos_emb(torch.arange(N_SHOP, device=dev).view(1, -1))
            tok.append(sh)
            # choices 16
            ch = self.item_proj(choices) + card_of("choices", (N_CHOICE,))
            ch = ch + self.type_emb(torch.full((B, N_CHOICE), 4, dtype=torch.long, device=dev)) \
                + self.pos_emb(torch.arange(N_CHOICE, device=dev).view(1, -1))
            tok.append(ch)
            # opponents 7: public + mean/max of last seen board
            ob_mean = ob.mean(dim=2)
            ob_max = ob.max(dim=2).values
            op = self.opp_proj(torch.cat([opp, ob_mean, ob_max], dim=-1))
            op = op + card_of("opp_heroes", (N_OPP,))
            op = op + self.type_emb(torch.full((B, N_OPP), 5, dtype=torch.long, device=dev)) \
                + self.pos_emb(torch.arange(N_OPP, device=dev).view(1, -1))
            tok.append(op)
            # entity18m: 8 pending-context tokens -> 56 entity tokens + global
            if self.n_extra:
                pend = x[:, S["pending"]]
                for i in range(self.n_extra):
                    ex = self.extra_proj(torch.cat([x[:, S["global"]],
                                                    pend[:, i:i + 1]], dim=-1))
                    ex = ex + self.type_emb(torch.full((B,), 6, dtype=torch.long,
                                                       device=dev)) \
                        + self.pos_emb(torch.full((B,), 16 + i, dtype=torch.long,
                                                  device=dev))
                    tok.append(ex.unsqueeze(1))

            tokens = torch.cat(tok, dim=1)  # entity 49 / entity18m 57
            hs = self.trunk(self.drop(tokens))
            g = hs[:, 0]
            base = 1
            hb = hs[:, base:base + N_BOARD]; base += N_BOARD
            hh = hs[:, base:base + N_HAND]; base += N_HAND
            hs_shop = hs[:, base:base + N_SHOP]; base += N_SHOP
            hc = hs[:, base:base + N_CHOICE]; base += N_CHOICE
            # ho = hs[:, base:base+N_OPP]  # opponent tokens currently unused in heads

            logits = torch.zeros(B, N_ACTIONS, device=dev)
            scalar = self.scalar_head(g)  # 0..7
            logits[:, 0:8] = scalar
            # buy 8..15
            logits[:, 8:16] = self.pointer_scale * (hs_shop * self.q_buy(g).unsqueeze(1)).sum(-1) + self.buy_bias
            # sell/activate 16..22 / 23..29
            qb = self.q_board(g).unsqueeze(1)
            logits[:, 16:23] = self.pointer_scale * (hb * qb).sum(-1) + self.sell_bias
            logits[:, 23:30] = self.pointer_scale * (hb * qb).sum(-1) + self.activate_bias
            # choose 30..45
            logits[:, 30:46] = self.pointer_scale * (hc * self.q_buy(g).unsqueeze(1)).sum(-1) + self.choose_bias
            # play 46..125: hand 10 × pos 8
            play = torch.einsum("bhd,pd->bhp", hh, self.pos_play)
            logits[:, 46:126] = self.pointer_scale * play.reshape(B, N_HAND * 8) + self.play_bias.reshape(1, -1)
            # magnetize 126..195: hand 10 × board 7
            mag = torch.einsum("bhd,bjd->bhj", hh, hb)
            logits[:, 126:196] = self.pointer_scale * mag.reshape(B, N_HAND * N_BOARD) + self.magnetize_bias.reshape(1, -1)
            # move 196..244: board from × board to
            # 默认（对称）: mv[i,j] = hb_i · hb_j（方向差只剩 move_bias 的反对称部分）
            # move_head_split: mv[i,j] = <move_from(hb_i), move_to(hb_j)>，有向
            if self.move_head_split:
                mv = torch.einsum("bid,bjd->bij",
                                  self.move_from(hb), self.move_to(hb))
            else:
                mv = torch.einsum("bid,bjd->bij", hb, hb)
            logits[:, 196:245] = self.pointer_scale * mv.reshape(B, N_BOARD * N_BOARD) + self.move_bias.reshape(1, -1)
            if mask is not None:
                logits = logits.masked_fill(~mask.bool(), -1e9)
            # 价值头看的是 g 的一个「梯度按比例」的视图：数值上就是 g，反向传到 trunk 的梯度乘 value_trunk_grad。
            # 默认 1.0 时直接用 g（与旧版逐位一致）。其余辅助头（seq / card / strength …）仍然接 g。
            _vtg = float(self.value_trunk_grad)
            g_v = g if _vtg == 1.0 else g.detach() + _vtg * (g - g.detach())
            rank = self.rank_head(g_v)
            value = torch.tanh(self.value_head(g_v)).squeeze(-1)
            return logits, rank, value, g

    return EntityAZNet()


#: 强度辅助头的初始化缩放（1.0 = ``nn.Linear`` 默认初始化；见 attach 的说明）。
STRENGTH_HEAD_INIT_GAIN = 1.0


def attach_strength_head(model: Any, *, norm: Optional[Dict[str, float]] = None
                         ) -> Any:
    """给**已加载的旧 checkpoint** 追加场面强度辅助头（``Linear(d, 2)``）。

    旧 checkpoint 没有 ``strength_head.*``：``load_checkpoint`` 不会构建它，因此在
    ``--strength-aux-coef>0`` 时在这里新建（``nn.Linear`` 默认初始化：零初始化会让辅助
    损失对 trunk 的梯度恒为 0），再把 ``norm``（log1p 强度的 z-score 参数）挂到
    ``model.strength_norm`` 上，
    随后 ``save_checkpoint`` 会把它写进 meta，checkpoint 自带归一化口径。
    幂等：已有时直接返回。
    """
    if getattr(model, "strength_head", None) is not None:
        if norm is not None:
            try:
                model.strength_norm = dict(norm)
            except Exception:  # noqa: BLE001 - 非 nn.Module 的测试替身忽略
                pass
        return model
    d = int(getattr(model, "d_model", 0) or 0)
    if d <= 0:
        raise ValueError(
            f"模型不是 entity（d_model={d}）：strength_head 只支持 entity/entity18m")
    torch = _torch()
    nn = torch.nn
    head = nn.Linear(d, 2)
    if float(STRENGTH_HEAD_INIT_GAIN) != 1.0:
        with torch.no_grad():
            head.weight.mul_(float(STRENGTH_HEAD_INIT_GAIN))
            head.bias.mul_(float(STRENGTH_HEAD_INIT_GAIN))
    model.strength_head = head
    model.strength_norm = dict(norm or {"mean": 0.0, "std": 1.0})
    return model


#: 终局"上限"辅助头的输出维度：0=log1p(终局Σatk+hp)、1=终局 tier/6。
#: 终局辅助头输出维度：0=log1p(终局强度) 1=终局tier/6 2=是否持有放大器 3=成长斜率
CEILING_HEAD_OUT = 4


def attach_ceiling_head(model: Any) -> Any:
    """给已加载的 checkpoint 追加"终局上限"辅助头（``Linear(d_model, 2)``）。

    输出两项（见 :data:`CEILING_HEAD_OUT`）：

    0. ``log1p(终局盘面 Σatk+hp)``：整局"能滚多肥"的上限；
    1. ``终局 tier / 6``：整局"能爬多高"的上限（高本带来的收益预期）。

    与 ``strength_head``（t+3 增量）的区别：这里预测的是**整局终点**，给"现在这一步
    会不会让我终局更肥 / 更高本"提供稠密梯度——B10 的核心机制。

    零权重初始化：初始 ``pred=0``，trunk 梯度为 0（不扰动策略），但 head 自身立刻
    按 ``dL/dpred·g`` 学习，几步后 trunk 才接到信号。
    """
    if getattr(model, "ceiling_head", None) is not None:
        return model
    d = int(getattr(model, "d_model", 0) or 0)
    if d <= 0:
        raise ValueError(f"模型不是 entity（d_model={d}）")
    torch = _torch()
    head = torch.nn.Linear(d, int(CEILING_HEAD_OUT))
    with torch.no_grad():
        head.weight.zero_()
        head.bias.zero_()
    model.ceiling_head = head
    return model


def forward_ceiling_model(model: Any, features: Any, cards: Any, mask: Any = None):
    """一条 batch 的终局强度预测：``(policy_logits, ceiling_pred|None)``。

    模型没有 ``forward_ceiling`` 时退回 ``forward_model``（``ceiling_pred=None``）。
    只在 ``ceiling_aux_coef>0`` 的损失分支调用。
    """
    fn = getattr(model, "forward_ceiling", None)
    if fn is None:
        return None
    out = fn(features, cards, mask)
    if not isinstance(out, (tuple, list)) or len(out) != 2:
        raise ValueError("forward_ceiling 必须返回 (policy_logits, ceiling_pred)")
    return out[0], out[1]


def attach_comp_head(model: Any) -> Any:
    """给已加载 checkpoint 追加 B15 阵容完成度辅助头（``Linear(d_model, 4)``）。

    输出：0=keep≥3、1=benefit_ok、2=amp、3=growth。零权重初始化，初始不扰动策略。
    与 ``ceiling_head`` 独立，避免改变 B14 checkpoint 的 4 维 ceiling 头。
    """
    if getattr(model, "comp_head", None) is not None:
        return model
    d = int(getattr(model, "d_model", 0) or 0)
    if d <= 0:
        raise ValueError(f"模型不是 entity（d_model={d}）")
    torch = _torch()
    head = torch.nn.Linear(d, 4)
    with torch.no_grad():
        head.weight.zero_()
        head.bias.zero_()
    model.comp_head = head
    return model


def forward_comp_model(model: Any, features: Any, cards: Any, mask: Any = None):
    """B15 阵容辅助头前向：``(policy_logits, comp_pred|None)``。"""
    fn = getattr(model, "forward_comp", None)
    if fn is None:
        return None
    out = fn(features, cards, mask)
    if not isinstance(out, (tuple, list)) or len(out) != 2:
        raise ValueError("forward_comp 必须返回 (policy_logits, comp_pred)")
    return out[0], out[1]


def attach_move_head_split(model: Any) -> Any:
    """给**已加载的旧 checkpoint** 追加有向 Move 投影（``move_from`` / ``move_to``）。

    只新建两个 ``Linear(d_model, d_model)``（默认初始化后乘
    :data:`MOVE_SPLIT_INIT_GAIN`），其余权重保持原样；随后 ``forward`` 走
    ``move_head_split`` 分支。幂等：已开启时直接返回。
    用于 ``--checkpoint old.pt --move-head-split 1``：旧权重继承、新增参数小初始化。
    """
    if getattr(model, "move_head_split", False) and \
            getattr(model, "move_from", None) is not None:
        return model
    d = int(getattr(model, "d_model", 0) or 0)
    if d <= 0:
        raise ValueError(
            f"模型不是 entity（d_model={d}）：move_head_split 只支持 entity/entity18m")
    torch = _torch()
    nn = torch.nn
    model.move_from = nn.Linear(d, d)
    model.move_to = nn.Linear(d, d)
    _scale_move_projection(model.move_from)
    _scale_move_projection(model.move_to)
    model.move_head_split = True
    return model


def attach_process_head(model: Any) -> Any:
    """给**已加载的旧 checkpoint** 追加过程价值辅助头（``Linear(d, 3)``）。

    旧 checkpoint 没有 ``process_head.*``：``load_checkpoint`` 不会构建它，因此在
    ``--process-value-coef>0`` 时在这里新建（``nn.Linear`` 默认初始化：零初始化会让
    辅助损失对 trunk 的梯度恒为 0）。幂等：已有时直接返回。

    该头只被 ``forward_process()`` 读取，不进入 ``forward()`` / ``forward_aux()`` /
    ``forward_bc()`` / ``forward_problem()``，所以**不影响策略前向**。
    """
    if getattr(model, "process_head", None) is not None:
        return model
    d = int(getattr(model, "d_model", 0) or 0)
    if d <= 0:
        raise ValueError(
            f"模型不是 entity（d_model={d}）：process_head 只支持 entity/entity18m")
    torch = _torch()
    nn = torch.nn
    model.process_head = nn.Linear(d, 3)
    return model
