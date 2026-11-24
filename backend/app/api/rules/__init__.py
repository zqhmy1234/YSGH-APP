"""L3 业务规则层（架构重构 2026-11-25 · 用户分层定义）。

分层约定（用户拍板）：
  L0 infra/  —— 碰数据库/模型/网络的实现
  L1 domain/ —— 纯数据模型与算法（不含策略判定）
  L2 ports/  —— 接口契约
  L3 api/    —— 门口 + **业务规则判定**（本目录承载）

本包只被 L3 的端点模块（api/*.py）调用；L0/L1 不得 import 本包
（否则形成下层依赖上层的反向边，由 import-boundary 门禁拦截）。

已上移的规则（2026-11-25 五刀返工）：
  crisis.py —— T1/T2/T3 等级判定 + 固定安全话术
  person.py —— B5-03 名字回填关联规则
  echo.py   —— 回响八闸判定 + 候选筛选编排

判定标准（什么算"业务规则"该上移 L3）：
  决定"用户该看到什么 / 系统该怎么回应"的产品策略判定 → L3。
  与之相对， protecting 数据完整性的技术约束（如 vault token 校验、
  consent scope 校验、search_filters 的未知键 fail-closed）——它们防止
  技术性错误（越权/脏数据），不决定产品行为——留 L0，不算业务规则。
  例：infra/search_filters.py 的 UnknownFilterKey 是"过滤键不被静默丢弃"
  的正确性防线（等同 vault 的 token 校验），故归类 L0，不上移。

Memory 例外（已评估，不上移）：domain/memory/read_model.read_snapshot 的
三态判定与 DB 查询深度交织（保险箱 fail-closed、先过滤再 LIMIT、digest
参与状态判定），强行拆分会破坏审判钉住的语义；其余独立规则
（conflict.resolve / write.decide / reconcile_texts）生产代码零调用（死代码），
搬动只制造死代码迁移。故 Memory 维持 L1 折中，不返工。
"""
