# TheBridge

「初次见面，指挥官。」

TheBridge 是~~又~~一个碧蓝航线游戏自动化工具，基于独立的元框架 [`thebridge-core`](packages/core/README.md)（参考 [Cordis](https://github.com/cordiverse/cordis) 与 [Koishi](https://github.com/koishijs/koishi) 设计）。核心包只维护插件生命周期、任务状态图 DSL、状态执行器、只读事件总线和资源预检；设备控制、OCR、视觉定位和具体游戏任务全部通过插件接入。

## 架构与内置插件

系统通过 Python entry point `thebridge.plugins` 发现 5 个内置插件，服务命名互不冲突，执行任意任务时可全部默认启用：

| 插件 ID | 提供服务 | 职责 |
|---|---|---|
| `builtin.android-adb` | `android.device@1` | 系统 ADB 原尺寸截图、`tap`/`swipe`/`back` 及显式 `restart_app` |
| `builtin.macos-vision` | `vision.text@1` | macOS 系统 Vision（revision 2）OCR，返回原图坐标文本框（需 `macos-vision` extra） |
| `builtin.text-locator` | `vision.locator@1` | 通用文本定位器工厂，按任务 `parameters.locators` 规则执行正则、同排锚点与字高偏移匹配 |
| `builtin.azurlane-cn` | `azurlane-cn.{campaign,exercise,opsi,event,story}-locator@1` | 单一国服插件：注册 13 个任务 YAML，并提供 5 个专用定位器工厂 |
| `builtin.azurlane-map-input` | `azurlane-cn.map-observer@1` | 活动棋盘外部观察桥接，首次 `observe()` 懒创建会话目录与 JSON Schema，等待外部 JSON 输入 |

每个任务 YAML 通过 `locator` 字段声明所需的定位器服务（默认 `vision.locator@1`），由 `run_task` 在每次运行时调用对应 `LocatorFactory.create()` 独立实例化。

运行模式分工明确：
- **`thebridge run`**：命令行任务执行器，默认激活上述 5 个插件并在真机运行指定任务 YAML。
- **`thebridge serve`**：只读状态与 SSE 事件监控服务（默认只激活 `builtin.azurlane-cn`），提供 `/api/v1/{health,plugins,tasks,events}` 并托管构建后的前端 `web/dist`。

## 快速开始

### 安装与自检

```bash
uv sync --extra macos-vision
uv run thebridge check
uv run thebridge validate src/thebridge/builtin/azurlane_cn/tasks/daily-raid.yaml
```

### 执行任务

默认插件集已包含全部 5 个内置插件，运行任意任务只需一条命令，无需手动 `--plugins` 切换或剔除 `builtin.text-locator`：

```bash
uv run --extra macos-vision thebridge run \
  src/thebridge/builtin/azurlane_cn/tasks/daily-raid.yaml \
  --serial <adb-serial> --timeout 180 --trace-dir /tmp/thebridge-daily-raid
```

常用参数说明：
- `--params PATH`：覆盖任务 YAML 的顶层 `parameters`（JSON 对象，例如修改主线关卡、演习战力上限或活动策略；若两边都包含 `locators` 字典则按键合并）。
- `--config PATH`：覆盖宿主插件配置（JSON 格式 `{"插件ID": {...}}`），例如为 `builtin.android-adb` 设置 `adb_path`/`serial`/`timeout_seconds`，或为 `builtin.azurlane-map-input` 设置 `request_dir`。CLI `--serial` 优先于 `--config`。
- `--plugins ID [ID ...]`：仅在替换基础 provider 时使用（例如用自定义 `vision.text@1` 替换 `builtin.macos-vision`，或用自动 CV 插件替换 `builtin.azurlane-map-input`）。
- `--restart-app PACKAGE`：显式终止并拉起指定应用（如 `com.bilibili.azurlane`）后再运行任务，常配合 `login.yaml` 恢复游戏卡死；不清除应用数据。
- `--trace-dir PATH`：将原尺寸截图 PNG 与 `events.jsonl` 写入仓库外的全新目录（已有 `events.jsonl` 时拒绝覆盖）。

例如，用 `--params` 覆盖 `daily-campaign.yaml` 的目标关卡与模式：

```bash
cat <<'EOF' > /tmp/campaign-params.json
{"mode": "normal", "runs": 3}
EOF
uv run --extra macos-vision thebridge run \
  src/thebridge/builtin/azurlane_cn/tasks/daily-campaign.yaml \
  --serial <adb-serial> --params /tmp/campaign-params.json --timeout 300
```

### Web 监控面板

```bash
# 后端只读监控服务（可选通过 THEBRIDGE_PLUGINS / THEBRIDGE_SERIAL / THEBRIDGE_ADB / THEBRIDGE_ADB_TIMEOUT 配置）
uv run thebridge serve

# 前端开发（Vite 将 /api 代理至 http://127.0.0.1:8000）
cd web && pnpm install && pnpm dev

# 生产构建后由 thebridge serve 直接托管 web/dist
cd web && pnpm build && cd .. && uv run thebridge serve
```

## 国服任务清单

任务文件位于 `src/thebridge/builtin/azurlane_cn/tasks/`（共 22 个，由 `builtin.azurlane-cn` 统一注册）：

| 任务 YAML | 定位器服务 | 起始页与核心参数 | 当前状态 |
|---|---|---|---|
| `daily-academy.yaml` | `azurlane-cn.academy-locator@1` | 主界面或左侧快捷栏；收大讲堂教材，仅在主界面油/物资低于软上限时点击海军食堂与小卖部 | 可直接运行 |
| `daily-archives.yaml` | `vision.locator@1` | 主界面、出击或作战档案页；领取每日作战档案数据密钥（满上限/已领自动跳过） | 可直接运行 |
| `daily-commission.yaml` | `azurlane-cn.commission-locator@1` | 主界面、快捷栏或委托页；收已完成委托并按 `priority` 自动推荐派遣（默认排除 `自主训练` 等耗油委托） | 可直接运行 |
| `daily-tactics.yaml` | `vision.locator@1` | 主界面、快捷栏或战术学院；收取已完成技能经验并按默认匹配教材续学 | 可直接运行 |
| `daily-research.yaml` | `vision.locator@1` | 主界面或快捷栏；收取军部研究室已完成科研队列奖励（不自动开新项目） | 可直接运行 |
| `daily-meta.yaml` | `vision.locator@1` | 主界面、快捷栏或信标·META；完成两轮自发信标解析/战斗/领奖与每日三次世界支援（含失效信标刷新） | 可直接运行 |
| `daily-guild.yaml` | `vision.locator@1` | 主界面或大舰队；后勤安全筹备（物资/材料/食物/战功，不碰魔方/石油）、领补给，以及加入大舰队作战并打每日首领战 | 可直接运行 |
| `daily-meowfficer.yaml` | `vision.locator@1` | 主界面或指挥喵；领离线休息经验、每日免费猫箱（仅 0 物资）、完成训练猫箱与喵窝打扫/喂食/陪玩 | 可直接运行 |
| `daily-dorm.yaml` | `vision.locator@1` | 主界面或后宅；收取休息经验并一键领取好感与家具币礼盒 | 可直接运行 |
| `daily-raid.yaml` | `vision.locator@1` | 每日挑战等级页（破交默认第二栏，其余最高档快速挑战） | 可直接运行 |
| `daily-rewards.yaml` | `azurlane-cn.rewards-locator@1` | 主界面或任务页；领取全部任务、每周任务与每周活跃进度条奖励 | 可直接运行 |
| `daily-feed.yaml` | `vision.locator@1` | 任务「每日」页，后宅饥饿起点（`0/40000`）且持有「食物1000」 | 可直接运行 |
| `daily-build.yaml` | `vision.locator@1` | 任务「每日」页，轻型舰建造 1 次并领奖 | 可直接运行 |
| `daily-exercise.yaml` | `azurlane-cn.exercise-locator@1` | 主界面、每日任务、出击或演习页；参数 `max_power`、`max_refreshes` | 可直接运行 |
| `login.yaml` | `vision.locator@1` | 游戏启动中或登录认证页（常配 `--restart-app`） | 可直接运行 |
| `event-enter.yaml` | `vision.locator@1` | 已选活动关卡详情页，两支水面舰队 `2/2` 可出击 | 可直接运行 |
| `event-battle.yaml` | `vision.locator@1` | 活动敌舰稳定编队出击页（处理 S 胜、掉船、EXP 与结算奖励弹窗） | 可直接运行 |
| `event-story.yaml` | `vision.locator@1` | 已进入单条活动剧情（含跳过、自动战斗等待与奖励关闭） | 可直接运行 |
| `daily-campaign.yaml` | `azurlane-cn.campaign-locator@1` | 主线章节页；参数 `stages`、`mode`、`runs`（次数加减点击与普通 12-4 实机战斗待验证） | 需局部注意 |
| `event-story-all.yaml` | `azurlane-cn.story-locator@1` | 活动剧情列表；参数 `swipe_region`、`max_swipes_without_progress`（终态奖励修订待无干扰真机复测） | 需局部注意 |
| `opsi-daily.yaml` | `azurlane-cn.opsi-locator@1` | 大世界海域、任务总汇或日常任务板；参数 `exclude_patterns`、`empty_board_pattern`（支持能源补给箱补行动力与默认提交物品，未覆盖迷雾开荒） | 可直接运行 |
| `event-stage.yaml` | `azurlane-cn.event-locator@1` | 指定活动单关或地图；参数 `stage`、`policy`、`mob_fleet`、`boss_fleet` | 依赖外部地图观察 |

活动 5 个任务的详细用法、策略规则与 `azurlane-cn.map-observer@1` 协议见 [docs/ACTIVITY_TASKS.md](docs/ACTIVITY_TASKS.md)。

## 全局运行约定

- **视觉闭环与原图坐标**：所有操作均按“截图 -> 识别 -> 操作 -> 下一帧确认”推进，使用设备原始截图坐标，不假设 1280x720 或 16:9，也不用固定休眠猜页面状态。
- **确定性失败语义**：当前页面未匹配任何状态或转移时持续等待直至超时，不猜状态也不自动重启游戏；超时仅终止脚本，不会取消游戏内已启动的自律或连续作战。
- **手动起始页**：当前未实现主界面全自动菜单遍历，需手动切至任务表标注的起始页后启动；大部分任务当前主要在 3200x2136 平板分辨率下实测。
- **游戏运行期约束**：任务执行期间请保持单控制器操作设备，避免外部点击干扰状态机。

## 仓库结构

- `packages/core/`：独立构建的 `thebridge-core` Python 包（禁止反向依赖 `thebridge`）。
- `src/thebridge/`：产品 CLI、运行器封装、FastAPI 监控服务与内置插件。
- `schemas/task.schema.json`：与 `thebridge_core.dsl:TaskSpec` 同步的任务 DSL Schema。
- `web/`：Vue 3 + TypeScript + Pinia 前端。

稳定跨文件入口见 [FUNCTION_MAP.md](FUNCTION_MAP.md)。

## 许可证

TheBridge 使用 AGPL-3.0-only。
