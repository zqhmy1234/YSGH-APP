# 《忆述》系统提示词源文件

本目录保存可版本化的系统提示词源文件；运行时仍以 `agent/config/agent_llm_config.json` 的 `sp` 为准。

## `yishu_v3.1_full.md`

- 2026-11-30 收口稿：在 2026-11-29 v3.1 全量修复稿上补 `find_file`、`export_knowledge_collections`、`read_skill` 三条路由，并把收藏口径改为“完整正文入库、回复只引短句”。
- 369 个换行 / **12,599 字符**；`MAX_BASE_PROMPT_CHARS` 2026-12-01 从 12,600 提到 **13,500**（用户拍板，留编辑余量）。
- 已接入运行时 `sp`：`agent/config/agent_llm_config.json` 的 `sp` 已逐字换成此稿；工具数组保持 18 项。
- 记人段已改为：角色卡名字不写进 `persons`；更新传 `person_id`，不静默覆盖；真同名需用户明确确认。
- 7 个技能的目录改由 `PromptAssembler` 的 `skill_catalog` 层注入，不再使用 `inject_skills` middleware。
- 已收口测试：`test_prompt_layers_v2.py` 按 v3.1 段名/层序更新；`test_g3_gap_closeout.py` 的 `find_file`/导出/`read_skill` 路由已通过；`test_receipt.py` 反转为“回执模板不得回来”。
