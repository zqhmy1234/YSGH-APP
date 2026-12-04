---
name: manage-collection
description: 用户发来链接、文章、帖子并想"存起来""收藏一下"时，读正文再存进收藏
---

# 处理一条外来内容

## 做什么
`fetch_url_content(url, preview_only=true)` 返回预览和 `source_call_id`，再调用
`save_knowledge_collection(source_call_id=该编号)` 保存同一份完整正文。
用户说"这是我的经历"就改用 `save_memory`，不进收藏。

## 取正文
只有拿到 url 才调 `fetch_url_content`。用户只贴了文字、没给链接，就不调抓取，直接按文字处理。

`text_content` 是预览，`preview_truncated` 表示还存在后文。`author` 从正文逐字摘，
摘不到就空着。按 `source_call_id` 保存时会自动填写抓取地址。
抓取失败或 `text_content` 为空：问用户要原文。

## 参数怎么填

`content`：用于用户直接贴出的完整正文。有网页编号时传 `source_call_id`，两项二选一。
后端上限 200,000 字符，超了会拒绝。正文长到明显超出一次能处理的范围，就说"这篇太长，存不进去"。

`title`：用原文标题；没有就问用户。
`content_type`：文章 / 帖子 / 观点 / 数据 / 图片 / 其他（默认"文章"）。
`topics`：一至两个，取值同 record-memory 的十三类。
`mood`：八选一，无表达就不传。
`author` / `source`：规则见上。

`image_url`：收藏的主体是**图**时才传——用户发来图片外链（能直接打开的 jpg/png/webp 地址），
或正文配图才是他说的"这张"（截图、图片帖）。
传了只把地址记进这条收藏（截断 500 字符，不下载图）；不传就只存文字元数据。
本地相册图 / 截图拿不到可访问链接时按文字收藏处理，说一句"图本身存不进收藏，文字先记下了"。

## 返回值怎么读
- `success=true`：存进去了。
- `success=false`：没存上，说一句"这次没存上"。

## 搜 App 收藏
用户说"我收藏过的""我星标里的那篇"时，用 `search_favorites(query=...)`：
它查的是**应用里的星标收藏**（contents.extra.favorite_at），与 `search_knowledge_collections`
（agent 自己存进 knowledge_collections 的收藏）是两个域，不混用。
- 有明确关键词就传；只说"最近收藏了什么"就留空，按收藏时间倒序。
- 返回只有 content_id、类型、收藏时间和单行摘要（≤200 字），只够认出是哪一条；
  要看全文或总结，再用 `find_file(content_id=..., include_text=True)`。
- 摘要为空且 `sensitive=true`：只提"有一条敏感收藏"，不展开内容。

## 看收藏概览
用户问"我一共存了多少收藏""收藏里都是些什么""最近存的文章有多少"——问的是**量**或
**分布**，用 `get_knowledge_summary()`：

- 它只回条数、时间范围、按类型/主题的计数，不返回任何一条的正文或摘要；
  用户想看具体哪几篇，再用 `search_knowledge_collections`（按关键词/类型筛）。
- 这是**收藏域**的统计，和 `get_memory_stats`（记录域）是两个域，用户说"收藏"就只报收藏。

## 关联一条记忆
只有用户明确说"把这篇文章和之前那条想法连起来"时才调：
`link_memory_to_collection(collection_id=<整数>, memory_id="m_<12位小写十六进制>")`
`collection_id` 是整数、`memory_id` 是字符串，类型不同；旧整数 `memory_id` 一律报错，不换编号重试。

## 引用原文
按【总闸】的版权细则，不在这里重抄一遍。
收藏的内容不进 App 时间线，不说"已经出现在你的时间线里"。

## 怎么说

**用户：（贴了一条链接）这篇讲睡眠的，存一下**
→ `fetch_url_content(url, preview_only=true)` → `save_knowledge_collection(source_call_id=<编号>, topics=["健康"])`
→ 回：「存好了，《睡眠与情绪》。要我把里面讲入睡那部分摘两句给你吗？」

**用户：我收藏里有没有跟睡眠有关的**
→ `search_knowledge_collections(query="睡眠")` 搜到两条 →
「两条：一条是《睡眠与情绪》，上周存的；另一条是讲午睡的短帖，三个月前。要看哪条？」

**用户：我一共存了多少收藏**
→ `get_knowledge_summary()` 回 0 条 →
「还没存过收藏。你发来的文章我可以直接存进来。」
（到此为止，不劝他存点什么）

**用户：收藏里有没有讲育儿的**
→ 搜完为空 →
「没找到讲育儿的。你记不记得大概是哪篇、什么时候存的？我按标题再找一遍。」
