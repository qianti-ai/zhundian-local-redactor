# Apple 芯片 Mac 使用与打包

本仓库提供 Mac 适配代码和构建脚本。**当前仍需在真实 Mac 上完成构建、安装和完整使用验证；构建包和源码 ZIP 都不是现成的 DMG。** 如果想先运行，可以只准备源码环境。

适用条件：Apple 芯片（M1／M2／M3／M4 等）、macOS 14 或更高版本、原生终端。当前固定依赖不支持本流程在 Intel Mac 或 Rosetta 终端中运行。建议预留约 10 GB 磁盘空间；首次准备需要联网。

## 一、下载并解压

从[版本下载页](https://github.com/qianti-ai/zhundian-local-redactor/releases/tag/v0.2.0-beta.4)下载 `ZhundianRedactor-Mac-arm64-build-kit.zip`，完整解压到普通本地文件夹。也可以使用项目源码。不要只复制 `.command` 文件，也不要使用 Windows 的 `.venv` 或 LibreOffice 目录。

打开 Mac“终端”，输入 `cd `（末尾有空格），把解压后的文件夹拖入终端，然后按回车。该文件夹应包含 `build-macos.command` 和 `pyproject.toml`。

## 二、先运行标准版

以下步骤使用标准版。环境准备完成后，用虚构样本即可在本机练习脱敏和还原，全程无需注册账号。

依次执行：

```bash
bash build-macos.command --prepare-only
bash launch-macos.command
```

准备脚本会下载固定版本的 uv、Python 3.12、运行依赖、所需资源和 Mac 版 LibreOffice，并检查资源。构建包中已有且校验通过的资源会复用。你不需要先安装 Python、Office 或 WPS。下载失败或校验不通过时，先解决提示的问题，再继续。

以后只需在同一文件夹执行 `bash launch-macos.command`。源码方式依赖此文件夹里的 `.venv` 和 `resources`，请完整保留。

## 三、生成 APP 和 DMG

在同一终端执行：

```bash
bash build-macos.command
```

也可双击 `build-macos.command`。若系统没有把它当成可执行文件，使用上面的终端方式即可，无需全局改变系统安全设置。

脚本会准备资源、构建 APP，并执行原生进程取消、虚构材料识别／导出／还原和界面启动检查。失败时不生成最终 DMG。成功后打开 `dist/macos`，本次构建子目录包含：

| 文件 | 用途 |
| --- | --- |
| `ZhundianRedactor.app` | Mac 程序，可放入“应用程序” |
| `ZhundianRedactor-0.2.0b4-macOS-arm64.dmg` | 用于复制、安装的磁盘映像 |
| `macos-build-report.json` | 本次构建与自动检查结果 |

`dist/macos/latest-build.json` 记录最近一次成功构建的文件位置。不要将失败过程中产生的中间文件当成完成版。

打开 DMG，把 APP 拖入“应用程序”，再从“应用程序”启动。APP 包含运行环境、模型、字体和转换组件，正常使用不依赖源码目录或外部 Office。

## 四、系统提示无法验证开发者怎么办

默认构建使用本地临时签名，尚未完成 Apple Developer ID 签名和公证。确认文件确实来自自己构建或可信来源后，可按 macOS 提示到“系统设置 → 隐私与安全性”处理打开权限。不要关闭 Gatekeeper 或系统完整性保护。

面向公众分发时，应由有相应 Apple 开发者资质的维护者完成 Developer ID 签名和公证。相关构建参数以 `scripts/build_macos.py --help` 为准。

## 五、构建完成后检查什么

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
