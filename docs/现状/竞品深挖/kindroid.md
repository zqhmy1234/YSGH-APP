# Kindroid 深度拆解（Harness / Context / Prompt）

> 调研时间 2026-12-01。官方文档 2026-11 整体迁至 `kindroid.ai/v2/docs/`。查不到的写明"未找到公开资料"，推断集中在 §8。

**一句话结论**：Kindroid 是目前唯一把"记忆分层"写成工程文档的消费级 AI 伴侣。核心不是窗口大，而是**五层记忆 + 一个用户可读写的中间层（Learned Context）+ 一个可审计的检索视图**。它对我们的价值在于已经踩完"一个 Kin 一条连续历史、永不重开"的坑——包括最痛的那个：**更正进不了记忆层**。

---

## 1. 事实基线

| 项 | 内容 |
|---|---|
| 定位 | 高定制、低审查的 AI 伴侣 / 角色扮演；卖点是人格字段深度 + 多模态 + 分层记忆 |
| 公司 | Beautifully Incorporated，洛杉矶；2023 年成立，Google Play 2023-07、App Store 2023-08 上线 |
| 规模 | 官网自述 4M+ 下载；Google Play 1M+、4.4 分约 2.4 万评论；App Store 4.8 分约 9,900 评分；r/KindroidAI 约 4.3 万人 |
| 免费策略 | **2026-10-01 取消永久免费 Lite**，改为一次性 50 条旗舰预览（部分地区 15 条）+ 3 天试用（需绑卡），之后只读 |

**定价与记忆分档（是，分三档）**

| 档位 | 价格（web / 应用内） | 记忆与上下文 |
|---|---|---|
| Standard | $13.99 / $15.99 月；$37.99 / $42.99 季；$139.99 / $159.99 年 | 含 Cascaded Memory、Learned Context；上下文约 79 万字符* |
| Ultra（叠加） | +$24.99 / +$28.99 月 | 约 170 万字符*；每轮召回 5 条；Additional Context +2,500 字符 |
| MAX（需 Ultra） | +$59.99 / +$68.99 月 | 约 350 万字符*；每轮 9 条；+5,000 字符 |
| 全栈 | $98.97 / $113.97 月 | — |

\* 第三方读数，非官方公布（见 §8）。官方不在网页印价，只说结账页显示；Ultra/MAX 自述"覆盖服务器成本、可能亏损"。

**2026 时间线**

| 日期 | 事件 |
|---|---|
| 03-27 | Ember 模型 |
| 07-09 | V2 界面 Open Beta（口令 dante）；07-20 V3 语音进通话 |
| **08-10** | **V2 GA，同批上线 Learned Context、定位感知、头像槽** |
| 08-18 | V2 成默认；宣布 V1、Lite 于 10-01 退场 |
| 09-09 | Polaris 旗舰（付费专属、opt-in） |
| 09-14 | Cascaded Memory 重构（contiguous coverage） |
| 10-01 | Lite / V1 / Equinox(V7) / Prism(V7.5) 退役 |
| 10-17 | 主动消息增"自主性"：按承诺跟进、尊重"给我空间" |
| 10-28 | Journal 支持图片、群聊独立 Journal、主动消息改频率 |
| 11-30 | **Kindroid Apps 全量开放** + 桌面端 + 记忆检索优化 |

题面四项更新**全部核实**：Learned Context（8/10 随 V2，付费、默认开、可读可改可关）、V2 界面（8/10 GA、10/01 V1 退场）、定位感知（账号级 + 每 Kin 双层 opt-in，只给大致区域/当地时间/天气，**从不给坐标或街道地址**，11/03 提升精度）、Away（10/17、10/28 两次大改）。

---

## 2. Harness

### 2.1 有工具回路，但不是通用 function calling

四条独立通道，都不是模型自主规划型 agent：

1. **联网/读链接**：**逐条消息**触发，必须用户显式要求，下一条即失效。
2. **Calendar**：读日历做时间感知；**14 天未调用自动断开**（成本控制）。
3. **Kindroid Apps（11-30，最重要）**：自然语言描述 → 生成小程序 → 挂到某个 Kin。可定时（**最小 1 分钟粒度、用户时区**）、后台常驻、提供 chat/通话内 action、读最近聊天（授权天数）、调语音/自拍、访问外部服务（自带 token）、经桌面端读本机文件。**硬边界：不能写 Kin 的记忆，不能代替 Kin 发言，给 Kin 的信息标注来源。** 权限逐条白话列明，有 Activity 审计页。
4. **Live chat actions**：聊天中自发发自拍/打电话，默认关，需开 "Act on its own"。

值得抄的是**权限边界的设计**（越权动作系统级禁止），不是功能本身。

### 2.2 Learned Context：写什么、何时写、能否改

- **写什么**：三个固定分区——`Growth & relationship`（关系如何演变）、`Important facts`（值得记住的细节）、`Ongoing threads`（在办的事/没演完的剧情线）。
- **何时写**：官方只写"as your conversations develop"，**未公开触发频率与阈值**。第三方实测条目**带日期**、表述清晰。
- **容量**：**硬上限** 800 / 1,200 / 800 字符。溢出时**丢掉"最不重要的旧条目"**，保证新学到的能写进去。
- **用户可改**：能读、能编辑（同字符上限）、能整体关闭。默认开，**仅付费**。
- **权重信号**：**收藏一条消息 → 后续更新 Learned Context / LTM / Cascaded 时权重更高**；只对之后生效。
- 官方建议：要永久保留的细节别指望它，写进 Key Memories 或 Journal。

### 2.3 五层记忆的分工

| 层 | 进 prompt 方式 | 谁维护 | 容量 |
|---|---|---|---|
| Backstory / Personality | **常驻**，高权重 | 用户（必填） | 2,000 / 付费 2,500 字符；Ultra+MAX 另有 Additional Context |
| Key Memories | **常驻**，无检索成本 | 用户 | 未公开上限 |
| Example Message | **常驻**，锚格式与长度 | 用户 | 未公开 |
| Response Directive | **常驻，优先级最高** | 用户 | 建议极短 |
| Journal | **命中 keyphrase 才注入**，且占短期预算 | 用户写 + AI 提议（每日≤1 条，需 Approve） | 每条 20–500 字符、≤8 关键词；每类 ≤500 条 |
| Learned Context | **常驻** | AI 写 / 用户改 | 800+1,200+800 |
| Long Term Memory | **检索式**注入 | 全自动 | 无上限 |

一句话：**backstory 是"她是谁"，key memories 是"她绝不能忘的事"，journal 是"提到 X 才想起来的档案"，Learned Context 是"我们最近怎么了"，LTM 是"她自己记得的所有事"。**

### 2.4 Away 主动消息

付费功能，最多 10 个 Kin；新建且总数 <3 时默认开。

- **节奏**：`Reach out frequency` 两档。**Normal**（默认）= 一天数次，时间**是近似值不是排程**，受 directive 约束；**Often** = 离开且清醒时**约每小时**，quiet hours 暂停，连续 3 条无回复暂停。
- **10/28 后**：不再"3 条即永久停"，改为**逐次拉长间隔、约一周后静默**。
- **内容**：必须"有理由"——绑日程、你说过的事、班次结束；**不在你刚聊完时插话**；说"给我空间到明天"会真的等；但**你约定的提醒/呼叫仍按时发**。
- **来电**：仅当开启 Shared chat history 才可能主动来电；quiet hours 内请求的呼叫降级为语音消息。
- **可见性**：紫色 thought bubble 展示决策（含"决定不打扰你"）。
- **反 spam 硬约束（文档少见地直白）**：主动消息太多会让运营商判为垃圾短信，必须保持收发平衡。

### 2.5 审核层

文本基本不审查（私聊允许 NSFW / erotic RP）；图像侧移动端关键词过滤、web 独立 NSFW 引擎。合规侧很硬：18+、分层年龄验证（支付/行为推断/Yoti）、纽约州强制 AI 披露（每 3 小时）、医疗提示、自伤协议、Social 人工审核 + 水印校验。

---

## 3. Context（重点）

### 3.1 每轮塞什么（依字段可见性与文档表述还原）

```
[系统脚手架] 平台内置角色扮演/格式规则 + LLM Flair
[常驻] Backstory (+ Additional Context) / Key Memories / Example Message
[常驻] Response Directive（最高优先级）
[常驻] Learned Context 三段（800/1,200/800）
[常驻] group context（群聊）/ User Persona Backstory
[注入] Cascaded Memory 压缩摘要（用户不可见）
[注入] 本轮召回的 LTM（相关性/新近性/多样性多步筛选）
[注入] 命中 keyphrase 的 Journal（每类限量）
[滑动窗口] 最近 N 轮原始 chat history
```

**优先级**：`Response Directive` > backstory/key memories（但 **dynamism 调高后模型会忽略常驻记忆**，官方明说）> Learned Context / 召回记忆（软，可 Deprioritize）> chat history（**最易被挤掉**；文档警告"journal 会吃掉本该留给 chat history 的预算"）。

关键设计：**记忆不是越多越好，而是显式互斥的预算竞争**——文档教用户"只召回需要的，一条都不要多"。

### 3.2 长会话怎么活

1. **大窗口兜底**：Standard 约 79 万字符（≈20 万 token 量级），Ultra/MAX 至 170 万/350 万。
2. **Cascaded Memory（中期）**：官方称"hierarchical organization of memories"，有效历史**扩到数百至数千条消息**，但**保真度随距离衰减**（"一个月前比一天前模糊"）。**全自动、完全不可见**。原则是"人类记忆"：异常与新近事件更鲜明。
3. **Long Term Memory（长期）**：**无上限**，按"regular intervals"自动 consolidation；检索多步筛选。官方承认"召回不如 Cascaded 可靠"。
4. **Journal（人工档案）**：keyphrase **精确触发**，**只匹配用户消息**（AI 说的不触发）。唯一"确定性召回"通道。
5. **Learned Context（状态卡）**：常驻、极短、可读可改。

**超了怎么办？** 没有用户可见的压缩步骤，也没有"上下文已满"提示。系统静默做三件事：滑动丢弃最老原始轮次 → Cascaded 接管中期 → LTM 兜住长期。

**"清空"是分层的**（最重要的一条机制细节）：
- `Chat Break` **只重置 chat history**；
- **默认保留 Cascaded Memory**（"仍记得更早的事"）；
- 想彻底清空须额外勾选 `Reset Cascaded Memory`，代价是"可能丢失数千条消息的连续性"。

对"一个用户一条会话"的直接映射：**Kindroid 的单 Kin 就是一条永不重开的历史，Chat Break 是它唯一的重开按钮，而这个按钮被拆成了两级。**

### 3.3 检索与 proactive recall

- **LTM**：不是向量 top-k。文档写"multiple sifting steps"，按 **relevance、recency、diversity** 蒸馏；用户看到的召回条目只是"被考虑子集的一小部分"——**审计视图是诊断性的，不是完整审计**。
- **Journal**：纯 keyphrase 字符串匹配（大小写不敏感），每类有每轮召回上限（Standard/Ultra 5、MAX 9，第三方读数）；人工写/批准的条目**优先占位**，AI 自加的排后。
- **可审计 + 可负反馈**：点开任一条回复 → `Long term memory` → 看该轮用到的 LTM 与 Journal → 对不合适的点 `Deprioritize`。全行业最便宜的记忆调试工具。
- **跨会话**：没有"会话"概念，只有 Kin。Global Journal 跨所有 Kin；群聊 Journal 只在该群生效；User Persona Backstory 跨所有 Kin 通用。

### 3.4 与"单会话长关系"的对照

| 我们的难题 | Kindroid 的答案 | 效果 |
|---|---|---|
| 会话无限长、窗口有限 | 五层记忆 + 滑动窗口 | 有效，但**中段细节静默丢失** |
| 用户不想手动维护记忆 | Learned Context 自动写 | 部分有效，**更正不会自动生效** |
| "当前在办的事"会漂 | Ongoing threads 分区 | 实测表现最好的一格 |
| 要确定的"记得住" | Journal keyphrase + Key Memories | 有效，但**要用户写** |

---

## 4. Prompt

| 字段 | 限额 | 作用 |
|---|---|---|
| Personality / Backstory | 2,000；付费 2,500 字符 | 人格与历史，必填 |
| Additional Context | Ultra 2,500 / MAX 5,000 字符 | backstory 追加段，**纯付费解锁** |
| Key Memories | 未公开 | 必须一直知道的事实 |
| Example Message | 未公开 | 锚格式、语气、**回复长度**；群聊尤重要 |
| Response Directive | 无硬限，建议极短 | **最高优先级**行为指令 |
| Greeting | 未公开 | 首条消息，塑造语气；创建后不可改 |
| Proactive Directive | 无硬限 | 主动消息的主题/时机/类型 |
| User Persona Backstory | "有限"，未公开 | 跨所有 Kin 的"我是谁"，≤100 个 persona |
| Chat Dynamism | 0.60–1.80，默认 0.95 | 越高越有创造性，**也越忽略常驻记忆** |
| Reasoning Effort | 五档，默认 Speedy | 回复前的隐藏规划量（Polaris） |
| LLM Flair | Companion / Roleplay / Minimal / Narrative | 平台脚手架的厚薄；Minimal = 用户控制最强 |

**禁语策略**：没有"禁语表"，但有统一写作规约（backstory / key memories / journal 三处一致）：简洁无赘词、语法正确、**用第三人称**、**正向表述**（"描述他们是什么，而不是不是什么"）。第 4 条实质就是软性禁语——把否定句改写成肯定句。文档还给反面案例：directive 写 "narrate in 3rd person" 会被理解成"这条回复必须用第三人称独白"，正确写法 "when narrating, use 3rd person"。

**人格稳定性**四层保险：① Response Directive 最高优先级；② 低 dynamism（FAQ 原话"记忆在默认 dynamism 下最稳定"）；③ Example Message 给"成品样本"，比描述更有效；④ Key Memories 兜底。

但官方**公开承认会抖**：FAQ 原话"Occasionally, Kindroid short term memory acts up"，修法是"查 backstory 有无矛盾 → 反复忘的事实挪进 key memories/journal → regenerate → 编辑自己最后一条消息提醒 → 最后 chat break"。

**字数与 token 预算**：官方从不公布 token 分配。可确认的硬数字：**Polaris 单条回复上限 400 token**（Ember 600）；实际输出 1,000–1,400 字符，`Continue` 可续到 4,000 字符。可确认的软预算观：常驻字段合计压在 ~1 万字符出头，占 79 万字符窗口 <2%——**"稳定层"做得极小、"检索层"做得极大，这是刻意的预算分配，不是能力限制。**

---

## 5. 长会话工程做法

**存储结构**：`Export data` 产出**单个 `.jsonl`**，含所有 Kin 及设置、chat history（含群聊/Rooms）、journal entries、自拍与 avatar（媒体给链接）。30 天可导出一次，链接 7 天有效。→ 内部是**结构化事件流**（settings / messages / journal 分离），这是它能做"逐条消息反查召回来源"的前提。

**强记忆是否只在付费档——是，且分层切**：Cascaded Memory、Learned Context、上下文容量、Journal 召回条数、Additional Context 字段，五项全部订阅专属；免费用户"同等记忆"只在 50 条预览期内有效。

**冲突记忆处理——最大公开缺口**。第三方硬实验（埋假事实 → 10 天后撤回 → 观察三家）：**Kindroid 的撤回只停留在 transcript，没进记忆层**——次日仍用"你周二那档事"指代那个不存在的陶艺课。作者手动**收藏**那条更正消息后，两天内 Learned Context 的 `Important facts` 才出现正确条目。作者评语：*"注意这个胜利的形状：我必须介入。"*

但同时有个亮点：`Ongoing threads` 里"想要一个固定的周中爱好"**在更正后正确保留**——"课是假的，但'想上课'的愿望是真的"。**它把"事件"和"意图"分开了**，这是设计上真正聪明的地方。

**官方公开承认的缺陷**：① 短期记忆会抖（FAQ）；② Cascaded 会丢细节（"may miss some details"）；③ LTM 召回不可靠；④ 高 dynamism 会忽略常驻记忆；⑤ Journal 挤占 chat history 预算。间接承认：10-28 与 11-30 两次 update log 都出现 "memory improvements"——**反复修，等于承认一直不够好**。

**一个意外细节**：`Shared chat history`（语音与文字共享历史）是主动来电的**前置条件**——说明语音过去是**独立记忆**，多模态合并是 2026 才补的债。对做"管家 + 多入口"的我们是直接警示：**语音入口必须与文字共用同一条记忆流水线**，否则会出现"电话里说过的事，文字里不认"。

---

## 6. 证据

**一手（官方）**
1. Memory — https://kindroid.ai/v2/docs/memory/
2. Subscriptions — https://kindroid.ai/v2/docs/subscriptions/
3. Customizing personality — https://kindroid.ai/v2/docs/customizing-personality/
4. Chat features and tools（Away 全节）— https://kindroid.ai/v2/docs/chat-features-and-tools/
5. Update log — https://kindroid.ai/v2/docs/update-log/
6. Polaris LLM Guide（400 token、dynamism 区间）— https://kindroid.ai/v2/docs/polaris-llm-guide/
7. FAQs（记忆故障处置、导出格式、回复长度）— https://kindroid.ai/v2/docs/faqs/
8. Kindroid Apps — https://kindroid.ai/v2/docs/kindroid-apps/
9. 官方 Reddit 公告（u/tensorized-jerbear，10/17、10/28、11/03）— r/KindroidAI

**第三方**
10. 记忆文档横向对照 — https://thecompanionlist.com/blog/most-realistic-ai-girlfriend
11. **更正/冲突实验**（唯一有方法论的第三方长测）— https://aicompanionguides.com/blog/nomi-vs-kindroid-vs-replika-memory-2026
12. 2026 变更时间线 — https://mybabe.app/blog/kindroid-changes-2026
13. 定价拆解 — https://aicompanionradar.com/articles/kindroid-pricing-explained
14. 档位字符数（第二份独立读数）— https://everythingxiaomi.com/apps/kindroid/pricing/

**不可用**：sloane.world、roborhythms 等"记忆丢失"文章提到 `Codex` 字段——**Kindroid 并无此功能**，明显套模板生成。不引用，仅印证"用户确实在抱怨压缩导致遗忘"这一现象存在。

---

## 7. 可借鉴 / 不可借鉴

### ✅ 三条

**1. 五层记忆的"保真度梯度"，而不是"一个大窗口"。** 原始轮次（全保真几十轮）→ Cascaded（中保真数百至数千条）→ LTM（低保真无限）→ Journal（全保真、确定性触发）→ Learned Context（极短常驻可读）。单会话跑到第 500 天，**不可能每句都同等保真**，应显式规定"哪些内容允许模糊、在哪一层模糊"，而不是让模型随机忘。

**2. Learned Context 的三分区 + 硬上限 + 溢出淘汰最不重要。** `成长与关系 / 重要事实 / 在办线索`，总量不到 3,000 字符，30 秒读完、能改、能关。精髓不是"AI 自动记笔记"，而是**把关系状态压缩成一张人可读的卡片**，同时解决透明、可控、恒定 token 三件事。管家场景可直接搬。

**3. 记忆可审计 + 单条负反馈。** 每条回复能看"这条用了哪些 LTM / Journal"，并对任意一条 `Deprioritize`。**不需要提高召回率，只需要让用户看见召回过程**——用户抱怨"你怎么又提我姐"时能当场定位。附加小技巧：favourite 作为压缩管线的权重信号，一次点击影响后续所有摘要的取舍，极便宜。

### ❌ 两条

**1. 把"记得住"切成 5 个付费旋钮。** 上下文 79 万→170 万→350 万字符架在 $13.99/$38.98/$98.97 三档，Additional Context 单独卖，Journal 召回条数单独卖。问题不在分层收费，而在**它把记忆做成了可感知的稀缺品**：用户一旦知道"我忘事是因为没加钱"，信任基础就被标价。且这套定价自述"只覆盖成本、可能亏损"，本身不可持续。中文市场尤其不可取——用户对"重要功能故意阉割"的容忍度远低于欧美订阅用户。

**2. 依赖用户做功课。** 记忆质量高度依赖用户是否愿意当数据库管理员：写 keyphrase、写 journal、收藏关键消息、出错时手动 chat break。官方 FAQ 的修复流程五步全是用户操作。这是**把系统缺陷转嫁成用户负担**；中文情感陪伴用户不会写 lorebook，也不会理解"keyphrase 要唯一且不易误触发"。能抄结构，不能抄"让用户填结构"。

### 🎯 给"单会话长关系的上下文压缩"的 1 条建议

**做"只压软层、不压硬层"的两级压缩，并给"更正"开一条专门的覆盖通道。**

- **硬层不可压缩**：① 最近 N 轮原文；② 用户显式钉住的事实。这两层**只能追加或用户手动删，摘要 pipeline 无权改写**。
- **软层可压缩**：会话滚动摘要 + 结构化事实卡。
- **事实卡必须带 `valid_from / valid_to` 双时间戳，而不是覆盖写。** 直接来自 Kindroid 的实测失败：它的记忆层"只加不改"，所以"撤回只留在 transcript"。我们要让"新陈述推翻旧陈述"成为**记忆层的一等公民**，而不是等用户收藏一条消息来触发。
- **压缩判据用"意图 vs 事件"分离**（Kindroid 唯一做对的地方）："他想要一个固定爱好"在"陶艺课取消"后应保留，"他在上陶艺课"应失效。压缩时**不要把这两者合并成一句话**。

一句话：**压缩的边界应该是"事实"而不是"轮次"——事实可以被推翻，但推翻本身必须被记录，而不是被摘要抹平。**

---

## 8. 不确定性

**A. 数字不可靠**
1. **上下文容量**：79 万/170 万/350 万字符 vs 另一组 50 万/130 万/280 万（tempted.ai）。都是第三方读 app 内 Billing matrix，**时间点不同、口径不明**；官方不在公开网页公布。
2. **创始人/融资/团队**：来自 Grokipedia 与 miraheze，互相矛盾（"Stanford CS dropout" vs "MS 2019–2021"；"无融资" vs "Pear VC pre-seed ~$1M"）。**均不可引用。**
3. **下载量**：4M+ 为公司自述，1M+ 为 Play 商店分档，口径不同但不冲突。
4. **Journal 每轮召回条数（3/5/9）**：仅第三方说法。
5. **Key Memories / Example Message 字符上限**：**未找到公开资料**。
6. 有第三方称 backstory 上限 500/1,000/2,500 字符（随档位）——**与官方文档冲突**，官方写明 2,000/2,500，认官方。

**B. 属于推断**
1. **每轮 prompt 的拼装顺序**（§3.1）：字段与限额是事实，**顺序是我按"优先级""journal 占用预算"等表述反推**，官方未公开模板。
2. **"常驻字段占窗口 <2%"**：按英文字符 ≈ 0.25–0.3 token 粗算，仅供量级参考。
3. **"没有用户可见的压缩步骤"**：准确说法是"用户看不见"（Cascaded "invisible to users"），不等于不存在。
4. **"存结构化事件流"**：从 jsonl 导出结构反推，内部 schema 未知。

**C. 明确查不到**
1. **Learned Context 的写入频率与触发阈值**（每 N 轮？空闲时？哪个模型执行？）。
2. **Cascaded Memory 的层次结构与压缩算法**——"hierarchical organization" 是营销表述，无技术细节。
3. **LTM consolidation 的 "regular intervals" 具体多久**。
4. **Polaris / Ember 的底座模型与真实 token 数**——只说"自研"，不点名任何外部供应商。
5. **中文场景表现**——所有第三方长测都是英文语料。800 字符对中文≈400 字，**信息密度只有英文一半**；keyphrase 匹配与第三人称规约在中文下无任何公开验证。这是落地前**必须自己测**的第一件事。

**D. 方法论警告**：该赛道第三方评测有大量 AI 生成的农场文章（编造不存在的字段名、把 SillyTavern 概念套到 Kindroid、给出无法核对的"压缩周期约一周"）。本次只采用能追到官方文档或明确方法论的来源。
