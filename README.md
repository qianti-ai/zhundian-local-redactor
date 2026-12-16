<p align="center"><img src="src/local_redactor/assets/zhundian-logo.png" width="110" alt="准典 Logo"></p>

# 准典本地脱敏 · 开源版

**在自己的电脑上隐藏敏感信息，把脱敏材料交给 AI，返回后再在本地还原真实名称。**

面向律师、法务和材料经办人员的桌面工具。帮助你检查 Word、Excel、PDF 和扫描图片中的姓名、机构、证件、联系方式、账户及详细地址，并换成可以还原的代号。原件和还原字典留在本机，是否向外发送脱敏成果由你决定。

由 **杭州千替智能科技有限公司** 发起。此仓库是独立的开源项目，不包含准典企业版的账号、云端服务或业务材料。

## 下载 v0.2.0-beta.4 公开试用版

Windows 10/11 的 64 位电脑可选标准版或增强版。Apple 芯片 Mac 请选择标准版 DMG。安装后可在本机识别、复核、脱敏和还原。

| 下载 | 怎么选 |
| --- | --- |
| [Windows 标准版](https://github.com/qianti-ai/zhundian-local-redactor/releases/download/v0.2.0-beta.4/ZhundianRedactor-0.2.0-beta.4-windows-x64.zip) | 建议首次使用选这版。适合日常合同、表格和扫描件，已含文字识别和印章提示。 |
| [Windows 增强版](https://github.com/qianti-ai/zhundian-local-redactor/releases/download/v0.2.0-beta.4/ZhundianRedactor-0.2.0-beta.4-windows-x64-enhanced.zip) | 包含标准版全部功能。额外用 HaS 0.6B Q4 在本机补查人名、机构和地址，耗时和内存占用更高。 |
| [Apple 芯片 Mac 标准版 DMG](https://github.com/qianti-ai/zhundian-local-redactor/releases/download/v0.2.0-beta.4/ZhundianRedactor-0.2.0b4-macOS-arm64.dmg) | 适用于 M 系列芯片。打开镜像，将应用拖到 Applications。首次打开请看 [Mac 说明](MACOS.md)。 |

**Windows 启动方法**　右键压缩包，选择“全部解压”，在解压后的文件夹里双击 `ZhundianRedactor.exe`。升级时请解压到新文件夹，避免旧文件混入。

[全部文件及校验值](https://github.com/qianti-ai/zhundian-local-redactor/releases/tag/v0.2.0-beta.4) · [使用指南](docs/使用指南.md) · [常见问题](docs/常见问题.md) · [问题反馈](https://github.com/qianti-ai/zhundian-local-redactor/issues)

> **旧版台账请重新检查。** 在早期版本中，多列台账的短账号可能漏进工作簿和配套 AI 文本。升级后请重新识别并核对原文件，重新导出。本地更新不能撤回曾经发送的文件。

## 第一次用，跟着主按钮走

1. **新建事项**，输入一个好记的名称，妥善保存密码。处理同一批材料时，下次打开这个事项即可。
2. **导入文件**，选中材料后点 **识别并复核**。一次导入多份时，可以先点“批量识别”。
3. **核对原文**。有高风险时，点列表就能看到原文位置。逐处选择遮蔽或保留，别忘了检查页边、签名和印章。
4. 点 **确认复核并生成预览**。左右对照无误后，再点 **导出脱敏成果**。程序不会自动发送任何文件。
5. 收到使用代号的文档后，打开原事项，点 **返回稿还原**，核对结果并保存在本机。

如果提示暂时不能导出，点“查看导出问题”。能定位的项目会直接显示原文。看清楚后补标文字或遮住图片，再生成预览。**无法确认时请保留原件，先不要外发。**

## 这次更新了什么

- **简化操作。** 文件处理到哪一步，底部就显示对应的主按钮。选中文字后才出现标记按钮，生成预览后才显示左右对照。
- **查漏标。** 例如合同首页已标了公司名称，后文还出现同一名称时，点“复查”可核对遗漏。短词和人名请逐项确认。已明确取消的位置不会被批量重新标记。
- **复查图片。** 补查页边骑缝章、浅色印迹、蓝章和扫描漏行。程序还会检查生成后的文件。图片有残留疑点时，先停下来让你核对。印章、签字仍可能漏检，遮蔽框内的正文也会一起消失。
- **增强版对照机构名。** 点“增强识别”后可对照原来的标记与建议，缩短遮蔽范围须单独确认。[查看增强版说明](docs/HaS增强识别.md)

打开旧事项，原字典仍能用于还原。要重新导出，请先重新识别、检查标记和图片，再生成新预览。

## 复核时可以用这些功能

- **先处理高风险。** 点击“处理高风险”查看原文。也可以按 F8 跳到下一处，Shift + F8 返回。账号疑点、图片遮蔽位置异常和二维码等必须明确处理，可以勾选同类项一起决定。
- **检查 Excel 的整列。** 在“表格对照”选中账号列，点击“整列标记账号”。复查隐藏行、前导零及超长数值。生成后，程序按位置核对工作簿，同时复读实际写出的 AI 文本。
- **直接在扫描页上选字。** 点击“拖选文字”，在识别到的文字上拖动。遇到红章，程序会比较原图和去红色干扰后的识别结果。二维码、条形码、骑缝章可以在图像列表中复核。
- **按业务选择模板。** 新建事项时可选通用、合同、诉讼、金融、劳动人事或尽职调查。机构简称及粘连名称会提供可核对的建议。

![虚构扫描样本。左边显示标记过的原件，右边显示实际生成的脱敏文件](docs/images/preview-beta4.png)

## 它能帮你做什么

- **外发前检查材料。** 在原文档页面上查看识别位置，左右对照实际脱敏成果，补充遗漏、取消误报。
- **多份材料保持同一称呼。** 一个事项使用一份字典，同一主体在不同文件中使用稳定代号；同名不同人可以拆开，全称和简称可以关联。
- **处理扫描材料。** 本地 OCR 读取图片文字，再擦除敏感像素；印章、骑缝章等提供疑似区域提示和人工框选。
- **AI 返回后再还原。** 将返回稿导入原事项，按字典精确替换回原词。被改写、未知或来自其他事项的代号会列出异常，不猜测还原。
- **不用注册或登录。** Windows 离线包解压后即可在本地处理。是否使用外部工具处理脱敏稿，由你自行决定。

```mermaid
flowchart LR
    A[本机：导入原件] --> B[本机：识别与人工复核]
    B --> C[本机：导出脱敏稿]
    C -->|用户选择上传| D[可选的外部工具]
    D -->|用户下载返回稿| E[本机：检查并还原]
    K[本机加密事项与字典] -.-> B
    K -.-> E
```

例如，虚构材料中的“示例科技有限公司”可以变为 `〔机构_事项标识_0001〕`。AI 仍能围绕这个主体分析合同关系，返回稿中的原样代号再由本机字典还原。**这是可逆替换，不是保证无法根据剩余上下文识别身份的匿名化。**

![合同中的简称关联建议](docs/images/contract-risks-v2.png)

上图取自早期 Windows 版本，使用虚构材料。采纳建议前，请核对原文中的两个名称是否指同一主体。

## 下载和启动

### Windows：下载后直接用

1. 在上方下载表中选择标准版或增强版，也可以打开[版本下载页](https://github.com/qianti-ai/zhundian-local-redactor/releases/tag/v0.2.0-beta.4)，在 **Assets** 中选择文件名以 `windows-x64.zip` 或 `windows-x64-enhanced.zip` 结尾的文件。
2. 右键压缩包，选择“全部解压”，放到普通本地文件夹。不要在压缩包预览窗口里运行，也不要只取出 EXE。
3. 在解压后的目录中找到 **`ZhundianRedactor.exe`**，双击打开。请保留旁边的全部文件和文件夹。
4. 先使用仓库中的[虚构样本](tests/fixtures/documents)走完一次“导入—复核—导出—还原”，再处理工作材料。

运行包包含所需环境、模型、字体和文档转换组件，**不需要另外安装 Python、Office 或 WPS，不要求显卡，也不需要 API Key**。材料处理在本机完成，可以断网使用。安装包和验证范围请以对应版本说明为准。

### Apple 芯片 Mac 安装

[下载标准版 DMG](https://github.com/qianti-ai/zhundian-local-redactor/releases/download/v0.2.0-beta.4/ZhundianRedactor-0.2.0b4-macOS-arm64.dmg)，打开后把 **ZhundianRedactor.app** 拖到 **Applications**。推出镜像，从“应用程序”里启动。模型、中文字体和文档转换组件都随包提供。

需要 Apple 芯片和 macOS 14 或更高版本。GitHub 自动安装检查在 macOS 15 上进行。此试用版使用临时签名，未获 Apple 公证，首次打开可能被系统拦截。请先阅读 [安装说明和校验方法](MACOS.md)。

| 平台 | 当前交付方式 | 验证边界 |
| --- | --- | --- |
| Windows 10／11，64 位 | 完整离线 ZIP，解压运行 | 开发机与发布自检不等于所有电脑和所有材料均通过 |
| Apple 芯片 Mac，macOS 14+ | 标准版 DMG，拖入应用程序 | macOS 15 自动化测试，未在 14 上实测，未完成 Apple 公证 |
| Intel Mac、Linux | 暂无受支持的安装流程 | 未验证 |

**不要选错下载文件：** GitHub 自动生成的 `Source code (zip)` 以及 **Code → Download ZIP** 都是源码；`portable-assets.zip` 是给源码开发者使用的模型／字体资源。它们不能代替 Windows 完整运行包。

<details>
<summary>希望运行源码？展开查看 Windows 首次准备步骤</summary>

下载并解压整个源码文件夹，按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/)安装 uv。在包含 `pyproject.toml` 的文件夹中打开 PowerShell，依次执行：

```powershell
uv python install 3.12
uv sync --frozen --no-group model-build
.venv\Scripts\python.exe scripts/provision_portable.py
.venv\Scripts\python.exe scripts/provision_office.py
.venv\Scripts\python.exe scripts/build_release.py --assets-only
.venv\Scripts\python.exe scripts/run_source.py
```

首次准备需要联网。下载或校验失败时请解决提示的问题，不要跳过检查。以后可双击 `启动源码版.cmd`；源码目录、`.venv` 和 `resources` 都需要保留。

Mac 源码运行可执行 `bash build-macos.command --prepare-only`，准备完成后执行 `bash launch-macos.command`。更多内容见[开发与构建](docs/开发与构建.md)。

</details>

## 支持哪些材料

| 导入材料 | 脱敏后输出 | 需要了解的处理方式 |
| --- | --- | --- |
| Word：DOCX、DOC、WPS | 可编辑 DOCX | 旧格式本机转换；外发副本接受原有修订并清除历史批注等信息，原件保留 |
| Excel：XLSX、XLS | 静态值 XLSX | 检查隐藏工作表等内容；输出不保留公式和外部连接，缺少公式结果时不能按空白导出 |
| 文字／扫描／混合 PDF | 重建 PDF | 检查页面图像与文字，重新生成文档，不复制原附件、批注或隐藏对象 |
| PNG、JPEG、TIFF | 重建 PDF | 本地 OCR 和人工框选，可包含多页 TIFF |
| 粘贴的提问、纯文本 | 脱敏文本 | 补充提问也应先脱敏；工具不能拦截在网页上直接输入的内容 |

返回稿支持文本、DOCX、XLSX；返回 PDF 经提取／OCR 后还原为 DOCX，版式可能变化。扫描件“还原”指恢复返回稿里的文字信息，不是将印章、签名或原图像素填回去。

## 原件和字典怎么保管

| 内容 | 用途与保存方式 |
| --- | --- |
| 原始用户文件 | 程序不修改原文件；事项中的原件副本另行加密保存 |
| 本地事项与加密备份 | 保存原件副本、字典、识别文本和进度；妥善备份，不随脱敏稿上传 |
| 脱敏成果及附带的 AI 文本 | 人工检查后，按实际业务需要外发 |
| 还原成果 | 含真实信息，在本机保存；再次交给 AI 前需重新脱敏 |

事项使用 **AES-256-GCM** 加密，密码通过 **scrypt** 派生密钥。**没有密码找回服务，丢失密码或字典就可能无法还原。** 加密保护保存下来的事项；打开事项及处理文件时，电脑仍会使用内存和受限的本地临时文件，请使用可信电脑。

默认事项位置：Windows 为 `%LOCALAPPDATA%\Zhundian\LocalRedactor\projects`；Mac 为 `~/Library/Application Support/Zhundian/LocalRedactor/projects`。不要将事项目录迁入 OneDrive、iCloud 等同步目录。

## 识别原理和当前边界

识别结合**校验规则、法律场景词典、本地中文 NER 和 OCR**。NER（命名实体识别）结合上下文寻找人名、机构等文字；OCR 读取扫描图像。当前 NER 使用 `shibing624/bert4ner-base-chinese` 的固定版本，转换为 ONNX 在本地运行。它不是聊天大模型，也不是 BM25 文档检索；正常使用不会训练模型或将材料上传训练。

- 日期、金额、行政区划默认保留，可按需要开启脱敏。
- 识别可能漏掉或误选内容。即使风险清单为空，也请逐页检查低质量扫描、手写签名、人脸、印章和骑缝章。
- 转换和代号替换可能改变分页、换行及字体效果，预览应检查实际生成的成果。
- 图片敏感区域使用像素擦除及短代号／图例，手工遮蔽区域不等于可恢复原图。
- 无法安全处理的对象、失败页面或校验失败会阻止相应文件导出；不承诺任意复杂 Office 文件都能处理。
- AI 若改写代号，程序不推测原词。请让 AI 保持代号完整，返回后检查异常。

具体已验证与待验证事项见[验证状态](docs/验证状态.md)。

## 参与开源

欢迎提交可复现的问题、规则改进、虚构样本和界面建议。请先看[贡献指南](CONTRIBUTING.md)；代码、测试与打包见[开发与构建](docs/开发与构建.md)。反馈时不要上传真实客户合同、账号、密码或还原字典。安全问题按 [SECURITY.md](SECURITY.md) 报告。

本项目原创代码采用 [Apache License 2.0](LICENSE)。模型、字体、LibreOffice 及其他组件按各自许可证使用和分发，见[第三方组件说明](THIRD_PARTY_NOTICES.md)、[NOTICE](NOTICE) 与资源中的许可文件。准典名称和 Logo 的使用不表示获得品牌授权或官方背书，详见[品牌说明](BRANDING.md)。
