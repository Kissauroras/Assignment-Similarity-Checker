# 作业/实验报告提交、相似度辅助检查与反馈系统

## 项目简介

一个基于 Flask 的 Web 作业管理系统，支持学生提交、教师批改、文本相似度检测、代码静态检查、LLM 辅助批改建议、成绩统计与导出。

## 环境要求

| 软件 | 最低版本 | 说明 |
|------|:--:|------|
| Python | 3.10+ | 项目开发使用 3.12 |
| Tesseract OCR | 5.0+（可选） | 仅 docx 中图片文字识别需要，不装也能正常运行 |

## 快速开始（解压即用）

> ⚠️ **首次使用前必须配置环境变量**：项目不含数据库和 API Key，请按下方步骤操作。

### 第一步：配置环境变量

```bash
# 复制环境变量模板
copy .env.example .env        # Windows CMD
# 或
cp .env.example .env          # macOS / Linux
```

编辑 `.env`，填入你的配置：

```ini
SECRET_KEY=你的随机密钥（可自行生成）
LLM_API_KEY=sk-你的DeepSeek-API-Key（可选，不填则使用规则引擎）
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
LLM_TIMEOUT=30
```

> 💡 **LLM_API_KEY 是可选的**：不配置时系统使用内置规则引擎生成批改建议，核心功能（相似度检测、批量批改、统计导出）不受影响。

### 第二步：创建虚拟环境并安装依赖

在项目根目录下打开终端：

```bash
# 创建虚拟环境
python -m venv .venv

# 激活虚拟环境
.venv\Scripts\activate        # Windows CMD / PowerShell
# 或者
source .venv/bin/activate      # macOS / Linux

# 安装依赖
pip install -r requirements.txt
```

### 第三步：初始化数据库

```bash
python init_data.py
```

执行后会在项目根目录生成 `app.db`，此时数据库中只有空表，需在网页上注册账号。

### 第四步：启动

```bash
python app.py
```

浏览器打开 **http://127.0.0.1:5000**，直接登录即可。

> Windows 也可双击 `run.bat` 一键启动。

### 预置账号

数据库初始化后为空，请自行注册。注册时选择"教师"或"学生"角色即可。

> 如需演示数据，可手动注册账号后创建课程、布置作业、提交文件。

---

## 可选：安装 Tesseract OCR

OCR 用于识别 docx 文档中嵌入图片的文字，不安装不影响核心功能。

**Windows**：
1. 下载安装包：https://github.com/UB-Mannheim/tesseract/wiki
2. 安装时勾选中文语言包（Chinese Simplified）
3. 将安装路径（如 `C:\Program Files\Tesseract-OCR`）添加到系统 PATH 环境变量
4. 重启终端，验证：`tesseract --version`

**macOS**：
```bash
brew install tesseract tesseract-lang
```

**Linux (Ubuntu/Debian)**：
```bash
sudo apt install tesseract-ocr tesseract-ocr-chi-sim
```

---

## 使用指南

### 基本操作流程

| 步骤 | 角色 | 操作 |
|:--:|------|------|
| 1 | 教师 | 注册 → 登录 → 创建课程 → 在课程下创建作业 |
| 2 | 学生 | 注册 → 登录 → 选课 → 进入课程 → 上传作业文件（支持 docx/pdf/txt/代码） |
| 3 | 教师 | 查看提交列表 → 点击批改 → 查看相似度/AI建议 → 评分并写反馈 → 保存 |
| 4 | 教师 | 查看对比报告 → 查看成绩统计 → 导出 CSV |

### 支持的提交文件格式

| 格式 | 支持程度 |
|------|---------|
| .docx | ✅ 完整支持（文本提取 + 格式化预览 + OCR 图片识别） |
| .pdf | ✅ 文本提取 |
| .py / .java / .js / .c / .cpp 等 21 种代码 | ✅ 文本提取 + 代码静态检查 |
| .txt / .md / .json / .csv 等 | ✅ 文本提取 |
| 纯文本粘贴 | ✅ 无需上传文件，直接粘贴提交 |

### 相似度说明

- 提交时自动与同作业的历史提交做 TF-IDF 余弦相似度计算
- 相似度 > 70% 会在多处显示红色警告
- 教师可在对比报告页面查看详细的句子级相似度分析
- 代码文件会自动归一化（去除注释、字符串、数字字面量）后再比较

---

## 项目结构

```
ComprehensivePracticalProject/
├── app.py              # Flask 主应用（26 个路由）
├── models.py           # 数据库模型（5 个实体）
├── similarity.py       # 相似度引擎（TF-IDF + 余弦相似度 + 代码检查）
├── llm_feedback.py     # LLM 客户端（DeepSeek API 集成）
├── utils.py            # 文件处理工具（docx/pdf/OCR）
├── init_data.py        # 数据库初始化脚本
├── requirements.txt    # Python 依赖清单
├── run.bat             # Windows 启动脚本
├── .env.example        # 环境变量模板
├── .gitignore
├── templates/          # 19 个页面模板
│   ├── base.html       #   基础布局
│   ├── dashboard.html  #   仪表盘
│   ├── login.html      #   登录
│   ├── register.html   #   注册
│   ├── teacher/        #   教师端页面（4个）
│   ├── student/        #   学生端页面（3个）
│   ├── submission/     #   提交相关页面（5个）
│   └── grade/          #   批改与统计页面（4个）
├── static/             # 静态资源（CSS / Chart.js）
├── scripts/            # 测试验证脚本
├── uploads/            # 上传文件存储目录（自动创建）
└── 项目分工说明书.md    # 团队分工文档
```

---

## 常见问题

### Q: 启动报错 `ModuleNotFoundError: No module named 'flask'`

**A**: 虚拟环境未激活或依赖未安装。执行 `pip install -r requirements.txt`。

### Q: 批改页没有 AI 建议标记

**A**: 检查 `.env` 中是否配置了有效的 `LLM_API_KEY`。未配置时系统自动使用规则引擎（无需 API Key）。

### Q: docx 文件上传后显示"提交含较少可比文本"

**A**: 文档内容过短（<200 字符），无法进行可靠的相似度判断。

### Q: 如何重置数据库？

**A**:
```bash
python init_data.py
```
然后重新在网页上注册账号、创建课程、上传作业。

### Q: 端口 5000 被占用？

**A**: 修改 `app.py` 最后一行，端口号改为 5001 等。

---

## 技术栈

| 层级 | 技术 |
|------|------|
| 后端框架 | Flask 3.x |
| 数据库 | SQLite + SQLAlchemy ORM |
| 前端 | Bootstrap 5.3 + Jinja2 + Chart.js |
| 相似度 | scikit-learn (TF-IDF + Cosine Similarity) |
| AI 批改 | DeepSeek Chat API (OpenAI 兼容) |
| 文件处理 | python-docx + PyPDF2 + mammoth + pytesseract |
