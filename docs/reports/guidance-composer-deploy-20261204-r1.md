# 作业指导紧凑布局部署记录

2026-12-04 更新本机 8000 的通用、ERP、MES 三个工作区。作业指导在查询前只显示标题与工单信息，结果返回后展开正文和引用，切换工序后收起。新对话输入框紧接「最近对话」，已有消息照常显示。

## 部署与核验

- 镜像 `enterprise-knowledge-manufacturing:frontend-20261204-composer-r1` 基于上一版 `frontend-20261204-guidance-r1`，只替换 `app.js`、`index.html` 和 `styles.css`。
- Compose 仅重建 `knowledge`、`erp` 和 `mes` 三个应用容器。保留原网关、Worker、数据库和文件卷配置。
- 84 项前端测试通过。独立预览用演示数据验证了桌面、窄屏、新对话、查询后展开及切换工序后收起。
- 三个应用容器均健康。8000 的 `/`、`/erp/`、`/mes/` 共通过 18 项 HTTP 检查，覆盖 HTML、CSS、JavaScript 的 SHA-256、工作区前缀、就绪状态与未登录访问控制。

## 本机启动与回退

在仓库根目录使用同一基础 Compose 和本次覆盖文件启动三个应用容器。

```powershell
docker compose -f tmp/unified-workspace-8000-20261114-r1/compose.json -f tmp/guidance-composer-deploy-20261204-r1/compose.override.json up -d --no-deps --pull never --wait knowledge erp mes
python tmp/guidance-composer-deploy-20261204-r1/verify.py
```

回退时切换到上一版覆盖文件，再运行对应的 HTTP 核验。

```powershell
docker compose -f tmp/unified-workspace-8000-20261114-r1/compose.json -f tmp/guidance-compact-deploy-20261204-r1/compose.override.json up -d --no-deps --pull never --wait knowledge erp mes
python tmp/guidance-compact-deploy-20261204-r1/verify.py
```

以上 `tmp/` 路径指本机现有部署文件。GitHub 保存前端源码和本记录。
