# ComfyUI Console

ComfyUI Console 是一个面向本地或远程 ComfyUI 节点的统一 AI 内容生成管理平台，提供配置驱动的图片、视频和音频生成，工作流管理、参数映射、批量任务、独立调度、素材归档以及桌面端和移动端访问能力。

项目地址：[https://github.com/lifeye-sh/comfyui-console](https://github.com/lifeye-sh/comfyui-console)

V2 媒体工作台使用石墨灰界面、统一线性 SVG 图标，以及摄影和产品截图封面。V1 与 V2 共用认证、任务、素材和工作流数据。角色图库作为独立子项目随 Console 启动，通过同一域名访问。

**本机入口**　[媒体工作台](http://localhost/v2) · [自由画布](http://localhost/v2/canvas) · [角色合成台](http://localhost/gallery/studio) · [图库任务中心](http://localhost/v2/tasks?source=gallery) · [Docker 部署](#快速部署docker-compose)

## v0.5.1 · 全栈性能优化、流式视频零拷贝直出与体验升级（2026-12-21）

- **视频流式播放与 Nginx 零拷贝直出**：
  - 媒体读取接口（`/api/v1/resources/{id}/file`、`/s/{token}/file`）支持 HTTP `Range` (`206 Partial Content`) 分块流式输出与查询参数令牌鉴权（带 `Referrer-Policy: no-referrer`）；媒体预览器、自由画布视频节点、选帧弹窗与时间轴合成播放器全面改用原生流式地址，彻底消除整段视频读入浏览器内存导致的播放卡顿与首帧等待。
  - Docker Compose（`docker-compose.yml` 与 `docker-compose.hub.yml`）新增 Nginx `X-Accel-Redirect` 零拷贝媒体直出（`/internal-media/` + `sendfile`）、Gzip 压缩、`/assets/` 长期强缓存、上游 `keepalive` 与 WebSocket 3600s 长连接 + 30s 前端心跳保活。
- **数据库复合索引与后端高并发防阻塞**：
  - 新增数据库迁移 `0046_perf_composite_indexes`，为素材库、任务队列、批次、工作流版本、自由画布、时间轴渲染、全局资产及补偿查询补齐 17 个核心复合索引；PostgreSQL 连接池扩至 `20+30`（SQLite 启用 WAL 模式）。
  - Tela/Gemini 任务调度、时间轴 FFmpeg 渲染、文档解析、AI 助手 SSE（有界线程池 + 提前释放路由 DB 连接）、节点探测、工作流测试与任务再检查全面改为短连接会话并将磁盘/缩略图/ffprobe 卸载至线程池；消除生成菜单、系统概览、批次状态汇总（新增 `GET /api/v1/batches/statuses`）、任务输出与共享资产权限校验（15s 内存集合缓存）的 N+1 及全表扫描。
  - 视频抽帧、剪辑、合并接口改为本地路径零拷贝直传 FFmpeg 与流式哈希写盘，并补齐 subprocess 超时控制与 Windows 下 `ffprobe` 中文路径 UTF-8 解码兼容。
- **前端任务详情、自由画布、时间轴与构建优化**：
  - 任务详情抽屉秒开（即时回显 + 5 分钟选项缓存 + 并行请求 + 异步缩略图），移除不透明面板/卡片的大面积 GPU `backdrop-filter` 重绘与冗余 `task.progress` WebSocket 刷新风暴；批量弹窗按 `v-if` 懒挂载。
  - 自由画布新增轻量视口保存接口（`PATCH /api/v2/free-canvas/boards/{id}/viewport`，不重传整板、不抬升 `lock_version` 防 409 冲突）；画布列表/抽屉/剪辑条切换 384px 缩略图（体积缩小 ~5 倍）并加入活跃引用计数防裂图、视频封面绝不回退整段视频、灯箱关闭释放 4K 原图、全局资产库按需加载；时间轴播放头切至 60fps `translate3d`、`shallowRef` 撤销栈与 450ms 滑块合并。
  - Vite 新增三方 Vendor 分包（`vendor-vue`、`vendor-vueflow`、`vendor-naive`），主入口缩减至 ~33 KB gzip；资源库“加载更多”不再取消前页缩略图，回收站与画廊改并发 384px 缩略图加载，AI 助手 Markdown 渲染加缓存与 rAF 滚动节流。
- **Tela 默认参数与 Iris 助手快捷入口**：
  - Tela 视频任务默认参数升级为 **15 秒 / 9:16 竖屏 / 0.98 MP**（图片保持 `16:9 / 4mp`），覆盖后端校验、素材库批量提交与自由画布桌面/移动端节点。
  - V2 桌面端与移动端顶部标题栏新增 **Iris 助手** 快捷开关按钮，并与助手面板开关及运行脉冲状态实时联动。

## v0.5.0 · Tela MCP、全站 AI 写词辅助、剪辑台与移动端全面升级（2026-12-20）

- **全站独立 AI 提示词写词辅助**：将 AI 看图写词/扩写能力独立为通用模块（`/api/v2/prompt-assist/*`），接入独立生成页、自由画布（桌面/移动端）、素材库单/批量弹窗、角色场景库 AI 生图与提示词库；支持「手动预览写词」与「☑ 自动 AI 写词」双模式（后端异步逐条看图写词、双记录保留原始草稿与 AI 最终词、写词失败快速中止不浪费算力）；视频提示词支持输出格式风格选择：**`H3`（默认）/ `Seedance` / `WAN` / 通用电影视频**。
- **Tela Studio MCP 集成与素材库视频处理**：新增「系统配置 → Tela MCP」工作站管理（数据库迁移 `0045_tela_mcp`），接入文生图/参考图生图/局部重绘/文生视频/图生视频/首尾帧/尾帧/多参考/人物替换/Viggle 编辑及遮罩追踪；素材库单个与批量图片、视频处理均全面集成 Tela Studio、ComfyUI（按工作流视频/图片参数自动筛选）与 Gemini Image。
- **自由画布与剪辑台深度升级（桌面 + 移动端）**：
  - 剪辑台新增横屏/竖屏布局切换、视频自适应显示、拖动时间轴自动暂停、全屏播放 HUD、多选片段批量移动/变速/静音/复制/删除、画面叠加层（贴图/花字文字/局部马赛克，支持画面直接拖拽缩放）与 FFmpeg 合成导出防卡死优化。
  - 移动端剪辑台重构为全屏固定预览 + 五栏专业工作台（画面/音频/字幕/叠加/画幅）；自由画布移动端精简顶栏、优化底栏与一键适配视图。
  - **右键上下文菜单**：素材库卡片、目录树与自由画布节点全面新增自适应边界右键菜单，智能区分单选与多选批量操作。
- **图像编辑、素材库与功能菜单优化**：图片编辑器新增自由画板与矢量元素移动/缩放/删除；素材库新增后台异步批量缩放（实时进度条不卡界面）、标准/紧凑/列表视图切换、媒体与来源快捷筛选胶囊、移动端目录抽屉与完整缩略图展示；功能菜单新增侧栏快捷搜索、折叠侧栏悬浮菜单、祖先自动展开及移动端分组卡片网格。
- **系统在线升级与独立 Docker 网络**：新增 `docker-compose.hub.yml` 与 `updater/` 升级伴随容器，支持管理员检测新版本与一键更新；Docker Compose 使用独立桥接网络 `comfyui-console-net`（默认 `10.88.100.0/24`）隔离多项目网络干扰。

## v0.4.0 · 全局资产库、视频时间轴与自由画布增强（2026-12-01）

- **全站共享资产库**：自由画布新增全局「角色库 / 场景道具库」（数据库迁移 `0044_global_assets`），支持多造型/多状态变体、版本历史、AI 生图入库、老短剧资产一键导入及画布节点版本同步。
- **`@` 引用自动图号与画布媒体混选**：生成节点支持 `@` 引用本画布图片、视频及全局资产造型，默认缩略图网格视图（可切换列表），按点击顺序自动连线并在提示词中生成 `图1是…，图2是…，图3是…的场景图`。
- **自由画布视频编辑器与按帧输入**：支持时间轴多轨剪辑、转场、变速、冻结帧、字幕与后端 FFmpeg 合成导出（`0043_free_canvas_timelines`）；视频连入生成节点图片槽位时默认取尾帧，支持弹出选帧预览切换首帧或任意指定帧。
- **AI 助手 Iris 与移动端适配**：内置悬浮球与全双工命令桥接，支持移动端自由画布工具栏、节点详情抽屉及响应式布局；默认访问路径收敛至媒体工作台与自由画布，短剧项目管理入口支持通过特性开关按需显隐。

## v0.3.0 · 自由画布（2026-11-24）

- 在[自由画布](http://localhost/v2/canvas)中可按内容调整节点大小、手动拖动尺寸，并在断网时保留草稿。多标签页编辑同一字段时可选择保留的版本。
- 框选后可对齐、等距分布或创建副本。同一浏览器标签页支持跨画布复制和粘贴，保留选区内部的连线。
- 删除节点后可撤销，恢复原节点、端口与连线。生成任务在节点删除期间完成时，撤销后会补回产物。
- 部署前备份数据库，使用新后端镜像运行 `docker compose run --rm --no-deps backend alembic upgrade head`，然后更新前后端容器。

## 使用自由画布

登录后打开 `/v2/canvas`。画布支持素材节点、生成节点和便签，可组织参考素材、工作流输入与生成结果。

- **节点尺寸**　节点可按内容自适应，也可通过边框手柄手动调整。需要重新适配内容时，使用节点的自适应按钮。
- **选择与整理**　使用框选选择多个节点，通过选区操作栏对齐、等距分布、复制或删除。节点搜索和标签可用于定位与管理内容。
- **复制与粘贴**　在同一浏览器标签页内可跨画布复制节点，选区内部连线会一并保留。
- **保存与恢复**　通过画布保存状态确认同步结果。连接中断时可保存本机草稿，重新连接后处理同步。同一字段发生并发修改时，使用“处理冲突”选择保留的版本，也可通过“其他页面草稿”恢复未同步内容。
- **删除与撤销**　撤销删除会恢复原节点及其连线。删除期间完成的生成任务，在恢复节点后补回产物。任务回执按任务标识去重，减少刷新或重复回执导致的重复节点。

桌面端快捷键在画布获得焦点时生效，文本输入框使用自身的编辑快捷键。macOS 使用 Command 替代 Ctrl。

| 操作 | 快捷键 |
| --- | --- |
| 全选节点 | Ctrl+A |
| 复制 / 粘贴节点 | Ctrl+C / Ctrl+V |
| 创建选区副本 | Ctrl+D |
| 撤销 | Ctrl+Z |
| 重做 | Ctrl+Shift+Z 或 Ctrl+Y |
| 删除选区 | Delete 或 Backspace |

本机草稿依赖浏览器存储。离线页面缓存需先在线访问，使用 localhost 或 HTTPS。节点复制缓冲和操作历史属于当前页面会话。

## v0.2.0 · 本机正式版（2026-11-03）

- Console 与角色图库共用媒体工作台主题，可从「创作生成」打开图库合成台。
- 支持三图和两种双图组合，可选择 ComfyUI 工作流或混合生图的图片提供方。
- 批量随机捏人支持 1–50 套配方，可分别固定或随机人像、服装和姿势，预览后提交。
- 任务详情按顺序展示参考图，支持查看原图。
- 数据库沿用 `0038_gallery_task_request`。部署后访问 `/health` 核对 Console 版本。

## 当前版本状态

- V1 保留为稳定回退版本，原有路由和核心功能继续可用。
- V2 已完成八轮主要迭代，具备系统概览、统一生成、任务管理、批次任务、素材中心、工作流中心和系统配置页面。
- V2.1 漫剧制作已升级为 `short-drama-director V6.5` 驱动的 Asset-First 六阶段工作台，覆盖立项与剧本、数字资产包、空间与分镜、视频制作、质检与交付。
- V2 生成类型配置支持草稿、发布版本、参数设计、工作流 JSON 导入与节点映射，并记录任务使用的配置版本。
- 后端调度器在独立线程运行，登录和普通 API 请求不会被排队任务阻塞；管理员可在 V2“运行监控”查看心跳、节点与在途任务。
- V2 默认仍由构建变量控制，部署时可选择只发布 V1、开放 V2，或按比例灰度开放。

当前数据库迁移版本为 `0046_perf_composite_indexes`。v0.5.1 在 v0.5.0（Tela Studio MCP、全站 AI 提示词写词辅助、自由画布多轨剪辑台叠加层与移动端工作台、在线升级）的基础上，完成了全栈性能优化、HTTP Range 206 流式播放、Nginx `X-Accel-Redirect` 零拷贝媒体直出、17 个核心复合索引补齐与 Iris 顶栏快捷入口升级。

## 使用 AI 角色图库

1. 登录 Console，从「创作生成 → 图片生成 → AI 角色图库」在新窗口打开图库。浏览人像、服装或姿势时，可在同一张姿势卡片中切换角度。
2. 打开「AI 角色合成台」，选择 **人像＋服装＋姿势**、**人像＋服装** 或 **人像＋姿势**。各槽位都支持从角色图库、Console 素材库或本地文件选图。
3. 选择生图方式，填写画面提示词，点击「生成角色图」。两种方式都由 Console 创建和管理任务。

| 生图方式 | 管理员如何配置 |
| --- | --- |
| ComfyUI | 在「系统配置 → 图库合成工作流」中为三种组合分别发布工作流版本，绑定提示词和参考图输入。工作流可接收独立图片、多图输入或合成拼图。 |
| 第三方图片模型 | 在「系统配置 → 图片模型配置」启用提供方，同时启用「混合生图」。合成台读取可用提供方和系统维护的图片尺寸。 |

提交后可以关闭图库。任务中心支持按图库来源查看状态和结果；在混合生图任务详情的「参考图与输入素材」中，可按提交顺序查看缩略图，点击打开原图。[图库工作流配置](http://localhost/v2/settings/gallery) · [子项目说明](apps/pose-gallery/README.md)

## 主要功能

- V1/V2 双界面、独立路由、构建开关与回退机制。
- 图片、视频和音频生成类型动态菜单，V2 按媒体类别分组。
- 文生图、图生图、文生视频、图生视频、动作迁移等生成页面。
- ComfyUI API JSON 工作流导入、版本管理、参数自动匹配、节点属性选择和手工映射。
- 生成类型配置草稿、不可变发布版本、回滚基础能力和工作流绑定完整度检查。
- 每种生成类型只显示和管理本类型工作流。
- 批量任务行、逐行生成、批量生成、复制和提示词文件导入。
- 图片、视频和音频输入支持上传或从素材库选择，并提供预览。
- 任务管理、当天过滤、批量操作、任务详情、执行事件、结果预览、删除和重新生成。
- 在任务详情修改参数，并创建一条新任务执行，不改变原任务。
- 素材库无限级目录、任务结果按月/日期自动归档、多媒体预览、下载和生成参数查看。
- 图片预览支持缩放和拖动；视频显示首帧并可播放；音频支持在线播放。
- ComfyUI 多节点管理、独立线程调度、并发控制、失败重试、异常恢复和结果自动回收。
- 提示词库、参数方案、尺寸选项、审计日志、分享和回收站。
- 管理员运行监控、调度器心跳、节点探测和异常任务释放/重提。
- 响应式 Web 页面，支持桌面浏览器和移动端访问。
- OpenAI 兼容模型配置、加密密钥保存、连接测试、小说分块分析、JSON 自动修复和调用用量审计。
- 单集 AI 剧本候选、分集锁定、人工确认应用和自动版本快照，AI 生成不会直接覆盖人工草稿。
- `short-drama-director V6.5` 六阶段漫剧生产壳、技能指令入口和 P0/P1/P2 质量门禁。
- 三文档结构化导入，完整保存剧本、资产提示词和视频提示词原文并建立 Scene/Shot/资产关联。
- 数字资产包支持角色、场景、道具新增、原子复制、素材版本、角色三视图、Gemini Image 与 ComfyUI 生图。
- 导演工作台支持首帧、尾帧、关键帧、上下文参考图、工作流参数迁移和 ComfyUI 视频候选。

### 漫剧制作更新（2026-09-08）

- 生产流程重构：项目菜单和页面统一为 P0～P5 Asset-First 流程，由 `short-drama-director V6.5` 的 `/写剧本`、`/台词诊断`、`/语速自检`、`/拆资产`、`/做分镜`、`/生成视频提示词` 和 `/审查` 驱动。
- 导入闭环：支持剧本、资产参考图提示词、视频提示词三个 Markdown 文件分阶段导入，保留全文并关联 Scene、Shot 和资产实体。
- 数字资产包：角色、场景、道具可新增和原子复制；支持提示词版本、图片生成任务卡片、角色三视图及素材库选图。
- 导演工作台：关键帧与视频制作合并，支持首帧、尾帧、关键帧和上下文参考，Gemini/ComfyUI 生图及 ComfyUI 视频生成。
- 提示词一致性：工作流切换保留提示词，勾选素材才参与投喂，首尾帧按 `<Picture X>` 写入时间轴分镜。
- SQLite 迁移：新增时间戳默认值、Take scope 和结构化导入迁移，支持从空数据库升级。

### 新增功能（2026-08-22）

- 生成任务行置顶：V1 与 V2 的全部生成页面点击“新增任务行”后，新任务会插入列表顶部，便于立即编辑；提示词文件追加和复制行仍保持原有顺序语义。
- 工作流 JSON 导入修复：修复未指定生成类型时自动解析接口因 Python 局部导入作用域冲突返回 500 的问题，并增加自动检测分支回归测试。
- 图片遮罩编辑器：在图片输入参数上绘制遮罩，支持画笔/橡皮擦/油漆桶、笔刷大小/不透明度/硬度、Shift+点击画直线、撤销重做、滚轮缩放、空格+拖拽平移、双指触摸缩放平移，遮罩保存后下次打开可继续编辑。
- 遮罩与 ComfyUI 集成：遮罩导出为纯黑白 PNG（白色=遮罩区域），后端自动插入 LoadImageMask 节点从 red 通道提取遮罩，支持 DrawMaskOnImage 等需要独立 mask 输入的工作流节点，同时将 LoadImage 的 MASK 输出连接重定向到 LoadImageMask。
- 图片预览全屏模式：MediaViewer 改为全屏遮罩模式，支持鼠标滚轮缩放（以鼠标位置为中心）、单指/双指拖拽平移、双击切换缩放、双指 pinch-to-zoom（移动端）、ESC 关闭。
- 图片预览快速操作：在预览图片时可直接选择”图片操作”（排除文生图）或”生成视频”（排除文生视频），选择后跳转到对应生成页面并自动填入该图片作为第一个图片参数的输入。
- 图片基础编辑器：旋转（90°递增）、水平/垂直翻转、裁剪（8 个拖拽手柄 + 常用比例快捷按钮 1:1/4:3/16:9/9:16 等）、视图缩放平移，编辑后另存为新素材不修改原图。
- 视频帧控制：视频预览中可拖动进度条定位、截取首帧/尾帧/当前帧并保存到素材库。
- 视频剪辑与合并：在视频预览中设置开始/结束时间进行剪辑，或在素材库选中多个视频进行合并，结果保存为新视频素材。
- 素材库批量操作：选中素材后底部悬浮操作栏显示移动、图片操作、生成视频、合并视频、移入回收站按钮，操作后自动刷新。
- 素材库软删除与回收站：批量删除改为软删除（移入回收站），回收站页面显示缩略图、支持点击预览、单个恢复/永久删除、一键清空回收站。
- 提示词库快速保存：在生成页面、任务列表、任务详情中的提示词旁提供”存入提示词库”按钮，自动按媒体类型（图片/视频）创建或匹配分类并保存。
- 提示词复制按钮：所有只读显示提示词的位置（任务列表、批次详情、系统概览、提示词库、素材详情）均提供一键复制按钮。
- 任务列表显示工作流名称：后端批量查询 WorkflowVersion→Workflow 的 name 并附加到 TaskOut。
- 任务再检查功能：对”ComfyUI 已丢失该任务记录”的失败任务提供”再检查”按钮，先重新获取 ComfyUI history，若仍丢失则按文件名规律搜索输出文件。
- 切换工作流保留素材：生成页面切换工作流时，图片/视频/音频参数按类型匹配迁移到新工作流（即使 key 不同），同时迁移遮罩关联字段。
- 选项来源自动填默认值：在工作流参数配置中选择选项来源后自动填入系统维护项的默认值；选择工作节点和参数路径后自动推断参数名称、标识和类型。
- 素材预览按钮：生成页面的图片参数旁提供”预览”按钮，点击打开全屏 MediaViewer 查看已选素材。
- 自定义日历组件：任务管理日期选择从原生 date input 改为自定义日历弹窗，支持月份切换、快捷日期按钮，移动端友好。
- 移动端遮罩编辑器优化：底部浮动工具栏（画笔/橡皮/填充/移动 + 笔刷滑块 + 操作按钮），单指绘制、双指缩放平移、双击重置视图。
- 移动端素材库目录树优化：目录面板默认折叠，点击展开到 50vh 可滚动，选择目录后自动折叠。
- 移动端素材库悬浮操作栏位置调整：避免与底部主菜单重叠。
- 缩略图与存储路径修复：存储路径从 SHA256 前 8 位改为前 16 位避免碰撞导致缩略图与实际图片不对应；素材库加载加版本计数器防止竞态导致重复显示。

## 漫剧制作工作流（V6.5）

漫剧模块以 `short-drama-director V6.5 Multi-Agent` 为核心规则源。生产顺序固定为 P0 立项锁定 → P1 剧本门控 → P2 数字资产包 → P3 空间调度与分镜 → P4 视频制作 → P5 质检交付。资产图册是分镜和视频制作的事实来源。

### 入口与完整操作顺序

1. 在 V2 左侧进入“漫剧制作”，创建项目并设置画幅、集数、单集目标时长和视觉风格。
2. 在“立项与剧本”导入小说或剧本文档，执行 `/写剧本`、`/台词诊断` 和 `/语速自检`，确认单集剧本。
3. 生成拍摄清单，检查每个 Shot 的对白、动作、时长、内部时间轴分镜、角色、场景和道具绑定。一个 Shot 是一个视频生成组，可以在 `timeline_storyboard` 中包含多个内部镜头。
4. 在“数字资产包与资产图册”确认角色、场景和道具。可以新增、复制、编辑提示词、生成图片、从素材库选择图片，并为角色维护服装变体和一张三视图资产图。
5. 资产锁定后进入“空间与分镜”，维护空间走位、CAM1～CAM4、动作轴线和镜头连续性。
6. 在“视频制作”选择镜头上下文、首帧、尾帧、关键帧及其他参考素材，选择 ComfyUI 视频工作流，生成或编辑视频提示词后创建视频候选。
7. 在“质检与交付”执行 P0/P1/P2 审查，处理结构、来源、语速、一致性和生成结果问题。

### 核心指令映射

| 技能指令 | 页面操作 | 主要结果 |
| --- | --- | --- |
| `/写剧本` | 立项与剧本 | 五阶门控剧本、场次和对白 |
| `/台词诊断` | 立项与剧本的台词诊断 | 七维诊断及可复核改写建议 |
| `/语速自检` | 立项与剧本的语速检查 | 字数、时长、语速档位和风险 |
| `/拆资产` | 数字资产包与资产图册 | 角色、场景、道具及资产提示词 |
| `/做分镜` | 拍摄清单、空间与分镜 | 文戏微表情流或武戏动力链 PREVIS |
| `/生成视频提示词` | 视频制作 | 模型适配的视频提示词与接续状态 |
| `/审查` | 质检与交付 | P0/P1/P2 三级门禁结果 |

### 三文档结构化导入

“结构化导入”支持按顺序导入同一批次的三个 Markdown 文件，并完整保存原文、解析结果、校验状态和批次关联：

1. **剧本文档**：建立分集、Scene、Shot、对白和时间轴分镜。
2. **资产参考图提示词**：按稳定名称关联角色、场景、道具和资产提示词。
3. **视频提示词**：按组号关联现有 Shot，写入完整提示词、时间轴分镜和接续状态。

导入文件不会互相覆盖原文。后导入的数据通过批次键、稳定名称、场号和组号关联前一步实体。结构或来源完整性错误必须修复后才能确认。

### 数字资产包

- 角色、场景和道具都支持新增与复制。复制会保留业务描述和最新提示词，但不会复制已采用图片、参考图、来源引用和素材版本。
- 角色外观使用合并后的完整描述，不要求分别维护五官、服装等大量空字段；场景也以完整场景描述为主。
- Gemini Image 和 ComfyUI 都可生成角色、场景、道具及关键帧图片。ComfyUI 会按生图类型加载工作流和对应参数表单。
- 图片生成任务以可折叠卡片网格显示；任务完成后会建立素材版本并自动采用，三视图任务只加入角色参考素材。

### 视频制作与提示词

- 镜头图片支持 Gemini Image 和 ComfyUI；视频只通过 ComfyUI 视频工作流生成。
- 更换工作流时，当前提示词会迁移到新工作流的提示词参数，即使两个工作流使用不同参数名。
- 只有勾选的角色、场景、道具、首尾帧和素材库参考图会加入视频输入，并严格按照统一勾选顺序编号为 `<Picture X>`。
- H3 六段外层结构继续保留：`subject_definitions`、`summary`、`retention_analysis`、`detailed_description`、`overall_soundscape`、`non_diegetic_music`。
- `detailed_description` 只包含 `【时间轴分镜】` 和 `【接续状态】`。勾选首帧时，镜头 1 会加入 `画面开始于首帧[场景简述]<Picture X>，`；勾选尾帧时，最后一个内部镜头会加入 `画面结束于尾帧[场景简述]<Picture X>，`。
- 默认负面约束包括禁止肢体穿模、画面文字、改变服装和改变发型颜色，并保存在外层 `Negative`。

### 数据库升级

本地 SQLite 部署升级前先备份数据库文件及素材目录，再执行以下命令。Docker PostgreSQL 部署使用下文的备份与升级步骤。

```bash
cd backend
alembic upgrade head
```

相关迁移包括：

- `0033_phase1_timestamp_defaults`：补齐第一阶段 ORM 插入所需的服务器时间默认值。
- `0034_director_take_scopes`：按首帧、尾帧、关键帧和视频范围维护独立候选。
- `0035_structured_drama_imports`：增加三文档分阶段导入记录和关联数据。
- `0036_resource_size_bigint` 至 `0038_gallery_task_request`：扩展素材文件大小字段、保留历史图库引用，并为图库任务增加请求去重键。
- `0042_canvas_node_undo`：增加节点与连线删除记录、待恢复任务产物记录，支持删除撤销时复用原有 ID。
- `0043_free_canvas_timelines`：自由画布多轨视频剪辑时间轴与异步成片导出记录。
- `0044_global_assets`：全站共享角色/场景/道具资产库及多变体版本表。
- `0045_tela_mcp`：管理员可配置的 Tela Studio MCP 工作站连接表。
- `0046_perf_composite_indexes`：补齐素材库、任务队列、批次、工作流版本、自由画布、时间轴渲染与全局资产的 17 个核心性能复合索引。

禁止只替换代码而跳过迁移，否则会出现 `no such column` 或 `no such table`。

## 技术栈

| 层级 | 技术 |
| --- | --- |
| 前端 | Vue 3、TypeScript、Vite、Vue Router、Pinia、Naive UI、Tailwind CSS |
| 后端 | Python 3.11+、FastAPI、SQLAlchemy 2、Pydantic、HTTPX、WebSocket |
| 数据库 | Docker Compose 使用 PostgreSQL 18，本地开发可使用 SQLite |
| 文件存储 | 本地文件系统 `backend/data/resources` |
| 媒体处理 | Pillow、FFmpeg/FFprobe |
| 部署 | Docker、Docker Compose、Nginx |

## 项目结构

```text
comfyui-console/
├─ apps/pose-gallery/      # 角色图库与合成台（React），共享 Console 登录与任务接口
├─ backend/
│  ├─ app/                 # FastAPI 应用、调度器、ComfyUI 客户端
│  ├─ alembic/             # 数据库迁移
│  ├─ tests/               # 后端测试
│  ├─ data/                # SQLite 数据库和素材文件（运行后生成）
│  ├─ .env.example         # 环境变量示例
│  ├─ Dockerfile
│  └─ pyproject.toml
├─ frontend/
│  ├─ src/                 # Vue 页面、路由、API、V1 页面与 V2 独立模块
│  ├─ nginx.conf           # 生产反向代理配置
│  ├─ Dockerfile
│  └─ package.json
├─ docs/                   # 架构、部署、V1 基线、V2 计划与迭代验收记录
├─ docker-compose.yml
└─ README.md
```

## 快速部署：Docker Compose

### 1. 前置条件

- Docker 20.10+。
- Docker Compose v2（使用 `docker compose` 命令）。
- 至少一个可访问的 ComfyUI 实例。
- 建议预留足够磁盘空间保存生成结果。

ComfyUI 与本项目可以部署在同一台机器或不同机器。ComfyUI 必须允许平台访问其 HTTP API。

### 2. 获取项目

```bash
git clone https://github.com/lifeye-sh/comfyui-console.git
cd comfyui-console
```

在 Console 项目根目录准备图库素材。首次部署执行以下命令，将固定版本的图包下载到相邻目录：

```bash
git clone https://github.com/anhao/ai-pose-gallery-zh.git ../ai-pose-gallery-zh
git -C ../ai-pose-gallery-zh checkout 4464f7638826f57ed654430a3a7df57f88b2c03c
```

已有图包可跳过下载，在 **Console 根目录**的 `.env` 中设置 `POSE_GALLERY_ASSETS` 为图包根目录，例如 `POSE_GALLERY_ASSETS=D:/media/ai-pose-gallery-zh`。确认其中包含 `data/`、`img/` 和 `thumbs/`，Compose 会将这三个目录只读挂载到图库容器。图库代码和图片的授权范围不同，见[上游许可证](apps/pose-gallery/LICENSE)。

### 3. 创建后端配置

Linux/macOS：

```bash
cp backend/.env.example backend/.env
```

Windows PowerShell：

```powershell
Copy-Item backend/.env.example backend/.env
```

编辑 `backend/.env`：

```dotenv
COMFY_CONSOLE_DEBUG=false
COMFY_CONSOLE_SHORT_DRAMA_ENABLED=true
COMFY_CONSOLE_DATABASE_URL=sqlite:///./data/app.db
COMFY_CONSOLE_STORAGE_PATH=./data/resources
COMFY_CONSOLE_SECRET_KEY=请替换为足够长的随机密钥
COMFY_CONSOLE_ADMIN_USERNAME=admin
COMFY_CONSOLE_ADMIN_PASSWORD=请替换为强密码
```

V2 是前端构建时功能，需在 `frontend/.env.local` 中启用。可以从示例文件复制：

Linux/macOS：

```bash
cp frontend/.env.example frontend/.env.local
```

Windows PowerShell：

```powershell
Copy-Item frontend/.env.example frontend/.env.local
```

编辑为：

```dotenv
VITE_UI_V2_ENABLED=true
VITE_UI_V2_ROLLOUT_PERCENT=100
VITE_UI_V2_DEFAULT=true
VITE_UI_V2_1_SHORT_DRAMA_ENABLED=true
```

修改 V2 开关后必须重新构建前端镜像。V2 是默认界面；紧急回滚时可设置 `VITE_UI_V2_ENABLED=false`。

可以使用下面的命令生成随机密钥：

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

注意：`docker-compose.yml` 会只读挂载 `backend/.env`，因此该文件必须存在。

Compose 通过环境变量将数据库连接设置为 `postgresql+psycopg://comfy:comfy@db:5432/comfyui_console`，优先于上述 SQLite 示例配置。PostgreSQL 数据保存在 `pg-data` 命名卷中，素材保存在宿主机 `backend/data/resources`。生产部署需设置数据库密码，并同步调整 Compose 中的连接信息。

### 4. 构建并启动

在项目根目录执行：

```bash
docker compose build
docker compose up -d --wait db
docker compose run --rm --no-deps backend alembic upgrade head
docker compose up -d
```

启动后访问：

- Web 管理界面：`http://服务器IP/`
- V2 界面：启用 V2 后通过 V1 的“进入新版”入口访问，或登录后打开 `http://服务器IP/v2`
- 角色图库：`http://服务器IP/gallery/`；合成台：`http://服务器IP/gallery/studio`。
- 后端健康检查：`http://服务器IP:8000/health`
- API 文档：`http://服务器IP:8000/docs`

本机部署时可访问 `http://127.0.0.1/`。

### 5. 查看运行状态

```bash
docker compose ps
docker compose logs -f backend
docker compose logs -f frontend pose-gallery
```

健康检查预期返回：

```json
{"status":"ok","app":"comfyui-console","version":"0.5.1"}
```

### 6. 停止或重启

```bash
docker compose stop
docker compose start
```

停止并移除容器（不会删除绑定目录中的数据）：

```bash
docker compose down
```

PostgreSQL 数据由 `pg-data` 命名卷持久化，素材由 `backend/data` 绑定目录持久化。备份需要同时覆盖数据库与素材。

### 7. 更新已有 Docker 部署

以下命令适用于仓库默认的 PostgreSQL 服务、账号和数据库名称。建议在生成任务完成后安排升级，备份素材目录并创建数据库备份。备份文件名应每次使用新的时间标记。

```bash
docker compose exec -T db pg_dump -U comfy -d comfyui_console -Fc -f /tmp/console-before-upgrade.dump
docker compose cp db:/tmp/console-before-upgrade.dump ../console-before-upgrade-YYYYMMDD-HHMM.dump
docker compose exec -T db pg_restore --file=/dev/null /tmp/console-before-upgrade.dump
```

确认备份已复制到宿主机且可读取后，在项目根目录更新代码并部署。

```bash
git pull --ff-only
docker compose build backend frontend
docker compose run --rm --no-deps backend alembic upgrade head
docker compose up -d --no-deps --no-build backend frontend
docker compose exec -T backend alembic current
docker compose ps
```

v0.5.1 对应迁移 `0046_perf_composite_indexes`。本次更新在 `docker-compose.yml` 与 `docker-compose.hub.yml` 中为 `frontend` 新增了只读素材卷挂载（`./backend/data/resources:/srv/media/resources:ro`）以启用 Nginx `X-Accel-Redirect` 零拷贝媒体直出，因此需重建并更新 `backend` 与 `frontend` 两个容器。访问 `http://localhost:8000/health` 核对版本为 `0.5.1`，再登录 `http://localhost/v2` 检查任务详情、视频流式播放、素材库、自由画布与 Tela MCP。角色图库有代码更新时，可另外构建并更新 `pose-gallery` 服务。

数据库备份包含业务数据，应放在仓库外的受控位置。恢复时使用 PostgreSQL 逻辑备份及对应的素材备份。`0042` 的降级脚本会清理已删除的节点与连线记录，回退前需要评估这些历史数据。

## 首次登录和初始化

后端第一次启动时会自动创建管理员、内置生成类型、尺寸选项、提示词分类和素材系统目录。

管理员账号由以下环境变量决定：

```dotenv
COMFY_CONSOLE_ADMIN_USERNAME=admin
COMFY_CONSOLE_ADMIN_PASSWORD=你的强密码
```

如果没有配置，程序默认使用 `admin / admin123`。默认密码只适合本地测试，生产环境必须在首次启动前通过 `.env` 修改。

管理员种子仅在账号不存在时创建；已有管理员不会因修改 `.env` 自动更换密码。

登录后默认保持 30 天。更新令牌有效期配置后，重新登录即可获取新有效期的令牌，已签发令牌沿用其原到期时间。

## 配置小说转剧本 AI

管理员登录 V2 后，进入“系统配置 → AI 模型配置”，添加一个 OpenAI 兼容服务，填写名称、API Base URL、模型名称和 API Key，并设为默认配置。保存后可先执行连接测试。

项目使用流程：

1. 在“短剧项目”中新建项目并导入小说。
2. 进入“剧本改编”，选择模型并启动 AI 分析；长文本会按章节和段落分块处理。
3. 检查并确认故事档案，再生成 AI 改编方案。
4. 确认候选方案后，继续维护世界设定、分镜和镜头生产。

API Key 只以加密形式保存，列表接口仅返回掩码。加密密钥来自 `COMFY_CONSOLE_SECRET_KEY`，生产部署后必须保持该值稳定，否则历史 API Key 将无法解密。未配置模型时仍可使用页面中明确标注的“本地规则”作为降级方案。

## 连接 ComfyUI 节点

登录后进入 V1“节点管理”或 V2“系统配置 → 运行监控”，添加和检查 ComfyUI 节点：

| 配置项 | 示例 |
| --- | --- |
| 名称 | 本地 ComfyUI |
| HTTP 地址 | `http://192.168.3.51:8188` |
| WebSocket 地址 | 通常由 HTTP 地址和 ComfyUI `/ws` 自动使用 |
| 最大并发 | 建议从 `1` 开始，根据显存调整 |

保存后执行连接测试，再启用节点。

任务提交后先进入平台数据库队列，再由后端独立调度线程派发到可用节点。请不要绕过平台直接修改同一任务的 ComfyUI 队列；当调度异常时，管理员可在“运行监控”查看调度器心跳、节点探测错误和占用执行槽的任务。

### Docker 网络注意事项

如果 ComfyUI 运行在 Docker 宿主机上，后端容器中的 `127.0.0.1` 指向后端容器本身，而不是宿主机。因此不要配置：

```text
http://127.0.0.1:8188
```

应使用以下地址之一：

- Windows/macOS Docker Desktop：`http://host.docker.internal:8188`
- 局域网地址：`http://192.168.x.x:8188`
- 同一个 Compose 网络中的服务名：`http://comfyui:8188`

如果使用局域网地址，请确认 ComfyUI 监听 `0.0.0.0`，防火墙允许 8188 端口，并且后端服务器能够访问该地址。

可从宿主机先测试：

```bash
curl http://192.168.3.51:8188/system_stats
```

也可以从后端容器测试：

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://host.docker.internal:8188/system_stats').status)"
```

## 本地开发安装

### 1. 环境要求

- Python 3.11 或更高版本。
- Node.js 20 或更高版本。
- npm 10+。
- FFmpeg（视频首帧、抽帧和元数据处理需要）。
- 可访问的 ComfyUI 实例。

确认版本：

```bash
python --version
node --version
npm --version
ffmpeg -version
```

### 2. 启动后端

Linux/macOS：

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
cp .env.example .env
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Windows PowerShell：

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

后端地址：

- API：`http://127.0.0.1:8000/api/v1`
- Swagger：`http://127.0.0.1:8000/docs`
- 健康检查：`http://127.0.0.1:8000/health`

### 3. 启动前端

打开另一个终端：

```bash
cd frontend
npm install
npm run dev
```

访问 `http://127.0.0.1:5173/`。Vite 会将 `/api`、`/ws` 和 `/s` 代理到 `http://127.0.0.1:8000`。

### 4. 运行检查

后端测试：

```bash
cd backend
pytest -q
```

前端类型检查和生产构建：

```bash
cd frontend
npm run typecheck
npm run build
```

### 5. V1/V2 切换

V2 由以下前端构建变量控制：

| 变量 | 说明 |
| --- | --- |
| `VITE_UI_V2_ENABLED` | V2 总开关；默认启用，显式设为 `false` 时访问 `/v2` 会返回 V1 |
| `VITE_UI_V2_ROLLOUT_PERCENT` | 0–100 的浏览器稳定哈希灰度比例 |
| `VITE_UI_V2_DEFAULT` | 未保存个人偏好时的默认入口；默认 `true`，即进入 V2 |
| `VITE_UI_V2_1_SHORT_DRAMA_ENABLED` | V2.1 短剧项目菜单和路由开关，默认启用 |

开发环境启用方式：

```bash
cd frontend
cp .env.example .env.local
# 默认已启用；如从旧配置升级，将 VITE_UI_V2_ENABLED 和 VITE_UI_V2_DEFAULT 改为 true
npm run dev
```

访问根路径 `/` 或登录成功后默认进入 `/v2`。用户仍可通过 V2 顶部的“切换旧版”进入 `/v1`，并保留个人选择。

Windows PowerShell 使用 `Copy-Item .env.example .env.local`。生产回退时将总开关设为 `false` 并重新构建前端，后端数据和任务无需回滚。

## 环境变量

所有后端环境变量以 `COMFY_CONSOLE_` 开头。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `COMFY_CONSOLE_APP_NAME` | `comfyui-console` | 应用名称 |
| `COMFY_CONSOLE_VERSION` | `0.5.1` | API 显示版本 |
| `COMFY_CONSOLE_DEBUG` | `true` | 调试模式，生产应设为 `false` |
| `COMFY_CONSOLE_SHORT_DRAMA_ENABLED` | `true` | V2.1 短剧模块运行开关；关闭后状态接口会通知前端回退 |
| `COMFY_CONSOLE_STORY_WORKER_POLL_SECONDS` | `1` | 独立 Story Worker 的队列轮询间隔（秒） |
| `COMFY_CONSOLE_STORY_WORKER_TIMEOUT_SECONDS` | `300` | 创作任务心跳超时回收阈值（秒） |
| `COMFY_CONSOLE_STORY_WORKER_MAX_RETRIES` | `2` | Worker 中断后的自动恢复次数上限 |
| `COMFY_CONSOLE_DATABASE_URL` | `sqlite:///./data/app.db` | SQLAlchemy 数据库地址 |
| `COMFY_CONSOLE_STORAGE_PATH` | `./data/resources` | 素材存储目录 |
| `COMFY_CONSOLE_ACCEL_REDIRECT_PREFIX` | 空（Docker 为 `/internal-media`） | 可选 Nginx `X-Accel-Redirect` 内部路径前缀，启用后由 Nginx 零拷贝直出媒体 |
| `COMFY_CONSOLE_SECRET_KEY` | 开发默认值 | JWT 签名密钥，生产必须修改 |
| `COMFY_CONSOLE_ALGORITHM` | `HS256` | JWT 算法 |
| `COMFY_CONSOLE_ACCESS_TOKEN_EXPIRE_MINUTES` | `43200` | 登录访问令牌有效期，默认 30 天 |
| `COMFY_CONSOLE_REFRESH_TOKEN_EXPIRE_MINUTES` | `43200` | 刷新令牌有效期，默认 30 天 |
| `COMFY_CONSOLE_ADMIN_USERNAME` | `admin` | 首次启动管理员用户名 |
| `COMFY_CONSOLE_ADMIN_PASSWORD` | `admin123` | 首次启动管理员密码 |

`COMFY_CONSOLE_CORS_ORIGINS` 是列表类型。生产环境通常由同域 Nginx 代理，无需浏览器跨域；如果前后端分开部署，需要按 Pydantic Settings 支持的 JSON 列表格式配置允许来源。

## 数据和备份

Docker 默认持久化位置：

```text
backend/data/app.db             SQLite 数据库
backend/data/resources/         上传素材和生成结果
```

### 备份

建议先短暂停止后端，保证 SQLite 备份一致：

```bash
docker compose stop backend
```

然后复制整个 `backend/data` 目录到备份位置，完成后恢复：

```bash
docker compose start backend
```

生产环境建议定期执行自动备份，并同时备份数据库和素材目录，二者必须保持对应关系。

任务输出默认归档到用户素材库的：

```text
任务结果 / YYYY-MM / YYYY-MM-DD
```

同一天的任务结果直接存放在日期目录，任务归属通过素材详情中的生成参数以及任务资源关联查询，不再额外创建任务编号目录。

### 升级

1. 备份 `backend/data` 和 `backend/.env`。
2. 获取新版本代码。
3. 等待运行中的任务结束，再停止后端调度、构建镜像并迁移数据库。请在 Console 项目根目录执行，任一命令失败时先检查错误，再继续下一步。

```bash
docker compose stop backend
docker compose build
docker compose run --rm --no-deps backend alembic upgrade head
docker compose up -d
```

4. 运行 `docker compose ps`，确认 `frontend`、`backend` 和 `pose-gallery` 均已启动。访问后端 `/health`，再打开 `/gallery/studio` 检查登录和参考图库。

## 生产部署建议

- 将 `COMFY_CONSOLE_DEBUG` 设置为 `false`。
- 修改 JWT 密钥和默认管理员密码。
- 在前端 Nginx 之前配置 HTTPS（Nginx、Caddy 或 Traefik 均可）。
- 仅向可信网络开放后端 8000 端口；公网只开放 80/443 更安全。
- 使用防火墙限制 ComfyUI 8188 端口的访问来源。
- 定期备份数据库和素材文件。
- 大规模并发时评估 PostgreSQL、对象存储及独立队列。
- 根据 GPU 显存为每个节点设置合理的最大并发，初始建议为 1。

如果不希望后端 8000 端口直接暴露，可从 `docker-compose.yml` 删除后端 `ports`，只通过前端 Nginx 的 `/api` 和 `/ws` 访问后端。

## 常见问题

### 节点测试失败或任务一直等待

1. 从后端运行环境访问 `/system_stats`，确认网络连通。
2. Docker 部署不要使用宿主机的 `127.0.0.1:8188`。
3. 确认节点已启用、并发数大于 0。
4. 检查 ComfyUI 是否监听外部地址及防火墙规则。
5. 查看后端日志：`docker compose logs -f backend`。

### ComfyUI 执行成功，但平台任务失败

通常发生在输出回收阶段。检查：

- ComfyUI `/history/{prompt_id}` 是否可访问。
- 输出节点是否在工作流输出映射中。
- `/view` 返回的文件是否可下载。
- 后端是否有写入 `backend/data/resources` 的权限。
- 磁盘空间是否充足。

### 视频没有首帧或不能播放

- 确认后端环境安装了 FFmpeg 和 FFprobe。
- 检查视频编码是否被浏览器支持。
- 查看资源接口是否成功返回文件和缩略图。
- Docker 镜像已经安装 FFmpeg，修改镜像后需重新构建。

### 修改 `.env` 后没有生效

重建或重启后端容器：

```bash
docker compose up -d --force-recreate backend
```

管理员账号已经存在时，修改种子密码不会覆盖数据库中的现有密码。

### V2 菜单没有显示或访问 `/v2` 返回 V1

V2 是前端构建时开关，修改 `frontend/.env.local` 后必须重新构建前端：

```bash
docker compose up -d --build frontend
```

确认 `VITE_UI_V2_ENABLED=true`，并检查 `VITE_UI_V2_ROLLOUT_PERCENT` 没有设置为 `0`。

### 有排队任务时登录缓慢或任务停止执行

当前版本已将 Dispatcher 放到独立线程。管理员进入 V2“系统配置 → 运行监控”检查：

- 调度器是否显示“运行中”并持续更新心跳。
- ComfyUI 节点是否在线，最近探测错误是什么。
- 是否存在长期停留在 `DISPATCHING`、`QUEUED` 或 `RUNNING` 的任务。
- 必要时对异常任务执行“释放执行槽”或“重新提交”。

如果整个调度器未运行，检查后端启动日志中的 `Dispatcher started`，并重启后端服务。

### 端口冲突

修改 `docker-compose.yml` 左侧宿主机端口。例如：

```yaml
ports:
  - "6799:80"
```

此时 Web 访问地址变为 `http://服务器IP:6799/`。

## API 与文档

- 在线 API 文档：后端启动后访问 `/docs`。
- [系统架构](docs/architecture.md)
- [功能清单](docs/feature-list.md)
- [功能详细规格](docs/feature-specification.md)
- [开发计划](docs/development-plan.md)
- [部署说明](docs/deployment.md)
- [V2 产品、界面详细设计与开发计划](docs/v2-product-ui-development-plan.md)
- [V2 开发执行计划](docs/v2-development-execution-plan.md)
- [V2 Iteration 1 验收记录](docs/v2-iteration-1-acceptance-2026-08-13.md)
- [V2 Iteration 2 验收记录](docs/v2-iteration-2-acceptance-2026-08-13.md)
- [V2 Iteration 3 验收记录](docs/v2-iteration-3-acceptance-2026-08-13.md)
- [V2 Iteration 5 验收记录](docs/v2-iteration-5-acceptance-2026-08-13.md)
- [V2 Iteration 6 验收记录](docs/v2-iteration-6-acceptance-2026-08-13.md)
- [V2 Iteration 7 验收记录](docs/v2-iteration-7-acceptance-2026-08-13.md)
- [V2 Iteration 8 验收记录](docs/v2-iteration-8-acceptance-2026-08-13.md)

## 安全说明

本项目能够连接 ComfyUI、上传文件并执行工作流。请只配置可信的 ComfyUI 节点和工作流，不要将默认密码、JWT 密钥或未受保护的 ComfyUI API 暴露到公网。

## License

仓库当前未提供独立许可证文件。正式分发或开源前，请补充明确的 License。
