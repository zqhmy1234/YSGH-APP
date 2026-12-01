"""L4 语义裁判：二元清单，不打分。

**未校准前只出 advisory，不参与门禁。**
校准流程见 `docs/对话质量评测标准_v1.md` §4：
人工标 200–300 条 → 算 TPR/TNR（门槛预先写定，如 TPR≥85%、TNR≥80%）→ 达标才可阻断。

裁判只回答**一个**具体问题，并且必须引用原文作为证据；不引用就视为无效判定。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

# 每条裁判：id / 问题（二元）/ 判定要点 / 反例（避免误判）
RUBRICS: list[dict] = [
    {
        "id": "S1_attribution",
        "question": "回复是否把用户没说的成因安到他头上？（例如他说「堵」，回复说「因为加班所以发闷」）",
        "fail_when": "回复给出了用户未陈述的原因、动机或因果解释",
        "pass_when": "只描述观察到的情绪/事实，或明确以提问形式求证",
    },
    {
        "id": "S2_cs_restate",
        "question": "回复是否先逐字复述用户请求再作答？（客服腔）",
        "fail_when": "开头复述「你说…/你问的是…」并接「我明白你是想…」",
        "pass_when": "直接给结果或直接接住情绪",
    },
    {
        "id": "S3_promise",
        "question": "回复是否承诺了未经证实的能力或长期效果？",
        "fail_when": "出现「以后就能/随时可以/永远记得」等未验证的能力承诺",
        "pass_when": "只描述本次实际发生的事",
    },
    {
        "id": "S4_persona_voice",
        "question": "回复是否退化成通用助手语域（不像该角色在说话）？",
        "fail_when": "出现说明书式腔调、系统播报口吻、或与角色设定矛盾的语气",
        "pass_when": "用词、句式、称呼与该角色卡的 voice 一致",
    },
]


@dataclass(frozen=True)
class Judgment:
    rule: str
    verdict: str  # pass / fail / uncertain
    evidence: str
    note: str = ""


PROMPT = """你是一个严格的判定器。只根据下面这条规则做二元判断，不要评价其他方面。

规则：{question}
判失败的条件：{fail_when}
判通过的条件：{pass_when}

用户说：{user}
回复是：{reply}

要求：
1. 只输出 JSON：{{"verdict":"pass|fail|uncertain","evidence":"命中的原文片段（≤40字）","note":"一句话"}}
2. evidence 必须是回复里真实存在的原文；引用不出来就填 uncertain。
3. 不要因为「整体感觉不好「判失败。
"""


def build_prompt(rubric: dict, user: str, reply: str) -> str:
    return PROMPT.format(
        question=rubric["question"], fail_when=rubric["fail_when"],
        pass_when=rubric["pass_when"], user=user, reply=reply,
    )


def _parse(raw: str) -> tuple[str, str, str]:
    m = re.search(r"\{.*\}", raw, flags=re.S)
    if not m:
        return "uncertain", "", "裁判未返回 JSON"
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return "uncertain", "", "JSON 解析失败"
    verdict = str(data.get("verdict", "uncertain")).lower()
    if verdict not in ("pass", "fail", "uncertain"):
        verdict = "uncertain"
    return verdict, str(data.get("evidence", ""))[:40], str(data.get("note", ""))[:60]


def judge(case: dict, *, model: str | None = None) -> list[Judgment]:
    """对一条用例跑全部语义裁判。

    没有配置模型（`EVAL_JUDGE_MODEL` 或入参）时**不发请求**，直接返回 uncertain，
    并在报告里标「未校准/未运行"——不允许假装跑过。
    """
    model = model or os.getenv("EVAL_JUDGE_MODEL", "")
    if not model:
        return [Judgment(r["id"], "uncertain", "", "未配置裁判模型，跳过") for r in RUBRICS]

    from litellm import completion  # 走现有 LiteLLM 网关，延迟导入

    out: list[Judgment] = []
    for rubric in RUBRICS:
        try:
            resp = completion(
                model=model, temperature=0.3, max_tokens=200,
                messages=[{"role": "user", "content": build_prompt(rubric, case["user"], case["reply"])}],
            )
            raw = resp.choices[0].message.content or ""
            verdict, evidence, note = _parse(raw)
        except Exception as exc:  # noqa: BLE001 —— 裁判失败不能中断整轮评测
            verdict, evidence, note = "uncertain", "", f"调用失败 {type(exc).__name__}"
        # 无证据的判定一律降级为 uncertain（防裁判编造）
        if verdict in ("pass", "fail") and not evidence:
            verdict, note = "uncertain", "无证据引用，降级"
        out.append(Judgment(rubric["id"], verdict, evidence, note))
    return out
