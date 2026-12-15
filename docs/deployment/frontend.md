# 前端入口部署与回退

[开发说明](../../frontend/README.md) · [基础部署](README.md) · [运行维护](operations.md) · [隔离验证](../evaluation/frontend-acceptance.md)

本页描述从单镜像工作台迁移至独立前端的步骤。现有站点切换需另行批准。以下命令只作为运维示例，不应对照端口猜测正在运行的 Compose 项目。

## 请求与配置

```text
浏览器 ── 127.0.0.1:8012 ── frontend:8080（Caddy）
                              ├── /、/assets/*、/FONT-OFL.txt
                              └── /api/*、/ui/config、/health/ready ── api:8000
浏览器 ── Keycloak 公开 issuer（授权、换码、刷新、退出）
Prometheus ── api:8000/metrics
```

| 设置 | 位置与约束 |
| --- | --- |
| `CONTRACT_PORT` | 前端在 IPv4 回环发布的端口，基础默认 8012。容器内 API 端口不再映射到宿主机 |
| `CONTRACT_FRONTEND_IMAGE` | 独立前端标签，开发默认 `docpilot-frontend:local` |
| `CONTRACT_IMAGE` | Python API、Worker 及其他应用进程使用的镜像。切换入口只涉及 API 和前端，迁移及处理进程无需随前端重启 |
| `CONTRACT_OIDC_ISSUER` | API 与前端共享的公开地址。Caddy 启动时提取并校验源，网页 CSP 允许浏览器直连该源换码。完整 issuer 由 API 返回 |
| 客户端与身份绑定 | 保留现有 client ID、受众、JWKS、用户 sub 与租户映射。使用原回环入口时无需追加开发回调。新环境需分别配置登录回调、退出回调和 Web Origin |
| 上传与文件 | 前端从 `/ui/config` 读取字节上限。网关透传 multipart 和文件响应，FastAPI 保留文件校验及请求体额外 64 KiB 余量。Caddy 不挂载原件、数据库或私有配置目录 |

[前端镜像](../../deploy/docker/Dockerfile.frontend)采用 Node 构建阶段和非特权 Caddy 运行阶段。从仓库根目录构建，按[该镜像专用白名单](../../deploy/docker/Dockerfile.frontend.dockerignore)仅取前端源码、构建配置和 Caddy 入口。后端镜像不含网页、Node 或前端依赖。运行时配置、API 和首页禁缓存，带哈希的资源可长期缓存。未知地址、已移除的 `/ui/assets/*`、健康详情、指标和 OpenAPI 文档不会返回首页。部署默认使用根路径。外层代理须保留同源、回调 URI、Authorization、文件响应及状态码。

## 全新测试环境

使用[演示启动器](README.md)自动生成隔离项目，或按基础部署文档创建独立配置。手动启动前，确认镜像标签、端口、存储、身份域和网络都与现有应用分离。标准构建分别执行 `docker compose … build api` 和 `docker compose … build frontend`。两者都构建后再启动。仓库根目录下的其他 Compose 文件不属于这套流程。

从空环境建立服务需要原有迁移和身份初始化。已部署实例切换网页时不需要这些步骤。运行离线演示时必须同时准备前后端不同的镜像标签和全部依赖镜像。旧演示的 run.json 只有应用镜像，继续使用创建它的旧版工具管理。

## 已有实例切换前

1. 识别实际 Compose 项目名、配置文件顺序、profiles、环境文件、密钥挂载、网络、回环端口和卷。把这些信息与旧 API 镜像 ID、仓库摘要、源代码提交、登录回调、健康检查和回退命令保存在受限目录。记录时避免打印解析后的环境变量或完整容器配置。
2. 保留可启动的旧版。`c695f74` 包含内嵌工作台和原 API 端口映射，可用于重建基线。实际回退优先使用原部署保留的镜像及其原文件组合和私有配置。镜像引用必须可解析到同一 ID，避免使用会被下一次构建覆写的标签。
3. 在隔离环境以独立标签构建新镜像。检查网关只发布目标回环地址，API 没有主机端口。重点核对所有额外覆盖文件中的 `api.ports`，Compose 可能将列表合并。检查内部监控继续访问 `api:8000`。生产 API 与前端的公开 issuer 必须相同。
4. 使用合成资料完成登录、权限、上传、原件、版本差异、无授权查询、回看与回退演练。记录健康基线、数据和文件校验值，确认已有备份可用。正式切换前再次确认没有正在进行的上传、查询或复核提交，并安排短暂维护窗口。

## 已获批准后的切换顺序

以下 PowerShell 片段约定 `$currentStack` 和 `$previousStack` 是两套已经核对的 **Compose 参数数组**，均含相同项目名、准确的项目目录、全部环境文件、`-f` 及必要的 profile。两套配置分别固定双镜像和旧版 API 镜像。`$approvedOrigin` 是已批准的完整入口地址，不含末尾斜线。不得把一键演示的项目与凭据代入正式实例。

```powershell
docker compose @currentStack config --quiet
if ($LASTEXITCODE -ne 0) { throw "新配置检查失败" }
docker compose @previousStack config --quiet
if ($LASTEXITCODE -ne 0) { throw "回退配置检查失败" }
docker compose @currentStack up -d --no-build --pull never --no-deps --wait --wait-timeout 120 api
if ($LASTEXITCODE -ne 0) { throw "新 API 启动失败，按下节回退" }
docker compose @currentStack up -d --no-build --pull never --no-deps --wait --wait-timeout 120 frontend
if ($LASTEXITCODE -ne 0) { throw "新入口启动失败，按下节回退" }
Invoke-RestMethod -Uri "$approvedOrigin/health/ready"
```

先由内网 API 接替原 API，再由前端占用释放出的原端口。切换期间浏览器会短暂不可用。检查首页和带哈希资源的状态、配置字段、登录退出、业务 GET、原件鉴权和内部监控。刷新浏览器后重新登录。授权不足、正文错位、原件不一致、首次登录持续失败或无法加载静态文件时，停止后续发布并回退。不要把尚未完成的写请求自动重发。

## 回退到内嵌工作台

```powershell
docker compose @currentStack stop frontend
if ($LASTEXITCODE -ne 0) { throw "请核实前端状态与端口占用" }
docker compose @previousStack up -d --no-build --pull never --no-deps --wait --wait-timeout 120 api
if ($LASTEXITCODE -ne 0) { throw "旧 API 未能接替，请核实原镜像与配置" }
Invoke-RestMethod -Uri "$approvedOrigin/health/ready"
```

旧配置应让 API 重新发布原回环端口并提供 `/` 和 `/ui/assets/workspace.js`。检查原账号可登录退出，已有档案、版本、原件和权限可读。核对数据库和原件基线，单独说明维护窗口内的合法新增。保留两套镜像及停止的前端服务。应用回退不恢复 SQL、不降级数据库、不重建向量、不覆盖原件、不重置身份，不运行 `down -v`、`prune` 或 `--remove-orphans`。

如果已完成首次分离，后续纯网页变更可只更换 `CONTRACT_FRONTEND_IMAGE` 并更新 `frontend`。回退同理。API 契约改变时重新验证版本兼容性。
