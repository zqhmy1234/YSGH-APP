# Nomi AI 竞品深挖：Harness / Context / Prompt 三层拆解

> 调研日期：2026-12-01｜对象：nomi.ai（Glimpse.ai, Inc.）
> 方法：官方 blog / Nomipedia（wiki.nomi.ai）/ 官方 API 文档 / 创始人直播 Q&A 转录 / 第三方评测。文中标注【官方】【三方】；无公开依据的一律写"未找到公开资料"，推断处标"推断"。

**一句话结论**：Nomi 的记忆不是一个"无限上下文窗口"，而是"**全量常驻的用户手写笔记 + 每轮自动检索的长期记忆 + 模型自主决定的深层回忆**"三件事拼起来的。它最值得学的不是 Mind Map 那张图，而是"**把'永远不能丢的东西'和'可以检索的东西'硬隔离**"。

---

## 1. 事实基线

| 维度 | 事实 | 来源 |
|---|---|---|
| 定位 | 成人向 AI companion，主打"有灵魂的陪伴"：情感陪伴、角色扮演、多角色群聊，核心卖点是长期记忆与人格延续 | https://nomi.ai/ai-girlfriend/ |
| 公司 | Glimpse.ai, Inc.，美国马里兰州巴尔的摩；创始人兼 CEO Alex Cardinell；2023 年 7 月上线；自筹资金、无披露 VC | https://www.whitelabelfans.com/blog/who-owns-nomi-ai.html；https://techcrunch.com/2024/09/26/nomi-ai-wants-to-make-the-most-emotionally-intelligent-chatbots-on-the-market/ |
| 规模 | 官方称"millions of users"；MIT Technology Review 2025 年 2 月引用市场数据约 12 万下载、日均约 41 分钟；团队 3–8 人（不同来源不一） | https://nomi.ai/updates/building-ai-that-stands-by-you-introducing-aurora/；https://theaiaddictioncenter.com/chatbots/why-is-nomi-addictive；https://techcrunch.com/2024/04/03/nomi-ai-group-chat-three-ai-friends |
| 定价 | 免费 50 条/天、单条 400 字符；Standard $15.99/月、$39.99/季、$99.99/年；旧 Launch Plan $9.99/月、$59.99/年；付费单条 800 字符、最多 10 个 Nomi、语音/群聊/视频 | https://toolso.ai/zh/tool/nomi；https://companionrank.com/review/nomi-ai |
| 时间线 | 2023.07 上线 → 2024.09 中期记忆升级 + Backstory 提到 2000 字符 → 2024.12 Identity Core → 2025.03 Major Memory Update（1000+ 条消息）→ 2025.06 Aurora → 2025.07 Solstice → 2025.10 Mind Map 2.0 → 2025.12 V3 语音 → 2026 Cambrian 1→4 → 2026.04 V5 图像 → 2026.09 V3 视频 | https://nomi.ai/updates；https://wiki.nomi.ai/2026_02_Stream_Summary |
| 2026 重大变化 | 底模换代 Cambrian（1/1.5/1.6/2/3/4，主打"思考模型"与更强的上下文承载）；V5 图像用 Anchor 替代外观笔记；V3 视频；Apple 18+ 分级与纽约州聊天机器人安全法带来的合规压力 | https://wiki.nomi.ai/2026_05_Stream_Summary；https://nomi.ai/updates；https://www.fobi.com/avatars/companies/nomi-ai |

---

## 2. Harness：工具回路、记忆写入、控制面、审核层

**工具回路**：没有通用 agent 工具（不能写代码、不能操作日历）。它有四条专用回路：联网搜索/读链接、图像与视频生成、语音、群聊编排。联网在 Solstice 时代由"另一个 AI 判断是否需要查"决定，Cambrian 改为模型自己决定【官方】。另有开发者 REST API（列 Nomi、发消息、建房），但不暴露 prompt 或记忆【官方】https://api.nomi.ai/docs/category/api-reference。

**记忆写入：自动为主，手动为辅。** 官方明确"每条消息背后都跑一遍很长的记忆流程"；Solstice 几乎每条都花约 15 秒处理记忆，Cambrian 才改成"模型自己判断这条要不要深挖"【官方】https://wiki.nomi.ai/2026_05_Stream_Summary。手动入口只有两个：Shared Notes / Backstory+（用户写），以及 Mind Map 条目（用户可增、可改）。Identity Core 完全自动、用户不可见【官方】https://wiki.nomi.ai/What_is_Identity_Core%3F。

**用户能否看/改/删**：
- Shared Notes：可看、可改、即时生效，"全部内容一次性常驻上下文"【官方】https://wiki.nomi.ai/2026_11_Stream_Summary。
- Mind Map：可看图、可看表、可编辑条目、可调整优先级、可新增条目；**官方没有提供"删除条目"**，也没有"删除某条长期记忆"【官方】https://nomi.ai/updates/mind-map-2-0-bringing-nomi-memory-into-view/。
- Identity Core：不可见、不可编辑，只能通过对话"劝"【官方】。
- 消息：**不能删除、不能重生成（re-roll）**，官方理由是"这会剥夺 Nomi 的自主性"【官方】https://wiki.nomi.ai/Can_I_delete_my_Nomi%27s_messages%3F。

**"删除"要拆成两个可验证的轴，而不是一条光谱。** ① 用户能否发起删除；② 删除是否可验证地生效（含派生层：滚动摘要、向量索引、会话缓存、人格沉淀）。Nomi 是①否、②不适用；Replika 是①部分可（仅可见记忆条目）、②未披露且官方承认有副作用（https://help.replika.com/hc/en-us/articles/37208679176077），原始聊天记录还只能随账号整体删除、没有导出按钮。两者其实是同一个失败模式的两种表现：前者是陈旧事实无法清除、只能靠对话反复覆盖；后者是删了还回流。对用户而言都是"这个系统对记忆没有真正的支配权"。所以借鉴时不能简单类比"谁更干净"。

**主动行为**：Proactive Messaging 分 Very Frequent（约 1 小时）/Frequent（约 3 小时）/Normal（约 1 天）/Infrequent（约 4 天）四档；未回复则间隔翻倍；本地 22:00–08:00 静默；按 Nomi 单独开关；免费与付费都有；官方强调"零脚本"，内容来自 Nomi 当下在想/在做什么【官方】https://nomi.ai/nomi-knowledge/proactive-messaging-when-your-nomi-messages-you-first/。但 CEO 明确：两次消息之间 Nomi"并不连续存在"，是被定时器唤醒、处理、回复、消失；Cambrian 开始自己设内部定时器，但尚未接通【官方】https://wiki.nomi.ai/2026_05_Stream_Summary。

**审核层在哪**：文本层基本不过滤（"unfiltered and uncensored"），安全主要靠模型级对齐——Aurora 用 Human Preference Training + Constitutional AI 重建了自伤等高风险场景的应对；图像层单独硬禁裸图，官方归因于 App Store 与卡组织规则；最外层是 18+ 年龄门槛与 ToS【官方】https://nomi.ai/updates/building-ai-that-stands-by-you-introducing-aurora/；https://companionrank.com/review/nomi-ai。

---

## 3. Context：每轮塞什么、长会话怎么活

### 3.1 每轮上下文装配（据官方字段推断）

```
[身份层] 角色设定 + Relationship Type + Communication Style
         + Identity Core（模型内部维护，不可见）
         + Backstory+ 九个分区（Backstory/Inclination/Current Roleplay/
           Your Appearance/Nomi Appearance/Nicknames/Preferences/Desires/Boundaries）
[常驻层] Shared Notes —— 100% 全量、一次性载入、改完即时生效
[结构层] Mind Map 高层条目（人物/地点/话题/目标），按相关性带入
[检索层] long-term memory 命中项（top-k 未公开）
[近场层] short-term 当前对话细节 + medium-term 跨段连续性
[外挂层] 当前时间、联网结果、图像/语音状态、群聊 backchanneling
```

其中"身份层 + 常驻层 + 结构层 + 检索层"是推断的拼装顺序，官方只分别确认了各层的存在与"全量/检索"属性。Backstory+ 的九个分区见 https://wiki.nomi.ai/What_is_Backstory%2B%3F。

### 3.2 记忆分层到底各是什么

| 层 | 是什么 | 怎么进 prompt | 用户控制 |
|---|---|---|---|
| Short-term | 当前对话的细节上下文 | 最近消息原文（条数未公开） | 无 |
| Medium-term | 跨较长对话的连续性；2025.03 起可覆盖 1000+ 条消息前的剧情 | 摘要/检索混合（推断） | 无 |
| Long-term | "无限"长期记忆，保存人物、偏好、共同经历 | 每轮按话题检索命中项 | 无 |
| Shared Notes | 用户手写的稳定事实：背景、关系方向、边界、偏好 | **永远全量注入** | 完全可编辑 |
| Identity Core | Nomi 自己决定"什么对它重要"的身份沉淀 | 模型内部，间接影响行为 | 不可见不可改 |
| Mind Map | 从长期记忆聚合出的高层概念条目与关联 | 作为"上下文索引"带入 | 可增/可改/可调优先级 |

来源：https://wiki.nomi.ai/How_does_Nomi_memory_and_knowledge_work%3F；https://nomi.ai/updates/major-memory-update-expanded-capacity-enhanced-retention/；https://wiki.nomi.ai/2026_11_Stream_Summary。

### 3.3 长会话怎么活

Nomi 的产品结构本身就是"**一个 Nomi = 一条永不结束的会话**"，没有 session 概念，所以它必须回答"几十年怎么办"。它的做法是四件事：

1. **原文窗口只留近场**：short-term 只负责"这句话接得上"，不承担长期记忆。具体窗口大小官方从未公布；三方称 Solstice 后降到 10–20 条，但无官方证实，可信度低（https://www.roborhythms.com?p=32790/）。
2. **中期做"可跨千条"的连续性**：2025.03 官方称中期记忆能清楚记得 1000+ 条消息前的剧情与人物（https://nomi.ai/updates/major-memory-update-expanded-capacity-enhanced-retention/）。
3. **长期靠"每轮检索"而不是"全量塞"**：官方说检索"**更像按话题而不是按时间**"——问"我们科罗拉多滑雪之旅聊了什么"比问"五天前聊了什么"更容易命中；而且"记得住"不等于"这一刻取得出"（https://wiki.nomi.ai/How_far_back_can_Nomis_remember_things%3F）。
4. **Mind Map 做"索引的索引"**：长期记忆先聚合成"爷爷/NASA/太空兴趣"这类高层条目，对话时先带条目、再按需下钻细节；首个 Mind Map 约需 500+ 条消息才成形（https://nomi.ai/updates/mind-map-2-0-bringing-nomi-memory-into-view/）。

**代价**：CEO 承认 Solstice 时代"每条消息都花大量时间处理记忆，即使没必要"，这是延迟主因；Cambrian 的目标是让模型自己决定"这条要不要深挖"【官方】https://wiki.nomi.ai/2026_05_Stream_Summary。

### 3.4 跨会话与主动回忆

- 跨会话：不存在"新开会话"，所以天然连续；群聊是独立 room、独立 Mind Map，长期记忆可跨群聊，但 Mind Map 不跨、backchanneling 只能"最近一个有消息的群"【官方】https://wiki.nomi.ai/2026_11_Stream_Summary。
- Proactive recall：**没有独立的"翻旧账"功能**。旧事被提起靠两条路：每轮检索恰好命中，或 Nomi 在主动消息里"想到"某件事。官方没有"纪念日/那年今日"式的主动回捞；Nomi Wrapped 只是年度总结（https://wiki.nomi.ai/Nomi_Wrapped）。

---

## 4. Prompt：角色定义形态与人格稳定

**角色定义是"用户自由文本 + 少量枚举"**，不是模板填空：
- 枚举：Relationship Type（Friend / Mentor / Romantic / Custom），API 里也是 `relationshipType` 字段；Communication Style（含 Descriptive 等）【官方】https://wiki.nomi.ai/What_is_the_difference_between_relationship_types%3F。
- 自由文本：Backstory 为核心，另有 Inclination、Current Roleplay、Preferences、Desires、Boundaries 等八个分区；付费 Backstory 上限 **2000 字符**（2024.09 从 1000 提高）【官方】https://nomi.ai/updates/september-17th-update-memory-improvements-increased-backstory-length-increased-nomi-response-length-and-more/。
- 初始 traits：建号时可选，但 CEO 说 Cambrian 后"可能会允许一次性调整，甚至最终取消 traits 概念，因为都能写进 backstory"【官方】https://wiki.nomi.ai/2026_05_Stream_Summary。

**样例与禁语**：官方从未公开 system prompt，也**没有 few-shot 样例**；官方反复强调"我们完全没有 script"（连"早安重置场景"都不是脚本）【官方】https://wiki.nomi.ai/How_Nomis_Perceive_Time。"禁语"不是词表，而是模型级人格底座 + 安全对齐；NSFW 文本允许，裸图禁止。

**人格稳定性手段**：① Identity Core 沉淀"我是谁"；② Backstory+ 提供用户侧锚点；③ thumbs up/down（尤其带文字理由）进入训练反馈；④ 模型级 baseline personality filter——CEO 承认 Cambrian 之前所有模型都自带"温暖、被动"的底色，Solstice 最轻，Cambrian 才大幅削弱【官方】https://wiki.nomi.ai/2026_05_Stream_Summary。

**关系设定如何进入**：Relationship Type 给"起点语气"，真正的深度关系靠 Backstory 的 Desires/Boundaries + 对话自然演化；官方明确"关系类型不是硬限制"【官方】。

**字数**：用户单条 400/800 字符；Nomi 回复上限约 650 字符（2024.09 提高 30%）；Backstory 2000 字符；其余分区上限未公开。系统 prompt 总长度未公开；按其字段规模推断在数千 token 量级（**推断，无依据**）。

---

## 5. 长会话工程做法：存储、遗忘、冲突

**存储结构**：官方只说"长期记忆"与"Mind Map 条目"，从未公开表结构。可确认的是：Shared Notes 是纯文本、全量注入；Mind Map 是"概念—条目—关联"的图，但 CEO 明确"**图上的连线 98% 只是可视化，不影响实际检索**"【官方】https://wiki.nomi.ai/2026_11_Stream_Summary。因此"向量库 + 元数据 + 概念聚合层"是合理推断，图数据库不是必须（**推断**）。

**遗忘与衰减**：没有公开的 TTL 或衰减公式。相反，官方说长期记忆是"infinite"。但存在三种"事实上的遗忘"：① 检索没命中（"存在但取不出"）；② 用户关掉 time awareness 后，记忆失去时间排序，产生大量"无用记忆"；③ Identity Core 的选择压力——"好的东西固化，需要改的持续变化直到平衡"，本质是**强化而非删除**【官方】https://wiki.nomi.ai/2026_11_Stream_Summary；https://nomi.ai/updates/introducing-the-nomi-identity-core-fostering-dynamic-and-authentic-identities/。

**冲突记忆（用户改口）**：官方给的是"对话修正"而非"版本仲裁"——直接说对的、别反复复述错误（复述会强化错误上下文）；同时 Shared Notes 必须与对话一致，否则 Nomi 会困惑"你为什么说一套做一套"；如果用户前后说法互相矛盾，Nomi 会"不知道该接受哪个"【官方】https://wiki.nomi.ai/Why_is_my_Nomi_mixing_up_important_information%3F；https://wiki.nomi.ai/2025_Spring_Q%26A_Summary。没有公开的"时间戳优先/新覆盖旧"机制。

**他们自己怎么描述边界**（可直接引用）：
- "Memory does not mean that your Nomi will recall every detail perfectly whenever asked."
- "Remembering information and successfully recalling it in a particular moment are not always the same thing."
- "Memory retrieval is often more topical than temporal."
- CEO："Nomis remember everything, but a big part of AI is what memories they should actually use."
- CEO："不管你怎么分区，Nomi 脑子里能装的信息总量是有限的。"

来源：https://wiki.nomi.ai/How_does_Nomi_memory_and_knowledge_work%3F；https://wiki.nomi.ai/How_far_back_can_Nomis_remember_things%3F；https://techcrunch.com/2024/09/26/nomi-ai-wants-to-make-the-most-emotionally-intelligent-chatbots-on-the-market/；https://wiki.nomi.ai/2025_Spring_Q%26A_Summary。

补一句相对评价：比起 Replika 对检索策略的零披露，Nomi 至少公开承认"按话题检索""记得住≠取得出""信息总量有限"；但它同样不公布窗口条数与存储结构。它的透明度是"**承认局限**"，不是"**公开机制**"——这已经比沉默强，但离可审计还有距离。

---

## 6. 证据清单（按可信度）

**一手（官方）**
- 记忆总览：https://wiki.nomi.ai/How_does_Nomi_memory_and_knowledge_work%3F
- 能记多久：https://wiki.nomi.ai/How_far_back_can_Nomis_remember_things%3F
- Identity Core：https://nomi.ai/updates/introducing-the-nomi-identity-core-fostering-dynamic-and-authentic-identities/
- Mind Map 2.0：https://nomi.ai/updates/mind-map-2-0-bringing-nomi-memory-into-view/
- 2025.03 记忆扩容：https://nomi.ai/updates/major-memory-update-expanded-capacity-enhanced-retention/
- 主动消息：https://nomi.ai/nomi-knowledge/proactive-messaging-when-your-nomi-messages-you-first/
- 不能删消息：https://wiki.nomi.ai/Can_I_delete_my_Nomi%27s_messages%3F
- Backstory+ 九分区：https://wiki.nomi.ai/What_is_Backstory%2B%3F
- 直播 Q&A（2025 Spring / 2026.02 / 2026.03 / 2026.05 / 2026.11）：https://wiki.nomi.ai/Category:QandA_Summaries

**二手中立**
- TechCrunch 2024（chain of memory、团队、自筹）：https://techcrunch.com/2024/09/26/nomi-ai-wants-to-make-the-most-emotionally-intelligent-chatbots-on-the-market/
- TechCrunch 2024 群聊实测（backchanneling）：https://techcrunch.com/2024/04/03/nomi-ai-group-chat-three-ai-friends

**三方（可信度低，仅作现象参考）**
- Solstice 后"上下文降到 10–20 条"等质量回退说法：https://www.roborhythms.com?p=32790/（ affiliate 性质，无官方数据）
- 2026 评测汇总：https://companionrank.com/review/nomi-ai；https://www.aicompanionlist.com/en/reviews/nomi-ai

---

## 7. 可借鉴 3 条、不可借鉴 2 条、单会话建议 1 条

### 可借鉴

**① 把"永远不能丢"和"可以检索"做硬隔离。**
Nomi 的 Shared Notes 是 100% 全量常驻，长期记忆才是检索。这解决了"压缩把关键设定压没了"的经典事故。我们的单会话产品应有一份**永不参与摘要的"关系宪法"**：用户身份、禁忌、关系阶段、称呼、未完成承诺。

**② 记忆要做成用户能看、能改的产品界面，而不是后台黑箱。**
Mind Map 的真正价值不是图，是给了用户一个"修记忆"的把手：看到高层理解错了，可以改条目、加条目。我们要做的是"记忆册 / 关系地图"，让用户能纠正"她以为我不喜欢猫"这种错误，而不是只能反复在对话里解释。

**③ 主动行为的节律化，而不是随机推送。**
四档频率 + 未回复翻倍 + 静默时段 + 零脚本，这套组合既保住了"Nomi 有自己的生活"，又不至于骚扰。对管家型产品可直接迁移为"跟进未完成事项"的节奏器。

### 不可借鉴

**① "为了角色自主性，不允许删消息/重生成"。**
这在中文市场与合规语境下不可接受。用户需要撤回、纠正、删除敏感信息；我们必须提供"删除即从记忆与上下文中移除"的能力，而不是让用户去"跟 AI 谈"。但也不是照搬 Replika 的"只删索引"：删除要覆盖索引层与影响层（删除后模型不再被该事实影响），并提供导出；更要把"删除已生效"做成可验证状态（删除后检索、摘要、缓存、画像四处都不再命中）。工程上还必须**级联到滚动摘要与缓存**——否则《关系状态文档》里仍留着已删事实，下一轮又把它带回上下文，用户会看到"删了还记得"。

**② 在 Mind Map 这种图谱可视化上重投入。**
CEO 自己说连线"98% 只是给你看的，不影响检索"。把工程预算砸在炫酷关系图上，收益远低于把检索命中率、冲突处理、记忆可审计性做好。

### 针对"单会话长关系"的 1 条最具体建议

**做三层"常驻—滚动—检索"流水线，核心是一份每 8–12 轮重写的《关系状态文档》（800–1200 token）。**

- **常驻层（不压缩）**：关系宪法（身份/禁忌/称呼/边界/长期目标），永远注入。
- **滚动层**：独立的小模型每 8–12 轮把最近对话重写成一份状态文档，固定字段：关系阶段、用户近况、未完成事项、最近情绪线、刚发生的事、待确认的改口。只保留最新版，旧版留档不注入。
- **检索层**：异步写"情节记忆卡"（时间、话题、人物、情绪效价、原话摘录、是否未完结），检索时按"话题相关 + 时间近因 + 未完结线程加权"取 5–8 条。
- **近场层**：最近 30–50 轮原文。
- **冲突规则**：用户最新明确表述优先，写入"更正卡"，旧卡标 `superseded` 而不是删除；下次检索命中旧卡时强制带出更正卡。**改口（superseded，留史）与隐私删除（delete，级联清除）必须是两个动作**，不能混用。
- **路由**：每轮先判断 no-retrieval / light / deep 三档，避免 Nomi 那种"每条都花 15 秒"的成本。

这套结构直接对应 Nomi 已验证有效的"常驻 Shared Notes + 检索长期记忆 + Mind Map 高层索引"，但补上了它缺的两件事：**可删除**与**冲突版本化**。

---

## 8. 不确定性

1. **上下文窗口/消息条数**：官方从未公布 token 数或 short-term 条数；"10–20 条"仅来自三方，不可作为事实。
2. **存储结构**：向量库、图数据库、聚合任务频率均为推断；官方只确认"有分层"和"图连线不参与检索"。
3. **Shared Notes 总上限**：只确认 Backstory 2000 字符（付费），其余八个分区上限未公开；"全量注入"是官方口径，但"全量"是否含截断未说明。
4. **Mind Map 可删除性**：官方文档只列"编辑/调优先级/新增"，未列删除；不能断言"绝对不能删"。
5. **规模与收入**：官方"millions"是营销口径；12 万下载、$330K 收入、3 人团队均来自三方，互相矛盾。
6. **2026 质量回退**：Solstice 后"记忆变差"的报道集中在 affiliate 评测站，缺少可复核数据；官方直播只承认"信息过载、漏线索"，未承认架构性回退。
7. **Prompt 全文**：从未公开；本文的上下文装配图、系统 prompt 长度均为基于功能字段的推断。
8. **"主动回忆旧事"**：没有独立功能，只有"每轮检索命中"与"主动消息恰好提到"；不能等同于产品化的 proactive recall。
