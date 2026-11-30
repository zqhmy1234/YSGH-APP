# Postgres：哪些表是真相，哪些是派生

> **读者** 工程师 / 产品　｜　**覆盖** 后端全部表　｜　**验证时间** 2026-11-30
> **复验** `docker exec yishu-v3-postgres psql -U postgres -d yishu -tAc "select count(*) from information_schema.tables where table_schema='public'"`

## 一句话

库里有 **51 张表**，但真正“丢了就没了”的只有十来张。其余都能从真相重算——分不清这一点，就会把派生表当账本，或者把账本当缓存清掉。

## 数字从哪来

| 口径 | 数字 | 怎么来的 |
|---|---|---|
| 模型里的表名 | **50** | `backend/app/db/models/*.py` 中 `__tablename__` 去重 |
| 库内实际表 | **51** | `information_schema.tables`，多出的是 `alembic_version` |

**两套口径别混**：11-25 基线里的「ORM 32 表 = Alembic 32 表」指当时的核心业务表；现在按 `__tablename__` 去重是 **50**，库内 **51**（含 `alembic_version`）。说“表数对上了”必须带口径。

两个数字不一样时，先怀疑“镜像模型”（`models/memory_agent.py` 里为 schema 对齐而写的模型），不要直接当成“有表没建”。

## 四类表，四种命运

| 类 | 代表表 | 丢了会怎样 | 备份要求 |
|---|---|---|---|
| **真相** | `contents`、`chat_messages`、`memory_entries`、`persons`、`consent_grant` | 不可恢复 | 必须每日全量 + 保留期 |
| **派生** | 事件卡与时间轴条目、画像投影、摘要 | 能从真相重算，重算要几十分钟 | 可降级 |
| **日志** | `audit_log`、管线运行记录 | 不影响功能，但**排障靠它** | 至少 30 天 |
| **外部系统** | agent 的 checkpoint、LiteLLM 消费表（独立库 `litellm`） | 可重建 | 跟业务库分开备 |

## 三条硬约定（违反就出事故）

**① 软删过滤。**
所有对外查询必须带 `deleted_at IS NULL`。`api/corrections.py:42` 记过一次同类事故：纠错接口漏了过滤，能把已删内容写回去——与“删了就该消失”直接冲突。

**② 双时序不能合并。**
记忆同时存 `valid_from`（事实何时成立）与 `recorded_at`（何时被记下）。用 `created_at` 代替业务时间，会让“去年今日”错一整年。

**③ 迁移只认 Alembic。**
`schema.sql` 是 CI 建库的参考，不是权威。漂移检查：`python scripts/check_schema_drift.py`；当前 ORM 与 Alembic 表数一致（32 张核心表口径，含历史表则 50）。

## 数据怎么流

```
写：API → L3 编排 → 校验 → L0 适配器 → 表
读：API → L3 → Port(DTO) → 适配器 → 表 → DTO 返回（不返回 ORM 对象）
删：软删写 deleted_at → 派生层（向量 / 列表 / 回响）同步失效 → 回收站可恢复
```

## 哪里脆

1. **checkpoint 表长得飞快**。agent 每轮写一次，它跟业务库同库但**不是业务数据**，备份与清理策略必须单独定，否则恢复时会拖死。
2. **软删只改一张表**：PG 改了、Qdrant 没改，就会出现“搜得到、点不开”。
3. **表数对不上**时先看是不是镜像模型，再怀疑迁移没跑。

## 待核

- 50 张表里，哪些有 `deleted_at`、哪些没有，尚未逐张整理（影响软删是否彻底）。
- 回收站的保留期在代码里没有集中常量，散在各清理任务里。
