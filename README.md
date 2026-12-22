# Smart-Learn

Smart-Learn 是一个面向个人课程资料的学习问答项目。导入 PDF 或 Word 讲义后，可以选择学科、提出问题、在同一会话里继续追问，并展开回答下方的引用查看出处。

![Smart-Learn 首页](docs/home.png)

[查看手机版首页](docs/mobile.png)

## 功能

- 在首页切换示例问题，选择一个或多个学科。支持即时回答、流式回答和中途停止。
- 按标题和页码切分课程资料，通过 SQLite FTS5 和 BM25 在本地查找相关段落。
- 使用 MySQL 保存会话与消息，Redis 缓存近期上下文。Redis 不可用时可从数据库读取历史。
- 使用 FastAPI 托管网页与接口。浏览器支持深色模式、代码高亮、复制代码和 Markdown 表格。

## 首次运行

准备 Python 3.11、MySQL 和一个兼容 OpenAI 接口的对话模型。建议同时启动 Redis。网页无需单独启动 Node 服务。

1. 在项目根目录安装依赖。已有 Conda 的 Windows 用户可以在 Anaconda Prompt 运行以下命令。

   ```sh
   conda env create -f environment.yml
   conda activate edu-rag-bj30
   ```

   如果使用自己的 Python 环境，运行 `python -m pip install -r requirements.txt`。

2. 在 MySQL 中创建数据库，启动时应用会执行 `deploy/init.sql` 初始化表。

   ```sql
   CREATE DATABASE IF NOT EXISTS subjects_kg CHARACTER SET utf8mb4;
   ```

3. 将 `documents/config.example.ini` 复制为 `documents/config.ini`。填写 MySQL 和 Redis 连接信息，并在 `[llm]` 下配置可用的模型名、接口地址及密钥。也可通过环境变量 `DASHSCOPE_API_KEY` 提供密钥。

4. 将可提取文字的 PDF 或 DOCX 放入 `documents/data/` 下的学科目录。人工智能、Java、软件测试、运维和大数据分别对应 `ai_data`、`java_data`、`test_data`、`ops_data`、`bigdata_data`。如暂时没有资料，可先运行 `python scripts/create_sample.py` 创建一份示例。

5. 运行 `python start.py` 或在 PyCharm 中运行 `start.py`。打开 [学习助手](http://127.0.0.1:8001/)，输入“什么是大语言模型？”试用。服务启动时会检查资料变更并更新索引。

## 测试

完成本地配置文件复制后执行 `python -m unittest discover -s tests`。前端测试可通过 `npm ci` 和 `npm test` 运行。启动服务后，运行 `npm run test:browser` 测试浏览器交互，需要本机安装 Chrome 或 Edge。

[接口文档](http://127.0.0.1:8001/docs) · [服务状态](http://127.0.0.1:8001/api/health/ready)

## 数据与依赖

原始讲义、配置文件、索引和日志不随源码发布。检索在本地完成，问答时模型服务会收到问题、必要的对话上下文和相关资料片段。请使用允许发送给所配置模型服务的资料。

页面使用 Marked、DOMPurify 和 highlight.js。依赖来源与许可文件位于 [app/static/vendor](app/static/vendor)。
