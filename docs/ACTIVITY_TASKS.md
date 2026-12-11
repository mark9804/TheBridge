# 活动任务包说明

活动相关任务位于 `src/thebridge/builtin/azurlane_cn/tasks/`，覆盖普通活动进图、单场战斗、单关持续推进与剧情模式。所有任务均可直接用 `thebridge run` 启动，无需手动调整 `--plugins`。

## 任务组成

| 任务 YAML | 定位器服务 | 入口条件 | 终态 | 职责 |
|---|---|---|---|---|
| `event-enter.yaml` | `vision.locator@1` | 已打开活动关卡详情页，两支水面舰队 `2/2` | `map` | 点击前往、确认 `2/2` 舰队并等待入图及索敌结束 |
| `event-battle.yaml` | `vision.locator@1` | 已在敌舰稳定编队出击页 | `done` | 出击、S 胜结算、掉船/EXP 确认、结算奖励弹窗退出 |
| `event-stage.yaml` | `azurlane-cn.event-locator@1` | 目标单关选关/详情/普通编队页或地图 | `completed`、`needs-fleets` | 串联进图、棋盘决策、切队移动与多战结算直至 Boss 通关 |
| `event-story.yaml` | `vision.locator@1` | 已进入单条活动剧情或自动战斗 | `returned` | 循环跳过/确认、等待自动战斗、关闭奖励并返回剧情列表 |
| `event-story-all.yaml` | `azurlane-cn.story-locator@1` | 活动剧情列表页 | `completed` | 识别未完成节点、双向拖动扫描、逐条核验进度直至满进度 |

## 单关持续作战（`event-stage.yaml`）

### 参数配置

业务参数位于 YAML 顶层 `parameters`（除 `locators` 外），可通过 `--params` 传入 JSON 覆盖：

```json
{
  "stage": "SP",
  "policy": "boss_first",
  "mob_fleet": 1,
  "boss_fleet": 2
}
```

- `stage`：`T1`–`T6` 或 `SP`。
- `policy`：
  - `clear_all`：四邻域 BFS 优先打最近可达护卫；仅当本帧 `guard_count == 0` 且无可见护卫时攻击 Boss。每次战后重新观察增援，不靠旧计数推算。
  - `boss_first`：Boss 出现后优先由 `boss_fleet` 接近或攻击；若路径被护卫阻断，先切 `mob_fleet` 清除阻挡。
- `mob_fleet` / `boss_fleet`：`1` 与 `2` 必须互斥；固定道中与 Boss 分工，无补给点时零弹药不换队。
- **分段移动规则**：游戏自动寻路仅在当前允许行动范围内生效。当目标超出本次行动范围时，`battlefield.select_target` 仅返回安全前缀终点，由游戏寻路至中间格后再观察下一帧。

### 运行命令

```bash
thebridge_event_run="$(mktemp -d /tmp/thebridge-event.XXXXXX)"
uv run --extra macos-vision thebridge run \
  src/thebridge/builtin/azurlane_cn/tasks/event-stage.yaml \
  --serial <adb-serial> \
  --timeout 3600 \
  --trace-dir "$thebridge_event_run/trace"
```

如需切换关卡或策略，附加 `--params /tmp/event-params.json`。终态含义：
- `completed`：本次运行已确认 Boss 战 S 胜，并返回目标关卡选关页。
- `needs-fleets`：命中尚未支持自动确认的 SP 独立配队页，交由人工配队并进图后再启动。

## 地图观察协议（`azurlane-cn.map-observer@1`）

`EventLocator` 通过服务协议 `azurlane-cn.map-observer@1`（`async def observe(frame: Frame) -> BoardObservation`）获取棋盘状态。接入自动 CV 或视觉模型插件时，只需实现该服务并通过 `--plugins` 替换 `builtin.azurlane-map-input`，无需改动任务 DSL 或 `battlefield.select_target`。

### 默认本地桥接（`builtin.azurlane-map-input`）

`LocalMapObserver` 采用懒初始化：仅在首次调用 `observe()` 时创建会话目录并写入 `observation.schema.json`。默认根目录为 `${XDG_CACHE_HOME:-~/.cache}/thebridge/map-input/<session-id>/`，可通过 `--config` 为 `builtin.azurlane-map-input` 指定 `request_dir` 覆盖。

每次需要新帧地图观察时，插件会在 `<session-id>/<frame_id:06d>/` 下落盘 `frame.png` 与 `request.json`，发出 `bridge.event.observation-required` 事件，并轮询等待外部写入同目录 `response.json`。同一 `frame_id` 复查直接命中内存缓存。

### `BoardObservation` 结构示例

以下是仅用于说明字段格式的合成示例（非真实坐标）：

```json
{
  "frame_id": 7,
  "width": 200,
  "height": 100,
  "stable": true,
  "active_fleet": 1,
  "origin": [0, 0],
  "guard_count": 1,
  "mobility": "bounded",
  "walkable_cells": [[0, 0], [1, 0], [2, 0]],
  "blocked_cells": [],
  "allowed_cells": [[1, 0], [2, 0]],
  "cells": [
    {"cell": [1, 0], "box": {"left": 70, "top": 20, "right": 110, "bottom": 60}},
    {"cell": [2, 0], "box": {"left": 120, "top": 20, "right": 160, "bottom": 60}}
  ],
  "enemies": [{"cell": [2, 0], "boss": false, "strength": 2}]
}
```

字段约束：
- `frame_id`、`width`、`height` 必须与当前请求帧完全一致；所有 `box` 必须为原图合法像素框。
- `origin`、`cell` 及格子列表使用零基 `[列, 行]` 网格坐标，不随镜头平移变化。
- `walkable_cells` / `blocked_cells` 描述当前帧已确认可通行与不可穿越格；不猜测未知地形。
- `guard_count` 为本帧普通敌舰数（未知填 `null`，`clear_all` 遇 `null` 暂停决策）。
- `mobility` 三态：
  - `bounded`：有限行动范围，必须提供 `allowed_cells`。
  - `unrestricted`：已确认无行动步数限制，全部可达格可参与规划。
  - `unknown`：无法确认行动范围，本帧不发动作。
- `stable: false` 表示仍处于移动或索敌动画中，本帧不发动作；`enemies` 仅列活敌（`strength` 为 `1`/`2`/`3` 或 `null`）。

## 剧情模式（`event-story.yaml` 与 `event-story-all.yaml`）

单条剧情（手动点进剧情后运行）：

```bash
uv run --extra macos-vision thebridge run \
  src/thebridge/builtin/azurlane_cn/tasks/event-story.yaml \
  --serial <adb-serial> --timeout 300 --trace-dir /tmp/thebridge-story-one
```

全量剧情扫描（在剧情列表页启动）：

```bash
thebridge_story_run="$(mktemp -d /tmp/thebridge-story.XXXXXX)"
uv run --extra macos-vision thebridge run \
  src/thebridge/builtin/azurlane_cn/tasks/event-story-all.yaml \
  --serial <adb-serial> --timeout 2400 --trace-dir "$thebridge_story_run/trace"
```

`event-story-all.yaml` 顶层可配参数（支持 `--params` 覆盖）：
- `swipe_region`：相对屏幕宽高的拖动矩形，默认 `[0.25, 0.64, 0.75, 0.72]`。
- `max_swipes_without_progress`：无进度最大拖动次数，默认 `40`。

`StoryLocator` 结合中央标题、图标颜色（金色已完成、白色可进入）与前置锁定文案挑选目标，使用局部 2x 放大 OCR 读取右下角完成进度；无可见候选时自动向左拖动，抵达边界（位置与节点标识双确认）后反向扫描，满进度后到达 `completed`。

## 当前未实现项

- **自动地图视觉解析与自动平移镜头**：当前仍依赖外部写入 `response.json` 驱动 `event-stage.yaml`。
- **SP 独立编队页自动确认**：当前在 SP 编队页停于 `needs-fleets`，需人工配队进图。
- **非 S 胜与战败撤退分支**：当前仅实现 S 胜（`大获全胜`）门禁，失败撤退分支待采集真实失败样本后补充。
- **跨关卡与上下篇自动切换**：所有活动任务均限定在单个已选关卡或剧情列表内运行。
