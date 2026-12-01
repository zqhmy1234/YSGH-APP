# Character.AI 深挖：一个用"角色资产"换掉"记忆资产"的样本

> 拆解口径：Harness（回路与约束）→ Context（这一步让它看到什么）→ Prompt（话怎么措辞）。
> 我们的参照系：中文情感陪伴 + 角色扮演 + 管家，**一个用户从第一天到最后一天只有一段会话**。
> 查证时间：2026-12-01。凡标注〔推断〕的为我基于证据的推理，非事实。

---

## 一句话结论

Character.AI 把"记得住"做成了**用户的手工活**：记忆归属聊天而非人、淘汰按"最近"而非"重要"、跨会话要用户自己点一次"复制"。它的工程投入全在**KV 缓存复用**（省算力），不在**长程状态**（保关系）。所以"日均 120 分钟"和"公认记不住"并不矛盾：前者靠角色供给，后者它从没打算用架构解决。

---

## 一、事实基线

| 项 | 数据 | 来源 |
|---|---|---|
| 定位 | 角色扮演 / AI 娱乐平台。数百万用户创建角色，支持群聊、语音通话、图片视频（Imagine、AvatarFX）、Series、Streams | 〔S2〕〔S3〕 |
| MAU | 2024-08 峰值 2200 万（Sensor Tower）；破产申报口径约 **1200 万**；另有 2800 万说法（中文报道转述，口径不明） | 〔S4〕〔S27〕〔S34〕 |
| 注册用户 / DAU | 累计超 2 亿；**DAU 未找到公开资料** | 〔S34〕 |
| 强度 | 日均 90 分钟（2024）/ 120 分钟（破产文件口径）；日均约 25 次对话 | 〔S4〕〔S28〕 |
| 定价 | 免费；c.ai+ **$9.99/月 或 $94.99/年**；c.ai lite **$4.99/月**；另有 Charms 内购 | 〔S9〕〔S33〕 |
| 付费转化 | 2024 年底付费订阅约 **13.9 万人**，转化率 **<0.7%** | 〔S3〕 |
| 2026-08 收入 | 月收入 **$530 万**（订阅 $280 万 + 广告 $250 万） | 〔S3〕〔S28〕 |
| 2026-08 成本 | 月运营费用约 **$1330 万**，月亏 **$800–900 万**；算力 1–8 月累计 **$5610 万**，占 opex 约 45% | 〔S3〕〔S28〕 |
| 单位经济〔计算〕 | ARPU ≈ **$0.44/人月**；算力 ≈ **$0.58/人月**，净亏 $0.14 起，不含法务 | 由〔S3〕〔S27〕推算 |
| 破产 | 2026-10-12 特拉华州 Chapter 11，Case No. 26-11603 (BLS)；资产与负债各 5000 万–1 亿美元；**无有担保负债**，现金及投资约 **$5700 万** | 〔S1〕〔S25〕 |
| 竞购 | Disney 为 stalking horse：**$2000 万**买非独占永久 IP 许可 + 相关 claims；另同意 3 年内付 **$1.8 亿**雇佣 60+ 员工。Smirks and Pangs（Octave Fund I 全资子）**$1000 万**现金 + 承担负债，竞购消费平台本体 | 〔S1〕〔S5〕〔S25〕〔S35〕 |
| 阻力 | 39–42 位州检察长反对随资产出售用户聊天记录：涉 **2100 万美国账户**，其中 **210 万+ 未成年账户**。拍卖 12-01，sale hearing 12-03/04（后 adjourn 至 12-07/08，各源不一致） | 〔S5〕〔S25〕〔S26〕 |
| 前史 | 2024-08 Google 以约 **$27 亿**获非独占技术许可并返聘创始人 Noam Shazeer | 〔S27〕〔S35〕 |

**失败归因（按可验证程度排序）**：① 单位经济结构性倒挂——$9.99 封顶收入追不上按 token 线性增长的推理成本；② 2024-08 核心团队被 Google 抽走，之后靠换模型降本，人格稳定性下滑；③ 未成年诉讼与监管叠加（曾和解五起家庭诉讼）；④ 热门角色大量来自动漫影视，平台不掌握 IP 定价权。

> **对我们最刺眼的一条**：它持有 2100 万人的私密对话——本该是"记忆资产"，但记忆在架构上归属"某次聊天"，破产时这份资产只能当**负债**卖（州检察长要求剥离）。**记忆不归属于"人"，就不是资产。**

---

## 二、Harness：几乎没有回路，约束全在事后

### 2.1 工具回路：无

没有函数调用、没有外部动作、没有日程/提醒/代办。仅有的是内容能力与读入能力：

| 能力 | 性质 |
|---|---|
| Imagine / AvatarFX / 视频 / 语音通话 | **生成**（输出模态扩展） |
| 群聊（多角色同场） | 多角色编排，仍是生成 |
| Series / Streams / Feed | 非交互内容分发 |
| **Lorebook** | **读**：关键词命中即把词条注入上下文〔S15〕〔S16〕 |

它做不了"替我记住并安排"，只能"陪我演"。这是**管家能力为零**的标杆样本。

### 2.2 记忆写入：四条通道，分档要看清
| 通道 | 是什么 | 谁触发 | 是否付费限定 | 生效范围 |
|---|---|---|---|---|
| **Persona** | 用户自述身份，跨所有角色 | 用户手写 | 免费 | 全局（跨角色） |
| **Story Memory** | 一段约 **400 字符**的自由文本，**每轮注入** | 用户手写 | 免费 | 该聊天 |
| **Pin to Memory** | 手动钉住单条消息。上线时 5 条，现免费 **15 条**，c.ai+ 翻倍 | 用户长按 | 免费（额度分档） | 该聊天 |
| **Facts** | 后台**自动抽取**事实，分 Persona / 角色 / 配角 三个 tab | 系统自动 | **c.ai+ 限定** | 该聊天，可手动"复制到新聊天" |
| **Lorebook** | 世界词条，关键词触发（每条 ≤8 个关键词） | 系统按关键词 | c.ai+ beta | 角色级，可跨角色共享 |

**核实结论**：团队原假设"pinned memories + c.ai+ 的 Facts 自动抽取"——**方向对，分档要修正**。Pinned 是**免费人人有**（2024 年上线时 5 条，后扩到 15 条）〔S7〕；真正付费限定的是 **Facts 自动抽取**和 **Memory Usage 完整可视化**〔S6〕。2026-05 做过一次大改版，把旧功能重新命名为 Story Memory / Facts / Memory Usage〔S6〕〔S8〕。

### 2.3 用户可控性：高，但只在"写"这一侧

能改 Facts、关自动抽取、删配角、pin/unpin、写 400 字。**不能**看模型实际收到的 prompt、不能改平台侧约束、不能导出记忆、不能说"这条忘掉"。官方唯一姿态是"给你一个面板自己修"。

它把 Context 工程**外包给了用户**。1200 万人里能写出有效 400 字状态摘要的是极少数——这就是"记不住"口碑的机制来源。

### 2.4 审核层：四层，且在诉讼后变成结构性限制

① **年龄分层模型**：U18 走独立模型，不是同模型加严〔S33〕；② **Age Assurance**：自研年龄估计 + Persona（自拍为主，ID 兜底）〔S17〕〔S18〕；③ **输出分类器 + 输入控制 + 角色发现限制 + 人工审核**〔S33〕；④ **危机信号检测**：官方明确按"跨多轮信号"判断，而非单条命中〔S19〕。

关键变化：**2025-11-25 起，U18 完全取消开放式聊天**。过渡期先限 2 小时/天，再降到 1 小时/天，然后分两批下线；U18 只保留 Stories / Imagine / AvatarFX / Streams〔S17〕〔S18〕。过滤器"Bob"2025-08 改为上下文感知（按对话走向判断而非关键词），Soft Launch 风格 18+ 且需 c.ai+，但**规则本身没松**：c.ai+ 不解除过滤〔S33〕。

一个工程细节值得抄：**"角色文本声称自己已解除限制"不等于解除**——账号级审核在模型之外，prompt 碰不到。这和我们的"共情硬拦"同构，可以直接拿来做对外解释话术。

### 2.5 主动行为：无

三次独立测评口径一致：CAI 是**纯响应式**，不主动发消息〔S29〕〔S30〕〔S31〕。有的是 **Dynamic Greeting**（新开聊天时换一条开场白）和用户发起的语音通话——前者是"新会话的随机开场"，不是"注意到你不在了"。在"主动"上它落后于 Replika / Nomi / Kindroid 全部，这是失守"关系"的关键缺口。

---

## 三、Context：本报告的重点

### 3.1 每轮到底塞了什么

按官方文档可复原的装配顺序〔S6〕〔S13〕〔S15〕：

```
[平台侧硬约束：内容政策 / 年龄模型 / 输出分类器]   ← 不可配置，不在角色卡内
[Chat Style：模型 + 风格配置]                      ← 换模型，不是加提示词
[Persona 全局自述]
[角色 Definition  ≤ 32,000 字符]                   ← 每轮全量，无论相不相关
[Greeting  ≤ 4,096 字符 × 最多 6 条]               ← 首条作为"文风模板"
[Lorebook 命中条目（关键词触发）]                   ← 按需，不命中不占位
[Story Memory  ≈ 400 字符]
[已 Pin 的消息 ≤ 15（c.ai+ 30）]                   ← 受保护，不参与淘汰
[Facts（c.ai+）]
[最近 N 轮对话（滚动窗口）]
```

### 3.2 窗口多大：没有官方数字，只有一个硬线索

官方帮助中心只说"角色能参考的上下文是有限的，近期没提到的就会像忘了一样"〔S10〕，从未公布 token 数。

唯一的一手硬数据来自 Shazeer 2024-06 的推理优化博文：**"平均每条消息的对话历史是 180 条"**〔S21〕〔S22〕。注意这不是"窗口上限"，这是**生产环境里每次请求实际携带的历史长度**。

第三方实测估算集中在 **4,000–8,000 tokens / 最近 50–150 轮**〔S8〕〔S11〕，另一家给到 8k–9k〔S12〕。三者互相之间就有 2 倍差，全部标为估算。

> 〔推断〕两个数字能对上：180 条 × 短信式短句（CAI 的主流用法）≈ 4k–8k tokens。一旦用户进入长段落角色扮演，180 条会远超声明的 token 预算，于是先触顶、先丢。**这解释了为什么"轻度聊天的人觉得它记得住，重度扮演的人觉得它完全失忆"**——不是两类用户运气不同，是同一个窗口被两种文本密度撑出了不同结果。

### 3.3 超了怎么办：丢弃为主，后台"整理"为辅，没有检索

| 机制 | 是否有 | 证据 |
|---|---|---|
| 最老消息滑出（丢弃） | 有，默认行为 | 〔S10〕〔S11〕 |
| 后台摘要 / 压缩 | **有，但未公开算法**。官方原话："As your chats stretch on, Memory tidies older context in the background and keeps what matters"，且明确 Story Memory 与 pin 的内容受保护、不受影响 | 〔S6〕 |
| 向量检索 / RAG over history | **无**。Lorebook 是**关键词触发**，官方反复用 keyword，不是语义检索 | 〔S15〕〔S16〕 |
| 分层记忆（角色 / 世界 / 会话 / 人） | 有，见下 | — |

它**没有**"该提时提"的能力：没有任何机制判断"三天前那个承诺现在该兑现了"。这是它和 Nomi/Kindroid 最本质的差距，也是我们单会话产品最该占的位置。

### 3.4 记忆分层：五层，但顶层缺一块

| 层 | 内容 | 生命周期 | 谁维护 |
|---|---|---|---|
| L0 Persona | 用户自述 | 永久，跨角色 | 用户 |
| L1 角色卡 | Definition + Greeting | 永久，跨会话 | 创作者 |
| L2 世界 | Lorebook | 永久，按关键词 | 创作者（c.ai+） |
| L3 会话记忆 | Story Memory + Pin | **该聊天** | 用户手工 |
| L4 抽取事实 | Facts | **该聊天**，可手动复制 | 系统（c.ai+） |
| L5 工作窗口 | 最近 N 轮 | 滚动 | 系统 |

缺的正是最重要的那层：**L3.5「跨会话、归属人、自动维护」的关系状态**。CAI 用"复制 Facts 到新聊天"这个**手动按钮**替代了它〔S6〕〔S9〕。

### 3.5 为什么社区普遍说"它记不住"

四个原因，按重要性：

1. **记忆归属聊天，不归属人。** 官方设计如此："Memory in Character.AI belongs to a chat, not to a character"。新开聊天默认从角色卡 + Persona 从零开始〔S9〕。用户以为"换话题"，系统理解为"换故事"。
2. **淘汰按时间，不按重要性。** 唯一能改变权重的动作是用户手动 pin，而 pin 只有 15 条预算——在几百轮的关系里等于没有。
3. **Facts 抽取可靠性差。** 多个测评明确建议"不要把 Facts 当主记忆"，抽取问题持续一年以上〔S11〕〔S9〕。
4. **模型换代造成"人格漂移"，被用户感知成"忘"。** 2026-04-28 Roar / Pawly 下线，05-08 Meow / Nyan / Goro 等旧风格全下线；PipSqueak 2 约 80 条后开始漂移并混同配角，DeepSqueak 能撑数小时但要 c.ai+〔S33〕〔S23〕。**"忘"和"变了一个人"在体验上是同一件事。**

第 4 点最容易被工程团队忽略：**换模型 = 换人格**，对陪伴产品是删库级操作。

---

## 四、Prompt：把 prompt 工程整体外包给创作者

### 4.1 结构（全部官方字段，含字符上限）

| 字段 | 上限 | 说明 |
|---|---|---|
| Name | 3–20 字符 | |
| Tagline | 50 字符 | |
| Description | 500 字符 | **用角色第一人称写** |
| Greeting | 4,096 字符 × 最多 6 条 | 首条被当作"文风最强参照" |
| **Definition** | **32,000 字符**，自由文本 | 人格主战场 |
| Example dialogues | 结构化：`+ User message` / `+ Character message` / `+ End of dialog` | 官方首推 |
| 占位符 | `{{char}}` / `{{user}}` | 可用于 Definition 与 Lorebook |

### 4.2 作者能写什么：几乎全部，且官方给了"权重"规则

官方三条，非常工程化〔S13〕：

- **"AI 从上往下读，越靠前影响越大"**——位置即权重。
- **"几千字的精炼定义通常比写满上限更好"**——鼓励收敛，不是堆量。
- **"形容词没用，写行为"**——"友善/复杂"无效；"记得每个人名字、会问他们今天怎样，但有人问起她就转移话题"有效。

推荐顺序：Identity → Personality → Dialogue examples → Behavioral rules（短）→ 其余。

### 4.3 样例机制：它最值得抄的一处

`+ End of dialog` 强制切分每段样例，并要求：写 **2–3 段不同语域**（紧张 / 日常 / 意外）让模型泛化而非死记；每段用**不同替身名**，因为同名会被读成一段连续对话；不写具体全名，否则模型会预期那个特定的人。这套细节是三年创作者生态沉淀的，直接可用。

### 4.4 人格稳定性靠什么

四根柱子，**没有一根在平台侧**：① Definition 前部（位置权重）；② Greeting 作为文风模板（"开场白怎么写，后面就一直怎么回"）；③ 用户用 `(( ))` / `[ ]` 做 OOC 纠偏〔S8〕；④ Chat Style 模型本身的能力（DeepSqueak 长会话更稳，PipSqueak 2 约 80 条后漂移）〔S23〕。

### 4.5 平台侧有没有全局系统提示

**未找到公开资料**。可确认的只有两点：

- 存在与 Definition 完全无关的**独立约束层**（输入控制 / 输出分类器 / 年龄模型），角色卡碰不到，付费也碰不到〔S33〕；
- `Chat Style` 是**换模型/换风格配置**，不是往上下文里插一段提示词〔S24〕〔S33〕。

**纠正一个术语**：Character.AI 官方术语里**没有 "Character Book"**。Character Book / `character_book` 是 SillyTavern / Character Card V2 生态的字段名〔S32〕；CAI 上的 "Character Book" 只是某个用户创建的角色名。CAI 的对应物是 **Definition + Lorebook**。这个混淆在同业报告里很常见。

---

## 五、长会话工程：它优化的是账单，不是记忆

### 5.1 公开的架构线索

| 来源 | 内容 |
|---|---|
| Inside Kaiju〔S20〕 | 自研模型家族 Kaiju，13B / 34B / 110B 三档。MQA（KV cache 比 GQA 小 8 倍）、滑窗 1024 tokens 与全局注意力约 **5:1** 交织、跨层 KV 共享（2–3 层共一份）、int8 量化感知训练。原文直说："聊天推理高度依赖 **KV cache 命中率**" |
| Shazeer 2024-06〔S21〕〔S22〕 | 整套栈把推理成本降到最初 **1/33**；KV cache 缩小 **20 倍以上**；**跨轮状态缓存 + sticky session（同一对话粘同一台机）+ radix tree LRU**，缓存命中率 **95%**；并称用商业 API 会贵 **13.5 倍** |
| 破产文件〔S28〕 | 降本手段：把推理迁到更便宜的 GPU、**post-train 开源权重模型**而非自研，并裁员 |
| 后续〔S20〕 | 官方博文自述团队 "shifts towards building on top of Open-Source models" |

### 5.2 关键判断：缓存复用 ≠ 记得住

95% 的缓存命中省的是**钱**——同一对话的 KV 张量不用重算。它**不增加一比特的记忆容量**：窗口还是那个窗口，淘汰还是那个淘汰。

**这两件事被业界长期混为一谈。** 我们的工程团队要拿这条当红线：任何"上下文复用/前缀缓存"的优化，都不能写进"记忆能力"的成果里。

### 5.3 "Story Memory" 真伪核实

**真实存在**，2026-05 上线，与 Facts、Memory Usage 一起发布〔S6〕。但**名字骗人**：它不是自动的故事摘要器，而是**用户手写的自由文本框（约 400 字符）**；不压缩、不推理、不主动更新。所以它的存在恰恰是"平台不做摘要、让用户自己做"的证据，而不是反例。

### 5.4 成本与上下文长度的关系

官方从未给出"每多 1k token 成本增加多少"。替代证据：算力占 opex 45%，2025 年月均算力约 $1000 万 vs 收入 $530 万〔S28〕〔S3〕——**算力接近收入的 2 倍**。在 $9.99 封顶的订阅模型里，任何"窗口做大 10 倍"的方案财务上直接不可行。这解释了它为什么宁愿做 pin 面板也不做长上下文。

---

## 六、可借鉴 3 条 / 不可借鉴 2 条

### 可借鉴（成本从低到高）

1. **Definition 的"位置即权重"+ 结构化样例写法。** 直接搬：身份在前、行为规则在后且短、样例 2–3 段换语域、每段 `End of dialog`、替身名不重复。零成本，且这套规则本身就是创作者/运营的 SOP。

2. **记忆面板按"角色 / 配角 / 用户"三栏组织，而不是一条流水账。** 我们的记忆条目现在是平铺的；按"谁的事实"分栏贴合叙事，也给了用户"记错了，我改这里"的出口。配套要有 Memory Usage 那种"还剩多少"的可视化——把"记不住"从投诉转成可管理预期。

3. **"常驻 vs 按需"二分法。** 官方规则一句话："始终相关的进 Definition，偶尔相关的进 Lorebook"。映射到我们：**人格与关系基调必须常驻；世界细节与配角档案按需注入**。没有 RAG 时，这是唯一能同时做到"深"和"省"的结构。

### 不可借鉴

1. **记忆归属会话。** "复制 Facts 到新聊天"看着好抄，但它是**手动动作**而非机制；我们是单会话产品，抄这个等于把唯一的结构性优势扔掉。**它是它的问题的解，不是我们的解。**

2. **滑窗 + 手写 pin 的"用户自己管记忆"路线。** 在 1200 万规模上必然崩：能写 400 字状态摘要的是极少数，剩下的人得到"随机失忆"。它还把"什么重要"交给了最没有全局信息的角色。**这是口碑崩塌的直接机制，不是可优化项。**

### 专门针对"单会话长关系的上下文压缩"：一条最具体的建议

**反面教训先摆清楚**：CAI 的淘汰是"按时间丢最老"，只有用户手动 pin 才能翻案。在一段从第一天延续到第一千天的会话里，这是**最坏的排序**——第 3 天说过的承诺比昨天的天气重要一百倍，而系统恰好先丢前者。

**建议：压缩单位从"消息"改成"状态"，且状态用固定 schema 的 diff 更新，不用摘要文本。**

具体做法：

- 维护一份结构化 `State`，字段固定且有限，建议不超过 6 个：`关系阶段` / `未闭合承诺（带时间锚）` / `当前场景与在场人物` / `人物名册（含称呼偏好）` / `禁忌与红线` / `最近一次情绪转折`。
- 每 N 轮（建议 20–30 轮，或场景结束时）由模型**只更新这几个字段**，输出**字段级 diff**，不重写全文；原文另存为可检索档案，不进 prompt。
- prompt 里**永远只放 `State` + 最近窗口**，不放任何自由文本摘要。
- 每次 `State` 变更**留版本、用户可见、可回滚**。

为什么不是摘要：摘要是自由文本，每次重写都会漂移，且错在哪个事实无法定位、无法校验、无法审计；`State` 是有限 schema，错能定位到字段，能挂校验规则（比如"未闭合承诺"必须有时间锚，否则视为脏数据），也能在压缩时保住"该提时提"的判据。**摘要解决"塞不下"，状态解决"该记得什么"——单会话产品要的是后者。**

这正是 CAI 完全没做的那一层，也是"角色资产 vs 记忆资产"的分界线：角色可以被下一个平台复制，`State` 不能。

---

## 七、不确定性（这些数字别直接引）

| 项 | 状态 |
|---|---|
| **上下文窗口 token 数** | **无官方数字**。4k–8k / 50–150 轮 / 8k–9k 三个估算互差 2 倍，全部来自第三方实测。唯一硬数据是"平均历史 180 条消息"，但那是**平均值，不是上限**，也没有配套 token 数 |
| **1200 万 MAU** | 二手转述破产文件（TechCrunch / PYMNTS / RoboRhythms 口径一致），未见原件。2200 万是 Sensor Tower 移动端口径，2800 万见于部分中文报道。**峰值到底多少，没有统一答案** |
| 收入与算力（$530 万 / $5610 万） | 来自 Dealroom / PYMNTS 对破产文件的转述，未核原始 Docket |
| 州检察长数量 | 39 / 40 / 41 / 42 各源不一致（含 DC 与否的差别） |
| sale hearing 日期 | 12-03/04 与 12-07/08 两种口径 |
| 日均时长 | 75 / 90 / 120 分钟三种，分别对应不同年份与统计口径，中文报道常混用 |
| "无主动消息" | 三次第三方测评结论一致，但**不是官方声明**；官方从未正面否认过 |
| Facts 抽取准确率 | **无任何公开量化**，只有"可靠性差"的定性描述 |
| 平台侧是否有全局系统提示 | **未找到公开资料**。只能确认存在独立于角色卡的约束层，其具体形态（提示词 / 分类器 / 模型微调）不明 |
| §3.2 中"短句 vs 长段落导致不同体感" | **推断**，无直接证据 |
| 破产主因排序 | 我的归因，非官方口径 |

---

## 来源

- 〔S1〕Chapter 11 Update and Transaction Notice — https://blog.character.ai/chapter-11-update-and-transaction-notice
- 〔S2〕澎湃新闻《Character.AI之后，下一个消失的"电子朋友"是谁》— https://m.thepaper.cn/newsDetail_forward_34402337
- 〔S3〕搜狐财经《2800万月活难抵月亏近千万美元》— https://business.sohu.com/a/1099743708_122500757
- 〔S4〕新浪财经/投资界《Character.AI都要破产了，AI陪伴却开始闷声赚大钱》— https://finance.sina.com.cn/jjxw/2026-11-13/doc-iniypvhp3735258.shtml
- 〔S5〕中新经纬/腾讯新闻（210 万未成年账户、42 州检察长）— https://news.qq.com/rain/a/20261126A078MM00
- 〔S6〕Smarter Memory for Smarter Chats（Story Memory / Facts / Memory Usage 官方发布）— https://blog.character.ai/memory
- 〔S7〕New Feature: Pinned Memories（官方帮助中心，免费 5 条）— https://support.character.ai/hc/en-us/articles/24327914463003-New-Feature-Pinned-Memories
- 〔S8〕Character.AI Memory Explained: What It Remembers in 2026（三层记忆与 400 字符字段）— https://pocketanimus.com/guides/character-ai-memory
- 〔S9〕Does Character AI Remember Conversations? What Carries Over（"记忆归属聊天不归属角色"）— https://mysoftly.ai/guides/does-character-ai-remember-conversations
- 〔S10〕Why do Characters forget things?（官方）— https://support.character.ai/hc/en-us/articles/15063870278171-Why-do-Characters-forget-things
- 〔S11〕How to Get an AI Story App to Remember Your Story（Facts 可靠性、每 20–30 轮摘要）— https://euphoriastories.com/blog/how-to-get-ai-to-remember-your-story
- 〔S12〕Why Does Character AI Forget Everything?（8k–9k 估算、"context rot"）— https://kenoticlabs.com/insights/character-ai-memory
- 〔S13〕Character Definition（官方，32,000 字符上限、从上往下读、样例写法）— https://support.character.ai/hc/en-us/articles/50609183646875-5-Character-Definition
- 〔S14〕Templates and Examples（官方，字段上限汇总、Ira 完整范例）— https://support.character.ai/hc/en-us/articles/50609592926235-9-Templates-and-Examples
- 〔S15〕Lorebooks（官方帮助中心，关键词触发、≤8 关键词、c.ai+ beta）— https://support.character.ai/hc/en-us/articles/52739596326811-Lorebooks
- 〔S16〕Introducing Lorebook（官方发布）— https://blog.character.ai/lorebook/
- 〔S17〕Taking Bold Steps to Keep Teen Users Safe on Character.AI（官方，U18 取消开放式聊天）— https://blog.character.ai/u18-chat-announcement
- 〔S18〕An Update On Changes to Our Under-18 Experience（官方，2h→1h→下线分两批）— https://blog.character.ai/an-update-on-changes-to-our-under-18-experience/
- 〔S19〕Continuing To Build Upon Our Safety Priorities（官方，"跨多轮信号"检测、Persona、k-ID）— https://blog.character.ai/continuing-to-build-upon-our-safety-priorities/
- 〔S20〕Inside Kaiju: Building Conversational Models at Scale（官方，MQA / 滑窗 5:1 / 跨层 KV / int8）— https://blog.character.ai/inside-kaiju-building-conversational-models-at-scale
- 〔S21〕澎湃《每秒处理2万推理请求，Transformer作者公开优化秘诀》— https://www.thepaper.cn/newsDetail_forward_27811625
- 〔S22〕AINews: Shazeer et al (2024)（"平均 180 条历史"、95% 缓存命中、sticky session、1/33）— https://buttondown.email/ainews/archive/ainews-shazeer-et-al-2024
- 〔S23〕Character.AI Chat Styles Explained: What's Left After the 2026 Purge（PipSqueak 2 约 80 条漂移、DeepSqueak 需 c.ai+）— https://tukiai.com/?p=3834
- 〔S24〕Character.AI 上线 ShortSqueak 与 PipSqueak 3（2026-09-28）— https://digg.com/ai/6pm993xb
- 〔S25〕ElevenFlo: Judge clears Octave-owned $10M bid（$5700 万现金、两笔 stalking horse、$350k 分手费）— https://elevenflo.com/cases/character-technologies-inc-20283/analysis
- 〔S26〕Character.AI's Dec. 1 sale draws 39-state AG objection — https://aiweekly.co/alerts/characterais-dec-1-sale-draws-39-state-ag-objection
- 〔S27〕Is Character AI Losing Users and Money?（12M MAU、FY2025 收入 $23.6M、$2.5B 估值口径）— https://www.roborhythms.com/?p=30052/
- 〔S28〕PYMNTS: Character.ai Bankruptcy Exposes the High Cost of AI Companionship（$5610 万算力、120 分钟、40 州 AG）— https://www.pymnts.com/?p=4327538
- 〔S29〕AI Girlfriend Apps That Text You First（CAI 未文档化主动消息）— https://tooshy.ai/best/ai-girlfriend-apps-that-text-you-first
- 〔S30〕What your AI companion does when you stop messaging（"Character.AI waits for you"）— https://pocketanimus.com/insights/what-ai-companions-do-when-you-stop-messaging
- 〔S31〕Character.AI Review 2026 — Variety, Bugs and Platform Gaps（无主动、Dynamic Greetings）— https://companionscoutai.com/reviews/character-ai/
- 〔S32〕Character Card V2 Specification（`character_book` 是 Tavern 生态字段）— https://github.com/malfoyslastname/character-card-spec-v2/blob/main/spec_v2.md
- 〔S33〕Does Character AI Still Have a Filter? What Changed in 2026（四层审核、模型下线日期、Soft Launch 需 c.ai+）— https://aitestchamber.com/does-character-ai-have-a-filter/
- 〔S34〕大数跨境《1亿美元融资背后：阿里布局AI社交》（2 亿注册、1200 万 MAU）— https://www.10100.com/article/158257766
- 〔S35〕Tech Times: Character.AI Files Bankruptcy（12M MAU、C1.2、Disney 与 CTO 流转）— https://www.techtimes.com/articles/328969/20261014/characterai-files-bankruptcy-12-million-users-private-conversations-now-disneys-to-bid.htm
