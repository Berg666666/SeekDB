# SeekDB 智能图书馆管理系统

数据库系统课程「数智系统综合应用」实验工程。题目一：**基于 SeekDB 的智能图书馆管理系统**。

当前进度：**阶段一（实验 0）与阶段二（实验 3 中文语义查询）已完成并实跑通过**。

---

## 环境要求

| 组件 | 版本 | 说明 |
|---|---|---|
| Windows | 10/11 | 应用层运行环境 |
| WSL2 | 任意 | seekdb 服务器模式只提供 Linux 包，且 Windows 不支持嵌入式模式 |
| seekdb | 1.4.0 | 在 WSL 内由 apt 安装，监听 `127.0.0.1:2881` |
| Python | 3.11+ | 在 Windows 侧运行，通过 MySQL 协议访问 seekdb |

## 快速开始

```powershell
# 1. 安装 Windows 侧依赖（一次即可）
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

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

# 5. 停止数据库
powershell -ExecutionPolicy Bypass -File scripts\stop_db.ps1
```

首次运行 `lab0_02_vector.py` / `lab0_03_collection.py` 会下载中文 Embedding 模型
（`bge-small-zh-v1.5`，约 95 MB，走 `hf-mirror.com` 镜像），耗时约 30 秒。

## 目录结构

```
SeekDB/
├─ docs/
│  ├─ 01-设计方案.md                    综合应用总体设计（题目一 智能图书馆）
│  ├─ 实验0-环境配置与向量入门.md        阶段一实验步骤与实测结果
│  └─ 实验3-中文语义查询.md              阶段二实验步骤与实测结果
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
├─ scripts/
│  ├─ start_db.ps1                     启动 seekdb 并保活 WSL
│  ├─ stop_db.ps1                      停止 seekdb
│  └─ status_db.ps1                    查看状态
├─ sql/                                综合应用建表脚本（待补）
├─ requirements.txt
└─ .env.example
```

## 配置

连接参数从环境变量读取，默认值见 `.env.example`：

```
SEEKDB_HOST=127.0.0.1
SEEKDB_PORT=2881
SEEKDB_USER=root
SEEKDB_PASSWORD=
```

## 已知限制

- **WSL2 空闲约 1 分钟后自动关机**，数据库随之停止。`start_db.ps1` 用隐藏的
  `tail -f /dev/null` 客户端保活，因此该脚本启动后请勿手动关闭它。
- 数据目录在 WSL 的 `/var/lib/seekdb/store`，**不要**把数据库文件放到 `/mnt/c` 或
  `/mnt/f`（9P 协议，锁与 fsync 语义不完整）。
- 语义检索必须用中文模型；英文 `all-MiniLM-L6-v2` 对中文查询效果很差。

## 文档

- [实验 0 实验步骤与实测结果](docs/实验0-环境配置与向量入门.md)
- [实验 3 实验步骤与实测结果](docs/实验3-中文语义查询.md)
- [综合应用总体设计方案](docs/01-设计方案.md)
