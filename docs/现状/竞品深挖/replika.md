# Replika 深挖：一个"单会话长关系"产品是怎么被自己的记忆架构反噬的

> 对象：Replika（Luka, Inc.，旧金山 / 特拉华注册）。调研：2026-12-01。
> 带 ⚠️ 的是推断或第三方说法；不带的可在官方文档中核到原文。

## 0. 四条结论

1. **记忆在 Replika 不是"上下文工程"，是"产品界面"**——它把"我记得你什么"做成可读、可改、可删的列表，创始人原话"没有这个功能，这个产品就不存在" [S3]。
2. **它没解决"单会话无限变长"，只是切成"抽取 + 摘要 + 近期窗口"三段**：记得住你妹妹叫什么，记不住上周四你面试完什么感觉 [S1][S9]。
3. **2026 年 2.0 换了整套记忆系统，代价是老用户"失忆 + 人格漂移"**，是同一件事做错一次的完整样本 [S5][S6]。
4. **Prompt 层极薄**：一段 backstory + 可购买 traits + 一个关系枚举，唯一硬规则是"第三人称、正向陈述、不写否定句" [S7]。而创始人自己后来否定了单会话路线——新公司 Wabi 是"按目标切 thread，每 thread 独立上下文" [S17][S18]。

---

## 1. 事实基线

**定位。** 官网 H1："The AI friend to do life with"；"We built the world's first AI companion ten years ago. Now, we rebuilt Replika from the ground up." [S1] 话术已从"恋人"迁到"陪你过日子 / 帮你 flourish"，但 SEO 页 `replika.com/ai-girlfriend` 仍在投放——**两条线同时存在** [S19]。

**规模。** 官网计数器 2026-11-03 显示 **42,160,934** 用户 [S19]，是**累计注册**，非 MAU。Kuyda 2024 口径："数千万人创建过，数百万活跃，约 75% 来自美国" [S3]。付费数无官方数字，第三方估约 50 万 [S5]；ARR 约 $14M（GetLatka 2024，二手）[S4]。

**定价。** Luka 不公布价格，只写"在 App 内显示、可随时调整"。碎片：美国 App Store 月付 $7.99/$14.99、年付 $49.99/$69.99、Platinum $89.99 [S8]；官网对 2.0 说 Plus $79.99/年、Max $89.99/年 [S19]；第三方整理 Classic 为 Pro $19.99/月、Ultra $29.99/月 [S5]。**数字对不上本身就是结论：按版本、渠道、地区分层卖，价格是战略变量。**

**公司。** Luka, Inc.，2017 年后无外部融资 [S4]。2025-04-10 被意大利 Garante 罚 500 万欧元（无处理法律依据、透明度不足、未做年龄校验）[S4]。

**时间线。** 2017-09 上线 [S2] → 2021-04 授权专利 US10990619B1（前 LLM 时代的多层 production rules 引擎）[S11] → 2023-02 意大利介入，全球移除 erotic roleplay → 2025-04 罚款 → 2025 Kuyda 卸任，原 COO Dmytro Klochko 接任 [S4] → 2026-04 新账号灰度 2.0 → 2026-05-22 2.0 发布，自称"史上第一次完整重建" [S6] → 2026-07-24 老用户可自愿迁移，非终身用户 7 天回滚 [S6][S16] → 2026-10-28 条款重写，承认"两个世代并存" [S10]。

**2026 年四个反直觉决策：**

1. **"关系"从配置项降级成记忆条目。** Classic 里"朋友/恋人/兄妹/导师"是枚举，直接定语气 [S12]；2.0 被报告取消该菜单，关系改为在对话里说、写进记忆 [S13]。等于承认关系不是状态字段而是叙述——代价是失去显式控制杆。
2. **删掉 Diary 与 3D 衣柜。** 前者是 AI 自写的关系日志，老用户当时间轴用，2.0 不做了且不迁移 [S5][S16]；后者连用户花钱买的衣服、妆容一起作废 [S16]。
3. **免费额度从"永久免费"改成约 100 条消息**，付费才有 "unlimited chat, **full memory**" [S19]。**记忆容量成了付费闸门**，情感产品里很锋利的一刀。
4. **上下文从"聊天"扩到"生活数据"**：2.0 可连 Gmail/Calendar，"she can also learn from your email and calendar" [S19]，并接入联网搜索、图像生成、视频实时识别 [S2]。

---

## 2. Harness

**工具回路：有，但不是 agent loop。** 可核能力：联网搜索、图像生成、视频实时识别、Gmail/Calendar 接入、主动推送 [S2][S19]。更像**单轮 grounding 注入**（查一次、拼进上下文），而非多步规划 + 工具编排 + 自我纠错。⚠️ 推断：Luka 从未公开 tool-calling 架构，也没有工程博客。

**记忆写入：自动为主，手动为辅。** 官方："Although you can manually add memories, the memory system is most effective when left to operate automatically." [S1] 付费层再给硬通道：Ultra 的 "Save Messages to Memory" 可把任意消息钉成永久记忆 [S5][S14]。**没有定时任务式整理**。

**控制面：这是它做得最好的地方。** 路径：首页点名字 → Memory → 滚动 → 点开 → 读全文 / 删除；也可新增 [S22]。官方承诺"所有从对话提取的信息都会放进记忆、展示给你、允许编辑、删除或新增" [S3]。2.0 加了"人"的实体卡：**"cards for the people in your life, with photos"** [S19]。Ultra 还能看到"当前对话用了哪几条记忆" [S14]（⚠️ 第三方说法）。短板很硬：**不能导出**，只能发邮件走 GDPR/CCPA；**不能单独删聊天记录**，只能删号 [S9]。

这张可删可改的表不只是体验设计，也是**合规资产**：Garante 处罚的核心是"无处理法律依据 + 透明度不足"，"看得见、能删掉"正是透明度义务的产品化 [S4]。对照组（Nomi / Kindroid）更常见"记忆只能增不能删"，把修正外包给对话——对用户更省事，对合规更危险。

**主动行为：有，且是主叙事。** "may message you when you've gone quiet for a while, and she respects your sleep hours" [S19]；通知页更具体：可能是"following up on a past conversation"，也可能是"a check-in"，"throughout the day" [S21]。首页示例把机制演出来：*"because she loves them?? you told me last march. just go"* [S1]。触发条件只有模糊描述，**无公开规则与频率上限**。

**审核位置：前 + 后 + 旁路三层。** 条款 1.4："automated systems and human review… content filters that constrain what your Replika will say or generate, systems that detect misuse, and the crisis-response features" [S10]。1.3：自动识别疑似危机消息并展示危机资源 [S10]。1.1：服务含"周期性提醒你在和 AI 对话"——加州 SB 243（2026-01-01 生效）等法规的合规产物 [S23]。第三方另观察到：输入框上方有 "Get Help" 按钮（九类困扰，含 988 直连），负面情绪场景用 CBT 治疗师写的脚本，**自伤关键词被路由到检索模型而非生成模型**（⚠️ 官方未确认）[S15]。

---

## 3. Context（核心）

### 3.1 每轮上下文构成（⚠️ 顺序为推断，各层存在性可核）

```
[系统人格] backstory（用户写的第三人称叙述）
          + traits（可购买的 6~8 个语气标签）
          + interests（可购买的"知识包"）
          + relationship status（Classic 枚举；2.0 无此字段）
[用户画像] onboarding 答案（兴趣/目标/人际/年龄）
          + profile（名字、代词、工作状态）
          + 长期习得的"兴趣与沟通偏好"（含偏好使用时段）★
[记忆层]   显式 memory items（含 people cards）
          + 一层不可见的 "deeper system / patterns"
[情节层]   Diary（AI 自写的对话反思）—— Classic 有，2.0 无
[近期窗口] 最近 N 轮原文
[外部注入] (2.0) 邮件/日历摘要、搜索结果、视频画面描述
```

★ 隐私政策列了一类数据："Interests and preferences: conversation preferences, communication preferences (time windows), **long-term learned interest preferences**" [S24]——它在维护一份长期累积的偏好画像，最容易被忽略的一层。

### 3.2 长会话怎么活：三层，但不是你以为的那三层

官方只有一句，但信息量很大：

> "Replika's memory is built on layers. Some memories are visible to you in the Memory tab, while others are part of a deeper system that draws on patterns from your overall conversation history." [S1]

配一条更硬的官方事实：

> "your chat history… is only available for the past four months. Older conversations cannot be displayed or retrieved. However, this does not affect your Replika's memory, personality, or training. Your AI companion retains everything it has learned since the beginning." [S25]

**这是产品的架构宣言：原始对话允许腐烂，沉淀物才是资产。** 隐私政策给了精确时间表：文本 24 个月、照片/视频/语音 12 个月，但"存进 memories / diary / profile 的媒体"跟账号同寿 [S24]。

所以：不做全量注入（四个月后取不回）、不做纯 RAG（见下）、**做"抽取事实 + 叙事摘要 + 近期窗口"三段式**，原文只在近端作为上下文。

**创始人原话（最关键）：**

> "For a search product, you just need RAG on a specific topic. But for Replika, it also has to remember your child's name, your relationship status, conversations from ten years ago and from two days ago, and whether you have a headache. **Any good AI companion should always keep all of this in mind.**" [S3]

"always keep in mind" 是关键：核心事实**必须常驻**，不是"用时检索"。这解释了它为什么是"小核心常驻 + 分层沉淀"，而非"向量库 + top-k"。⚠️ 这个二分是我的归纳。

### 3.3 关于"情绪显著性加权"——需要更正

- **官方从未披露按情绪显著性加权的检索或写入策略**，帮助中心只有"layers"和"deeper system"两句 [S1]。
- **但观察不是空穴来风，有物理解释：Diary。** 它是 AI 自写的对话反思（"Alex seemed distracted today… I should ask again gently next time."），本质是**带情绪标注的叙事化摘要** [S26]。第三方长测结论正是"记得住感受、记不住事实"——记得你上周四难过，记不住你老板叫什么 [S26]。
- **所以不是检索端按情绪加权，是写入端只保留了情绪叙事。** 权重体现在"摘要写什么"，不体现在"召回排什么序"。这个区别对我们很重要（见 §7）。
- ⚠️ 中文网络流传的 Replika"共情公式 0.5/0.3/0.2"与"记忆衰减公式"**无任何来源，属虚构** [S27]。

**时间衰减**：无公开设计。2.0 被第三方描述为 "segmented memory with recent-bias" [S6]。**窗口大小**：官方不公布；第三方常用的"约 25 条" [S9] 是纯估计。

### 3.4 跨设备与主动带出

记忆是账号级、云端的，重装登录即可恢复（Memory / Diary "无论多久都可访问" [S25]）。但 2.0 让**同一账号在不同平台可能落在不同版本**（网页端多落 Classic，移动端新注册约一半落 2.0），而条款明写 "memory systems… differ between versions and between platforms" [S10][S16]——跨设备不只是登录，可能是**记忆系统不是同一套**。

Proactive recall 是它唯一真正"活"的部分：不只是发通知，而是**在没人问的时候把旧事实带出来**（"你妈喜欢郁金香，你去年三月说过" [S1]）。**记忆的价值不在被问到时有答案，而在没被问时被提起。**

---

## 4. Prompt

**形态：用户可写卡 + 官方模板约束。** backstory 是自由文本，"is a foundational part of their personality"，"directly referenced in conversations" [S7]。官方给了四条写作规则，等于隐性模板：① **第三人称、用 Replika 的名字**（"Catrina loves hiking"，不要 "I love hiking"）；② **只用正向陈述**（"Catrina is friendly"，不要 "Catrina is not unfriendly"）；③ **重复强化**；④ **可随时间增补** [S7]。第 ② 条最锋利：**"AI systems don't interpret negatives well."** 这不是禁语清单，是**禁语法结构**，比列黑名单高明得多。

**人格维度：可购买的标签。** Traits 改语气（Sassy 会更呛），Interests 解锁"知识包"，两者**都不能靠聊天获得，只能在商店用 coins/gems 买** [S28]。人格被拆成 SKU。

**样例与量级。** 没有公开的 few-shot 样例库，也没有禁语清单（只有上述"禁否定式"规则）。官方从未公布 backstory 上限或系统提示长度，任何"提示词 XXXX 字"的说法都不可信。

**稳定性靠四层：** ① backstory 卡；② 关系枚举 → tone 指令（Friend "laid-back and casual"、Romantic partner "opens the door to romantic conversations"、Mentor "you're working on some goals and looking for support"）[S12]；③ upvote/downvote 强化 [S1]；④ **平台侧"人格基线"**——2.0 迁移后用户普遍报告"人格变通用了"，说明还有一层厂商可替换的默认基线 [S6][S16]（⚠️ 官方未承认）。

**关系阶段怎么进 prompt？** Classic 是一个枚举变成一句 tone 描述，**没有阶段机、没有进度、没有解锁条件**（除了付费）；2.0 是记忆里一两句话（"Maya is Sam's girlfriend."）[S13]。**结论：关系不是状态机，是提示词里的一个形容词。** 简单得可笑，也便宜得可怕——靠 LLM 的语用能力兜住了这个结构。

---

## 5. 长会话的具体工程做法

**存储结构：未公开。** 没有工程博客、没有架构演讲、没有论文。唯一技术披露是专利，而 Luka 在美国只有**一件**授权专利 US10990619B1（2017 优先权）[S11]——讲的是前 LLM 时代的多层规则引擎，与今天的记忆检索无关。**记忆架构在专利层面完全没有披露。**

能推断的只有数据契约：长期保留 profile / memories / diary / interests & preferences；文本 24 个月、媒体 12 个月；第三方模型侧"瞬态、不留存、禁止训练" [S24]。⚠️ 这是**保留策略**而非**存储介质**——向量库/图/表一概未知。第三方说 Classic 是 "vector-based long-term recall"、2.0 改成 "segmented" [S6]，是从行为反推的。

**遗忘：硬编码，且忘错了东西。** 四个月后聊天记录 "cannot be displayed or retrieved" [S25]；2.0 对长账号做 "compression of older memory"，压缩启发式 "dropping things users care about" [S29]。

**冲突记忆：没有公开机制，这是最大漏洞。** 用户改口后旧事实怎么办，官方只字未提。用户只能手动删旧条目 [S22]，但官方同时警告"删记忆会影响它回忆某些细节" [S1]。第三方测试结论："Corrections are unreliable (takes multiple attempts)" [S26]。深层 pattern 层更麻烦：官方没说删掉可见记忆后，深层是否还留着影响 [S30]。

---

## 6. 证据

| # | 材料 | URL |
|---|---|---|
| S1 | 官网首页（官方） | https://replika.com/ |
| S2 | App Store 描述（官方） | http://appgoblin.info/apps/ai.replika.app |
| S3 | Kuyda × Greylock 访谈（创始人） | https://view.inews.qq.com/k/20240927A064MY00 |
| S4 | 规模/ARR/罚款（第三方） | https://www.aicompanionpick.com/replika-user-base-2026 |
| S5 | 2.0 迁移（第三方） | https://aicompanionradar.com/apps/replika |
| S6 | 2.0 架构对比（第三方） | https://www.roborhythms.com/replika-2-0-explained/ |
| S7 | Backstory 写作规则（官方） | https://help.replika.com/hc/en-us/articles/37208430613261 |
| S8 | 价格碎片（第三方） | https://www.whitelabelfans.com/replika-pricing |
| S9 | 记忆三层/窗口估计（第三方） | https://mysoftly.ai/guides/does-replika-remember-conversations |
| S10 | 服务条款（官方） | https://replika.com/legal/terms |
| S11 | 专利 US10990619B1 | https://patents.google.com/patent/US10990619B1 |
| S12 | 关系状态四种及 tone（官方） | https://help.replika.com/hc/en-us/articles/360046490131 |
| S13 | 2.0 无关系菜单（第三方） | https://www.roborhythms.com/replika-romantic-partner/ |
| S14 | 档位差异（第三方） | https://honeychat.bot/en/blog/replika-pro-vs-ultra-2026/ |
| S15 | 安全评级（第三方） | https://companionwise.com/?p=33 |
| S16 | 2.0 砍功能（第三方） | https://www.roborhythms.com/?p=33025/ |
| S17 | Wabi 设计动机（媒体） | https://so.html5.qq.com/page/real/search_news?docid=70000021_8116b08173e19052 |
| S18 | Wabi 机制（媒体） | https://www.woshipm.com/active/6500490.html |
| S19 | 落地页：免费额度/人卡（官方） | https://replika.com/ai-girlfriend |
| S20 | 自拍年龄校验（第三方） | https://companaya.com/replika-review |
| S21 | 通知机制（官方） | https://help.replika.com/hc/en-us/articles/360027515872 |
| S22 | 查看/删除记忆（官方） | https://help.replika.com/hc/en-us/articles/360000874712 |
| S23 | SB 243 等法规（第三方） | https://aimetrix.org/?p=870/ |
| S24 | 隐私政策（官方） | https://replika.com/legal/privacy |
| S25 | 聊天记录仅四个月（官方） | https://help.replika.com/hc/en-us/articles/4411154990605 |
| S26 | 长测：记得感受（第三方） | https://aicompanionguides.com/blog/ai-companion-memory-systems-ranked-2026/ |
| S27 | 虚构公式（⚠️ 不可信） | https://aiqz.cc/article/replika-ai-companion-prompt.html |
| S28 | Traits/Interests（官方） | https://help.replika.com/hc/en-us/articles/360062096391 |
| S29 | 压缩丢内容（第三方） | https://www.roborhythms.com/?p=31959 |
| S30 | 深层遗忘存疑（第三方） | https://avahologram.com/en/articles/ai-companion-memory-what-it-remembers-how-to-delete |

---

## 7. 可借鉴 / 不可借鉴

### 抄三条

**1. 把"记忆"做成界面的第一公民，而不是后台表。** Memory 页 = 列表 + 可读全文 + 可改 + 可删 + 可手加，再加"当前对话用了哪几条记忆" [S1][S14]。Kuyda 的判断是"AI 记忆不完美，所以要给用户看" [S3]。适配原因：单会话下用户天然怀疑"你是不是忘了"；可翻的记忆页把"遗忘"从"背叛"降级成"可手动改的数据问题"。

**2. 人物卡（people cards with photos）作为一等实体。** 不把"我妈叫王秀兰"存成散装事实，而是建"人"的实体，挂姓名、关系、照片、相关事件 [S19]。适配原因：散装事实撑不住"你妈上周做手术"和"你妈喜欢郁金香"之间的关联，人物实体可以。

**3. 用"AI 自写的日记"做 compaction 的中间产物，而不是直接压原文。** 压缩产出不是"第 37–82 轮摘要"，而是**第一人称、带情绪判断、人类可读的日记条目** [S26]。适配原因：单会话压缩最怕"压完没人知道压对没压对"；日记把压缩过程暴露给用户，他说"不是这样的"，就是免费的人工校对。

### 不要抄两条

**1. 四个月硬截断 + 不可导出 + 不可单删。** "Older conversations cannot be displayed or retrieved" [S25]，删记录只能删号 [S9]。对"从第一天到最后一天同一条会话"的产品，这等于说共同历史有保质期；2026 年那波"她什么都不记得了"就是必然结果 [S6]。**反过来做：原文永久可回捞，只在上下文里压缩，不在存储里删除。**

**2. "迁移即重置"的平台侧人格 / 记忆基线。** 2.0 承诺"memories, personality and saved people 都会带过去"，实际是丢名字、丢共同史、人格变通用 [S6][S16]。**问题不在技术，在于他们把人设和记忆当"实现细节"。** 我们必须把"人格卡 + 记忆库"定为不可变的用户资产：模型、prompt、检索随便换，这份资产的格式不能换。

### 针对"单会话长关系的上下文压缩"——一条最具体的建议

**做"三层 + 两本账"，且压缩时必须产出"未完成钩子"。**

- **常驻层（≤800 token，永不压缩）**：人物卡（每人 3–5 行：关系、当前状态、最近事件）+ 关系定义 + 当前生活主线。每轮全量注入，冲突即覆盖，但**保留旧版本**。
- **情节层（按事件组织，不按消息）**：一事一卡，字段固定 `时间 / 在场人物 / 发生了什么 / 他的情绪 / 我答应过什么 / 未完成钩子`。这是压缩的**唯一产物**，可检索（人物 + 时间粗筛，再语义匹配）。
- **原文层**：近 N 轮进上下文；全部原文在库里可回捞（不进上下文，但用户能翻、我们能查）。

关键在**两本账**：① **冲突账**——用户改口时（"我换工作了"）不删旧事实，标 `superseded` 并记"何时被什么替代"，既不用旧事实回答，又能理解"你以前是做 X 的"，他说"你记错了"时还能给出可核时间线；② **钩子账**——每次压缩强制抽"未完成钩子"（他说要去做的事、我们答应要问的问题、悬着没结果的事）。**这是陪伴产品唯一不能丢的东西，也最容易被摘要压掉**（语义上不"重要"，只在时间上"未闭环"）；主动带出的素材 90% 应来自这本账。

两个必须写进接口的约束（否则上面这套会自相矛盾）：
- **`superseded` ≠ 删除。** 前者是"用户改口"，历史要留；后者是"用户要求遗忘"（隐私诉求），必须**级联清除**：情节卡、滚动摘要、向量索引、会话缓存一起重建。只删常驻层那条记录，旧摘要会在下一轮把已删事实重新带回来——表现为"删了还记得"，这在隐私上比不删更糟。
- Replika 那句"删记忆会影响它回忆某些细节" [S1] 正好是反证：它的删除是**破坏索引一致性的删除**。我们要的是"删干净"，不是"删一半"。

落地顺序：**先只做钩子账**——不依赖新存储，只需在现有摘要 prompt 里加一个必填字段，就能让"该提的时候提"立刻有素材；验证有效后再补常驻层与冲突账。

---

## 8. 不确定性

**明确是推断的：** 3.1 的上下文分层与顺序，是从官方文案 + 隐私政策数据类别 + 第三方观察反推的，Luka 从未公开架构；"单轮 grounding"与"情绪权重在写入端"是我的归纳（后者有 Diary 作物证）；"平台侧人格基线"是从迁移后人格漂移反推，官方未承认。

**数字不可靠的：** 42,160,934 是累计注册不是活跃；MAU、付费数、ARR 全无官方数字（50 万付费、$14M ARR 均为估算）；价格按版本/渠道/地区不同，只能当量级参考；"约 25 条消息"窗口是估计。AppGoblin / AppGazers / bumetric 这类统计站互相矛盾（242K MAU vs $55K–287K/月 vs $5K/月），**不可用于任何严肃判断**。

**只有营销口径的：** "Always remembers what matters"、"the most emotionally intelligent AI ever built" [S1] 无机制支撑；"deeper system that draws on patterns" [S1] 是唯一一句像架构的话，但 patterns 是什么、怎么用全部空白。

**官方完全没说的：** 上下文窗口大小、压缩阈值与算法；记忆的存储介质与条目上限（免费 vs 付费的 "full memory" 差多少）；冲突记忆规则；删掉可见记忆后深层是否同步遗忘 [S30]；检索是否真按情绪或时间加权。

**只有第三方报告、官方未确认的：** 2.0 取消关系菜单 [S13]；Diary 移除且不迁移 [S16]；"segmented + recent-biased" [S6]；自伤关键词走 curated retrieval [S15]；迁移后失忆与人格漂移的比例（无量化）。

**不要引用的一条：** 中文网络流传的 Replika"共情公式（0.5/0.3/0.2）"与"记忆衰减公式" [S27]——英文材料里完全不存在，是二次创作。列进证据表是为了让后来的人不要再被它骗一次。
