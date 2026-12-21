# comfyui-console 部署指南

## 开发模式

### 后端
```bash
cd backend
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

### 前端
```bash
cd frontend
npm install
npm run dev                   # http://127.0.0.1:5173
```

### 测试
```bash
cd backend && pytest
```

## Docker Compose 部署

### 前置条件
- Docker 20+ 与 Docker Compose v2+
- 本机或远程 ComfyUI 实例运行正常（默认 `http://127.0.0.1:8188`）

### 步骤

1. 配置后端环境变量：
   ```bash
   cp backend/.env.example backend/.env
   # 编辑 .env，至少修改 COMFY_CONSOLE_SECRET_KEY
   ```

2. 一键启动：
   ```bash
   docker compose up -d --build
   ```

3. 访问 `http://<服务器IP>` 即可使用。

4. 查看日志：
   ```bash
   docker compose logs -f backend
   docker compose logs -f frontend
   ```

5. 停止：
   ```bash
   docker compose down
   ```

### 数据持久化与独立网络
- PostgreSQL 数据库：`pg-data` 命名卷（Docker Compose 默认使用 PostgreSQL 18；本地开发仍支持 SQLite `backend/data/app.db`）
- 资源文件：`backend/data/resources/`（宿主机挂载卷）
- 独立容器网络：`docker-compose.yml` 与 `docker-compose.hub.yml` 均默认创建独立桥接网络 `comfyui-console-net`（子网 `COMFY_DOCKER_SUBNET`，默认 `10.88.100.0/24`），避免与宿主机其他 Docker 项目冲突或干扰局域网 ComfyUI 路由。

### 预构建镜像部署与在线升级（v0.5.0+）
- 如需直接拉取 Docker Hub 预构建镜像并启用管理员「系统设置 → 在线升级」，可使用 `docker-compose.hub.yml` 启动（含 `updater` 伴随容器）：
  ```bash
  docker compose -f docker-compose.hub.yml up -d
  ```
- 升级前建议先备份 PostgreSQL 数据库与 `backend/data/resources/`，并在升级后执行 `docker compose run --rm --no-deps backend alembic upgrade head` 确保迁移至最新版本（v0.5.1 对应 `0046_perf_composite_indexes`）。
- v0.5.1+ 默认通过 `frontend` 只读挂载 `./backend/data/resources:/srv/media/resources:ro` 与后端 `COMFY_CONSOLE_ACCEL_REDIRECT_PREFIX=/internal-media` 开启 Nginx `X-Accel-Redirect` 零拷贝视频/缩略图直出；若手动维护独立 `docker-compose.yml`，升级时请同步这两项配置以获得最佳媒体加载与拖动体验（未配置时自动回落后端 Range 206 流式输出）。

### ComfyUI 节点配置
启动后在「节点管理」页面添加 ComfyUI 节点：
- 名称：本地节点
- HTTP 地址：`http://127.0.0.1:8188`（或远程地址）
- WebSocket 地址：`ws://127.0.0.1:8188/ws`
- 并发数：1（视显存而定）

### 默认管理员
首次启动自动创建：`admin / admin123`，请在生产环境中及时修改密码。

## 生产环境注意事项

1. **修改密钥**：`COMFY_CONSOLE_SECRET_KEY` 必须改为随机值
2. **修改管理员密码**：登录后在用户管理中修改
3. **HTTPS**：在 nginx 前面加 TLS 终端（Caddy / Traefik / nginx + certbot）
4. **PostgreSQL**：高并发场景建议切换到 PostgreSQL
5. **Redis**：队列性能瓶颈时切换 `QueueProvider` 为 Redis Streams
6. **MinIO/S3**：资源量大时切换 `StorageProvider` 为 S3 兼容存储
7. **ffmpeg**：视频抽帧功能需要后端环境安装 ffmpeg（Docker 镜像基于 python:3.11-slim，需在 Dockerfile 中添加 `apt-get install ffmpeg`）

## AI 助手（Iris）灰度配置

AI 助手为可选模块（docs/v4-ai-assistant-product-plan.md §5.10/§5.11），**默认完全关闭**——未开启时 `/api/v2/assistant/*` 返回 404，前端不挂载任何 UI，对既有功能零影响。

### 配置项

后端（环境变量前缀 `COMFY_CONSOLE_`，见 `backend/app/config.py`）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `COMFY_CONSOLE_ASSISTANT_ENABLED` | `false` | 总开关；`false` 时助手路由整体 404 |
| `COMFY_CONSOLE_ASSISTANT_TOOLS_ENABLED` | `l1` | 工具等级：`l0` 仅只读查询；`l1` 加生成提案；`l2` 加计划单；`l3` 加高危与 admin 工具 |
| `COMFY_CONSOLE_ASSISTANT_RATE_LIMIT_PER_HOUR` | `40` | 每用户每小时对话轮次上限（rolling 1h，计数落库重启不丢） |
| `COMFY_CONSOLE_ASSISTANT_PLAN_MAX_STEPS` | `8` | 计划单最多步骤数 |
| `COMFY_CONSOLE_ASSISTANT_PLAN_WAIT_TIMEOUT_MIN` | `15` | 计划单 wait 步最长等待（分钟） |
| `COMFY_CONSOLE_ASSISTANT_MAX_TOOL_ROUNDS` | `8` | 单轮对话最多工具调用轮数 |
| `COMFY_CONSOLE_ASSISTANT_CONTEXT_MESSAGES` | `20` | 注入的历史消息条数 |
| `COMFY_CONSOLE_ASSISTANT_TOOL_RESULT_LIMIT` | `10` | 列表工具单次返回上限 |
| `COMFY_CONSOLE_ASSISTANT_ACTION_TTL` | `900` | 确认提案有效期（秒） |

前端（`frontend/.env.*`）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `VITE_AI_ASSISTANT_ENABLED` | `false` | 前端开关；`false` 时不渲染悬浮球与面板 |

使用前还需在 **系统配置 → AI 模型** 中配置至少一个启用的文本供应商（OpenAI 兼容 `chat/completions` 端点），否则对话返回 503「未配置 AI 服务商」。

### 灰度顺序（建议）

1. **本地/测试环境**：后端与前端开关同时置 `true`，`TOOLS_ENABLED=l0`（纯只读）验证一周；
2. **单管理员试用**：`TOOLS_ENABLED=l1`，开放生成提案与两阶段确认；
3. **全员开放**：确认用量与配额（`RATE_LIMIT_PER_HOUR`）合适后，按需升级 `l2`（计划单）/ `l3`（高危+admin，仅管理员可用 admin 工具）。

### 回滚

任一阶段出问题：把 `COMFY_CONSOLE_ASSISTANT_ENABLED` 改回 `false`（或前端 `VITE_AI_ASSISTANT_ENABLED=false`）并重启即可——UI 立即消失、API 立即 404；`assistant_*` 六张表数据保留，不影响其他模块，无需数据迁移。