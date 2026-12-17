# Apple 芯片 Mac 安装指南

[下载开源标准版 DMG](https://github.com/qianti-ai/zhundian-local-redactor/releases/download/v0.2.0-beta.6/ZhundianRedactor-0.2.0b6-macOS-arm64.dmg) · [下载校验值](https://github.com/qianti-ai/zhundian-local-redactor/releases/download/v0.2.0-beta.6/SHA256SUMS-macOS.txt)

点屏幕左上角的苹果菜单，选择“关于本机”。芯片应为 Apple M 系列（例如 M1、M2、M3、M4），系统需 macOS 14 或更高版本。本版未适配 Intel 芯片。GitHub 的原生安装检查使用 macOS 15。

[查看 GitHub 安装测试记录](https://github.com/qianti-ai/zhundian-local-redactor/actions/runs/49984718338) · [本次 DMG 的构建源码](https://github.com/qianti-ai/zhundian-local-redactor/tree/af73b9686c7e4868e6d233173d18e5635f40f0c7)

## 三步安装

1. 双击刚下载的 `.dmg` 文件。
2. 把 **ZhundianRedactor.app** 拖到同一窗口里的 **Applications** 文件夹，等复制完成。
3. 推出“准典本地脱敏”磁盘映像，在“应用程序”中打开 **ZhundianRedactor**。无需安装 Python、Office 或额外模型。

本版供测试使用，建议先用虚构材料练习。自动识别会漏检或误报，外发前务必检查实际导出文件。新建事项并记住密码，导入一份文件后点“识别并复核”，再点“确认复核并生成预览”。[图文使用指南](docs/使用指南.md)中有逐步示例。

## 首次打开被系统拦截时

此版本使用临时签名，未使用 Apple Developer ID，也未经过 Apple 公证。GitHub 的自动测试没有模拟浏览器下载后的安全弹窗。

请确认下载来自本项目官方 GitHub 发布页。在“终端”输入 `shasum -a 256 `，在末尾留一个空格，把下载的 DMG 拖进终端并按回车。将输出的 64 位数字与字母和下载的校验值逐位比对。如不一致，请停止安装。

如果你确认来源和文件无误，了解风险且单位允许安装，请按 [Apple 官方说明](https://support.apple.com/zh-cn/102445) 在尝试打开后前往“系统设置 → 隐私与安全性”查看“仍要打开”。如果系统报告恶意软件、文件损坏，或单位设备不允许安装，请停止并联系管理员。无需关闭系统安全功能。

---

## 仅供需要从源码构建的开发者

使用本仓库主分支的源码。旧版构建包可能含已被上游替换的 LibreOffice 摘要。请使用新版构建脚本，保留校验步骤。开发环境首次准备需要联网，并建议预留 10 GB 以上可用空间。

打开 Mac“终端”，输入 `cd `（末尾有空格），把解压后的文件夹拖入终端，然后按回车。该文件夹应包含 `build-macos.command` 和 `pyproject.toml`。

### 准备源码运行环境

以下步骤使用标准版。环境准备完成后，用虚构样本即可在本机练习脱敏和还原，全程无需注册账号。

依次执行：

```bash
bash build-macos.command --prepare-only
bash launch-macos.command
```

准备脚本会下载固定版本的 uv、Python 3.12、运行依赖、所需资源和 Mac 版 LibreOffice，并检查资源。构建包中已有且校验通过的资源会复用。你不需要先安装 Python、Office 或 WPS。下载失败或校验不通过时，先解决提示的问题，再继续。

以后只需在同一文件夹执行 `bash launch-macos.command`。源码方式依赖此文件夹里的 `.venv` 和 `resources`，请完整保留。

### 生成 APP 和 DMG

在同一终端执行：

```bash
bash build-macos.command
```

也可双击 `build-macos.command`。若系统没有把它当成可执行文件，使用上面的终端方式即可，无需全局改变系统安全设置。

脚本会准备资源、构建 APP，并执行原生进程取消、虚构材料识别／导出／还原和界面启动检查。失败时不生成最终 DMG。成功后打开 `dist/macos`，本次构建子目录包含：

| 文件 | 用途 |
| --- | --- |
| `ZhundianRedactor.app` | Mac 程序，可放入“应用程序” |
| `ZhundianRedactor-0.2.0b6-macOS-arm64.dmg` | 用于复制、安装的磁盘映像 |
| `macos-build-report.json` | 本次构建与自动检查结果 |

`dist/macos/latest-build.json` 记录最近一次成功构建的文件位置。不要将失败过程中产生的中间文件当成完成版。

打开 DMG，把 APP 拖入“应用程序”，再从“应用程序”启动。APP 包含运行环境、模型、字体和转换组件，正常使用不依赖源码目录或外部 Office。

### 构建完成后检查什么

自动检查成功表示构建和内置样本通过，不等于所有文档或完整使用环境通过。请先使用仓库虚构样本，在真实桌面完成：

1. 新建事项，导入 Word、Excel、扫描 PDF 和图片。
2. 运行“批量识别”，进入“脱敏复核”。检查“风险”和“复查”两份清单，试着取消误报和补标漏项。
3. 点击“确认复核并生成预览”，放大检查账号、签章和页边。确认后点“导出脱敏成果”。
4. 在原事项的“返回稿还原”页，将刚导出的 DOCX 当作返回稿导入，核对代号是否恢复原词。
5. 测试任务取消、退出后重新打开事项和加密备份。
6. 断网重复上述流程，确认没有依赖外部 Python 或 Office。

完整无外发验证还需监测应用及转换子进程的网络活动，不能仅以“断网能用”替代。全项目记录见[验证状态](docs/验证状态.md)。

## 文件位置与故障排查

- 本地事项：`~/Library/Application Support/Zhundian/LocalRedactor/projects`
- 转换缓存：`~/Library/Caches/Zhundian/LocalRedactor`
- 构建日志：当前目录下 `build/macos-build.log`

忘记事项密码没有服务器找回方式，请保管密码和加密备份。不要将事项目录迁入 iCloud 或其他同步目录。

若构建失败，检查是否为 Apple 芯片、macOS 14 及以上、原生终端，以及下载是否完成。向[问题反馈](https://github.com/qianti-ai/zhundian-local-redactor/issues)提供系统版本和经过检查的错误信息，不上传真实客户材料或整个事项目录。

返回[项目首页](README.md) · [使用指南](docs/使用指南.md) · [开发与构建](docs/开发与构建.md)
