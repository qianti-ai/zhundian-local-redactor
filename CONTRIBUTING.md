# 一起改进准典本地脱敏

欢迎反馈问题、完善说明、补充虚构测试样本，也欢迎提交代码。不会编程也可以参与。

## 不会写代码，怎样反馈

先看 [常见问题](docs/常见问题.md)，再到 [Issues](https://github.com/qianti-ai/zhundian-local-redactor/issues) 选择“使用问题或错误”。说明以下内容即可：

- 使用 Windows 还是 Mac，以及系统版本；Mac 请注明 Apple 芯片或 Intel。
- 程序版本、文件格式，以及按了哪些按钮。
- 希望出现什么结果，实际出现什么结果；有错误提示时可贴提示或错误代码。
- 如果能重现，提供一小段**自己编造的内容**。例如把公司改为“示例科技有限公司”、联系人改为“张三”，再确认问题仍然存在。

**不要上传客户合同、身份证件、真实账号、签名印章、事项备份、还原字典、密码或访问令牌。** 图片也可能暴露文件名、客户姓名和正文；提供截图前请逐处检查。不能安全构造示例时，先描述现象，不必附文件。

涉及泄露、越权、解密或代码执行的问题，请按 [安全问题报告方式](SECURITY.md) 私下报告，不要先发公开 Issue。

## 提交代码

1. Fork 仓库，在自己的分支修改；建议一个 Pull Request 解决一件事。
2. 按 [开发与构建说明](docs/开发与构建.md) 准备环境。
3. 解释改动解决什么问题，并补充能证明修复有效的虚构样本。纯文案修正不要求增加测试。
4. 运行与改动相关的测试，在 Pull Request 中写明结果和未测试的平台。

不下载模型和 LibreOffice 也可以运行下面这组快速检查：

```bash
uv sync --frozen --no-group model-build
uv run --frozen --no-group model-build python -m pytest -q tests/test_core.py tests/test_detection_rules.py tests/test_account_detection.py tests/test_account_validation.py tests/test_resegment_engine.py tests/test_mac_packaging.py tests/test_mac_provision.py tests/test_release_integrity.py tests/test_portable_assets.py tests/test_mac_transfer.py::test_archive_preserves_command_execute_mode_and_utf8 tests/test_mac_transfer.py::test_transfer_manifest_rejects_changed_file_and_escape
```

这组检查覆盖加密存储、替换还原、号码规则、实体拆分和部分打包逻辑；缺少 NER 模型时会明确跳过相关测试。**检查通过不代表已经完成 OCR、文档转换、真实界面或断网验收。** 改动这些能力时，需要准备完整资源并执行相应集成测试。

## 项目约定

- 程序运行时不自动下载模型、不调用云端识别、不增加遥测或自动上传；构建时下载与日常处理要分开。
- 保留人工复核、失败阻止导出和未知占位符不猜测还原的行为。
- 区分“识别错误”与“用户选择保留真实信息”，不要把后者直接当作训练负例。
- 不在日志中记录原文、原词、密码和字典；错误反馈应能说明操作结果，而不泄露材料。
- 模型、资源或依赖变更须记录来源、版本、摘要与许可，运行包必须携带相应说明。
- Windows 与 Mac 的路径、权限、子进程和打包方式不同；没有执行的平台请写明“未验证”。

本项目自有代码使用 [Apache-2.0](LICENSE)。提交贡献时，请确认你有权提供相应内容；第三方片段保留来源与许可。Logo 和名称的使用范围见 [品牌说明](BRANDING.md)。
