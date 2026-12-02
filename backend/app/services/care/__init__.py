"""情绪关怀服务编排层（L2→L3 胶水）：DB 写入与跨模块调用。

纯规则在 `app.domain.care`；本包只做"取数 / 落库 / 调规则"，不写判定逻辑。
"""
from app.services.care.signal_writer import record_signal

__all__ = ["record_signal"]
