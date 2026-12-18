# SeekDB 智能图书馆管理系统

数据库系统课程「数智系统综合应用」实验工程。题目一：**基于 SeekDB 的智能图书馆管理系统**。

当前进度：**阶段一（实验 0）、阶段二（实验 3）、阶段三 M1（数据库设计与实现）、
阶段三 M2（Web 应用 + 图书/作者/类别/读者维护 + 罚款双渠道缴纳 + 库存调整与乐观锁）
及封面图片相似检索已实现**。

Web 应用：`http://127.0.0.1:8000`，管理员 `admin/admin123`，读者 `reader01~26/reader123`。
未登录首页提供「登录 / 注册」入口，新读者可在 `/register` 自助注册读者账号
（默认借阅上限 5 册、证件有效期 3 年，自动生成读者证号）。

四条可现场演示的链路：

- **改图书简介 → 向量自动重建 → 智能找书结果随之变化**；
- **上传封面图片 → CLIP 图像向量检索 → 返回视觉相似的在架图书**；
- **读者欠费 → 无法借书 → 自助缴纳逾期罚款 → 恢复借阅**；
- **读者有逾期未还图书 → 无法继续借书**（`BLOCK_BORROW_ON_OVERDUE=1`，可配置关闭）；
- **管理员在借阅管理页为读者代办借书**（与读者自助借书共用同一事务服务与校验）；
- **他人改简介 vs 管理员只改库存 → 两条路径互不覆盖**（乐观锁 + 增量语义）。

并发安全：`SELECT ... FOR UPDATE` + 短事务 + 唯一索引 + CHECK 约束四层防护，
`scripts/test_concurrency.py` 用 8 线程 Barrier 实测只会成功 1 单。

---

## 环境要求

| 组件    | 版本  | 说明                                                          |
| ------- | ----- | ------------------------------------------------------------- |
| Windows | 10/11 | 应用层运行环境                                                |
| WSL2    | 任意  | seekdb 服务器模式只提供 Linux 包，且 Windows 不支持嵌入式模式 |
| seekdb  | 1.4.0 | 在 WSL 内由 apt 安装，监听 `127.0.0.1:2881`                 |
| Python  | 3.11+ | 在 Windows 侧运行，通过 MySQL 协议访问 seekdb                 |

## 快速开始

```powershell
# 1. 安装 Windows 侧依赖（一次即可）
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
# 如需封面图片相似检索，再安装可选依赖（torch/transformers 体积较大）
.venv\Scripts\python.exe -m pip install -r requirements-image.txt

# 2. 启动数据库（每次开机后执行）
powershell -ExecutionPolicy Bypass -File scripts\start_db.ps1

# 3. 运行实验 0 的三个步骤
.venv\Scripts\python.exe labs\lab0_01_crud.py
.venv\Scripts\python.exe labs\lab0_02_vector.py
.venv\Scripts\python.exe labs\lab0_03_collection.py

# 4. 运行实验 3（中文语义查询）的三个步骤，必须按顺序执行
.venv\Scripts\python.exe labs\lab3_01_index.py
.venv\Scripts\python.exe labs\lab3_02_search.py
.venv\Scripts\python.exe labs\lab3_03_compare.py

# 5. 建库：建表 + 索引 + 测试数据 + 视图 + 图像向量表（同时创建最小权限账号 libapp）
.venv\Scripts\python.exe scripts\init_db.py

# 6. 仅当已有数据库需要补建图像向量表时执行（非破坏性；init_db 已包含该表）
.venv\Scripts\python.exe scripts\init_image_search.py

# 7. 生成 100 本图书的文本语义向量（首次约 20 秒，之后只增量更新）
.venv\Scripts\python.exe scripts\sync_embeddings.py

# 8. 生成封面图像向量（需已安装 requirements-image.txt；首次下载 CLIP 权重）
.venv\Scripts\python.exe scripts\sync_image_embeddings.py

# 9. 跑演示查询（多表 JOIN / 聚合统计 / 索引验证 / 语义检索）
.venv\Scripts\python.exe scripts\run_queries.py

# 10. 启动 Web 应用（run_app.ps1 会先执行 check_env.py 自检依赖），
#     浏览器打开 http://127.0.0.1:8000
powershell -ExecutionPolicy Bypass -File scripts\run_app.ps1

# 11. 回归验证（图片检索、图书/作者/类别、读者、罚款、并发、界面/CSRF、异常分类）
.venv\Scripts\python.exe scripts\test_image_search.py
.venv\Scripts\python.exe scripts\test_crud.py
.venv\Scripts\python.exe scripts\test_reader_crud.py
.venv\Scripts\python.exe scripts\test_fine_pay.py
.venv\Scripts\python.exe scripts\test_concurrency.py
.venv\Scripts\python.exe scripts\test_ui_features.py
.venv\Scripts\python.exe scripts\test_error_handling.py

# 12. 停止数据库
powershell -ExecutionPolicy Bypass -File scripts\stop_db.ps1
```

首次运行 `lab0_02_vector.py` / `lab0_03_collection.py` 会下载中文 Embedding 模型
（`bge-small-zh-v1.5`，约 95 MB，走 `hf-mirror.com` 镜像），耗时约 30 秒。
图片检索使用独立的 `openai/clip-vit-base-patch32` 图像编码器；首次同步或检索时会下载
数百 MB 模型权重，CPU 推理。上传图片不会持久化到馆藏目录或数据库，请求临时缓冲会关闭清理。
两类向量不能互换。

素材库自检（可选，改过 `assets/book_library` 后建议跑一次）：会校验数量/类别/编号连续
/ISBN 校验位/封面哈希，并按当前内容重新打包 `assets/book_library.zip`。

```powershell
.venv\Scripts\python.exe scripts\validate_book_library.py
```

## 目录结构

```
SeekDB/
├─ app/                                 Web 应用（FastAPI + Jinja2）
│  ├─ main.py                           入口：中间件、路由注册、统一异常处理
│  ├─ config.py                         配置（全部可用环境变量覆盖）
│  ├─ db.py                             连接池 + 事务上下文 + 查询辅助
│  ├─ security.py                       bcrypt 口令、会话、flash 提示、来源页解析
│  ├─ csrf.py                           表单令牌签发/轮换/校验（路由依赖）
│  ├─ deps.py                           current_user / require_admin / require_reader
│  ├─ errors.py                         BusinessError / AuthRequired
│  ├─ templating.py                     模板环境与统一 render()
│  ├─ routers/__init__.py               路由注册表
│  ├─ routers/                          home / auth / books / search / borrow / admin
│  ├─ services/                         全部 SQL 与事务逻辑
│  │  ├─ book_service.py                图书查询、分页、CRUD、库存调整
│  │  ├─ catalog_service.py             作者 / 类别维护（含删除引用保护）
│  │  ├─ reader_service.py              读者维护（账号 + 档案双记录）
│  │  ├─ borrow_service.py              借 / 还 / 续借 / 遗失 / 罚款（核心事务）
│  │  ├─ search_service.py              语义检索与相似推荐
│  │  ├─ image_embedding_service.py     CLIP 图像编码、上传图片校验
│  │  ├─ stats_service.py               统计报表
│  │  ├─ embedding_service.py           向量构造、编码、增量同步
│  │  └─ log_service.py                 审计日志
│  ├─ templates/                        29 个模板（含 base 与宏）
│  └─ static/                           Bootstrap 5.3（本地）+ app.css
├─ assets/book_library/                图书素材库（100 本、9 类、100 张封面）
├─ docs/
│  ├─ 01-设计方案.md                    综合应用总体设计（题目一 智能图书馆）
│  ├─ 实验0-环境配置与向量入门.md        阶段一实验步骤与实测结果
│  ├─ 实验3-中文语义查询.md              阶段二实验步骤与实测结果
│  ├─ 阶段三-数据库实现.md               数据库设计、索引、事务、方言限制
│  └─ 阶段三-应用层实现.md               应用架构、权限、事务、智能检索
├─ labs/
│  ├─ lab0_common.py                   连接、格式化输出、异常兜底
│  ├─ embedding.py                     bge-small-zh-v1.5 封装（含 L2 归一化）
│  ├─ lab0_01_crud.py                  DDL / CRUD / 约束 / 事务
│  ├─ lab0_02_vector.py                向量列 / HNSW 索引 / 语义检索
│  ├─ lab0_03_collection.py            pyseekdb Collection API / 混合检索
│  ├─ lab3_corpus.py                   36 本中文图书语料 + 10 条标注查询
│  ├─ lab3_01_index.py                 语料入库 + 向量索引构建
│  ├─ lab3_02_search.py                语义相似度 / Top-K / 阈值 / 结构化过滤
│  └─ lab3_03_compare.py               关键词 vs 语义 vs 混合 + Recall/MRR 评估
├─ sql/
│  ├─ 01_schema.sql                    10 张表 + 约束
│  ├─ 02_index.sql                     普通索引 + 全文索引
│  ├─ 03_seed.sql                      测试数据（由 gen_seed.py 生成）
│  ├─ 04_queries.sql                   演示查询（A 纯 SQL / B 向量）
│  ├─ 05_views.sql                     5 个视图 + 安全机制说明
│  └─ 06_image_search.sql              图片检索专用的非破坏性向量表迁移
├─ scripts/
│  ├─ start_db.ps1 / stop_db.ps1 / status_db.ps1   seekdb 启停与保活
│  ├─ run_app.ps1                      启动 Web 应用（uvicorn）
│  ├─ gen_seed.py                      从素材库生成 03_seed.sql（--anchor 指定基准日，含自校验）
│  ├─ init_db.py                       依次执行 SQL（含图像向量表）并做一致性检查
│  ├─ sync_embeddings.py               增量同步语义向量
│  ├─ init_image_search.py              非破坏性创建封面图像向量表
│  ├─ init_app_user.py                  创建最小权限应用账号 libapp
│  ├─ check_env.py                      启动前依赖自检
│  ├─ sync_image_embeddings.py         增量同步封面图像向量
│  ├─ test_image_search.py              图片校验与图像检索回归
│  ├─ test_crud.py                     图书/作者/类别 CRUD、库存调整、乐观锁回归
│  ├─ test_reader_crud.py              读者 CRUD 与账号/档案一致性回归
│  ├─ test_fine_pay.py                 罚款双渠道缴纳、损坏赔偿与越权防护回归
│  ├─ test_concurrency.py              并发与借还事务回归（8 线程 Barrier）
│  ├─ test_ui_features.py              排序/筛选/维度页/返回键/错误页/CSRF/隐私回归
│  ├─ test_error_handling.py           异常分类、连接池与 Embedding 并发初始化回归
│  ├─ regress_common.py                回归脚本共用：自动携带 CSRF 令牌的 TestClient
│  ├─ validate_book_library.py         素材库自检 + 重新打包 book_library.zip
│  └─ run_queries.py                   执行演示查询并格式化输出
├─ requirements.txt                     核心依赖
├─ requirements-image.txt               可选：封面图片检索（Pillow / torch / transformers）
└─ .env.example
```

## 演示账号

| 账号                         | 密码          | 角色   | 说明                                   |
| ---------------------------- | ------------- | ------ | -------------------------------------- |
| `admin`                    | `admin123`  | 管理员 | 统计看板、借阅管理、读者管理、操作日志 |
| `reader01` … `reader22` | `reader123` | 读者   | 正常账号                               |
| `reader23`                 | `reader123` | 读者   | 读者证已冻结：可登录，借书被拒         |
| `reader24`                 | `reader123` | 读者   | 账号已禁用：无法登录                   |
| `reader25` / `reader26`  | `reader123` | 读者   | 证件已过期：可登录，借书被拒           |

## 配置

连接参数从环境变量读取，默认值见 `.env.example`：

```
SEEKDB_HOST=127.0.0.1
SEEKDB_PORT=2881
SEEKDB_USER=libapp
SEEKDB_PASSWORD=libapp_dev_password
```

应用默认使用最小权限账号 `libapp`（仅 `SELECT/INSERT/UPDATE/DELETE`，无 DDL/授权权限），
由 `scripts/init_db.py` 自动创建，也可单独执行 `scripts/init_app_user.py`；正式部署请修改
`APP_DB_PASSWORD` 并同步 `SEEKDB_PASSWORD`。建库脚本自身使用管理员账号
`SEEKDB_ADMIN_USER`（默认 `root` 空密码）。

图片检索配置见 `.env.example`：`IMAGE_MODEL_NAME`、`IMAGE_SIMILARITY_THRESHOLD`、
`IMAGE_UPLOAD_MAX_BYTES` 与 `IMAGE_MAX_PIXELS`。当前功能是**封面视觉相似检索**，
不是 OCR 书名识别，也不是用图片语义替代文字语义搜索。新增或替换封面后运行
`scripts\sync_image_embeddings.py` 更新对应向量。

安全相关的配置（同样在 `.env.example` 里）：

| 变量                   | 默认                          | 说明                                                  |
| ---------------------- | ----------------------------- | ----------------------------------------------------- |
| `SESSION_SECRET`     | `dev-only-please-change-me` | 保持默认值时启动日志会告警：拿到源码即可伪造会话      |
| `SESSION_HTTPS_ONLY` | `0`                         | 走 HTTPS 时置 `1`，会话 Cookie 带 `Secure`        |
| `DEBUG_ERRORS`       | `0`                         | 置 `1` 才把异常原文显示在错误页；默认只写服务端日志 |
| `API_DOCS_ENABLED`   | `0`                         | 置 `1` 才开放 `/api/docs` 与 `/openapi.json`（默认关闭） |

借阅规则：`BLOCK_BORROW_ON_UNPAID` 与 `BLOCK_BORROW_ON_OVERDUE` 默认均为 `1`，
分别拦截“有未缴罚款”和“有逾期未还图书”的读者继续借书；可在 `.env` 中按需关闭。

登录失败限流：同一 IP + 用户名 10 分钟内失败 5 次即锁 60 秒，另设单 IP 失败总量上限；
同一 IP 自助注册提交 10 分钟内超过 10 次会被限流（见 `app/services/auth_service.py`）。
写操作另有表单令牌（CSRF）：每个 POST 表单带 `csrf_field`，服务端在路由依赖里校验，
登录/登出会轮换令牌（见 `app/csrf.py`）。
未登录只能看到公开首页（`/`，提供登录与注册入口）、登录页与注册页；图书/检索/作者/出版社/关于都在路由层要求登录；
会话绑定本次进程启动，**应用重启后旧会话自动作废，需要重新登录**；
修改/重置密码后，旧会话也会因口令指纹不匹配而立即失效
（见 `app/security.py` 的 `SESSION_EPOCH` / `password_fingerprint`）。
借阅规则里的 `MAX_RENEW` 受 `sql/01_schema.sql` 的 `ck_br_renew` 约束上限为 2，填更大只会被钳到 2 并在启动日志告警。

## 已知限制

- **WSL2 空闲约 1 分钟后自动关机**，数据库随之停止。`start_db.ps1` 用隐藏的
  `tail -f /dev/null` 客户端保活，因此该脚本启动后请勿手动关闭它。
- 数据目录在 WSL 的 `/var/lib/seekdb/store`，**不要**把数据库文件放到 `/mnt/c` 或
  `/mnt/f`（9P 协议，锁与 fsync 语义不完整）。
- 语义检索必须用中文模型；英文 `all-MiniLM-L6-v2` 对中文查询效果很差。
- **seekdb 1.4.0 方言限制**（详见阶段三文档第 5 节）：
  - `ENUM` 列建索引后字符串等值查询报 `1210 Invalid argument` → 已改用 `VARCHAR + CHECK`；
  - `ALTER TABLE ADD VECTOR INDEX` 不支持 → 向量索引内联建表。
- 种子数据的基准日期默认取**生成当天**（`gen_seed.py` 可用 `--anchor YYYY-MM-DD`
  或环境变量 `SEED_ANCHOR` 指定），重新生成后需重跑 `init_db.py`；查询与视图一律用
  `CURDATE()`，两者用途不同，不能混用。若长时间不重新初始化，在借图书会自然变成逾期。
- 完整封面图片检索需安装 `requirements-image.txt`；仅安装 `requirements.txt` 时
  文本检索与借阅功能正常，图片上传会提示缺少可选依赖。

## 文档

最终 Word 报告可由 Markdown 重新生成（需 `pip install python-docx`）：

```powershell
python scripts\export_report_docx.py
```

- [实验 0 实验步骤与实测结果](docs/实验0-环境配置与向量入门.md)
- [实验 3 实验步骤与实测结果](docs/实验3-中文语义查询.md)
- [阶段三 数据库设计与实现](docs/阶段三-数据库实现.md)
- [阶段三 应用层实现](docs/阶段三-应用层实现.md)
- [综合应用总体设计方案](docs/01-设计方案.md)
