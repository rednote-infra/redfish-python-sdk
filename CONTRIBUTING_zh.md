# 贡献指南

[English](CONTRIBUTING.md) | [中文](CONTRIBUTING_zh.md)

欢迎为 redfish-python-sdk 贡献错误修复、测试、文档、标准 Redfish API 和厂商适配。

## 报告问题或提出改进

**Issue 的标题和正文必须使用英文。**

提交新 Issue 前，请先搜索[已有 Issue](https://github.com/rednote-infra/redfish-python-sdk/issues)
和 PR，避免重复。使用 Issue 模板说明问题、预期行为和最小复现步骤。
设备相关问题还应提供 SDK 与 Python 版本、BMC 厂商和固件版本，以及能够说明问题的脱敏响应。

不要在 Issue、PR、测试数据或提交中包含凭据、令牌、私有地址、设备标识符或未经脱敏的本地日志。

## 准备开发环境

将仓库 Fork 到自己的 GitHub 账户，再克隆自己的 Fork。
将下面的 `YOUR_GITHUB_USERNAME` 替换为你的账户名：

```bash
git clone https://github.com/YOUR_GITHUB_USERNAME/redfish-python-sdk.git
cd redfish-python-sdk
git remote add upstream https://github.com/rednote-infra/redfish-python-sdk.git

python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]" build
```

Python 3.9 是最低支持版本，也是 CI 的验证版本。新增代码须保持 Python 3.9 兼容。

## 使用 Issue 分支

在官方仓库创建或复用 Issue。`origin` 指向自己的 Fork，
`upstream` 指向官方仓库 `rednote-infra/redfish-python-sdk`。
将下面的 `ISSUE_NUMBER` 替换为对应的 Issue 编号：

```bash
git switch main
git fetch upstream
git merge --ff-only upstream/main
git switch -c issue/ISSUE_NUMBER
```

每次变更应聚焦当前 Issue。同一项工作的后续修改应复用已有 Issue、分支和未合并的 PR。
无关清理、格式调整、重构和依赖变更应单独处理。

## 遵循现有实现

- 保持公开方法签名、返回类型、异常和导入路径向后兼容。确需破坏兼容性时，应先与维护者讨论。
- 实现行为变更之前，先新增或更新离线回归测试。
- 已知 API 契约使用明确的响应模型，并保留 Redfish 字段别名；真正动态的 OEM 数据在对应边界处理。
- Client 方法负责入口，共享执行逻辑放在 Manager 层，厂商差异放在
  `redfish_sdk/managers/oem_extractors/`。
- 领域值和协议值复用命名常量或枚举。
- 保留可用的下游错误消息。诊断展示边界复用现有凭据脱敏逻辑，不修改原始响应数据。
- 标识符、注释、文档字符串、日志消息、错误消息和提交信息使用英文。

## 验证变更

开发时运行与变更相关的测试。提交前运行与 [CI](.github/workflows/ci.yml) 一致的检查：

```bash
python -m ruff check redfish_sdk
python -m compileall -q redfish_sdk
python -m pytest --ignore=tests/test_real_bmc.py --strict-markers -ra
python -m build
git diff --check
```

所有离线测试必须通过，CI 还会拒绝跳过的离线测试。变更需要的离线测试数据应一并提交。
说明实际执行的验证命令，并区分离线测试结果和真实设备验证结果。

`tests/test_real_bmc.py` 是独立的集成测试，只能在已获授权且可访问的 BMC 上运行。
通过环境变量 `BMC_IP`、`BMC_USER`、`BMC_PASSWORD` 获取连接信息。
不要同时输出这三个值，也不要将其提交到仓库；分享诊断信息前应先脱敏。

## 提交 Pull Request

**PR 的标题和正文必须使用英文。**

提交当前范围内的修改，并将 Issue 分支推送到自己的 Fork：

```bash
git push -u origin issue/ISSUE_NUMBER
```

从自己的 Fork 向 `rednote-infra/redfish-python-sdk:main` 提交 PR。
说明解决的问题、变更后的行为、兼容性影响和验证结果，并关联对应 Issue；
适用时使用 `Closes #ISSUE_NUMBER`。PR 由维护者审核和合并。

只有任务明确要求修改 README 或 changelog 时，才改动这些文件。
本项目使用 [BSD 3-Clause 许可证](LICENSE)。
