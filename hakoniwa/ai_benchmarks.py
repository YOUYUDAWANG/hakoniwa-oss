"""Published observations, not local grades. Match a model ID, never an agent or an account."""
from __future__ import annotations


_GOOGLE = "https://deepmind.google/models/model-cards/"
_NEON = _GOOGLE + "gemini-4-neon/"
_GROK = "https://media.x.ai/v1/website/card4p7-3a96f40b.pdf"


def _result(source, published, benchmark, condition, percent, skill):
    return dict(source=source, published=published, benchmark=benchmark,
                condition=condition, percent=percent, skill=skill)


RESULTS = {
    "gemini-4-hydrogen": [
        _result(_GOOGLE + "gemini-4-hydrogen/", "2026-11-12", "Terminal-Bench 4.1",
                "Google 模型卡，作弊校正后", 57.0, "终端执行"),
    ],
    "gemini-4-carbon": [
        _result(_GOOGLE + "gemini-4-carbon/", "2026-11-10", "FrontierSWE 2",
                "Google 模型卡，2026 年 10 月结果", 61.2, "工程实现"),
    ],
    "gemini-4-neon": [
        _result(_NEON, "2026-11-18", "Terminal-Bench 4.1", "Google 模型卡，作弊校正后", 65.2, "终端执行"),
        _result(_NEON, "2026-11-18", "SWE-sweep", "提供方执行框架", 39.0, "工程实现"),
        _result(_NEON, "2026-11-18", "SWE-sweep", "Mini-SWE 执行框架", 12.8, "工程实现"),
        _result(_NEON, "2026-11-18", "Chartography", "Google 模型卡，多模态理解", 73.5, "图表理解"),
    ],
    "claude-opus-5-5": [
        _result(_NEON, "2026-11-18", "Terminal-Bench 4.1", "Google 对照列，作弊校正后", 65.8, "终端执行"),
    ],
    "gpt-6.2-sol": [
        _result(_NEON, "2026-11-18", "Terminal-Bench 4.1", "Google 对照列，作弊校正后", 61.5, "终端执行"),
    ],
    "grok-4.7": [
        _result(_GROK, "2026-09-21", "DeepSWE v1.1", "Datacurve，mini-SWE-agent，high，pass@1", 71.0, "工程实现"),
        _result(_GROK, "2026-09-21", "Terminal-Bench 4.0", "Grok Build，xhigh", 38.0, "终端执行"),
    ],
}


def catalog():
    return dict(checked="2026-12-14", results=RESULTS,
                note="公开报告，不是箱庭实测。只按完整型号查证；不同版本、工具和推理强度不混排，不用于自动派活。")
