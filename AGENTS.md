# DocPilot 会话指南

DocPilot 是合同档案管理与智能检索平台。SOPilot 和制造业的旧记录仅供历史追溯。数据库中的 `knowledge_bases` 仍用于合同库授权。

## 开始工作

- 用 `git status --short --branch` 和 `git worktree list` 确认当前分支和工作目录。保留用户及其他会话的改动，只暂存本次任务涉及的文件。
- 按需读 [项目说明](README.md)、[开发指南](DEVELOPMENT.md) 或 [架构与阶段计划](CONTRACT_PLATFORM_V1.md)。以当前检出的代码判断功能，以实际部署配置判断运行版本。
- 合同服务从 [main.py](backend/app/contracts/main.py) 进入。内置工作台在 [static/](backend/app/contracts/static/)。若有 `frontend/package.json`，独立前端从 `frontend/src/main.ts` 进入。先确认任务针对哪套界面。

## 数据与权限

- Keycloak 用 `sub` 绑定用户，租户、部门和合同库授权决定可见范围。保留既有绑定和合同数据，修改查询、引用或历史记录时检查越权和撤权场景。
- [Qwen 主题解析和辅助选句](deploy/contracts/analysis.md) 默认关闭，分别由用户在当次请求明确授权。解析可能在检索前发送问题，选句还会发送证据。翻页和追问不继承授权。
- 不输出或提交真实合同、凭据、私有配置、数据库备份及离线归档。注意 `.env`、`.secrets/`、`tmp/` 和本机笔记。

## 验证与交付

- 按改动运行相关测试。纯文档改动检查链接和路径。集成测试用隔离环境，部署参考 [deploy/contracts/](deploy/contracts/README.md)，避免误用本机根目录的 Compose。
- 按本次任务授权操作。日常开发保留现有服务、卷和索引，不自动部署、调用付费模型或推送。评测保留原始题集、评分口径、响应和追踪记录，新结果单独保存。
- 提交信息用中文。汇报验证范围与未验证项。此文件只保留长期有效的协作说明，单次验收、部署记录和临时授权另存。
