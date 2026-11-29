# 《忆述》系统提示词源文件

本目录保存可版本化的系统提示词源文件；运行时仍以 `agent/config/agent_llm_config.json` 的 `sp` 为准。

## `yishu_v3.1_full.md`

- 2026-11-29 的 v3.1 全量修复稿。
- 362 个换行 / 12,246 字符。
- 68/68 条审计项已落，10/10 blocker 有落点。
- **尚未接入运行时 `sp`**：`PromptAssembler` 的 `MAX_BASE_PROMPT_CHARS` 当前为 12,000，本稿 12,246，直接接入会 fail-closed（`12246 > 12000`）。
- 接入前需先压缩到 ≤12,000，并同步更新 `test_persona_prompt_render.py` 等旧提示词结构断言。
