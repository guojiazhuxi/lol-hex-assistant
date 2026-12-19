"""把统计出装、已选海克斯和敌方阵容/装备融合成一套六件推荐。

规则透明、可解释：
1. 先按本命统计推断默认路线；
2. 读取本局用户标记的「已选海克斯」，按关键词评估它偏向的路线，够强才切换；
3. 核心三件 + 鞋子占四格，其余格子优先给阵容针对装，再用补装填满；
4. 针对装本身也跟随最终路线（法系/物理/坦克/辅助）。

注意：除「维持本命路线」外，跨路线模板是通用规则迁移，不是该英雄在该海克斯
组合下的条件胜率；aramgg 当前每个英雄只有一份主流统计出装。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from .context import ContextAdvice, CounterItem, analyze_context
from .meta import BuildPlan, ChampionBundle, MetaRepository, clean_rich_text, short_effect

STYLE_LABELS = {
    "ap": "法系输出（AP）",
    "ad_crit": "物理暴击（AD/暴击）",
    "on_hit": "攻击特效/攻速",
    "tank": "坦克/生存",
    "enchanter": "治疗护盾辅助",
}
TAG_LABELS = {
    "ap": "法系",
    "ad": "攻击力",
    "crit": "暴击",
    "attack_speed": "攻速",
    "on_hit": "攻击特效",
    "tank": "生存坦克",
    "enchanter": "治疗护盾",
}
TEMPLATE_CHAMPIONS = {
    "ap": "Lux",
    "ad_crit": "Jinx",
    "on_hit": "Vayne",
    "tank": "DrMundo",
    "enchanter": "Soraka",
}
ENCHANTER_ITEM_IDS = {6617, 2530, 6621, 3504, 6616, 3107, 3222}
BASE_STYLE_PRIOR = 3.0

# 描述里不一定提属性、但明确改变输出方式的招牌海克斯。
EXTRA_TAGS_BY_NAME: dict[str, set[str]] = {
    "大法师": {"ap"},
    "尤里卡": {"ap"},
    "超凡邪恶": {"ap"},
    "沃格勒特的巫师帽": {"ap"},
    "亮出你的剑": {"ad", "attack_speed", "on_hit"},
    "双刀流": {"on_hit", "attack_speed"},
    "秘术冲拳": {"on_hit"},
    "注魔": {"on_hit"},
    "踢踏舞": {"on_hit", "attack_speed"},
    "珠光护手": {"crit"},
    "珠光手镯": {"crit"},
}
# 海克斯点名装备/任务装备：这些不是“泛泛的属性倾向”，而是清楚写明某个成装会获益。
# 值按优先级列出最终六件里的成装名；空元组表示改由路线偏好或仅作文字提醒。
DIRECT_SYNERGY_TARGETS: dict[str, tuple[str, ...]] = {
    "升级：中娅": ("中娅沙漏",),
    "升级：献祭": ("日炎圣盾", "璀璨回响"),
    "升级：收集者": ("收集者",),
    "升级：无尽之刃": ("无尽之刃",),
    "升级：花晓之剑": (),
    "升级：贪欲九头蛇": ("贪欲九头蛇",),
    "升级：焚天": ("焚天",),
    "升级：死亡之舞": ("死亡之舞",),
    "升级：风暴狂涌": ("风暴狂涌",),
    "升级：耀光": (),
    "沃格勒特的巫师帽": ("灭世者的死亡之帽", "中娅沙漏"),
    "艾卡西亚的陷落": ("日炎圣盾", "璀璨回响"),
    "钢化你心": ("心之钢",),
    "终极九头蛇": ("贪欲九头蛇", "巨型九头蛇", "亵渎九头蛇"),
}
# 升级：耀光的描述写的是全部“咒刃效果”，并非只升级900金币的耀光散件；
# 因此按最终路线只点名一件最合适的咒刃成装，避免把多个不相干装备全塞进六格。
SPELLBLADE_PREFERENCE: dict[str, tuple[str, ...]] = {
    "ap": ("巫妖之祸",),
    "enchanter": ("巫妖之祸",),
    "ad_crit": ("三相之力",),
    "on_hit": ("三相之力",),
    "tank": ("冰脉护手",),
}
SYNERGY_TAGS_BY_NAME: dict[str, set[str]] = {
    "升级：中娅": {"ap"},
    "升级：献祭": {"tank"},
    "升级：收集者": {"ad", "crit"},
    "升级：无尽之刃": {"ad", "crit"},
    "升级：花晓之剑": {"attack_speed", "on_hit"},
    "升级：贪欲九头蛇": {"ad", "on_hit"},
    "升级：焚天": {"ad"},
    "升级：死亡之舞": {"ad"},
    "升级：风暴狂涌": {"ap"},
    "升级：耀光": {"on_hit"},
    "沃格勒特的巫师帽": {"ap"},
    "艾卡西亚的陷落": {"tank"},
    "钢化你心": {"tank"},
    "终极九头蛇": {"ad", "on_hit"},
}
FATE_ITEM_IDS = {
    "storm": 4646,          # 风暴狂涌
    "void": 3135,           # 虚空之杖
    "botrk": 3153,          # 破败王者之刃
    "mortal": 3033,         # 凡性的提醒
    "ldr": 3036,            # 多米尼克领主的致意
    "endless_hunger": 2517, # 无穷饥渴
    "heartsteel": 3084,     # 心之钢
    "kaenic": 6665,         # 千变者贾修
    "deadman": 3742,        # 亡者的板甲
    "force_nature": 4401,   # 自然之力
    "dawncore": 6621,       # 黎明核心
}


@dataclass(frozen=True)
class PlannedItem:
    id: int
    name: str
    source: str              # 核心 / 鞋子 / 针对 / 补装
    tag: str = ""
    why: str = ""
    early: str = ""

    @property
    def source_text(self) -> str:
        return f"{self.source}·{self.tag}" if self.tag else self.source


@dataclass(frozen=True)
class LoadoutAdvice:
    items: tuple[PlannedItem, ...] = ()
    alternatives: tuple[PlannedItem, ...] = ()
    style: str = "ap"
    style_label: str = ""
    baseline_style: str = "ap"
    baseline_label: str = ""
    adjusted: bool = False
    evidence: tuple[tuple[str, int], ...] = ()
    notes: tuple[str, ...] = ()
    context: ContextAdvice | None = None
    spells: tuple[str, ...] = ()
    skill_text: str = ""
    synergy_lines: tuple[str, ...] = ()
    fate: "FateChoice | None" = None
    purchase_signals: tuple[str, ...] = ()

    @property
    def evidence_text(self) -> str:
        return " · ".join(f"{TAG_LABELS.get(k, k)}×{v}" for k, v in self.evidence if v > 0)


@dataclass(frozen=True)
class FateChoice:
    item_id: int
    name: str
    reason: str
    factors: tuple[str, ...] = ()
    already_owned: bool = False

def augment_tags(meta: MetaRepository, aug_id: int) -> frozenset[str]:
    """按卡牌描述抽取会对出装路线产生明显影响的标签。"""
    aug = meta.augments_by_id.get(int(aug_id))
    if not aug:
        return frozenset()
    name = str(aug.get("name") or "")
    text = clean_rich_text(aug.get("description") or aug.get("tooltip") or "")
    tags: set[str] = set()
    if re.search(r"法术强度|法强", text):
        tags.add("ap")
    if "攻击力" in text:
        tags.add("ad")
    if "暴击" in text:
        tags.add("crit")
    if re.search(r"攻击速度|攻速", text):
        tags.add("attack_speed")
    if "攻击特效" in text:
        tags.add("on_hit")
    # 只把正向生存收益算作坦克信号；穿透/击碎敌方护甲和自损生命不算。
    positive_tank = False
    # 必须是“获得/提升最大生命值”的生存收益；像「造成相当于最大生命值的伤害」
    # 属于输出成长，不能误判成坦克。
    if (re.search(r"(?:获得|提升|提高|增加|提供)[^。；]{0,24}最大生命值|最大生命值[^。；]{0,8}(?:提升|提高|增加|提供|加成)", text)
            and not any(x in text for x in ("减少", "降低", "消耗", "损失", "已损失"))):
        positive_tank = True
    if re.search(r"护甲(?!穿透)|魔法抗性", text) and not any(x in text for x in ("击碎", "穿透", "削减")):
        # 造成伤害后获得护甲或直接“获得额外护甲/魔抗”才是防御信号。
        if any(x in text for x in ("获得", "提升", "提供", "增加", "护甲和魔法抗性")):
            positive_tank = True
    if positive_tank:
        tags.add("tank")
    if re.search(r"治疗(?:效果)?和护盾|治疗和护盾|治疗效果|护盾效果", text):
        tags.add("enchanter")
    tags.update(EXTRA_TAGS_BY_NAME.get(name, set()))
    tags.update(SYNERGY_TAGS_BY_NAME.get(name, set()))
    return frozenset(tags)


def _item_id_by_name(meta: MetaRepository, name: str) -> int | None:
    for it in meta.items_payload.get("data", []):
        if it.get("name") == name and it.get("inStore") and int(it["id"]) in meta.items_by_id:
            return int(it["id"])
    return None


def resolve_item_synergies(
    meta: MetaRepository, style: str, selected_ids: Iterable[int]
) -> tuple[list[tuple[str, int, str]], list[str], list[str]]:
    """返回（必须优先带入的装备列表[(海克斯名,装备ID,原因)], 面板展示行, 额外提醒）。"""
    targets: list[tuple[str, int, str]] = []
    lines: list[str] = []
    notes: list[str] = []
    seen_aug: set[str] = set()
    for aid in selected_ids:
        aug = meta.augments_by_id.get(int(aid))
        if not aug:
            continue
        name = str(aug.get("name") or "")
        if name not in DIRECT_SYNERGY_TARGETS or name in seen_aug:
            continue
        seen_aug.add(name)
        wanted = DIRECT_SYNERGY_TARGETS[name]
        if name == "升级：耀光":
            wanted = SPELLBLADE_PREFERENCE.get(style, ("巫妖之祸",))
        desc = short_effect(aug.get("description") or aug.get("tooltip") or "", 58)
        found_names: list[str] = []
        for item_name in wanted:
            iid = _item_id_by_name(meta, item_name)
            if iid is None:
                continue
            found_names.append(item_name)
            targets.append((name, iid, f"{name}：{desc}" if desc else name))
        if found_names:
            suffix = "（按当前路线优选咒刃成装）" if name == "升级：耀光" else ""
            lines.append(f"{name} → {' + '.join(found_names)}{suffix}")
        elif name == "升级：花晓之剑":
            notes.append("已选「升级：花晓之剑」，但16.24物品字典没有收录【花晓之剑】，无法给出具体装备 ID；保留攻击速度/攻击特效路线倾向。")
        elif name == "升级：耀光":
            notes.append("已选「升级：耀光」，但当前路线未匹配到可用的咒刃成装。")
    return targets, lines, notes


def infer_baseline_style(meta: MetaRepository, bundle: ChampionBundle, plan: BuildPlan | None) -> str:
    if plan is None:
        return "ap"
    roles = set(bundle.roles or [])
    core_ids = [x.id for x in plan.core]
    all_cats: list[set[str]] = []
    for iid in core_ids:
        it = meta.items_by_id.get(iid) or {}
        all_cats.append(set(it.get("categories") or []))
    if any(i in ENCHANTER_ITEM_IDS for i in core_ids):
        return "enchanter"
    crit_items = sum("CriticalStrike" in c for c in all_cats)
    onhit_items = sum(("OnHit" in c and "AttackSpeed" in c) for c in all_cats)
    ap_items = sum("SpellDamage" in c for c in all_cats)
    if crit_items >= 2:
        return "ad_crit"
    if onhit_items >= 2:
        return "on_hit"
    if ap_items >= 2:
        return "ap"
    if "tank" in roles:
        return "tank"
    if crit_items >= 1 or "marksman" in roles:
        return "ad_crit"
    if onhit_items >= 1:
        return "on_hit"
    if ap_items >= 1 or "mage" in roles:
        return "ap"
    if "support" in roles:
        return "enchanter"
    return "ad_crit"


def _item_style_tags(meta: MetaRepository, item_id: int) -> set[str]:
    """从官方物品类别判断一件成装/合成目标主要服务于哪条路线。"""
    it = meta.items_by_id.get(int(item_id)) or {}
    cats = set(it.get("categories") or [])
    if "Boots" in cats or cats & {"Consumable", "Trinket", "Lane"}:
        return set()
    tags: set[str] = set()
    if "SpellDamage" in cats:
        tags.add("ap")
    if "CriticalStrike" in cats:
        tags.add("ad_crit")
    if "OnHit" in cats and "AttackSpeed" in cats:
        tags.add("on_hit")
    # 只把没有法强/暴击/攻击特效的防御属性装算作坦克意向；
    # 例如心之钢=Health+HealthRegen，兰德里的折磨带SpellDamage，不能被误算成坦克。
    if not (cats & {"SpellDamage", "CriticalStrike", "OnHit"}):
        if cats & {"Health", "Armor", "SpellBlock", "MagicResist", "HealthRegen"}:
            tags.add("tank")
    return tags


def purchased_item_signals(
    meta: MetaRepository, own_item_ids: Iterable[int]
) -> tuple[dict[str, float], tuple[str, ...]]:
    """把玩家已购成装/正在合成的小件转换为路线票，并给出可解释的原因。

    小件单买含义模糊，所以只有**同时持有某件传说装所需配方中的至少2件**才计票。
    例如巨人腰带+晶体护腕同时出现在心之钢和狂徒铠甲的配方里，两张坦克票明确指向坦克；
    单纯一个红水晶或一双鞋不会改变路线。
    """
    owned_ids: list[int] = []
    for raw in own_item_ids or ():
        try:
            iid = int(raw)
        except (TypeError, ValueError):
            continue
        if iid in meta.items_by_id and iid not in owned_ids:
            owned_ids.append(iid)
    if not owned_ids:
        return {}, ()
    scores: Counter[str] = Counter()
    reasons: list[str] = []
    completed = _owned_legendaries(meta, owned_ids)
    completed_tags: set[str] = set()
    for iid, name in completed:
        tags = _item_style_tags(meta, iid)
        completed_tags.update(tags)
        if not tags:
            continue
        for tag in tags:
            scores[tag] += 6.0
        reasons.append(f"已持有成装「{name}」→{STYLE_LABELS.get(sorted(tags)[0], '对应路线')}")

    have = Counter(iid for iid in owned_ids if not any(iid == c for c, _ in completed))
    component_scores: Counter[str] = Counter()
    targets: dict[str, list[str]] = {}
    used_names: list[str] = []
    for cid, it in meta.items_by_id.items():
        if not isinstance(it, dict) or not it.get("inStore") or it.get("to"):
            continue
        cats = set(it.get("categories") or [])
        if "Boots" in cats or cats & {"Consumable", "Trinket", "Lane"}:
            continue
        try:
            price = int(it.get("priceTotal") or 0)
        except (TypeError, ValueError):
            continue
        if price < 2000:
            continue
        req = Counter(int(x) for x in (it.get("from") or []) if int(x) in meta.items_by_id)
        if not req:
            continue
        matched = sum(min(need, have.get(iid, 0)) for iid, need in req.items())
        if matched < 2:
            continue
        tags = _item_style_tags(meta, cid)
        if not tags:
            continue
        name = str(it.get("name") or f"装备{cid}")
        for tag in tags:
            component_scores[tag] += matched * 1.5
            targets.setdefault(tag, []).append(name)
        for iid, need in req.items():
            if have.get(iid, 0) > 0:
                used_names.append(str((meta.items_by_id.get(iid) or {}).get("name") or iid))
    # 同一件成装对多条路线有标签时只按对应票计；小件合计封顶，避免多候选重复膨胀。
    for tag, value in component_scores.items():
        scores[tag] += min(6.0, value)
        target_names = list(dict.fromkeys(targets.get(tag, [])))
        parts = list(dict.fromkeys(used_names))[:4]
        if target_names:
            reasons.append(
                f"小件 {' + '.join(parts)} 可合成{' / '.join(target_names[:3])} →{STYLE_LABELS.get(tag, '对应路线')}"
            )
    return dict(scores), tuple(reasons)


def choose_style(
    meta: MetaRepository, bundle: ChampionBundle, baseline_style: str, selected_ids: Iterable[int],
    own_item_ids: Iterable[int] = (),
) -> tuple[str, dict[str, int], tuple[str, ...]]:
    """返回（最终路线，海克斯标签计数，已购装备依据）。默认路线3分先验；购买意向与海克斯均可改路线。"""
    counts: Counter[str] = Counter()
    for aid in selected_ids:
        for tag in augment_tags(meta, aid):
            counts[tag] += 1
    scores = {k: 0.0 for k in STYLE_LABELS}
    scores[baseline_style] += BASE_STYLE_PRIOR
    purchase_scores, purchase_reasons = purchased_item_signals(meta, own_item_ids)
    for tag, value in purchase_scores.items():
        if tag in scores:
            scores[tag] += float(value)
    scores["ap"] += 2.0 * counts["ap"]
    scores["ad_crit"] += 1.5 * counts["ad"] + 2.0 * counts["crit"] + 0.5 * counts["attack_speed"]
    scores["on_hit"] += (1.5 * counts["attack_speed"] + 2.0 * counts["on_hit"]
                         + 0.3 * counts["ad"] + 0.2 * counts["crit"])
    scores["tank"] += 1.2 * counts["tank"]
    scores["enchanter"] += (2.0 if "support" in set(bundle.roles or []) else 0.15) * counts["enchanter"]
    # 分数相同优先维持本命路线，不为了一个轻微相关词就推翻统计核心。
    best = max(STYLE_LABELS, key=lambda k: (scores[k], k == baseline_style, -list(STYLE_LABELS).index(k)))
    if scores[best] <= BASE_STYLE_PRIOR and best != baseline_style:
        best = baseline_style
    return best, {k: int(v) for k, v in counts.items() if v > 0}, purchase_reasons


def _planned_from_item(it, source: str, tag: str = "", why: str = "", early: str = "") -> PlannedItem:
    return PlannedItem(id=int(it.id), name=it.name, source=source, tag=tag, why=why, early=early)


def _fate_choice(meta: MetaRepository, key: str, reason: str, factors: tuple[str, ...],
                 already_owned: bool = False) -> FateChoice | None:
    iid = FATE_ITEM_IDS[key]
    it = meta.items_by_id.get(iid)
    if not it or not it.get("inStore"):
        return None
    return FateChoice(item_id=iid, name=it["name"], reason=reason, factors=factors, already_owned=already_owned)


def _owned_legendaries(meta: MetaRepository, own_item_ids: Iterable[int]) -> list[tuple[int, str]]:
    """已购的成装传说装备（排除鞋、散件、消耗品/饰品）。"""
    result: list[tuple[int, str]] = []
    for iid in own_item_ids:
        it = meta.items_by_id.get(int(iid))
        if not it or not it.get("inStore"):
            continue
        cats = set(it.get("categories") or [])
        if "Boots" in cats or cats & {"Consumable", "Trinket", "Lane"}:
            continue
        try:
            price = int(it.get("priceTotal") or 0)
        except (TypeError, ValueError):
            continue
        # 成装：价格≥2000、可购买且没有后续合成路径；多兰/药水/散件自然被排除。
        if price >= 2000 and not (it.get("to") or []):
            result.append((int(iid), str(it.get("name") or f"装备 {iid}")))
    return result


def choose_fate_item(
    meta: MetaRepository,
    bundle: ChampionBundle,
    style: str,
    baseline_plan: BuildPlan | None,
    enemies: Iterable[object],
    advice: ContextAdvice | None,
    own_item_ids: Iterable[int] = (),
) -> FateChoice | None:
    """为「命运之武器」选择第一件传说成装。

    先看是否已经买了传说成装（已锁定不可换），否则综合最终出装路线、英雄定位、
    敌方阵容/已购装备选择，不是简单把统计核心第一件照搬。
    规则依据：aramgg/ARAMMayhem/ARAMKit 在16.24/26.24前后的公开社区攻略 +
    本助手的敌方画像。它是可解释策略，不是逐英雄官方最优解样本。
    """
    owned = _owned_legendaries(meta, own_item_ids)
    if owned:
        iid, name = owned[0]
        extra = "（你已有多件传说装，按物品栏顺序取最早的一件；请以游戏内实际锁定为准）" if len(owned) > 1 else ""
        return FateChoice(
            item_id=iid, name=name, already_owned=True,
            factors=("已经持有传说成装", "不可更换/出售"),
            reason=f"你已持有传说成装「{name}」，命运之武器会锁定它且无法出售{extra}；后续围绕它补强，不要再按“空手选首件”换装。",
        )

    adv = advice or ContextAdvice(enemy_count=0)
    roles = set(bundle.roles or [])
    enemy_list = list(enemies)
    armor_items = 0
    mr_items = 0
    melee_enemies = 0
    tanky_enemies = 0
    for e in enemy_list:
        iids = tuple(getattr(e, "item_ids", ()) or ())
        cats: set[str] = set()
        for iid in iids:
            it = meta.items_by_id.get(int(iid))
            if it:
                cats.update(it.get("categories") or [])
        armor_items += sum("Armor" in (meta.items_by_id.get(int(i), {}).get("categories") or []) for i in iids)
        mr_items += sum(bool({"SpellBlock", "MagicResist"} & set(meta.items_by_id.get(int(i), {}).get("categories") or [])) for i in iids)
        eroles = set(getattr(e, "roles", ()) or ())
        if eroles & {"tank", "fighter", "assassin"}:
            melee_enemies += 1
        if "tank" in eroles or "Health" in cats:
            tanky_enemies += 1
    factors = (
        f"路线 {STYLE_LABELS.get(style, style)}",
        f"敌方回复{adv.healing_count}",
        f"敌护甲装{armor_items}",
        f"敌魔抗装{mr_items}",
        f"敌近战/坦克倾向{melee_enemies}",
    )
    if style == "ap":
        if mr_items >= 3 or (adv.magic_count >= 3 and mr_items >= 2):
            choice = _fate_choice(
                meta, "void",
                "敌方明显堆魔抗：先做「虚空之杖」的百分比法穿来处理前排；但穿透成长在近期版本已削弱，仅对高魔抗阵容作为情境选择。",
                factors,
            )
            if choice:
                return choice
        return _fate_choice(
            meta, "storm",
            "法系/法刺路线优先「风暴狂涌」：法强、固定法穿和移速都参与命运成长，兼顾爆发与拉扯；敌方没有明显堆叠魔抗。",
            factors,
        )
    if style == "enchanter":
        return _fate_choice(
            meta, "dawncore",
            "治疗/护盾辅助路线优先「黎明核心」：可成长属性集中在法强和治疗护盾强度，成长纯度高于带法力/冷却的混合辅助装。",
            factors,
        )
    if style == "tank":
        if adv.physical_count >= 2 and adv.magic_count >= 2:
            return _fate_choice(
                meta, "kaenic",
                "敌方是物法混合伤害：选「千变者贾修」兼顾生命、护甲、魔抗成长；比单纯堆生命的「心之钢」更稳。",
                factors,
            )
        if adv.physical_count >= 3 and adv.magic_count <= 1:
            return _fate_choice(
                meta, "deadman",
                "敌方明显偏物理：用「亡者的板甲」吃护甲、生命与移速成长，便于开团/拉扯。",
                factors,
            )
        if adv.magic_count >= 3 and adv.physical_count <= 1:
            return _fate_choice(
                meta, "force_nature",
                "敌方明显偏法术：用「自然之力」吃魔抗、生命与移速成长，比无脑心之钢更适合抗法术消耗。",
                factors,
            )
        if melee_enemies >= 2 or tanky_enemies >= 2:
            return _fate_choice(
                meta, "heartsteel",
                "敌方前排/近战较多、能持续肉搏：优先「心之钢」，每次达标参与击杀把成长集中到最大生命值，并继续触发装备自身叠血。",
                factors,
            )
        return _fate_choice(
            meta, "heartsteel",
            "坦克路线优先「心之钢」：成长集中在最大生命值，适合能站住的阵容。",
            factors,
        )
    if style in {"ad_crit", "on_hit"}:
        if "marksman" in roles:
            if adv.healing_count >= 2:
                return _fate_choice(
                    meta, "mortal",
                    f"射手路线通常选破败，但敌方有{adv.healing_count}名明确回复/吸血来源：首件「凡性的提醒」让重伤从第一件成装就生效，同时攻击力、暴击、穿甲都参与成长。",
                    factors,
                )
            if armor_items >= 3 and tanky_enemies >= 2:
                return _fate_choice(
                    meta, "ldr",
                    "敌方前排多且已堆护甲：用「多米尼克领主的致意」的护甲穿透与巨人杀手处理坦克，避免首件输出被护甲吞掉。",
                    factors,
                )
            return _fate_choice(
                meta, "botrk",
                "远程射手/特效路线优先「破败王者之刃」：攻击力、攻速、生命偷取都参与成长，当前生命值伤害对前排也持续有用；适合多数射手整局保留。",
                factors,
            )
        return _fate_choice(
            meta, "endless_hunger",
            "近战 AD 战士/刺客路线优先「无穷饥渴」：可成长预算实际集中在攻击力与全能吸血，持续作战越打越强；后续第二件再补重伤/保命。",
            factors,
        )
    if baseline_plan and baseline_plan.core:
        first = baseline_plan.core[0]
        it = meta.items_by_id.get(first.id)
        if it:
            return FateChoice(item_id=int(it["id"]), name=it["name"], factors=factors + ("通用回退：统计首件",),
                              reason=f"未匹配到更具体的定位规则，保守选择本命统计首件「{it['name']}」。")
    return None


def build_loadout(
    meta: MetaRepository,
    bundle: ChampionBundle | None,
    selected_ids: Iterable[int] = (),
    enemies: Iterable[object] = (),
    own_item_ids: Iterable[int] = (),
) -> LoadoutAdvice | None:
    if bundle is None:
        return None
    selected_ids = tuple(dict.fromkeys(int(x) for x in selected_ids))
    base_plan = meta.build_plan(bundle.id)
    baseline_style = infer_baseline_style(meta, bundle, base_plan)
    own_item_ids = tuple(own_item_ids or ())
    style, evidence, purchase_signals = choose_style(meta, bundle, baseline_style, selected_ids, own_item_ids)
    adjusted = style != baseline_style
    template_champion = ""
    plan = base_plan
    if adjusted:
        tb = meta.champion(TEMPLATE_CHAMPIONS[style])
        if tb:
            template_champion = tb.name
            plan = meta.build_plan(tb.id) or base_plan
        else:
            adjusted = False
            style = baseline_style
    if plan is None:
        return None

    enemy_tuple = tuple(enemies or ())
    advice = analyze_context(meta, bundle, enemy_tuple, forced_style=style)
    items: list[PlannedItem] = []
    seen: set[int] = set()

    def add(item: PlannedItem) -> bool:
        if item.id in seen or len(items) >= 6:
            return False
        items.append(item)
        seen.add(item.id)
        return True

    notes: list[str] = []
    fate: FateChoice | None = None
    if any(meta.augments_by_id.get(aid, {}).get("name") == "命运之武器" for aid in selected_ids):
        fate = choose_fate_item(meta, bundle, style, base_plan, enemy_tuple, advice, own_item_ids)
        if fate is not None:
            add(PlannedItem(id=fate.item_id, name=fate.name, source="命运", tag="首件", why=fate.reason))

    # 已购买的传说成装直接占用一个装备格并排在前面，核心/针对/补装都跳过它，避免重复推荐。
    for iid, name in _owned_legendaries(meta, own_item_ids):
        add(PlannedItem(id=iid, name=name, source="已有", tag="已成装",
                        why="你已购买，占用一个装备格；不再重复推荐。"))

    for it in plan.core[:3]:
        add(_planned_from_item(it, "核心"))

    # 已选海克斯点名/任务所需的成装优先级高于通用针对装和统计补装：
    # 紧接核心三件优先带入，随后才排鞋子、针对装和补装。
    synergy_targets, synergy_lines, synergy_notes = resolve_item_synergies(meta, style, selected_ids)
    if fate is not None:
        tagline = "已锁定首件" if fate.already_owned else "首件成装，优先合成"
        synergy_lines.insert(0, f"命运之武器 → {fate.name}（{tagline}）")
    for aug_name, iid, why in synergy_targets:
        item_meta = meta.items_by_id.get(iid)
        if not item_meta:
            continue
        if iid in seen:
            notes.append(f"「{aug_name}」的联动成装「{item_meta['name']}」已在核心/推荐中，优先级置顶。")
        else:
            add(PlannedItem(id=iid, name=item_meta["name"], source="联动", tag="海克斯", why=why))
    if plan.boots is not None:
        if not add(_planned_from_item(plan.boots, "鞋子")):
            notes.append("海克斯任务成装已占满六个格子，本次六件未列鞋子；完成任务后可再按局势换鞋。")
    notes.extend(synergy_notes)

    counters = list(advice.counter_items) if advice else []
    for c in counters:
        if len(items) >= 6:
            break
        if c.id in seen:
            notes.append(f"{c.name}已在核心/鞋/海克斯联动里，兼顾「{c.tag}」针对需求，不重复占格。")
            continue
        add(PlannedItem(id=c.id, name=c.name, source="针对", tag=c.tag, why=c.why, early=c.early))

    # 剩余格子用本路线统计补装填满。
    for it in plan.extensions:
        if len(items) >= 6:
            break
        if it.id not in seen:
            add(_planned_from_item(it, "补装", "统计"))

    alternatives: list[PlannedItem] = []
    alt_seen = set(seen)
    for c in counters:
        if c.id not in alt_seen:
            alternatives.append(PlannedItem(id=c.id, name=c.name, source="针对", tag=c.tag, why=c.why))
            alt_seen.add(c.id)
    if plan.boots is not None and plan.boots.id not in alt_seen:
        alternatives.append(_planned_from_item(plan.boots, "鞋子", "备选"))
        alt_seen.add(plan.boots.id)
    for it in plan.extensions:
        if it.id not in alt_seen:
            alternatives.append(_planned_from_item(it, "补装", "备选"))
            alt_seen.add(it.id)

    if adjusted:
        bases = []
        if evidence:
            bases.append("已选海克斯")
        if purchase_signals:
            bases.append("已购装备")
        basis = "与".join(bases) if bases else "已选内容"
        notes.insert(0, f"已按{basis}把路线从「{STYLE_LABELS[baseline_style]}」调整为「{STYLE_LABELS[style]}」，"
                        f"采用{template_champion or '通用'}的16.24统计模板；属于规则迁移，不是本英雄的专属条件胜率。")
    return LoadoutAdvice(
        items=tuple(items[:6]),
        alternatives=tuple(alternatives[:5]),
        style=style,
        style_label=STYLE_LABELS[style],
        baseline_style=baseline_style,
        baseline_label=STYLE_LABELS[baseline_style],
        adjusted=adjusted,
        evidence=tuple(sorted(evidence.items())),
        notes=tuple(notes),
        context=advice,
        spells=tuple(base_plan.spells),
        skill_text=base_plan.skill_text,
        synergy_lines=tuple(synergy_lines),
        fate=fate,
        purchase_signals=purchase_signals,
    )
