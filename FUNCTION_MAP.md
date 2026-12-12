# 函数地图

> 只记录跨文件稳定入口和真实复用点。新增入口或改变调用方向时同步更新。

| 状态 | 领域 | 稳定入口 | 调用方向与边界 |
|---|---|---|---|
| 可用 | CLI | `thebridge.__main__:main` | `serve`、`validate`、`run`、`check`；`run` 接收任务路径、`--serial`、`--config`、`--params`、`--restart-app`、`--timeout`、`--trace-dir`、`--plugins` |
| 可用 | 任务执行入口 | `thebridge.execution:run_task` | YAML `parameters` + `--params` 合并 → 5 个默认插件启动 → 资源/服务预检 → `LocatorFactory.create` 按次实例化 → `StateRunner.run` → 插件停止 |
| 可用 | 运行记录 | `thebridge.execution:RecordingDevice` | 异步写入原尺寸 PNG、透传 `tap`/`swipe`/`back`、发 `bridge.frame.captured`；`run_task` 同步落盘 `events.jsonl` |
| 可用 | API | `thebridge.app:app` | FastAPI 生命周期 → 只读 REST `/api/v1/{health,plugins,tasks,events}` 与 SSE 事件流；构建后托管 `web/dist` |
| 可用 | 产品公共协议 | `thebridge.vision:TextBox`、`thebridge.vision:TextOcrService`、`thebridge.vision:AppRestartableDevice` | OCR 与设备扩展契约，供基础插件、`execution.py` 与各游戏定位器共享 |
| 可用 | 离线自检入口 | `thebridge.checks:run_checks` | `thebridge check` 唯一入口：覆盖核心/运行时/Schema/22 个任务 YAML 与 14 个模块自检 |
| 可用 | 核心协议 | `thebridge_core.contracts:LocatorFactory`、`thebridge_core.contracts:DeviceService`、`thebridge_core.contracts:LocatorService` | 原始像素几何（`Point`/`Rect`/`Frame`/`Match`）、设备控制与按次构建定位器的工厂契约 |
| 可用 | 任务 DSL | `thebridge_core.dsl:TaskSpec`、`thebridge_core.dsl:parse_task`、`thebridge_core.dsl:load_task` | YAML → Pydantic 严格校验（含 `TaskSpec.locator`、标识符/服务名约束与静态图可达性） |
| 可用 | 插件生命周期 | `thebridge_core.plugins:PluginHost.discover`、`thebridge_core.plugins:PluginHost.start`、`thebridge_core.plugins:PluginHost.stop` | entry point `thebridge.plugins` 发现 → 拓扑排序 → 延迟配置校验与资源预检 → 激活/失败回滚/逆序撤销 |
| 可用 | 状态执行 | `thebridge_core.runner:StateRunner.run` | 原始截图 → 定位（同 `expect` 复用）→ `tap_match`/`swipe_left`/`swipe_right`/`back`/`observe` → 下一帧确认 |
| 可用 | 事件 | `thebridge_core.events:EventBus.emit`、`thebridge_core.events:EventBus.subscribe` | 有界内存队列的只读事实流，供内部订阅与 SSE 投影；不参与控制决策 |
| 可用 | 资源预检 | `thebridge_core.artifacts:ArtifactStore.missing`、`thebridge_core.artifacts:ArtifactStore.resolve` | `file://`（支持 `~` 展开）与固定 revision `modelscope://` 的源码树外只读缓存检查 |
| 可用 | ADB 设备插件 | `thebridge.builtin.android_adb.plugin:create_plugin`、`thebridge.builtin.android_adb.plugin:AdbDevice.swipe`、`thebridge.builtin.android_adb.plugin:AdbDevice.restart_app` | `builtin.android-adb` → `android.device@1`：原始截图、`tap`/`swipe`/`back` 与显式重启应用 |
| 可用 | macOS OCR 插件 | `thebridge.builtin.macos_vision.plugin:create_plugin`、`thebridge.builtin.macos_vision.plugin:MacosVisionOcr.read` | `builtin.macos-vision` → `vision.text@1`：Quartz 24-bit RGB `CGImage` + Vision revision 2，原图坐标与单帧缓存 |
| 可用 | 通用定位插件 | `thebridge.builtin.text_locator.plugin:create_plugin`、`thebridge.builtin.text_locator.plugin:TextLocatorFactory`、`thebridge.builtin.text_locator.plugin:parse_text_rules` | `builtin.text-locator` → `vision.locator@1`：按次解析 `parameters.locators` 构造 `TextLocator` |
| 可用 | OCR 复用 | `thebridge.builtin.text_locator.plugin:TextLocator.read_texts` | 通用文本规则与 `academy`/`campaign`/`commission`/`exercise`/`opsi`/`rewards`/`event`/`story` 八个国服定位器共享同帧 OCR 与空白规范化 |
| 可用 | 国服任务插件 | `thebridge.builtin.azurlane_cn.plugin:create_plugin` | `builtin.azurlane-cn`：单一国服插件，注册 22 个活跃 YAML，并提供 8 个 `azurlane-cn.*-locator@1` 定位器工厂 |
| 可用 | 国服定位公共工具 | `thebridge.builtin.azurlane_cn.common:split_parameters`、`thebridge.builtin.azurlane_cn.common:unique_match` | 8 个国服定位器复用的任务参数拆分（`locators` vs 业务配置）与唯一候选匹配 |
| 可用 | 学院资源定位 | `thebridge.builtin.azurlane_cn.academy_locator:AcademyLocator.locate`、`thebridge.builtin.azurlane_cn.academy_locator:parse_resource_caps` | `azurlane-cn.academy-locator@1`：主界面顶部 2x 放大 OCR 读取油/物资软上限，超上限时跳过食堂与小卖部 |
| 可用 | 主线定位 | `thebridge.builtin.azurlane_cn.campaign:CampaignLocator.locate` | `azurlane-cn.campaign-locator@1`：章节翻页、困难/普通模式切换、关卡与连续作战次数校验 |
| 可用 | 军事委托定位 | `thebridge.builtin.azurlane_cn.commission_locator:CommissionLocator.locate`、`thebridge.builtin.azurlane_cn.commission_locator:select_commission` | `azurlane-cn.commission-locator@1`：可派舰队计数、委托行解析、耗油排除与夜间/奖励/最短时长排序 |
| 可用 | 任务领奖定位 | `thebridge.builtin.azurlane_cn.rewards_locator:RewardsLocator.locate` | `azurlane-cn.rewards-locator@1`：每周活跃奖励进度 `current >= target` 判定，避免误点灰置按钮 |
| 可用 | 演习选择 | `thebridge.builtin.azurlane_cn.exercise:select_opponent` | `exercise_locator` 复用的纯函数：按主力+先锋总战力筛不超过上限的最低对手 |
| 可用 | 演习定位 | `thebridge.builtin.azurlane_cn.exercise_locator:ExerciseLocator.locate` | `azurlane-cn.exercise-locator@1`：四卡/详情/剩余次数识别与主动刷新控制 |
| 可用 | 大世界定位 | `thebridge.builtin.azurlane_cn.opsi_locator:OpsiLocator.locate` | `azurlane-cn.opsi-locator@1`：任务行配对、名称排除、单条补领与行计数完成核验 |
| 可用 | 战棋纯决策 | `thebridge.builtin.azurlane_cn.battlefield:select_target` | `event_locator` 复用的纯函数：四邻域 BFS、三态行动范围、`clear_all`/`boss_first` 目标与安全移动前缀 |
| 依赖外部输入 | 地图观察插件 | `thebridge.builtin.azurlane_cn.map_observation:create_plugin`、`thebridge.builtin.azurlane_cn.map_observation:MapObserver`、`thebridge.builtin.azurlane_cn.map_observation:LocalMapObserver.observe`、`thebridge.builtin.azurlane_cn.map_observation:BoardObservation.validate_frame` | `builtin.azurlane-map-input` → `azurlane-cn.map-observer@1`：首次 `observe()` 懒创建会话目录与 Schema，等待外部 JSON 响应 |
| 依赖外部输入 | 活动关卡定位 | `thebridge.builtin.azurlane_cn.event_locator:EventLocator.locate` | `azurlane-cn.event-locator@1`：结合同帧 OCR 与 `MapObserver`，驱动道中/Boss 切队、分段移动、接战与通关判定 |
| 可用 | 剧情节点视觉 | `thebridge.builtin.azurlane_cn.story_nodes:find_story_nodes`、`thebridge.builtin.azurlane_cn.story_nodes:read_story_progress` | `story_locator` 复用的节点金/白图标与锁定识别，及 2x 局部放大进度 OCR |
| 可用 | 剧情全量定位 | `thebridge.builtin.azurlane_cn.story_locator:StoryLocator.locate` | `azurlane-cn.story-locator@1`：剧情列表防抖扫描、边界双向拖动与进度递增核验 |

## 当前主链

```text
thebridge run TASK.yaml [--params PARAMS.json] [--config CONFIG.json]
  → thebridge.execution:run_task
  → TaskSpec + 合并参数 → PluginHost.start（5 个默认插件）
  → LocatorFactory.create(task_params, host.services)
  → thebridge_core.runner:StateRunner.run
  → DeviceService.screenshot
  → LocatorService.locate
  → DeviceService.tap / swipe / back，或 observe（无设备输入）
  → 下一帧状态确认
  → EventBus
  → CLI 事件/原图轨迹（thebridge serve 提供只读 REST/SSE 与 Web UI）
```
