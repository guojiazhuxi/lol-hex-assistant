"""海克斯候选的绝对质量与刷新建议。

只做建议，不读取刷新次数、不点击刷新按钮、不自动选卡。
阈值按本命适配榜的相对位置，目的是避免把「三张都差时的第一名」包装成好选择。
"""
from __future__ import annotations

from dataclasses import dataclass

from .meta import RankedAugment

TOP_ACCEPTABLE = 0.40   # 本命适配榜前 40%：值得保留的可接受线
TOP_STRONG = 0.15       # 本命适配榜前 15%：优质选择
MIN_COMPLETE_CANDIDATES = 3


@dataclass(frozen=True)
class RerollAdvice:
    verdict: str = "unknown"  # reroll / keep / acceptable / unknown
    should_reroll: bool | None = None
    headline: str = ""
    detail: str = ""
    best_rank: int | None = None
    best_total: int | None = None

    @property
    def is_reroll(self) -> bool:
        return self.verdict == "reroll"


def assess_reroll(hero_name: str, ranked: list[RankedAugment], detected_count: int) -> RerollAdvice:
    """三张或四张候选全部低于可接受线时，建议有刷新机会就用。"""
    if not ranked:
        return RerollAdvice()
    best = ranked[0]
    if not hero_name:
        return RerollAdvice(
            verdict="unknown",
            should_reroll=None,
            headline="尚未识别英雄",
            detail="未识别本局英雄时只按全服数据参考，先不做刷新判断。",
            best_rank=best.rank,
            best_total=best.total,
        )
    if detected_count < MIN_COMPLETE_CANDIDATES or len(ranked) < MIN_COMPLETE_CANDIDATES:
        return RerollAdvice(
            verdict="unknown",
            should_reroll=None,
            headline="候选尚不完整",
            detail=f"当前只识别到 {min(detected_count, len(ranked))} 张，先不做刷新判断；看清全部卡牌后再评估。",
            best_rank=best.rank,
            best_total=best.total,
        )
    if any(a.rank_percent is None for a in ranked):
        return RerollAdvice(
            verdict="unknown",
            should_reroll=None,
            headline="本命样本不足",
            detail="有候选缺少本命排名，无法可靠判断是否该刷新；请结合卡牌效果选择。",
            best_rank=best.rank,
            best_total=best.total,
        )
    hero = hero_name
    acceptable = [a for a in ranked if a.rank_percent is not None and a.rank_percent <= TOP_ACCEPTABLE]
    strong = [a for a in ranked if a.rank_percent is not None and a.rank_percent <= TOP_STRONG]
    if not acceptable:
        n = len(ranked)
        return RerollAdvice(
            verdict="reroll",
            should_reroll=True,
            headline=f"本次已识别的 {n} 张整体偏弱，建议刷新",
            detail=(f"{hero}本命适配榜前 {int(TOP_ACCEPTABLE * 100)}% 为可接受线；"
                    f"最高顺位的「{best.name}」仅第 {best.rank}/{best.total} 名。"
                    "如果还有刷新机会，建议优先刷新；没有次数时再从这组里选相对最好的它。"),
            best_rank=best.rank,
            best_total=best.total,
        )
    if strong:
        pick = strong[0]
        return RerollAdvice(
            verdict="keep",
            should_reroll=False,
            headline=f"有优质选项，建议保留：{pick.name}",
            detail=f"「{pick.name}」进入{hero}本命适配榜前 {int(TOP_STRONG * 100)}%，不建议为刷新放弃它。",
            best_rank=best.rank,
            best_total=best.total,
        )
    pick = acceptable[0]
    return RerollAdvice(
        verdict="acceptable",
        should_reroll=False,
        headline=f"可拿：{pick.name}",
        detail=(f"「{pick.name}」位于{hero}本命适配榜前 {int(TOP_ACCEPTABLE * 100)}%，"
                "不属于顶级但达到可接受线，通常不必强刷。"),
        best_rank=best.rank,
        best_total=best.total,
    )
