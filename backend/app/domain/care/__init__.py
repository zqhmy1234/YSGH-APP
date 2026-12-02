"""情绪关怀域（L1）：纯规则，不依赖 DB / services / API。

本包只放可单测的确定性逻辑：
  · signal.py            —— 信号是否记录的防误报判据 + 情绪标签归一
  · template_selector.py —— 文案模板挑选（只读传入的 pool list，零 IO）
"""
from app.domain.care.signal import normalize_label, should_record
from app.domain.care.template_selector import select_templates

__all__ = ["normalize_label", "select_templates", "should_record"]
