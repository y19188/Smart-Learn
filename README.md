# Smart-Learn 教育知识库问答系统

把 PDF 讲义和 Word 课程大纲放进学科目录，就能围绕自己的资料连续提问。回答中的编号对应原文片段，方便核对哪些内容来自课程、哪些是模型补充的通用知识。

[功能演示](#功能演示) · [快速启动](#快速启动) · [检索与问答流程](#检索与问答流程) · [接口与测试](#接口与测试)

![Smart-Learn 桌面首页，包含学科选择、历史会话和示例问题](docs/home.png)

## 功能演示

下面两张图来自同一次本地实测。选择「人工智能」后，先问基础概念，再留在原会话里追问。截图使用真实模型回复，具体内容会随讲义和模型变化。

### 1. 按学科提问，核对资料来源

> 什么是大语言模型？请结合课程资料，用三点解释它的原理、训练方式和应用，每点一句话。

回答按原理、训练方式和应用展开。点击回答下方的「参考资料」即可查看文件名、原文摘要和可用的页码信息。引用编号方便回查，仍需与原文核对。

![人工智能学科问答，回答附带编号引用和三条参考资料](docs/answer.png)

### 2. 在同一会话追问，生成对比表

> 接着上面的问题，用表格比较预训练和微调的目标、数据和效果。最后用一个问答助手的例子说明区别，控制在 200 字以内。

无需重新选择学科或复述上一轮问题。深色模式下，表格、引用和复制按钮都保留在对话中。

![深色模式下的连续追问，按目标、数据和效果对比预训练与微调](docs/follow-up.png)

<details>
<summary>查看手机端首页</summary>

<img src="docs/mobile.png" width="320" alt="手机端的学科筛选与提问入口">

</details>

## 检索与问答流程

```mermaid
flowchart LR
    A[PDF / DOCX] --> B[解析与父子分块] --> C[(SQLite FTS5)]
    D[网页提问] --> E[FastAPI]
    E --> F[结合历史改写问题]
    F --> G[学科过滤与 BM25 排序]
    C --> G
    G --> H[合并同一父段落]
    H --> I[模型生成回答]
    I --> J[SSE 流式回复与引用]
    E <--> K[(Redis 上下文缓存)]
    E <--> L[(MySQL 会话与消息)]
```

- **资料更新**　启动时检查文件变化，跳过未修改的资料。解析失败时保留旧索引，避免一次错误覆盖已有内容。
- **定位原文**　默认检索 10 个候选子块，按父段落去重后最多保留 3 段。小块用于匹配关键词，较长的父段落为回答提供上下文。此处采用全文检索，不需要向量数据库。
- **连续对话**　MySQL 持久化会话，Redis 缓存近期消息。缓存版本不一致或缓存不可用时，从 MySQL 读取历史。
- **回答展示**　支持即时和流式两种模式，可中途停止输出。前端使用 Marked、DOMPurify 和 highlight.js 处理 Markdown、内容过滤和代码高亮。

## 快速启动

准备 Python 3.11、MySQL 和兼容 OpenAI 接口的对话模型。建议同时启动 Redis。网页由 FastAPI 提供，无需单独启动前端服务。

### 1. 安装依赖

在 Windows PowerShell 中运行以下命令。已克隆仓库时，直接从项目根目录安装依赖即可。

```powershell
git clone https://github.com/y19188/Smart-Learn.git
cd Smart-Learn
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (!(Test-Path documents/config.ini)) { Copy-Item documents/config.example.ini documents/config.ini }
```

也可以使用 `conda env create -f environment.yml` 和 `conda activate edu-rag-bj30` 准备环境，再复制配置模板。

### 2. 配置数据库与模型

在 MySQL 中执行下列语句。应用启动时使用 [建表脚本](deploy/init.sql) 初始化表。

```sql
CREATE DATABASE IF NOT EXISTS subjects_kg CHARACTER SET utf8mb4;
```

编辑本机的 `documents/config.ini`，参考 [配置模板](documents/config.example.ini)。

| 配置段 | 需要确认的内容 |
| --- | --- |
| `[mysql]` | 主机、端口、数据库名、用户名和密码，账号需有建表及读写权限 |
| `[redis]` | 服务地址、端口、密码及数据库编号 |
| `[llm]` | 将 `model` 改为账号可用的模型，设置 `dashscope_base_url` 和 `api_key`，也可以通过环境变量 `DASHSCOPE_API_KEY` 提供密钥 |
| `[retrieval]` | 资料根目录、索引位置、分块大小和候选数量 |

### 3. 导入资料并启动

将可提取文字的 PDF 或 DOCX 放入 `documents/data/` 下对应的学科文件夹。纯扫描件请先做文字识别。

| 人工智能 | Java | 软件测试 | 运维 | 大数据 |
| --- | --- | --- | --- | --- |
| `ai_data` | `java_data` | `test_data` | `ops_data` | `bigdata_data` |

没有讲义时可先运行仓库自带的 `python scripts/create_sample.py` 生成示例文档。然后启动服务。

```powershell
python start.py
```

打开 [学习助手](http://127.0.0.1:8001/)，选择「人工智能」，输入“什么是大语言模型？”。新增或替换讲义后，重启服务更新索引。

## 接口与测试

| 接口 | 用途 |
| --- | --- |
| `GET /api/health/ready` | 检查数据库、缓存、索引和模型配置状态 |
| `POST /api/query` | 查看关键词检索命中的原文与出处 |
| `POST /api/chat` | 获取完整回答 |
| `POST /api/chat/stream` | 通过 SSE 接收回答片段与引用 |

[本地接口文档](http://127.0.0.1:8001/docs) · [检索请求示例](examples/query.http) · [会话请求示例](examples/backend.http)

安装依赖并准备配置文件后，在项目根目录运行以下命令。前端测试需要 Node.js，浏览器测试另需启动应用并安装 Chrome 或 Edge。

```powershell
python -m unittest discover -s tests
npm ci
npm test
npm run test:browser
```

## 数据与隐私

仓库不包含实际课程讲义、聊天记录、数据库、日志或本机密钥。索引和关键词检索在本地完成，生成回答时会向所配置的模型服务发送问题、必要的上下文和检索片段。请仅导入允许发送给该服务的资料。

第三方前端组件的来源及许可证见 [app/static/vendor](app/static/vendor)。
