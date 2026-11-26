# 参与开发

欢迎补充球队别名、修复上游数据解析、改进 AstrBot 接入或报告问题。

1. 先查看现有 Issue，描述复现步骤、插件/AstrBot/Python 版本和数据源。
2. 提供最小化、去标识的样本；不要附 API Key、聊天记录、会话 ID 或完整第三方文章。
3. 为行为变化添加回归测试，默认测试不得联网或调用模型。
4. 提交前运行 `python -m ruff check .`、`python -m ruff format --check .` 和 `python -m pytest -q`。
5. 如修改第三方数据字段，更新 `providers.py`、相关测试和 README 中的边界说明。

代码注释和日志使用英文，用户可见说明优先使用中文。提交采用 `feat:`、`fix:`、`docs:` 等 conventional commit 前缀。

贡献按仓库 AGPL-3.0-only 许可提供；引用他人代码时须保留原许可和归属。
