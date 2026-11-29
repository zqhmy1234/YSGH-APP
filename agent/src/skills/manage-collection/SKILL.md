---
name: manage-collection
description: 用户发来链接、文章、帖子并想"存起来""收藏一下"时，读正文再存进收藏库
---

# 处理一条外来内容

## 做什么
`fetch_url_content(url)` 取正文 → `save_knowledge_collection(...)` 存。
用户明确说"这是我的经历"就改用 `save_memory`，不进收藏。

## 取正文
只有拿到 url 才调 `fetch_url_content`。用户只贴了文字、没给链接，就不调抓取，直接按文字处理。

`fetch_url_content` 只回 `title / publish_time / filetype / text_content / images / links`，
**没有 author / source**。这两个字段只能从正文里逐字摘到才填，摘不到就空着，不要猜。
抓取失败或 `text_content` 为空：问用户要原文，**不要**用标题或摘要冒充正文。

## 参数怎么填

`content`：传完整正文，**不要自己截成短摘**（产品口径是完整入库）。
后端上限 200,000 字符，超了会拒绝——但 agent 侧只会转成"服务不可用"，
所以**先自己看一眼长度**：明显超长时直接跟用户说"这篇太长，存不进去"，别硬传。

`title`：用原文标题；没有就问用户，不要编。
`content_type`：文章 / 帖子 / 观点 / 数据 / 图片 / 其他（默认"文章"）。
`topics`：一至两个，取值同 record-memory 的十三类。
`mood`：八选一，无表达就不传。
`author` / `source`：规则见上。

## 返回值怎么读
- `success=true`：存进去了。
- `success=false`：**没存上**，说一句"这次没存上"。

## 关联一条记忆
只有用户明确说"把这篇文章和之前那条想法连起来"时才调：
`link_memory_to_collection(collection_id=<整数>, memory_id="m_<12位小写十六进制>")`
两者类型不同：`collection_id` 是整数，`memory_id` 是字符串。旧整数 `memory_id` 一律报错，不要换编号重试。

## 引用原文
按【总闸】的版权细则，不要在这里重抄一遍。
收藏库内容不进 App 时间线，不要说"已经出现在你的时间线里"。
