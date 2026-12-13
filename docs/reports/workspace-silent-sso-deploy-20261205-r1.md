# 工作区切换静默登录部署记录

2026-12-05 更新本机 8000 的通用、ERP、MES 工作区。已登录用户从工作区选择器切换时，读取目标工作区的登录配置，以目标客户端和目标回调路径发起一次 `prompt=none` 授权。回调沿用 PKCE、状态校验和目标工作区各自的存储键。需要交互时停在目标工作区的现有登录入口。令牌继续只保存在页面内存，权限继续由目标工作区 API 校验。

## 部署与验证

- 应用镜像 `enterprise-knowledge-manufacturing:frontend-20261205-sso-r1` 基于 `frontend-20261204-composer-r1`，只替换 `app.js` 和 `auth.js`。三个应用容器通过健康检查。部署范围限于三个应用容器，沿用原网关、Worker、Keycloak 和数据配置。
- 88 项前端测试通过，覆盖六个切换方向、目标客户端和回调路径、`login_required` 回退、配置加载失败及主动退出与切换并发。
- 8000 的三个入口共通过 21 项 HTTP 检查，覆盖 HTML、CSS、两个 JavaScript 文件的 SHA-256、工作区前缀、就绪状态和未登录访问控制。
- 使用现有只读测试账号在实际 Keycloak 完成通用↔ERP、通用↔MES、ERP↔MES 共六个方向。切换后各目标工作区可直接读取该账号有权访问的知识库。
- 在独立 Keycloak 账号页结束同一测试会话，保留原工作区的页面内存态，复现服务端会话失效。切换至 ERP 停在原登录入口，刷新后仍停留在 ERP。该验证通过结束测试会话触发，未等待自然空闲超时。
- 重新登录后，从 ERP 主动退出，再切换 MES 和通用，两处均显示登录入口。

## 本机启动与回退

在仓库根目录使用本次覆盖文件启动三个应用容器并复核。

```powershell
docker compose -f tmp/unified-workspace-8000-20261114-r1/compose.json -f tmp/workspace-silent-sso-deploy-20261205-r1/compose.override.json up -d --no-deps --pull never --wait knowledge erp mes
python tmp/workspace-silent-sso-deploy-20261205-r1/verify.py
```

回退时改用上一版覆盖文件并运行对应核验。

```powershell
docker compose -f tmp/unified-workspace-8000-20261114-r1/compose.json -f tmp/guidance-composer-deploy-20261204-r1/compose.override.json up -d --no-deps --pull never --wait knowledge erp mes
python tmp/guidance-composer-deploy-20261204-r1/verify.py
```

以上 `tmp/` 路径指本机现有部署文件。GitHub 保存前端源码、回归测试与本记录。
