# case-workbench RUNBOOK

一页运维与接手手册，说明环境隔离、启动、鉴权、WAL 备份/恢复、生成预算熔断与常见路径覆盖。

## 1. 环境与数据分离

- 当前工作树默认根目录下的 `case-workbench.db` 是**空测试库**（业务表均为 0 行），请勿把生产/真实案例库直接放进临时 worktree。
- 生产真实库与案例目录须由操作者在启动环境显式传入：

| 环境变量 | 用途 | 默认行为 |
| --- | --- | --- |
| `CASE_WORKBENCH_DB_PATH` | SQLite 主库绝对路径 | `<repo>/case-workbench.db` |
| `CASE_WORKBENCH_SCAN_ROOTS` | 案例照片扫描根目录（多目录按系统分隔符） | 见下方硬编码路径 |
| `CASE_WORKBENCH_TOOL_RUN_ROOT` | 工具中心图片运行产物目录 | `<repo>/case-workbench-ai/tool-runs` |
| `CASE_WORKBENCH_VIDEO_RUN_ROOT` | 视频运行产物目录 | `<repo>/case-workbench-ai/video-runs` |
| `CASE_WORKBENCH_BRAND_LOGO_DIR` | 品牌 Logo 上传历史目录 | `<DB_PATH 同级>/brand-logos` |
| `CASE_WORKBENCH_DIRECT_ENV_FILE` | Direct 生图/生视频 API 配置文件 | 见下方硬编码路径 |

## 2. 启动命令与端口约定

- 后端（默认 `127.0.0.1:5291`）：
  ```bash
  ./start.sh
  ```
- 前端开发服（默认 `127.0.0.1:5175`，代理 `/api` 与 `/healthz` 到 `5291`）：
  ```bash
  cd frontend && npm run dev
  ```
- E2E / 隔离测试端口：默认 `5292`（CORS 已同时放行 `5175` 与 `5292`，可用 `CASE_WORKBENCH_CORS_ORIGINS` 逗号分隔追加）。

## 3. 鉴权与非本机暴露红线

- 绑定 `127.0.0.1` / `localhost` / `::1` 时，默认免 token（且拒绝带 `X-Forwarded-For` 或非 loopback `client.host` 的直连请求，返回 `403`）。
- 绑定 `0.0.0.0` 或经局域网/隧道/反向代理暴露时，**必须**同时设置 `CASE_WORKBENCH_API_TOKEN`（否则 `start.sh` 与后端启动都会直接拒绝退出）：
  ```bash
  HOST=0.0.0.0 CASE_WORKBENCH_API_TOKEN='<strong-random-token>' ./start.sh
  ```
- 客户端需携带 `Authorization: Bearer <token>` 或 `X-API-Token: <token>`；`/healthz` 保持免鉴权供存活探测。

## 4. SQLite WAL 在线备份与恢复

- 因数据库启用了 `WAL` 模式，**禁止直接 `cp` 拷贝运行中的 `.db` 文件**。请使用在线一致性备份脚本：
  ```bash
  .venv/bin/python scripts/backup_db.py \
    --db /path/to/case-workbench.db \
    --out-dir /path/to/backups \
    --keep 14 \
    --json
  ```
- 脚本使用 `sqlite3.Connection.backup()` 写入临时文件，执行 `PRAGMA quick_check` 校验为 `ok` 后原子落盘，并自动保留最近 `--keep` 份。
- 定时示例（每日 03:30 cron）：
  ```cron
  30 3 * * * cd /path/to/case-workbench && .venv/bin/python scripts/backup_db.py --db /path/to/case-workbench.db --out-dir /path/to/backups --keep 14 >> /path/to/backups/backup.log 2>&1
  ```
- 恢复步骤：停止后端服务 → 校验备份文件 `sqlite3 backup.db 'PRAGMA quick_check;'` 返回 `ok` → 替换主库文件并删除旧的 `.db-wal` / `.db-shm` → 重启服务并确认 `/healthz`。
- 案例原始照片目录请独立使用增量 `rsync` 备份，不要与 SQLite 混打包。

## 5. 生成调用次数与预算熔断闸

统一生图（`direct_images_edits` / `direct_images_generations`）与生视频（`submit_video_task`）出口已接入 `generation_usage_log` 预算硬闸；超限返回 HTTP `429`。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CASE_WORKBENCH_GEN_DAILY_CALL_LIMIT` | `200` | UTC 当日总调用次数上限（`<=0` 不限） |
| `CASE_WORKBENCH_GEN_DAILY_BUDGET_USD` | `50.0` | UTC 当日估算美元预算上限（`<=0` 不限） |
| `CASE_WORKBENCH_GEN_MAX_ATTEMPTS_PER_TASK` | `9` | 单任务 `retry × fallback` 总尝试次数上限（`<=0` 不限） |
| `CASE_WORKBENCH_GEN_IMAGE_EST_USD` | `0.05` | 单次生图尝试估算单价（USD） |
| `CASE_WORKBENCH_GEN_VIDEO_EST_USD` | `0.30` | 单次生视频提交估算单价（USD） |

- 查看当日用量与限额：`GET /api/system/budget`（带 token 若已启用鉴权）。
- 命中 `429` 后先核查是否有批量任务/重试风暴，再决定等待次日 UTC 重置或临时调高对应环境变量。

## 6. 已知默认本机路径与排查

以下路径仍为跨项目默认绝对路径，换机或目录迁移时请通过对应环境变量覆盖：
- `PS_AUTOMATION_ENV`（默认 `/Users/a1234/Desktop/飞书Claude/claude-feishu-bridge/.env`）→ 用 `CASE_WORKBENCH_DIRECT_ENV_FILE` / `CASE_WORKBENCH_PS_ENV_FILE` 覆盖
- `PS_ENHANCE_SCRIPT`（默认 `/Users/a1234/Desktop/飞书Claude/skills/case-layout-board/scripts/case_layout_enhance.js`）→ 用 `CASE_WORKBENCH_PS_ENHANCE_SCRIPT` 覆盖
- `scanner.DEFAULT_ROOTS`（默认 `/Users/a1234/Desktop/飞书Claude/...`）→ 用 `CASE_WORKBENCH_SCAN_ROOTS` 覆盖
- `brand_logos.BRAND_META` 默认 Logo 路径 → 通过前端上传或 `CASE_WORKBENCH_BRAND_LOGO_DIR` 覆盖
