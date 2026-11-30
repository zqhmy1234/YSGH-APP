# Harness：前馈 4 件、反馈 4 件、约束 5 条

> **验证时间** 2026-12-01　｜　**代码** `agent.py:84/322`、`output_validator.py:234/467`

## 它做到什么

让模型**第一次就做对**（前馈），做错了**能发现并改**（反馈），并且**不能闯祸**（约束）。这是本项目最扎实的一层。

## 内部架构：三组实体

### 前馈（Guides）

| 实体 | 形态 | 位置 |
|---|---|---|
| sp | 12600 字符文本 | `config/agent_llm_config.json` |
| 技能 | 5 个 Markdown | `agent/src/skills/` |
| 工具描述 | 16 个 docstring | `tools/*.py` |
| 人格片 / 关系约定 | 注入块 | 见 01-提示词 |

### 反馈（Sensors）

| 实体 | 查什么 | 位置 |
|---|---|---|
| `OutputValidator` | 7 项检查 | `output_validator.py:234` |
| `run_agent_with_validation` | 校验 + 改写编排 | `:467` |
| `handle_tool_errors` | 工具错误回灌 | `agent.py:84` |
| 共情守卫（backend） | 出口硬拦/改写 | `api/chat.py` |

### 约束（Controls）

| 约束 | 值 | 防什么 |
|---|---|---|
| `user_id` 缺失即拒 | —— | 跨用户串档 |
| `thread_id` 隔离 | run_id 或 user_id | 会话混淆 |
| `recursion_limit` | 10（默认 25） | 工具循环烧钱 |
| 悬空修复 | 补 ToolMessage | 会话永久失败 |
| 写库通道 | 记忆/人物/导出走 HTTP；**收藏 6 + 抓取 1 直连库** | 两套真相（已有破例） |

## 内部运转步骤（一次失败怎么被纠正）

```
工具调用
  → handle_tool_errors 包住
      ├ 成功 → 记 tool 名/耗时
      └ 异常 → 转 ToolMessage 回灌 → 模型看到原因 → 自己改参数重试
模型输出
  → OutputValidator.validate()
      ├ 7 项全过 → 返回
      └ 有 issue → 分类
            ├ 可重试（格式/语言/共情/措辞）
            └ 不可重试（重复工具调用）
  → 可重试 → 直接调模型（System+Human）改写这一句 → 再校验一次 → 通过则返回
```

## 机制：两条纠错通道，按入口分

| 入口 | 函数 | 做法 | `will_retry` |
|---|---|---|---|
| 非流式 `chat()` | `run_agent_with_validation:467` | 只**改写这一句**：`_rewrite_reply_only` 直接 `build_model().invoke(System+Human)`，不建图、不带中间件（`:99-124`） | 恒 `False`（`:670-672`） |
| 流式 `chat_stream()` | `stream_agent_with_validation:1039` | `will_retry` 按轮次/预算/可重试算出（`:1168`），为真时用 `build_agent_no_tools()` **重跑一轮**（`:1196-1207`） | 可为 `True` |

两条都不带工具：改写走裸模型，重试轮走无工具图。区别是非流式只换一句话，流式会整轮重来。

**只看非流式那一半，会误判“无工具 agent 永不执行”**——它是流式路径在跑的。

## 机制：工具错误回灌的价值

`handle_tool_errors` 的注释记着实测：

> 没有日志时，同一个 `save_memory` 被调 **16 次**、耗时 **32 秒**、token 涨到 **13K**，最后撞递归上限。

修法有两条：把异常转成 ToolMessage 让模型看到原因；记工具名 + 异常类型。

## 7 项校验各查什么

| 项 | 查什么 | 判错后 |
|---|---|---|
| `format` | 格式合规 | 改写 |
| `category` | 分类是否在七类内 | 改写 |
| `duplicate_tool_calls` | 同一工具重复调用 | **不可重试** |
| `capability_boundary` | 输出里有没有**代码块 / SQL 语句** | 改写 |
| `language` | 语言是否匹配 | 改写 |
| `empathy` | 有没有接住 | 改写 |
| `save_confirmation` | 有没有报“已保存” | 改写 |

## 业界对照

| 做法 | 常见实现 | 我们 |
|---|---|---|
| 输出校验 | LLM-as-judge | **规则**（快、可复现） |
| 失败处理 | 整轮重试 | 局部改写（无工具） |
| 工具错误 | 抛给用户 | 回灌给模型自纠 |
| 约束 | 运行时沙箱 | 设计约定（不持凭据） |

## 缺陷

1. **规则判语义会误判**：“我妈住院了”曾被判没点名。
2. **没有死信队列**：工具连续失败只能翻日志。
3. **评测没接进回路**：B9 是 FAIL，等于最重要的传感器缺席。
4. **约束靠自觉**：“不持凭据”是设计约定，不是运行时强制。
