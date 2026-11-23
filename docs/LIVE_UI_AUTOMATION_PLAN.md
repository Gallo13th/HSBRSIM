# 炉石 UI 自动打牌方案（恢复 + 人类化 + 子桌面）

## 1. 现状

合作者文件里没有 UI 自动打牌实现；只有回放、引擎推理、obs2 模型。

本仓历史提交 `c53148c^` 有完整的 `hsbg/live` Win32 UI 自动化：

- `hsbg/live/wininput.py`：ctypes Win32 输入、窗口查找、相对坐标、截图、F12；
- `hsbg/live/runner.py` / `planner.py` / `click_bot.py`；
- `scripts/livebot.py`、`scripts/live_pilot.py`、`scripts/live_bridge_pilot.py`；
- `tools/livebot_calibrate.py`。

这些文件已在本地恢复，并可用 `python scripts/livebot.py --list-coords` 与
`--dry-run --simulate` 跑通。

## 2. 历史实现的问题

旧 `InputController.drag`：

```text
12 个等距线性点
每个点固定 sleep
速度基本恒定
无加减速、无抖动、无悬停、无终点停稳
```

旧重试：

```text
set_foreground 5 次
game_over 8 次
英雄选择 3 次
每张牌每回合最多 2 次拖拽
```

容易出现不必要的重复点击。

## 3. 本次修改

### 3.1 人类化 drag

新增 `hsbg/live/human_mouse.py`：

- minimum-jerk 位移曲线：起止速度为 0；
- 中段加速、末段减速；
- 轻微垂直弧线；
- 1 px 级抖动；
- 随机时长/点间隔；
- 精确落在终点，不在终点抖动。

`InputController.drag` 改为生成 timed path，并调用 `backend.drag_timed`：

```text
press 前 hover
按下
按最小 jerk 轨迹移动（每点有自己的 delay）
到达后停 60–120ms
松开
```

可用 `human_drag_path(...)` 单独测试。

### 3.2 减少 retry

- `foreground_retries` 5 → 2；
- `max_game_over_retries` 8 → 3；
- 英雄选择 3 → 2；
- end-turn retry 5 → 2；
- 每张牌每回合只拖 1 次；
- 进入对局尝试上限 4 次，失败停止并截图；
- 不再对同目标盲点多次。

## 4. GitHub 调研

相关项目/方向：

- [AutoHearthStone](https://github.com/Joooook/AutoHearthStone)：视觉识别 + 屏幕自动化；
- [HSbotPython](https://github.com/Holego/HSbotPython)：Windows 炉石 CV 屏幕 bot；
- [jev-hearthstone](https://github.com/Lanternko/jev-hearthstone)：Power.log 判盘 + 模型/搜索 + 鼠标点击；
- [HumanCursor](https://github.com/riflosnake/HumanCursor)：人类鼠标轨迹；
- [WindMouse](https://github.com/asfhtgkdavid/windmouse)：wind/gravity 鼠标移动；
- [Windows 自动化跨桌面问题](https://bbs.huaweicloud.com/blogs/504838)：输入/截图绑定当前桌面。

我们的路线与 jev 类似：**Power.log/内存状态 → 决策 → UI 动作**，不是纯视觉。
人类化轨迹采用 minimum-jerk + 小幅弧线/抖动，而不是 WindMouse 的大幅随机游走
（游戏拖拽需要落点准确）。

## 5. 子桌面/不影响工作的方案

关键限制：

> Windows 的窗口和输入队列按 desktop 隔离。`SendInput` 和截图只对**当前线程所在桌面**有效。
> 把游戏/自动化放到隐藏 CreateDesktop，用户留在 Default 桌面时，输入可能
> `ERROR_ACCESS_DENIED`、截图黑屏；切到目标桌面又会打断用户。

因此：

### 不建议

- Windows 虚拟桌面（Win+Ctrl+D）：不隔离输入；
- 隐藏 `CreateDesktop` + 后台 `SendInput`：跨桌面输入不可靠；
- 在同一默认桌面上直接自动化：会影响用户鼠标/焦点。

### 推荐

1. **独立 Windows 会话**
   - 单独本地账号 + RDP 会话（或 console/RDP 分离）；
   - 游戏和自动化都在该会话；
   - 用户在默认会话继续工作；
   - 输入队列天然隔离；
   - 需要 Windows Pro/Enterprise、账号和 RDP 权限。

2. **独立 Windows VM**
   - Hyper-V/VMware + GPU（或可接受的软件渲染）；
   - 最彻底，不影响宿主；
   - 需要额外 Windows license、GPU 配置、Battle.net/游戏安装。

3. **CreateDesktop 原型**
   - 只作为实验：进程内 `CreateDesktop` + `SetThreadDesktop`；
   - 需要实际验证 Hearthstone 是否接受该桌面的输入/渲染；
   - 不能假设可行，fallback 到独立会话/VM。

## 6. 当前状态

- `hsbg/live` 已恢复；
- dry-run/list-coords 通过；
- human drag + timed backend 已实现；
- retry 已收紧；
- 未执行 `--live`，未发送任何真实输入；
- 子桌面尚未实机验证。

## 7. 下一步

1. 用 `scripts/livebot.py --dry-run --simulate` 回归；
2. 在有游戏的机器上先做单局 dry-run/校准；
3. 实机验证人类化 drag 的落点与购买/出牌成功率；
4. 选择独立 RDP 会话或 VM 做隔离验证；
5. 实机 `--live` 仅在用户明确授权后、单局、可中断条件下进行。

## 8. 子桌面探针

新增 `hsbg/live/desktop.py` 与 `tools/live_desktop_probe.py`：

```bash
python tools/live_desktop_probe.py
```

输出：

```json
{"available": true, "thread_desktop": "Default", "input_desktop": "Default", "same_desktop": true}
```

这只做诊断，不创建桌面。若 `same_desktop=false`，`SendInput`/截图可能落在错误桌面，
必须先切到独立会话或目标桌面；不能假设隐藏桌面可用。

## 9. HDT-Rizling / HearthMirror 状态桥

`HDT-Rizling-1.0.5` 不是自动打牌器：它是 HDT 改版 + 战斗模拟/回放。

已新增：

- `tools/hearthmirror_state.ps1`
- `hsbg/live/hearthmirror_state.py`

实测从 HearthMirror 读到了：

```text
match.local / match.opponent
friendly_board（卡牌 ID + 位置）
opponent_board
hero_options
card choices
lobby players
game_over / mulligan
```

限制：

- 不提供 hand / shop / gold / tier / turn；
- 只能做 phase/board/hero 校验；
- 完整自动买牌/出牌仍需要 Power.log 或 HDT watcher。

设置 `HSBRSIM_HDT_RIZLING` 指向 HDT-Rizling 目录即可：

```bash
set HSBRSIM_HDT_RIZLING=C:\path\to\HDT-Rizling-1.0.5
python hsbg/live/hearthmirror_state.py
```
