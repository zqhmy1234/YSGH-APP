# Agent Skill 编写与验收标准（忆述）

来源：Agent Skills 开放规范 <https://agentskills.io/specification>、Anthropic《Equipping agents with Agent Skills》(2025-10)、OpenAI《Rethinking skills and prompts for GPT-6 Astra》(2026)。
本文件只写**可执行、可打勾**的规则；背景论述见上述原文。

---

## 一、硬性格式（不满足即不合规）

| 项 | 要求 |
|---|---|
| 目录 | `agent/src/skills/<name>/SKILL.md` |
| frontmatter | 必须有 YAML，含 `name` 与 `description` |
| `name` | ≤64 字符；仅 `a-z 0-9 -`；不首尾连字符、不连续连字符；**必须与目录名一致** |
| `description` | 1–1024 字符；必须写清"**什么时候用**"，并含能触发它的关键词 |
| 正文 | ≤500 行（规范建议 <5000 tokens）。当前 5 篇均 20–25 行，达标 |
| 引用 | 用相对路径；只引用一层深（如 `references/x.md`） |

## 二、内容原则（决定它会不会帮倒忙）

1. **description 只写触发条件，不写规则。**
   OpenAI 明确指出：描述过长或塞入规则，会被运行时截断，导致模型选错技能。
   ❌ "……并保存；不贴回执模板"
   ✅ "用户讲述自己的经历、情绪、计划时，把它存进记忆库"

2. **技能补 prompt 没有的，不复述 prompt 已有的。**
   v3.1 是唯一规则源。技能里出现"不要报回执""最多一个问句"这类**全局规则**，属于重复；
   两处一旦不同步就是 bug 源。技能只写：调用顺序、参数取值、失败分支、工具特有的坑。

3. **不要事无巨细规定每一步。**
   OpenAI：过度具体的分步指引在强模型上反而降低效果。写"要做到什么"，不写"每句话怎么说"。

4. **每个断言都要能被工具或后端验证。**
   技能里出现的参数名、枚举值、字段名、字符上限，必须在该工具实现里存在。
   反例：`record-memory` 写"主题只从枚举里选"，而 `save_memory` 的 `topics` 是自由文本 —— 模型照做会卡住。

5. **一篇技能只管一个动作族。**
   跨族的（如"记录 + 收藏 + 关联"）要么合并成一个族的边界写清，要么拆成两篇。

6. **按需分层。**
   正文超过 150 行，或含大量示例/对照表时，拆到 `references/`，正文只留指路。

## 三、验收清单（逐篇打勾）

- [ ] `name` 与目录名一致，字符集合规
- [ ] `description` 只写"何时用"，不含任何"不要/必须"类规则
- [ ] `description` 的触发词能覆盖用户真实说法（不是设计者术语）
- [ ] 正文没有重复 v3.1 的全局规则（抽查 3 条：回执、问句数量、隐私）
- [ ] 文中每个工具参数名都在工具实现中存在（`grep def <tool>` 核对）
- [ ] 文中每个枚举值都能在工具或 schema 里找到
- [ ] 文中每个数字（长度上限、条数上限、有效期）都能在代码里找到出处
- [ ] 覆盖了失败分支：工具报错/为空/超限时说什么
- [ ] 与工具实际返回值一致（不引用不存在的字段）
- [ ] 没有时间敏感信息（"现在""暂时""以后会"）

## 四、本仓库额外约束

1. **技能目录必须进装配器**。当前 `inject_skills` 把 `skill_catalog()` 直接拼在 system prompt 末尾，
   绕过 `PromptAssembler` 的 12,600/20,000 预算与泄漏扫描；而装配器里已有一个 `skill_catalog` 层
   （`prompt_layers.py`），只是没人往 `ctx` 写这个键。两套并存 = 未来重复注入。
2. **技能与工具的改动必须同一个提交**。本轮已出现"技能引用 `mode="update"`，工具还没加参数"的中间态；
   中间态上线会让模型调不通。
3. **改完必须跑 `tests/agentv3/` 全量**，并把结果写进提交信息。

---

## 五、当前 5 篇的审计结论（2026-11-30 重写后，经独立子 Agent 复核）

| Skill | 判定 | 主要问题（已修 / 待修） |
|---|---|---|
| record-memory | PASS-WITH-ISSUES | 已修：`idempotent` 实为近似去重（前缀 ≥12 字 / 公共前缀 ≥20 字），不能保证"同一句"；`mood` 不传会落"平静"；补 `unavailable` 分支 |
| manage-collection | PASS-WITH-ISSUES | 已修：`fetch_url_content` 不回 author/source，只能从正文逐字摘；工具说明原写"先截断"与"完整入库"相反，已同步改掉 |
| record-person | PASS（原 FAIL） | 已修：`relation` 只收英文码 `family/friend/colleague/classmate/other`，传中文 422；`closeness` 是 0–9 整数；`side` 六值；`confirmed_real_person` 只在 create 生效 |
| review-memory | PASS-WITH-ISSUES | 已修：空值有 `未分类`/`未标注` 兜底 key；`total_memories` 含已关闭条目而 `category_counts` 只算有效，两者不可互校 |
| revise-memory | PASS（原 FAIL） | 已修：`get_recent_memories` 后端固定 5 条，找旧条目应先用 `search_memories`；进第 3 步前必须校验 `save_memory` 返回 `ok` 且新 ID ≠ 旧 ID；`delete_memory` 本来就是软删，`superseded_by` 是留链不是解锁 |

### 这轮审计最值得记住的一条

**"参数存在" ≠ "取值正确"。** 第一版审计表把 record-person 判为通过，理由是
`mode/person_id/confirmed_real_person` 都落地了；但真正会让"记一下我妈"失败的是
`relation` 的**取值域**（英文码 vs 中文），不是参数名。
核接口时三层都要核：**函数名 → 参数名 → 参数取值域**。
