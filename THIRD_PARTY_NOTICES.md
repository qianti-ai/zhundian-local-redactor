# 第三方组件与资源

本项目自有代码采用 Apache-2.0。下列组件复用已有开源成果，许可不由本项目重新授予；准确版本以 `uv.lock`、资源来源文件和实际构建包为准。

| 组件 | 用途 | 上游及许可说明 |
| --- | --- | --- |
| PySide6 / Qt | 桌面界面 | [Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)，按实际使用模块的 LGPL/GPL 或商业许可条款核对；本项目未购买或附送商业许可 |
| LibreOffice | 本机旧格式转换、Word 页面渲染 | [LibreOffice 许可](https://www.libreoffice.org/about-us/licenses/)，保留应用内版权、许可及源码获取说明 |
| PDFium / pypdfium2 | PDF 读取与页面渲染 | [pypdfium2](https://github.com/pypdfium2-team/pypdfium2)，保留包装库及 PDFium 的各自许可 |
| RapidOCR | 扫描件文字识别 | [RapidOCR](https://github.com/RapidAI/RapidOCR)，运行包 `rapidocr-onnxruntime==1.4.4`，保留随包许可与模型来源 |
| ONNX Runtime | 本机模型推理 | [ONNX Runtime](https://github.com/microsoft/onnxruntime)，MIT |
| bert4ner-base-chinese | 中文人名、机构等识别 | [模型卡](https://huggingface.co/shibing624/bert4ner-base-chinese)，上游标注 Apache-2.0；固定模型版本与来源摘要见 `scripts/provision_ner.py` 和生成的 `provenance.json` |
| Noto Sans CJK | 中文界面与导出字体 | [Noto CJK](https://github.com/notofonts/noto-cjk)，SIL Open Font License 1.1；保留字体许可 |

Python 依赖还包括 cryptography、openpyxl、python-docx、lxml、Pillow、ReportLab、pypdf、tokenizers 等。构建脚本会复制相应许可并生成版本清单。模型资源包中的许可目录必须随资源保留。

程序以独立进程调用 LibreOffice；其原生库不会混入 Python 的运行库目录。发布包采用可分离目录或应用包结构。再分发时仍需逐项满足上游条款（例如保留声明、源码获取或允许替换相关库）；本文件不代替上游许可证。

本仓库不包含 PyMuPDF，不依赖准典云模型、RAG 或企业账号。Git 中不提交模型权重、LibreOffice 安装文件及开发环境；这些资源通过固定地址和摘要准备，或从带校验值的 Release 资源包获取。

## 可选的本机增强识别

标准包不携带 HaS 权重及推理绑定。内测构建可加入腾讯玄武实验室发布的原版 [HaS_Text_0209_0.6B_Q4](https://huggingface.co/xuanwulab/HaS_Text_0209_0.6B_Q4/tree/24fa20ec46069e3355a5bef30879b616e3585fa6)（Apache-2.0）及 llama.cpp、llama-cpp-python（MIT）等运行依赖。完整文件来源、摘要、许可和声明随增强构建保存在应用资源目录的 licenses/has 中。具体版本见[增强识别说明](docs/HaS增强识别.md)。

本项目的复核、表格校验、遮蔽和映射逻辑独立实现。曾调研 DataInfra-RedactionEverything 的公开能力，未将其源码、配置、样本或模型资产纳入本项目。二维码和一维条码的图形定位复用已随包提供的 OpenCV。
