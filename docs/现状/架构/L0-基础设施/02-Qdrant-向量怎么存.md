# Qdrant：向量怎么存，怎么才算“能搜”

> **读者** 工程师　｜　**覆盖** 向量库访问层　｜　**验证时间** 2026-11-30
> **复验** `sed -n '1,12p' backend/app/infra/vector_store.py`

## 一句话

一个 collection 里放三种**命名向量**，不是每个模型一个库。写入成功不等于能搜到——payload 的软删标记和向量本身都要对。

## 里面有什么

`vector_store.py:1-6` 写得最准：

| 向量名 | 来源 | 维度 | 干什么 |
|---|---|---|---|
| `text_vec` | BGE-M3 dense | 1024 | 语义召回 |
| `sparse` | BGE-M3 lexical | —— | 关键词召回 |
| `image_vec` | Qwen3-VL | —— | 以图搜图（M1 后接） |

融合参数写死在注释里：dense + sparse 走 **RRF，k=60，权重 0.7/0.3**（源自 WeKnora）。这不是可随手调的常数——改它要连 `rag_benchmark` 一起跑。

## 怎么算“能搜到”

三个条件同时满足：

1. 向量已写入且维度正确
2. payload 里带内容身份（能回表拿原文）
3. 该内容在 PG 里 `deleted_at IS NULL`

少任何一个，表现都是“列表里有、搜不出来”，而且**不报错**。

## 数据怎么流

```
入库：文本/图片 → 嵌入服务(8020) → 向量 → upsert(collection, named vector, payload)
查询：查询文本 → dense + sparse → 两路各自排序 → RRF 融合 → 回表取原文
删除：PG 软删 → 同步从 collection 移除（或让 payload 过滤兜底）
```

## 哪里脆

1. **软删不同步**：PG 删了、Qdrant 没删 → 搜到一条点不开的记录。这是“删不干净”的头号原因。
2. **collection 名带环境后缀**：测试用 `test_collection_name()` 生成，生产路径写死名字会在换环境时静默查空库。
3. **向量失败不阻断**：提取成功、向量没写成，`status` 仍可能是 `done` → “能看不能搜”，与管线篇的“假完成”是同一类问题。

## 待核

- payload 里到底存了哪些字段（决定能否只靠向量库渲染卡片）。
- 删除时是“物理移除”还是“payload 过滤”，两种做法的一致性风险不同。
