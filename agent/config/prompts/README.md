# 《忆述》系统提示词源文件

本目录保存可版本化的系统提示词源文件；运行时仍以 `agent/config/agent_llm_config.json` 的 `sp` 为准。

## `yishu_v3.1_full.md`

- 2026-11-29 的 v3.1 全量修复稿。
- 362 个换行 / 12,246 字符。
- 68/68 条审计项已落，10/10 blocker 有落点。
- **已接入运行时 `sp`**：`agent/config/agent_llm_config.json` 的 `sp` 已逐字换成此稿；`MAX_BASE_PROMPT_CHARS` 已从 12,000 提到 12,300，装配可通过。
- 仍需收尾：`test_persona_prompt_render.py` 已按 v3.1 段名/层序更新；`test_prompt_layers_v2.py`、`test_g3_gap_closeout.py`、`test_receipt.py` 仍有旧契约断言（旧 `【铁律】/【协议】`、`find_file` 路由、`receipt`），需按 v3.1 收口或补路由。
