# V5 短剧画布创作模式 RFC（Canvas Production Mode）

> 规划日期：2026-11-19
> 参照对象：LibTV（LiblibAI）、RunningHub 无限画布 / RHTV、AI-Canvas-tauri
> 定位：**不推翻 V2.1～V3 领域模型与治理契约**，为短剧制作增加一个空间化操作层
> 状态：设计稿（待评审）
> 说明：本文为新增文档，不改动 `architecture.md` / `feature-list.md` / `feature-specification.md` / `development-plan.md` 的版本号与编号语义。

## 1. 背景与问题诊断

### 1.1 现状：页面流水线

短剧项目当前是**页面流水线**模式：`frontend/src/v2/features/short-drama/DramaProjectShell.vue:16` 的左侧导航固定五段（立项与剧本 P0–P1 → 数字资产包 P2 → 空间与分镜 P3 → 视频制作 P4 → 质检与交付 P5），路由见 `frontend/src/v2/routes.ts:9-20`。

优点是治理完善：稳定键、版本化资产、审批与门禁（`docs/v3-director-rfc.md`）、Manifest 编译后先入平台队列再调度（architecture §1.1）、Task → Resource → Take 自动回写。

缺点在创作体验：

1. **上下文割裂**：一次常见返工循环（看 Take → 改镜头设定 → 重新生成 → 采用）要横跨 3 个页面；角色改一版发型，再回到视频制作页逐个重做镜头。
2. **无空间记忆**：角色/场景/道具/镜头之间的关系只存在于表单字段与列表中，无法"一眼看到整场戏"。
3. **AI 助手绑定单页**：导演会话与 ActionProposal（`backend/app/api/v2/short_drama_director.py:1310-1486`）挂在导演工作台页内，缺少"我选中什么，什么就是上下文"的直觉入口。
4. **单镜头主视角**：`DramaDirectorWorkspace.vue:270-279` 是镜头总览 + 镜头制作双 tab 与镜头轨道，全局批量调度与跨场观察弱。

### 1.2 外部参考要点

- **LibTV（LiblibAI）**：无限画布 + 5 类基础节点（文本/图片/视频/音频/脚本），双击添加、连线传递、打组成工作流、整组执行；20 余项独家功能（角色三视图、主体库、多机位 9/25 宫格、剧情推演 4 宫格、画面推演 ±3/5s、电影级灯光控制、镜头聚焦、宫格切分）；首个"人类 + Agent 双入口"产品——给人无限画布，给 Agent Skills。
- **RunningHub 无限画布 / RHTV**：2026-02-27 上线画布 Beta；Agent 内嵌画布，自然语言驱动"需求分析 → 脚本 → 分镜 → 成片"全程，背靠 ComfyUI 节点生态；覆盖图/视/音/3D/文本五模态。
- **AI-Canvas-tauri**：本地 ComfyUI 与云工作流参数统一到节点浮层，输入徽章标注（正面/负面/共用），批量任务有明确提交边界，混合队列并发上限（≤3），项目隔离。

### 1.3 结论：借"画布之形"，不弃"治理之魂"

本项目与通用生成平台的本质差别在于已有一套**结构化短剧生产方法论**（稳定键台账、审批门禁、版本化资产、Manifest 编译、Take 溯源）。直接克隆 LibTV 式自由画布会破坏这套治理；维持现状又会失去画布的直觉与效率。

因此本设计的核心立场是：

> **画布是投影，台账是事实源（Canvas as Projection, Ledger as Source of Truth）。**
> 画布上的每个节点是既有领域对象的空间呈现与直接操作入口；画布唯一自有数据是布局。叙事、资产、执行的全部语义仍由现有 API 与状态机承载。

## 2. 设计原则

| # | 原则 | 内容 |
|---|---|---|
| P1 | 画布只是投影 | 节点 = 领域对象（以稳定键定位）；画布仅持久化布局（位置/折叠/图层）；刷新 = 重新拉取领域数据再套布局，杜绝双事实源漂移 |
| P2 | 治理不降级 | 门禁（Checkpoint A/B/C）、审批（draft→candidate→approved）、lock_version、平台队列红线在画布全部可见且强制；画布执行入口是既有接口的语法糖，不是旁路 |
| P3 | 连线表达关系，不表达执行 | 与 LibTV 的关键分歧：边是**叙事/资产/产物关系可视化**（场→镜→Take、资产→引用它的镜头），执行单位是"选区/场容器/拍摄清单"，不是任意连线。理由：执行语义必须走 Manifest 编译 + 平台队列（架构 §1.1），自由边执行等于再造一个不受治理的执行引擎 |
| P4 | 选中即上下文 | 画布选区自动成为 AI 会话与批量操作的上下文；人类在画布上操作，Agent 以选区为工作面——双入口共享同一份领域数据 |
| P5 | 语义 LOD，不做无限平铺 | 短剧是强结构对象，画布用**容器嵌套 + 缩放分级**（剧集远景 → 镜头卡中景 → 参数近景）组织，而不是无限散点 |
| P6 | 渐进共存 | 画布模式与页面模式共存，特性开关控制；页面模式继续承担 P0–P5 全流程，画布先做只读镜像，再开放操作 |

## 3. 画布信息架构

### 3.1 范围分层

- **集画布（默认工作面）**：一集一个画布，含该剧集的节拍、场容器、镜头、资产引用、产物与风险。规模 30–60 镜头，性能可控。
- **项目画布（聚合视图）**：全剧集为容器行，可下钻；用于排期、跨集资产复用与进度总览。

### 3.2 节点体系（与领域对象一一映射）

节点键约定 `node_key`（画布布局的定位键，同时是渲染组件的分发键）：

| 画布节点 | node_key | 领域对象 / 数据来源 | 说明 |
|---|---|---|---|
| 剧本节点 | `doc:{story_version_id}` | StoryVersion / Episode.script_text | 文本卡，双击进剧本视图；可"展开为分镜" |
| 节拍节点 | `beat:{BT-key}` | StoryBeat | 显示事件/冲突/情绪强度色条；故事级远景观 |
| 场容器 | `scene:{SC-key}` | LedgerScene / Scene | 折叠容器，头卡显示场景标题、时段、内/外景；内含镜头卡序列 |
| 镜头节点 | `shot:{shot_id}` | Shot | 核心卡：分镜帧缩略 + 意图 + 景别/运镜/时长 + Take 状态徽章 |
| 产物节点 | `take:{take_id}` | Take / Resource | 生成结果卡；同镜头多 Take 可展开并排比较 |
| 资产节点 | `asset:char:{CH-key}` / `asset:charstate:{CH-key-S01}` / `asset:prop:{PR-key}` / `asset:locview:{LOC-key-V01}` | CharacterAnchor/State、PropAnchor、LocationView | 锚点卡，approval 状态徽章；approved 自动注入下游镜头任务 |
| 风格节点 | `style:{STYLE-key}` / `palette:{PAL-key}` | StyleBibleVersion / PaletteVersion | 色卡与风格圣经卡 |
| 导演台节点 | `spatial:{SPL-key}` | SpatialPlanVersion + LocationView | 俯视/机位视图网格（对应 LibTV 多机位宫格），截图回填镜头首帧 |
| 工作流节点 | `workflow:{generation_type_id}` | GenerationTypeConfig / WorkflowVersion | 能力卡：显示输入徽章（正面/负面/共用）与参数摘要；**配置驱动**，不硬编码生成类型（架构 §5.2） |
| 清单节点 | `manifest:{manifest_id}` | GenerationManifestVersion(+Items) | 批次容器：镜头选择 → 编译 → 任务，状态随任务回写 |
| 风险节点 | `risk:{issue_id}` | AuditIssue / DetectedGap / ContinuityFact | 红/黄风险卡，点开处理；解决后归档到风险区侧栏 |

### 3.3 边体系（只表达关系）

| 边 | 含义 | 生成方式 |
|---|---|---|
| 叙事边 | 节拍 → 场 → 镜头顺序 | 由 sort_order / 稳定键自动推导 |
| 资产边 | 资产节点 → 引用它的镜头 | 由 shot.character_ids / prop_ids / location_id 推导 |
| 产物边 | 镜头 → 采用的 Take；镜头 N 尾帧 → 镜头 N+1 首帧（当显式引用时） | 由 Take.is_selected 与首尾帧资源引用推导 |
| 执行边 | 清单节点 → 其包含的镜头 | 由 ManifestItem 推导 |

用户**不手工连线**；手工操作仅有"引用素材到镜头"这类领域语义操作（落到镜头卡的引用字段，边自动重算）。

### 3.4 容器与 LOD

```text
缩放宽度        LOD 呈现
zoom ≤ 0.35    剧集远景：节拍情绪曲线横条 + 场容器标题行（只渲染容器头）
0.35–1.1       镜头中景（默认工作位）：场容器展开，镜头卡缩略图 + 状态徽章
zoom ≥ 1.1     镜头近景：镜头卡全部字段 + 内嵌 Take 对比 + 工作流参数浮层
```

- 小地图常驻；容器默认折叠时只渲染头卡（DOM 数量随 LOD 收敛）。
- 性能预算：单集 60 镜头滚动/缩放 60fps（中端办公本）；视口外低 LOD 节点虚拟化。

### 3.5 门禁轨道（Checkpoint Rail）

画布顶部常驻一条**流程轨道**：按 `DirectorWorkflowRun` 的 step 0–8 与 gate 状态渲染站点（0 导入 → 1 台账 A → 2 改编 → 3 场景台账 → 4 风格 B → 5 锚点 C → 6 拓扑 → 7 Manifest → 8 生产编译）。轨道既是进度显示，也是画布执行前的校验面：Run Set 提交时被 blocker 拦截的站点标红并给出原因（数据来自 `workflow-runs/gates` 与 `checkpoint-b/c` 端点）。

### 3.6 LibTV 独家功能 → 本项目画布落地

| LibTV 功能 | 画布实现 | 复用的既有设施 |
|---|---|---|
| 角色三视图 | 资产节点"宫格生成"：对锚点批量提交多角度生成，产物以 3×3 Take 网格呈现供挑选锁定 | CharacterAnchorVersion + 生成类型配置 + Take |
| 主体库（角色一致性） | 资产区 + approved 锚点自动参与下游镜头 prompt 编译，锁定项不再逐镜选择 | 锚点审批 + 提示词编译器 |
| 剧情推演 4 宫格 | 节拍节点"推演分支"：同一 beat 生成 4 个走向分镜候选，选中的候选物化为场次/镜头 | StoryBeat + StoryboardCandidate |
| 画面推演 ±3/5s | 镜头节点首尾帧推演产物对（前一秒/后一秒分镜帧） | first/last_frame_resource_id + 图像工作流 |
| 多机位 9/25 宫格 | 导演台节点：SpatialPlanVersion 视图网格，选中的机位截图一键回填镜头首帧 | spatial-plans / location-views API |
| 电影级灯光 / 镜头聚焦 | 镜头卡"导演预设" chips（光位、景别、聚焦组合）写入镜头字段与提示词模板 | shot_size / camera_* 字段 + 提示词库 |
| 9/25 宫格切分 | 分镜候选网格：一次生成 9 版构图供挑选 | StoryboardCandidate |
| 打组 → 工作流 → 整组执行 | 场容器 → 整场编译为 Manifest；镜头多选 → Run Set 批量执行 | manifests compile-preview / create-tasks |

## 4. 核心交互旅程

### 4.1 首次进入：从剧本到画布

1. 用户从项目导航切到"画布"（或首次进入引导）。
2. 系统调 `GET /canvas-data` 一次性聚合剧集领域数据，按稳定键摆放初始布局（自动布局策略：左→右时间轴，场容器纵列，资产区顶部固定行，风险区右栏）。
3. 已有数据的项目直接看到"整场戏"；空项目在画布中央给出起点卡（导入文档 / 一句话创意），对应既有导入端点。

### 4.2 选区执行（Run Set）

1. 框选/多选镜头卡（或点场容器的"整场制作"）。
2. 画底弹出演算条：**预估量**（图片/视频/音频张数与耗时，调用既有估算）、**门禁校验结果**、可切换质量档位与工作流（配置驱动下拉）。
3. 确认 → 走既有 `compile-preview` → 展示每镜头解析后的提示词/参数差异 → `create-tasks`（带 `idempotency_key`）→ 任务入平台队列。
4. WS 推送任务状态；完成产物在新位置弹出对应的 Take 产物节点并连线到所属镜头。并发遵循平台队列，画布不做自己的并发池。

### 4.3 返工循环（画布内闭环）

- 镜头卡展开多 Take 并排 → 点选采用（既有 Take 审批接口）→ 未采用的保持候选可溯源。
- "只改一个变量重做"：卡上快捷键（换表情 / 换运镜 / 换时长），在编译差异预览里只展示变化量。
- 风险节点（如"第 3 场主角服装与第 5 场冲突"）点开 → 定位受影响镜头（反向资产边高亮）→ 批量选中 → 回到 4.2 重做。**全程不离开画布。**

### 4.4 资产锁定与批量变体

资产区：角色锚点卡 → 三视图宫格生成（4.2 同一执行通道）→ 挑选锁定（审批接口）→ 生成服装/状态变体（Checkpoint C 校验"每角色批准一个锚点后才准变体"）。

### 4.5 质检与交付视图

画布右上角切换"交付视图"：风险节点聚合、各集镜头采用率、缺失声音/字幕清单、Manifest 状态汇总——对应 P5 质检页的数据，只是换空间布局呈现。

## 5. Agent 双入口

复用既有设施，不另起炉灶：

- **上下文注入**：画布选区 → `POST /context-snapshot`（已存在）的参数即来自选区；镜头/资产/清单的稳定键集合作为 Agent 会话上下文。
- **对话与提案**：复用 `DirectorConversation` + `DirectorActionProposal`（`short_drama_director.py:1310,1438-1486`）。Agent 提案在画布上以**幽灵节点**呈现（半透明 + diff 摘要），用户点"应用"才落为真实对象——延续 V3"AI 只出候选、人工审批"的契约。
- **布局类操作**：Agent 可提案布局调整（分组摆放/重排场序），作为新 proposal 类型存 payload，应用 = 前端执行布局变更并保存 board。
- **与 V4 Iris 的关系**：Iris 的 Plan Run 可将画布工具（`canvas.get_selection`、`canvas.update_layout`、`canvas.run_set` 等）纳入工具契约；画布为 Iris 提供空间化执行面板。新增工作流跑批一律复用既有编译与队列，Agent 没有直连 ComfyUI 的通道。

## 6. 数据模型与 API 变更

### 6.1 新表（迁移 `0040_drama_canvas_boards.py`）

```python
class DramaCanvasBoard(Base, TimestampMixin):
    __tablename__ = "drama_canvas_boards"
    __table_args__ = (
        UniqueConstraint("project_id", "episode_id", "scope", name="uq_canvas_board_scope"),
        Index("ix_canvas_boards_project", "project_id"),
    )
    id: int 主键
    owner_id: int FK users.id          # 沿用归属测试约定
    project_id: int FK short_drama_projects.id CASCADE
    episode_id: Optional[int] FK drama_episodes.id SET NULL   # scope=project 时为空
    scope: str                          # 'episode' | 'project'
    layout: JSON                        # {nodes: {node_key: {x,y,w,h,layer,z,collapsed,pin}}, viewport:{x,y,zoom}, options:{}}
    revision: int = 1                   # 自动保存版本号
    lock_version: int = 1               # 乐观锁，沿用全局约定
    deleted_at: Optional[datetime]
```

**注意**：`layout.nodes` 的键是 `node_key` 字符串，不含领域数据。领域对象删除后残留的键由加载时对账清理（tombstone 列表返回给前端提示）。

### 6.2 新端点（读投影 + 布局两个关注点）

```text
GET  /api/v2/short-drama/projects/{pid}/canvas-boards?scope=&episode_id=
PUT  /api/v2/short-drama/projects/{pid}/canvas-boards/{board_id}      # layout/viewport + lock_version 自动保存
GET  /api/v2/short-drama/projects/{pid}/canvas-data?scope=episode&episode_id=
```

`canvas-data` 由新的只读投影服务 `backend/app/services/canvas_projection_service.py` 聚合返回（避免前端 N+1 拉取）：

```json
{ "project": {}, "episode": {}, "brief": {}, "workflow_run": {}, "gates": {},
  "episodes": [], "style_bibles": [], "anchors": {"characters": [], "props": [], "location_views": []},
  "scenes": [{"scene": {}, "beats": [], "shots": [{"shot": {}, "takes": [], "candidates": []}]}],
  "manifest_items": [], "risks": {"issues": [], "gaps": []},
  "thumbs": {"resource_id": "/url"} }
```

### 6.3 不新增执行端点

Run Set / 整场编译 / 资产宫格生成全部复用既有端点（`manifests/{id}/compile-preview`、`manifests/{id}/create-tasks`、production 的 `compile`/`createProductionTasks`）。若后续发现需要原子化的"选区执行"事务，再评估新增 `run-sets` 端点，不在本期。

### 6.4 WS 事件

沿既有 ws 基础设施，新增 `short_drama.canvas` 频道：`take.created`、`task.state`、`audit.issue`、`proposal.created`。实现前必须满足 v3-implementation-plan §1.2 的"WebSocket 先完成用户/项目隔离"前提。

## 7. 前端架构

### 7.1 技术选型

引入 **`@vue-flow/core`**（Vue 3 原生、MIT、节点-连线画布模型与需求完全匹配：缩放/平移/小地图/自定义节点/受控边）。

- 否决自研 Canvas/SVG：小地图、框选、缩放、连线命中测试重复造轮子，收益低。
- 否决 konva/pixi：像素画布模型适合自由绘制，不适合"对象卡片 + 语义边"；HTML 节点可复用现有卡片组件与样式体系。
- 体积代价约 +150KB gz，可按路由懒加载，开关关闭时零加载。

### 7.2 文件清单（新增）

```text
frontend/src/v2/features/short-drama/canvas/
├── DramaCanvasView.vue            # 画布主视图（对应路由 episodes/:id/canvas）
├── canvasStore.ts                 # Pinia store：layout/selection/LoD/自动保存
├── useCanvasProjection.ts         # canvas-data 拉取与 node_key 映射
├── useRunSet.ts                   # 选区执行编排（估算→预览→提交）
├── nodes/                         # 节点卡组件（复用现有卡片样式）
│   ├── ShotNode.vue / TakeNode.vue / AssetNode.vue / SceneGroupNode.vue
│   ├── BeatNode.vue / StyleNode.vue / SpatialNode.vue / ManifestNode.vue / RiskNode.vue / WorkflowNode.vue
├── CheckpointRail.vue             # 门禁轨道
├── RunSetBar.vue                  # 执行演算条
└── ProposalGhost.vue              # Agent 提案幽灵节点
backend/app/api/v2/short_drama_canvas.py    # boards CRUD + canvas-data
backend/app/services/canvas_projection_service.py
backend/app/models/canvas_board.py → 并入 app/models/short_drama.py 或独立模块
```

路由挂载：`DramaProjectShell` 导航增加"画布"项（`frontend/src/v2/features/short-drama/DramaProjectShell.vue:16` 的 navItems），或在 shell 顶部提供"页面/画布"模式切换。

### 7.3 特性开关与兼容

- 后端 `COMFY_CONSOLE_V5_CANVAS_ENABLED`（默认 false），前端 `VITE_V5_CANVAS_ENABLED`——沿用 V3 双开关模式（v3-director-rfc §1）。
- 关闭时：无路由、无菜单、无 bundle 引入；现有页面模式回归全绿。
- 移动端：画布仅桌面端编辑；`max-width:700px` 时退化为只读概览（继续用既有移动审核面板，符合产品规划 §2.6"桌面生产、移动审核"）。

## 8. 实施计划（卡片化，一卡一提交）

| 卡 | 内容 | 依赖 | 验收要点 |
|---|---|---|---|
| VC-01 | 画布底座：引入 @vue-flow/core；shell 加导航入口与双开关；空画布 + 小地图 + 缩放 | — | build/typecheck 绿；开关关闭零影响 |
| VC-02 | 只读投影：迁移 0040 + boards CRUD + canvas-data 聚合端点；集画布渲染全部节点/关系边 | VC-01 | 打开既有项目，节点与领域对象一一对应；无布局时自动布局可用 |
| VC-03 | 布局持久化：拖动/缩放/折叠自动保存（debounce 800ms），lock_version 冲突合并，tombstone 清理 | VC-02 | 刷新/重进恢复视口与布局；并发保存不丢节点 |
| VC-04 | 卡片操作桥：镜头编辑、Take 采用、资产生成/审批、风格批准等内联走既有 API | VC-02 | 页面模式与画布双向数据一致；审批状态徽章即时更新 |
| VC-05 | Run Set 选区执行：多选→估算→门禁校验→编译预览→create-tasks→WS Take 落点 | VC-04 | 场容器整场执行成功；被 blocker 拦截时轨道站点标红 |
| VC-06 | Agent 接入：选区上下文 → 导演会话；ActionProposal 幽灵节点应用/忽略 | VC-05 | 提案应用产生真实领域对象；忽略不留痕 |
| VC-07 | 质检视图：风险节点 + audit-runs / detected-gaps / ContinuityFact 呈现与处理 | VC-04 | 风险定位可反向高亮受影响镜头 |
| VC-08 | 项目画布聚合：全剧集容器、下钻、跨集资产复用视图 | VC-03 | 项目/集两级画布切换保持布局 |
| VC-09 | 创作宫格：三视图/剧情推演/画面推演/机位宫格（§3.6 前四行） | VC-05 | 每种宫格产物可选定并物化为领域对象 |
| VC-10 | 验收与回归：V2.1/V3 页面回归 + 画布验收清单 + 文档更新 | 全部 | §10 全部指标达成 |

## 9. 风险与对策

| 风险 | 对策 |
|---|---|
| 双事实源漂移（画布存了一份领域数据） | 画布只存布局；领域数据每次从 canvas-data 拉取；node_key 全部指向稳定键或对象 id |
| 大画布性能 | 集作用域 + LOD 虚拟化 + 容器折叠；缩略图懒加载 |
| 治理被"画布直觉"绕过（用户想直接连线执行） | 执行仅由选区/容器/清单触发；工作流节点卡明确标注"能力配置，不直接运行"；连线均为只读关系 |
| 画布沦为第二套 UI 的维护负担 | 节点卡尽量复用既有组件与样式变量；画布视图不写业务逻辑，只调用现有 API 层 |
| 用户学习成本 | 默认页面模式；画布入口带 LibTV 式新手引导；两种模式随时切换 |
| 并发协同冲突 | board lock_version + 按节点合并；本项目当前单 owner 假设成立 |

## 10. 验收标准

1. 典型返工循环（看 Take → 改镜头 → 重生成 → 采用）全程在画布完成，主操作 ≤ 4 次，不切换页面模式。
2. 镜头多选到任务入队 ≤ 2 次主操作；常规参数自动填充率 ≥ 90%（对齐产品规划 §13.1）。
3. 刷新/重进画布，视口、布局与选中态完整恢复。
4. 单集 60 镜头画布滚动/缩放 60fps（中端办公本）。
5. 画布产生的任务 100% 经 Manifest 编译与平台队列（审计抽查可溯源到 manifest/task-link）。
6. 关闭特性开关后后端路由、前端菜单与 bundle 均不可见；页面模式回归全绿。
7. Agent 提案应用后对象可溯源 proposal_id；拒绝的提案不影响画布状态。

## 11. 参考链接

- LibTV 发布与玩法：[量子位报道](https://zhuanlan.zhihu.com/p/2018380826870567607)、[品玩](https://www.pingwest.com/a/312307)、[极客公园](https://w.geekpark.net/news/361466)、[卡兹克实测](https://cloud.tencent.cn/developer/article/2649453)、[LibTV 全攻略（五大节点）](https://gitcode.csdn.net/69e6d3ac54b52172bc6b1fe7.html)
- RunningHub 无限画布 / RHTV：[百度百科词条](https://baike.baidu.com/item/RunningHub/67615455)、[RHTV 介绍（CAICT）](https://aihub.caict.ac.cn/daily_papers/hyUn77rj87R4)
- 同类开源实现：[AI-Canvas-tauri v0.10.23](https://github.com/Tenney95/AI-Canvas-tauri/releases/tag/v0.10.23)、[infinite-canvas 功能文档](https://raw.githubusercontent.com/tigerowo/infinite-canvas/main/docs/overview/features.md)
- 平台对比：[短剧画布工具怎么选](https://juejin.cn/post/7708962204872474665)

## 12. 修订 V2（2026-11-19）：直达画布 · 画布资产标记 · 直创视频

依据用户反馈：进入单集制作直接进入全屏画布、不再需要左侧菜单；画布内生成或导入的资产可标记为角色/场景/道具等类型；然后直接在画布上创建视频。本节为 RFC 的增量修订，与 §1–§11 冲突处以本节为准。

### 12.1 变更点

| # | 变更 | 内容 | 影响 |
|---|---|---|---|
| R2-1 | 单集直达画布（全屏外壳） | 进入"单集制作"直接打开全屏画布：取消左侧 P0–P5 侧栏，顶层仅保留 40px 顶栏（面包屑 + 集切换 + 视图切换 + 保存状态 + 页面模式入口），CheckpointRail 移交为顶栏下方主管道；页面流水线保留为"页面模式"高级入口（画布内随时切换），维持 P6 渐进共存 | 新增 CanvasShell（全屏 grid：40px 顶栏 / 轨道 / 画布），DramaProjectShell 仅服务页面模式；VC-01 交付物由"导航入口"改为 CanvasShell |
| R2-2 | 画布资产源与类型标记 | 画布"资产源"入口三种来源：(a) 素材库选资源、(b) 能力卡直接生成图片、(c) 本地上传。产物先落 **未分类资产 staging 节点**（灰色 draft，`unclassified`），点"标记类型"→ 角色（建 V3CharacterAnchorVersion candidate）/ 场景（V3LocationViewVersion candidate）/ 道具（V3PropAnchorVersion candidate）/ 风格（StyleBible/Palette）→ 转正进锚点审批流；转正后自动推导资产边连到引用镜头。未分类资产允许滞留画布（灰色节点、不参与编译、不阻塞他人） | 锚点数据模型零改动：标记 = 按既有 v3 anchor 创建端点建 candidate + provenance 记录 `canvas:{resource_id}`；新增语法糖端点 `POST /canvas/assets/classify`（内部转发既有端点）；staging 对象持久为 ProjectResourceLink + `canvas_state=unclassified` |
| R2-3 | 画布直接创建视频 | 镜头卡/选区/新建镜头卡上直接"创建视频"：画面描述（或首帧来源选已标记资产）→ 选工作流（配置驱动）→ 复用 Run Set 同一通道（轻量门禁校验 → compile-preview → create-tasks → 平台队列）；新增 Shot 允许 `status=sketch`（画布草稿镜头），允许最少字段起拍（至少一个角色资产或首帧来源），其它缺口自动生成 risk 节点，卡片提供"一键入台账"补录 StoryVersion | 执行红线不变：100% 走 Manifest 编译 + 平台队列；`sketch` 状态为新增枚举值，编译器对 sketch 镜头注入"未入台账"提示而非拒绝 |

### 12.2 交互旅程修订

- §4.1"首次进入"改写为：项目 → 单集制作 → **直接全屏画布**；空画布中央起点卡给出三步：① 导入/生成资产 → ② 标记类型（角色/场景/道具）→ ③ 选资产 + 镜头 → 创建视频。
- 新增 §4.6 资产标记旅程：资产源 → staging 灰节点 → 标记类型 popover（类型卡 + 最小字段）→ 转正 + 自动连线。
- §4.2 Run Set 补充：单镜头卡"创建视频"按钮 = Run Set 的 n=1 快捷路径，校验/预览/入队交互完全一致。

### 12.3 实施卡增补

| 卡 | 内容 | 依赖 | 验收要点 |
|---|---|---|---|
| VC-11 | CanvasShell 全屏外壳：单集制作直达画布、40px 顶栏 + 轨道 + 页面模式切换；隐藏侧栏 | VC-01 | 单集入口 0 次多余点击直达画布；页面模式仍可一键回退 |
| VC-12 | 资产源与类型标记：素材库选图/上传/能力卡生成 → staging 未分类节点 → 标记角色/场景/道具（建锚点 candidate → 审批）→ 转正自动连线 | VC-02 | 标记后画布节点与锚点台账一致；provenance 含 canvas 来源；未分类资产不参与编译 |
| VC-13 | 直创视频快路径：空/草稿镜头卡 + 资产选填 → 轻量门禁 → compile-preview → create-tasks；缺口自动 risk 节点；sketch 镜头一键入台账 | VC-05 | 单镜头创建视频 ≤ 2 次主操作；任务可溯源 manifest/task-link |

### 12.4 验收标准增补

8. 全屏画布内完成"导入资产 → 标记为角色 → 参与镜头 → 创建视频"全流程，全程不离开画布、不打开页面模式。
9. 未分类资产允许滞留画布（灰色节点、不参与编译）；标记转正后 100% 走锚点审批契约（candidate → approved）。

## 13. 修订 V3（2026-11-19）：自由画布模式（Freestyle Canvas）——全面取代约束设计

依据用户决策：**摒弃原有的门禁、锚点等一切创作约束，画布是完全自由、无预定义的创作模式**。本节为最高优先级修订：与 §1–§12 冲突处以本节为准，被取代内容的具体清单见 §13.3。

### 13.1 模式重定义

| 维度 | 原 V1/V2 设计 | 自由画布 V3 |
|---|---|---|
| 画布地位 | 台账的投影，台账是事实源 | **第一事实源**：节点、连线、参数与产物在画布上自洽存在，不投影任何领域对象 |
| 节点 | 12 类预定义 node_key 映射领域对象 | **无预定义节点类型**。仅三种基础形态：**内容节点**（图/视频/音频/文本，来自上传/素材库/生成产物）、**生成节点**（绑定一个平台工作流配置 + 连线输入 + 提示词参数）、**便签节点**（可选文本笔记）。节点对"角色/场景/剧情/门禁"等语义零假设 |
| 边 | 只读关系边（自动推导） | **用户自由连线** = 数据流：内容 → 生成节点输入 → 产物节点 → 继续再生成；可随意增删改，无校验 |
| 门禁 | CheckpointRail 9 站 + Run Set 门禁校验 | **全部移除**。无轨道、无站、无 gate 状态、无审批步骤 |
| 资产标记 | 锚点 candidate→approved 审批状态机 | 降级为**可选自由标签**：任意节点可打一个或多个标签（"角色/场景/道具"或任意自定义词），标签仅用于组织/筛选/检索，无状态、不阻断、不参与任何校验 |
| 执行 | Manifest compile-preview + create-tasks + 门禁校验 | 生成节点 **Run** 即执行：取连线上游 + 参数 → 提交平台任务入平台队列 → 产物回写为内容节点并自动连线。编译预览不再是强制步骤（可按工作流配置选择展示）；耗时/数量估算仅作非阻断提示 |

保留的**基础设施**（属于执行调度契约，不是创作约束）：任务 100% 先入平台队列统一调度（不直连 ComfyUI 节点队列，架构 §1.1）、素材库资源、WS 状态回写、小地图/缩放/框选/多选、移动端只读。

**生成节点工作流来源（m00352/m00431 约束）：仅系统内配置的本地工作流**。生成节点的 `workflow_version_id` 只能取自平台工作流库（`Workflow` / `WorkflowVersion`，backend/app/models/production.py:65/:84），工作流选择器**仅列出系统内配置的全部本地工作流**——既包括管理员在系统工作流库（工作流页）注册/导入的工作流，也包括创作过程中保存进库的工作流（`GET /api/v1/workflows` 全量可见，v1 CRUD backend/app/api/v1/workflows.py 提供注册、版本、测试运行全套管理，v2 gallery.py:65 / director_workspace.py:36 提供只读列举）；**不接入任何外部 API 生成模型**（seedance / qwen / minimax 等云服务模型名不得出现在画布执行链路）。即：画布执行 100% 走本机 ComfyUI 的 WorkflowVersion，范围 = 系统配置的整个工作流库，不设额外白名单。生成类型仍为配置驱动（`GenerationType` + `GenerationTypeConfigVersion`），不硬编码。

### 13.2 自由画布数据模型（替换 §6）

新迁移 `0040_free_canvas_boards.py`（替代 §6.1 的 DramaCanvasBoard 方案）：

```python
class FreeCanvasBoard(Base, TimestampMixin):        # project_id + 命名画布；一集/一剧/任意用途皆可建
    __tablename__ = "free_canvas_boards"
    # id, project_id, episode_id(可空), title, viewport(json), lock_version

class FreeCanvasNode(Base, TimestampMixin):
    __tablename__ = "free_canvas_nodes"
    # kind: content | generator | note
    # content:   resource_id, source(uploads|library|run_output), label_ids[]
    # generator: generation_type_id, workflow_version_id, params(json), prompt, source_refs(from连线)
    # note:      text
    # payload 全部为自由 JSON，后端不做领域校验、无领域外键

class FreeCanvasEdge(Base, TimestampMixin):          # 用户连线：from→to 即数据流
    __tablename__ = "free_canvas_edges"
    # board_id, from_node_id, from_port, to_node_id, to_port

class FreeCanvasLabel(Base, TimestampMixin):         # 项目级自由标签，用户可建任意名
    __tablename__ = "free_canvas_labels"
    # project_id, name, color
```

- 执行端点：`POST /free-canvas/{board_id}/run`（生成节点 id 列表）→ 逐节点读取连线输入组装请求 → 平台队列建任务（记录 canvas node 关联）→ WS 回写 → 完成产物写回新 content 节点（source=run_output）并自动连输出边。批量 Run = 框选多节点。
- 端点族：boards / nodes / edges / labels CRUD + run。**无** gates、无审批、无 compile-preview 依赖、无领域投影端点。
- 前端组件（沿用 §7.1 的 @vue-flow/core 与 §7.3 双开关）：`FreeCanvasView.vue` / `ContentNode.vue` / `GeneratorNode.vue` / `NoteNode.vue` / `LabelPopover.vue` / `RunBar.vue`，目录 `frontend/src/v2/features/canvas-free/`。

### 13.3 与既有章节的取代关系

| 原内容 | 状态 |
|---|---|
| §2 P1 投影 / P2 治理不降级 / P3 边只表达关系 | 作废（P3 反转为"连线即数据流与执行拓扑"） |
| §2 P4 选中即上下文 | 弱化为"选中即 Run 输入"；Agent 上下文后续独立评估，不绑定治理元素 |
| §3.2 节点体系 / §3.3 边体系 / §3.4 容器与 LOD / §3.5 门禁轨道 / §3.6 宫格 | 作废（无预定义节点与容器；缩放分级降级为普通视图体验） |
| §4 全部旅程（含 Run Set 门禁、返工循环、锚点措辞） | 作废，由 §13.4 取代 |
| §6 数据模型与端点 | 作废，由 §13.2 取代 |
| §12 R2-1 全屏外壳 | 延续（顶栏照 §13.4 精简）；R2-2 锚点转正 / R2-3 门禁快路径作废 |
| §7 前端架构 / §10 验收 6 / 移动端只读 | 载体延续，内容按本节重命名与简化 |
| §8 VC-01~VC-13 | 作废，由 §13.5 取代 |
| 页面模式（P0–P5 流水线） | 与画布解耦继续存在；本 RFC 不再对其做任何约束或复用声明 |

### 13.4 核心旅程

1. 进入单集/项目 → **全屏自由画布**。顶栏仅：`‹ 项目`面包屑、画布切换下拉、保存状态。无轨道、无模式切换装饰。
2. 空画布中央起点卡：`＋ 上传图片` / `▤ 素材库选择` / `✦ 新建生成节点` / `☐ 便签` / `▶ 空白画布直接开始`。
3. 任意节点可选打**自由标签**（如"角色·灰灰""地窖"）——纯组织用途，随建随删。
4. 连线：内容节点端口 → 生成节点输入口；生成节点选工作流（**仅系统配置的本地工作流库 WorkflowVersion**，含创作中保存入库的全部工作流，配置驱动）→ 填提示词 → **Run**。
5. 产物自动落为新内容节点（输出边指回生成节点），可继续连线到下一个生成节点、改参数再 Run——无限迭代，无需任何审批。
6. 框选多个生成节点 → 底部浮条 `▶ Run (n)` 批量执行，全部入平台队列，WS 逐个回写进度。
7. 唯一的"阻断"只发生在 Run 一瞬：上游为空/必填参数缺失时 Run 按钮置灰并标注原因；保存、连线、打标签、删节点永远不受限。

### 13.5 实施卡（自由画布）

| 卡 | 内容 | 验收要点 |
|---|---|---|
| VC-F1 | 自由画布底座：FreeCanvasBoard/Node/Edge/Label + 全屏视图（上传/素材库选择/便签/自由连线/小地图/debounce 自动保存） | 空画布→上传→连线→删除全程无任何门禁/审批元素与新约束弹窗 |
| VC-F2 | 生成节点与 Run：工作流仅从系统配置的本地库（Workflow / WorkflowVersion 全量，含创作生成的）配置驱动选择、读取连线上游作为输入、平台队列建任务、WS 回写、产物落节点并自动连线 | 内容→生成→产物闭环 ≤ 3 次主操作；任务 100% 可溯源平台队列与 canvas node 关联；选择器列表 0 个外部 API 模型 |
| VC-F3 | 批量与组织：框选多生成节点批量 Run；自由标签（新建/打标/按标签筛选与框选） | 批量 n 节点一次入队；标签可自定义、删除不破坏数据 |

### 13.6 验收标准（替换 §10）

1. 空画布 → 上传/选图 →（可选）打标签 → 连线生成节点 → Run → 产物节点落画布 → 再连线再生成：全程 0 次审批/门禁交互。
2. 画布 UI 不存在任何 gate/审批/领域状态机元素；标签可自定义、可留空、不阻断任何操作。
3. 所有生成任务 100% 入平台队列，并可从任务日志溯源到 canvas node。
4. 刷新/重进画布，节点、连线、标签、视口完整恢复。
5. 100 内容节点 + 20 生成节点的画布拖动/缩放 60fps（中端办公本）。

## 14. 开发计划（自由画布 VC-F 系列 · 一卡一提交）

> 范围 = §13 自由画布（当前唯一生效方案）。VC-01~VC-13 已作废不再排期。约定：每卡含迁移/代码/测试/验收命令四件套；后端命令 `cd backend && pytest`，前端命令 `cd frontend && npm run typecheck && npm run build`；提交格式 `feat(v5-canvas): VC-FX 描述` / `test(v5-canvas): ...`。

### 14.0 依赖盘点（已核对代码）

| 依赖 | 现状 | 结论 |
|---|---|---|
| `@vue-flow/core` | frontend/package.json 未安装（naive-ui/pinia/vue-router 已有） | VC-F1 首步 `pnpm add @vue-flow/core`（版本锁定 ^1.x） |
| alembic head | `0039_assistant_skeleton.py`（最新） | 新迁移从 **0040** 起编号 |
| 平台队列执行链 | `app/services/batch_service.py:41 create_batch` / `:124 submit_batch`（含 `_resolve_workflow_version` + `workflow_service.validate_task_params` workflow_service.py:94） | 自由画布 Run **不新造执行器**，复用 batch/task 全链；产物落节点需在任务完成事件上挂 canvas 回写钩子 |
| WS 回写 | `app/ws/gateway.py:78 _on_task_event` 已广播 `task.*` 到 owner；`send_to_project`（:63）带 project 校验 | 画布节点进度直接复用 `task.*` 事件（前端按 task↔node 映射点亮节点）；无需新事件类型 |
| 工作流列举 | `app/short_drama/director_workspace_service.py:551 workflow_list`（项目维度、配置驱动）；`app/api/v2/gallery.py:65`（admin）；`app/api/v1/workflows.py:107 GET ""`（owner 全量） | 画布选择器数据源 = v1 全量列表（owner_id in (None, user)）∪ 项目已用版本；**过滤 status=active** |
| 资源上传/列举 | `app/services/resource_service.py:302 upload_resource`（v1 resources.py:39 入口）；缩略图/元数据齐备 | 画布拖拽上传直接调 v1 upload；content 节点存 resource_id |
| 短剧路由注册 | `app/main.py:125-126` v2 drama 两条 router | 新 router `app/api/v2/free_canvas.py` 挂 main.py 同段（prefix `/api/v2`） |

### 14.1 卡片拆解与排期

| 卡 | 内容 | 依赖 | 规模 | 验收命令/标准 |
|---|---|---|---|---|
| **VC-F0** 迁移与模型 | `0040_free_canvas_boards.py`：FreeCanvasBoard / FreeCanvasNode / FreeCanvasEdge / FreeCanvasLabel 四表（§13.2 字段；node.kind CheckConstraint；payload JSON）；schemas + models 注册 | — | S | `alembic upgrade head` 干净升降级；`pytest backend/tests/test_free_canvas_models.py` |
| **VC-F1a** 画布底座（后端） | `app/api/v2/free_canvas.py`：boards CRUD（项目鉴权 owner 校验）+ nodes/edges/labels 批量端点（`PUT nodes/batch` 增改删一次提交，乐观锁 lock_version）；注册 main.py；feature 开关 `COMFY_CONSOLE_V5_CANVAS_ENABLED`（config.py，默认关，关闭时路由 404） | VC-F0 | M | pytest：CRUD + 批量 + 开关关闭 404；并发保存 lock_version 冲突合并 |
| **VC-F1b** 画布底座（前端） | `pnpm add @vue-flow/core`；`frontend/src/v2/features/canvas-free/`：FreeCanvasView.vue（全屏 shell、顶栏面包屑/画布切换/保存态）+ ContentNode/NoteNode + 自由连线 + 小地图 + 框选 + debounce 800ms 自动保存 + 起点卡 5 入口 + LabelPopover；路由 `/projects/:id/canvas`（router 守卫挂开关 `VITE_V5_CANVAS_ENABLED`，默认关） | VC-F1a | L | typecheck/build 绿；空画布→上传(v1 upload)→连线→删除→刷新恢复全流程 0 阻断；开关关闭时路由不存在、零影响 |
| **VC-F2a** Run 通道（后端） | `POST /free-canvas/{board_id}/run`：读生成节点+连线上游 → 组 BatchCreateIn（每生成节点=一行 BatchRowIn）→ `batch_service.create_batch + submit_batch`；Task.params 增 `__canvas_ref={board_id,node_id}`（溯源）；订阅任务完成事件：产物 resource 落新 content 节点（source=run_output，自动连 from 生成节点边）；入队前仅做两校验：工作流版本存在且 active、连线输入资源存在，失败该节点 error 返回不入队（其余节点照常） | VC-F1a | M | pytest：单节点/批量 Run 全入平台队列；溯源字段可查；上游缺失仅该节点阻塞；产物回写落节点 |
| **VC-F2b** 生成节点（前端） | GeneratorNode.vue：工作流选择器（数据源 v1 `/api/v1/workflows` + 项目维度 `director_workspace_service.workflow_list` 合并，只列 status=active 与 owner 范围内；**0 外部 API 模型**）+ param_schema 渲染参数表单 + 提示词框 + Run 按钮（未选工作流/输入为空置灰标原因）+ 运行态（task.* WS 进度条→完成落产物）；RunBar.vue 框选浮条 `▶ Run (n)` | VC-F1b, VC-F2a | L | 内容→生成→产物闭环 ≤3 次主操作；运行中节点实时进度；产物节点自动出现并保持连线 |
| **VC-F3** 批量与组织增强 | 框选批量 Run 已在 F2b；本卡补：自由标签筛选面板（按标签高亮/框选节点）、标签批量打标、画布切换下拉（项目内多 board）、只读移动端适配（viewport 缩放仅浏览） | VC-F2b | M | 批量 n 节点一次入队；标签删除不破坏节点；移动端可浏览不可编辑 |

关键路径：**VC-F0 → VC-F1a → (VC-F1b ∥ VC-F2a) → VC-F2b → VC-F3**，串行总规模 S+M+L+M+L+M ≈ 6 卡、预计 5–7 个工作日（单人）。

### 14.2 里程碑与演示点

| 里程碑 | 内容 | 可演示 |
|---|---|---|
| M1（F0+F1a+F1b 后） | 空画布可上传/连线/便签/标签，自动保存 | 图 1 版式（无 Run） |
| M2（F2a+F2b 后） | 选工作流 → Run → 队列 → WS 进度 → 产物落节点，再迭代 | 图 2/图 3 全旅程 |
| M3（F3 后） | 批量 Run + 标签筛选 + 多画布切换 | §13.6 全验收 |

### 14.3 风险与对策

| 风险 | 概率 | 对策 |
|---|---|---|
| @vue-flow/core 版本与 Vue 3.5 兼容问题 | 低 | F1b 首日锁定 ^1.x 并跑 build；不引 d3-zoom 等额外依赖 |
| Run 组装参数与 WorkflowVersion.param_schema 校验冲突 | 中 | 直接复用 `validate_task_params`（workflow_service.py:94）；错误文案原样置灰展示，不做二次转译 |
| 任务完成回调找不到 canvas node（画布已删/节点已删） | 中 | 回写前判 node 存在；不存在则产物只落素材库并在 WS 提示，不报错 |
| 批量上传/大批节点自动保存频率过高 | 低 | debounce 800ms + 批量端点合并提交；payload 压缩仅存必要字段 |
| 用户把 seedance 等外部模型想进画布（范围误解） | 低 | 选择器数据源仅本地 Workflow 表；选择器标题固定"仅系统工作流库"；VC-F2 验收含 0 外部 API 模型检查 |

### 14.4 与 CLAUDE.md 红线对照

- 任务先入平台队列再调度：Run 走 `create_batch + submit_batch`，100% 合规（架构 §1.1）。
- 生成页配置驱动不硬编码生成类型：工作流/生成类型全部来自库与配置，选择器运行时读取 param_schema。
- 不修改 docs 四大文档版本编号：本计划仅新增 RFC §14，不动 v0.2/v1.0 文档。
