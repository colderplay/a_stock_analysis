"""
A-share observation signal engine.

This module only generates watch-list style signals. It never places orders,
never talks to broker APIs, and should be treated as research automation rather
than investment advice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any


class SignalAction(str, Enum):
    WATCH_BUY = "watch_buy"
    HOLD = "hold"
    WATCH_SELL = "watch_sell"
    AVOID = "avoid"


@dataclass
class SignalEvidence:
    name: str
    score: int
    detail: str


@dataclass
class StockSignal:
    code: str
    name: str = ""
    action: SignalAction = SignalAction.HOLD
    score: int = 0
    confidence: str = "low"
    evidence: list[SignalEvidence] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    generated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    source_snapshot: dict[str, Any] = field(default_factory=dict)
    disclaimer: str = "观察信号，不构成投资建议，不包含任何自动下单行为。"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "action": self.action.value,
            "score": self.score,
            "confidence": self.confidence,
            "evidence": [e.__dict__ for e in self.evidence],
            "risks": self.risks,
            "generated_at": self.generated_at,
            "source_snapshot": self.source_snapshot,
            "disclaimer": self.disclaimer,
        }


def _num(value: Any, default: float = 0.0) -> float:
    if value in (None, "", "-", "N/A"):
        return default
    try:
        return float(str(value).replace("%", "").replace(",", ""))
    except (TypeError, ValueError):
        return default


def _latest_flow(flow_history: list[dict[str, Any]] | None) -> dict[str, Any]:
    if not flow_history:
        return {}
    return flow_history[0] or {}


def _score_to_action(score: int, hard_avoid: bool) -> SignalAction:
    if hard_avoid:
        return SignalAction.AVOID
    if score >= 45:
        return SignalAction.WATCH_BUY
    if score <= -35:
        return SignalAction.WATCH_SELL
    return SignalAction.HOLD


def _confidence(evidence_count: int, risk_count: int) -> str:
    if evidence_count >= 4 and risk_count <= 1:
        return "high"
    if evidence_count >= 2:
        return "medium"
    return "low"


def generate_observation_signal(
    code: str,
    *,
    name: str = "",
    quote: dict[str, Any] | None = None,
    valuation: dict[str, Any] | None = None,
    hot_reason: dict[str, Any] | None = None,
    fund_flow_history: list[dict[str, Any]] | None = None,
    dragon_tiger: dict[str, Any] | None = None,
    lockup: dict[str, Any] | None = None,
    concepts: dict[str, Any] | None = None,
    trade_date: str | None = None,
) -> StockSignal:
    """
    Generate a no-trade observation signal from already fetched data.

    Inputs intentionally mirror the existing skill endpoints, so callers can
    pass raw dictionaries returned by Tencent quote, valuation workflow, Baidu
    fund flow, dragon tiger board, lockup expiry, and concept block helpers.
    """
    quote = quote or {}
    valuation = valuation or {}
    hot_reason = hot_reason or {}
    dragon_tiger = dragon_tiger or {}
    lockup = lockup or {}
    concepts = concepts or {}
    trade_date = trade_date or date.today().isoformat()

    signal = StockSignal(
        code=code,
        name=name or quote.get("name", "") or valuation.get("name", ""),
        source_snapshot={
            "trade_date": trade_date,
            "has_quote": bool(quote),
            "has_valuation": bool(valuation),
            "has_hot_reason": bool(hot_reason),
            "fund_flow_days": len(fund_flow_history or []),
            "dragon_tiger_records": len(dragon_tiger.get("records", []) or []),
            "upcoming_lockups": len(lockup.get("upcoming", []) or []),
            "concept_count": len(concepts.get("concept_tags", []) or []),
        },
    )

    hard_avoid = False

    change_pct = _num(quote.get("change_pct", hot_reason.get("涨幅%", 0)))
    turnover = _num(quote.get("turnover_pct", hot_reason.get("换手率%", 0)))
    pe_ttm = _num(quote.get("pe_ttm", valuation.get("pe_ttm", 0)))
    pb = _num(quote.get("pb", valuation.get("pb", 0)))

    if change_pct >= 3 and turnover >= 2:
        signal.evidence.append(SignalEvidence("price_volume", 12, f"涨幅 {change_pct:.2f}%，换手 {turnover:.2f}%，量价活跃。"))
    elif change_pct <= -4:
        signal.evidence.append(SignalEvidence("price_weakness", -12, f"跌幅 {change_pct:.2f}%，短线偏弱。"))

    reason = str(hot_reason.get("题材归因") or hot_reason.get("reason") or "").strip()
    if reason:
        tags = [x.strip() for x in reason.replace("，", "+").split("+") if x.strip()]
        score = min(18, 6 + len(tags) * 3)
        signal.evidence.append(SignalEvidence("theme_reason", score, f"同花顺题材归因：{reason[:80]}。"))

    latest_flow = _latest_flow(fund_flow_history)
    main_in = _num(latest_flow.get("mainIn", latest_flow.get("mainForce", 0)))
    super_in = _num(latest_flow.get("superNetIn", latest_flow.get("super", 0)))
    if main_in > 0 and super_in >= 0:
        signal.evidence.append(SignalEvidence("fund_flow", 18, f"最近主力净流入 {main_in:.0f} 万，超大单 {super_in:.0f} 万。"))
    elif main_in < 0:
        signal.evidence.append(SignalEvidence("fund_outflow", -18, f"最近主力净流出 {abs(main_in):.0f} 万。"))

    records = dragon_tiger.get("records", []) or []
    inst = dragon_tiger.get("institution", {}) or {}
    inst_net = _num(inst.get("net_amount", 0))
    if records and inst_net > 0:
        signal.evidence.append(SignalEvidence("dragon_tiger_institution", 15, f"近阶段龙虎榜 {len(records)} 次，机构净买入 {inst_net:.0f}。"))
    elif records:
        signal.evidence.append(SignalEvidence("dragon_tiger_attention", 6, f"近阶段龙虎榜 {len(records)} 次，说明资金关注度较高。"))

    peg = valuation.get("peg")
    digest_years = valuation.get("digest_years")
    analyst_count = int(_num(valuation.get("analyst_count", 0)))
    if peg is not None:
        peg_num = _num(peg, 999)
        if peg_num <= 1.2 and analyst_count >= 3:
            signal.evidence.append(SignalEvidence("valuation", 14, f"PEG {peg_num:.2f}，机构覆盖 {analyst_count} 家，估值有支撑。"))
        elif peg_num >= 2.0:
            signal.evidence.append(SignalEvidence("valuation_expensive", -12, f"PEG {peg_num:.2f}，成长定价偏贵。"))
    if digest_years is not None and _num(digest_years, 99) >= 4:
        signal.risks.append(f"PE 消化时间约 {_num(digest_years):.1f} 年，估值消化压力偏大。")

    upcoming = lockup.get("upcoming", []) or []
    if upcoming:
        total_unlock = sum(_num(x.get("unlock_mcap_yi", x.get("market_value_yi", 0))) for x in upcoming)
        signal.risks.append(f"未来 90 天存在 {len(upcoming)} 批限售解禁，估算市值 {total_unlock:.2f} 亿。")
        if total_unlock >= 5:
            hard_avoid = True

    if pe_ttm > 120:
        signal.risks.append(f"PE(TTM) {pe_ttm:.1f}x，估值波动风险高。")
    if pb > 15:
        signal.risks.append(f"PB {pb:.1f}x，账面估值偏高。")
    if turnover > 20:
        signal.risks.append(f"换手率 {turnover:.2f}%，短线交易拥挤。")

    if not signal.evidence:
        signal.risks.append("有效证据不足，建议先补齐行情、资金流、估值和事件数据。")

    signal.score = sum(item.score for item in signal.evidence)
    signal.action = _score_to_action(signal.score, hard_avoid)
    signal.confidence = _confidence(len(signal.evidence), len(signal.risks))
    return signal


def explain_signal(signal: StockSignal) -> str:
    """Render a compact human-readable explanation."""
    lines = [
        f"{signal.name or signal.code}({signal.code})",
        f"观察动作: {signal.action.value} | 分数: {signal.score} | 置信度: {signal.confidence}",
        "证据:",
    ]
    lines.extend(f"- {item.detail} ({item.score:+d})" for item in signal.evidence)
    if signal.risks:
        lines.append("风险:")
        lines.extend(f"- {risk}" for risk in signal.risks)
    lines.append(signal.disclaimer)
    return "\n".join(lines)
