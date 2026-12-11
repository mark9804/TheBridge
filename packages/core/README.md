# TheBridge Core

TheBridge Core 是 TheBridge 的可复用运行时，只提供无产品依赖的核心契约与执行机制：

- `contracts`：原始像素坐标与帧数据结构（`Point`/`Rect`/`Frame`/`Match`），以及 `DeviceService`、`LocatorService`、`LocatorFactory` 协议。
- `dsl`：严格任务状态图 DSL（含 `TaskSpec.locator`、标识符与服务名格式约束及静态图可达性校验）。
- `plugins`：`PluginHost` 发现、依赖拓扑排序、延迟配置校验、资源预检与失败回滚。
- `runner`：`StateRunner` 帧驱动“截图 -> 识别 -> 操作 -> 下一帧确认”状态循环。
- `events`：有界内存 `EventBus` 与异步订阅队列。
- `artifacts`：`file://` 与固定版本 `modelscope://` 只读资源预检。

设备控制、视觉实现、Web API 和具体游戏任务不属于该包。

项目使用 AGPL-3.0-only，完整文本见本目录 `LICENSE`。
