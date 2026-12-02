# B3 敏感加密观察期届满复验（2026-11-25）

> 依据：`docs/后端步骤3_密钥交接与一周观察_20261113.md` §一周观察口径（届满后须重新核验密文/hash、API/回响/导出、备份与密钥可恢复，再由用户明确决定是否进入步骤 8）。
> 性质：**届满复验记录**。届满 ≠ 放行——是否切 `sensitivity_mode=enforced`、是否删旧明文列，均需用户单独书面决定，本文不代替。

## 观察期事实

| 项 | 值 | 证据 |
|---|---|---|
| 用户拍板起点 | 2026-11-13，暂定一星期（连续 7×24 小时） | `后端步骤3_密钥交接与一周观察_20261113.md:27` |
| start | `2026-11-13T14:24:22.820259+00:00`（北京 11-13 22:24） | `backend-step3-custody-20261113.json:176-184 period_decision` |
| not_before_end | `2026-11-20T14:24:22.820259+00:00`（北京 11-20 22:24） | 同上 |
| 今日 | 2026-11-25 | — |
| 结论 | **已届满约 5 天** | —

## 复验清单（按文档要求逐项）

### 1. 密钥与密文（只读核对已有证据，不重新解密生产 key）

| 检查项 | 结果 | 证据 |
|---|---|---|
| key 格式/独立性（两把 32 字节且不同） | PASS | `backend-step3-custody-20261113.json` `key_format_and_independence: true` |
| worker/API key 一致、durable env 与 runtime 一致 | PASS | 同上 `worker_api_keys_match` / `durable_env_keys_match_runtime: true` |
| env 文件权限 root/0600 | PASS | 同上 `env_file_mode: "0o600"` / `env_file_uid: 0` |
| runtime 加解密往返、归一化 | PASS | 同上 `runtime_crypto_roundtrip` / `normalization: true` |
| 生产敏感表统计 | rows=0, missing_cipher=0, decrypt_failed=0, hash_mismatch=0, legacy_plaintext_rows=0 | 同上 `production.profile_sensitive` |
| ⚠️ 限制 | **空表不构成"生产存量解密成功"的证据**；加密正确性只在副本合成值上验过 | `后端步骤3_密钥交接与一周观察_20261113.md:19-20` |

### 2. API / 回响 / 导出路径

| 路径 | 现状 | 代码证据 |
|---|---|---|
| 画像敏感话题管理（添加/删除） | 三端点真链路已接 | `client/pages/portrait/manage.uvue:375-460` |
| 回响敏感双查 | 八闸之一，`forbid/caution/review` + `sensitive_status` + LLM moderate | `api/rules/echo.py:75-86,97-116` |
| 检索敏感过滤（观察期模式） | `sensitivity_mode=observation` 默认，敏感条目不进召回 | `ports/search.py:64-65`、`domain/search/recall_kernel.py:145,457-460` |
| 导出含敏感话题 | 含 `topic`（解密 property） | `infra/export.py:148-174`；已加测试 `test_export.py::test_profile_export_includes_sensitive_topics` |

### 3. 备份与密钥可恢复

- 11-13 已完成"独立保管恢复 + 最新数据库备份恢复 + 全量本地验收"并登记为观察起点（文档 :27-29）。
- 证据 JSON 记录 `production_keys_decrypted_on_local_machine: false`（未在本地解密生产 key——合规）。
- **本次复验未重新执行备份恢复演练**：文档要求"届满后重新核验"，但完整灾备演练需要生产环境配合，不属于代码可验证范围。列为待用户安排项。

## 复验结论

1. **观察期已届满**（11-20 22:24 北京时），静态证据齐全、代码路径未变。
2. **未自动放行**：`sensitivity_mode` 默认仍为 `observation`；旧明文列 `profile_sensitive.topic` 仍在（迁移未写、`old_topic_drop_authorized=false`）。
3. **待用户书面决定**（两项，均不由本记录代替）：
   - 是否进入步骤 8：切 `sensitivity_mode=enforced` 默认，允许敏感条目进召回
   - 是否授权删除旧明文列（需另写迁移 + 确认备份/回滚路径）
4. 配套口径（用户 2026-11-25 已拍板）：注销清除敏感话题（`domain/memory/purge.py` 已改），导出含敏感话题（`infra/export.py` 现状保持 + 测试钉住）。

> 本记录只陈述可验证事实，不宣称"门禁达标"或"可以放行"。
