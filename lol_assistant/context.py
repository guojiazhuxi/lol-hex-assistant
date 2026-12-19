"""敌方阵容 / 已购装备的轻量情境规则。

这里不是训练出来的胜率模型：现有公开统计没有「敌方五人阵容 × 出装 × 海克斯」
的条件样本。因此输出明确标为按英雄定位与已购装备估算的规则建议，用于调整
针对装的优先级，不冒充统计数据。全程只读，不触碰游戏操作。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .meta import ChampionBundle, MetaRepository

# 以 Riot 内部别名为键。只列较明确的持续回复/护盾技能来源；
# 未收录英雄仍会依据定位与已购装备参与物理/法术/普攻威胁判断。
HEALING_CHAMPIONS = {
    "Aatrox", "Briar", "DrMundo", "Fiora", "FiddleSticks", "Garen", "Gwen",
    "Hecarim", "Illaoi", "Kayn", "Kayle", "Karma", "Maokai", "Mordekaiser",
    "Nami", "Nasus", "Nidalee", "Nunu", "Olaf", "Rakan", "Rengar", "Seraphine",
    "Sett", "Sona", "Soraka", "Swain", "Sylas", "TahmKench", "Taric",
    "Tryndamere", "Vladimir", "Warwick", "Wukong", "Yuumi", "Zac", "Janna",
    "Milio",
}
SHIELD_CHAMPIONS = {
    "Lulu", "Janna", "Karma", "Seraphine", "Sona", "Milio", "Orianna", "Lux",
    "Rakan", "Shen", "Taric", "Sett", "Mordekaiser", "Camille", "Nautilus",
    "Sivir", "Nocturne", "Annie", "Malphite", "TahmKench", "Riven", "Yasuo",
    "LeeSin", "Diana", "Rumble", "Volibear", "Viktor", "Ivern", "JarvanIV", "Vi",
    "Galio",
}
# 纯看职业会把部分法系战士/刺客误算成物理，以下用已购法强装 + 名单修正。
AP_MARTIAL_CHAMPIONS = {
    "Akali", "Diana", "Ekko", "Elise", "Evelynn", "Fizz", "Gwen", "Katarina",
    "Leblanc", "Lillia", "Mordekaiser", "Rumble", "Singed", "Sylas", "Kayle",
}
AUTO_ATTACK_CHAMPIONS = {
    "Yasuo", "Yone", "Tryndamere", "MasterYi", "Jax", "Irelia", "Fiora", "Vayne",
    "Kalista", "KogMaw", "Twitch", "Ashe", "Jinx", "Caitlyn", "Kaisa", "Aphelios",
    "Yunara", "Zeri", "Nilah", "Draven", "Lucian", "Viego", "Belveth", "Warwick",
}

PHYSICAL_ITEM_CATS = {"Damage", "CriticalStrike", "AttackSpeed", "LifeSteal", "ArmorPenetration"}
MAGIC_ITEM_CATS = {"SpellDamage", "MagicPenetration"}
AUTO_ITEM_CATS = {"CriticalStrike", "AttackSpeed", "OnHit"}

COUNTER_ITEMS: dict[str, tuple[int, str]] = {
    # key: (成装 id, 可先出的小件名；没有合适小件则为空)
    "morello": (3165, "可先出湮灭宝珠"),
    "mortal": (3033, "可先出死刑宣告"),
    "chainsword": (6609, "可先出死刑宣告"),
    "thornmail": (3075, "可先出棘刺背心"),
    "serpent": (6695, ""),
    "randuin": (3143, ""),
    "frozen_heart": (3110, ""),
    "zhonya": (3157, "可先出探索者的护臂"),
    "ga": (3026, ""),
    "deaths_dance": (6333, ""),
    "force_nature": (4401, ""),
    "banshee": (3102, ""),
    "maw": (3156, ""),
}


@dataclass(frozen=True)
class CounterItem:
    id: int
    name: str
    tag: str
    why: str
    early: str = ""


@dataclass(frozen=True)
class ContextAdvice:
    enemy_count: int = 0
    physical_count: int = 0
    magic_count: int = 0
    healing_count: int = 0
    shield_count: int = 0
    auto_count: int = 0
    threat_lines: tuple[str, ...] = ()
    counter_items: tuple[CounterItem, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        if self.enemy_count <= 0:
            return ""
        return (f"敌方 {self.enemy_count} 人：物理倾向 {self.physical_count} · "
                f"法术倾向 {self.magic_count} · 回复 {self.healing_count} · "
                f"护盾 {self.shield_count} · 普攻/暴击 {self.auto_count}")


def _cats(meta: MetaRepository, item_ids: Iterable[int]) -> set[str]:
    out: set[str] = set()
    for iid in item_ids:
        it = meta.items_by_id.get(iid)
        if it:
            out.update(it.get("categories") or [])
    return out


def _my_archetype(meta: MetaRepository, bundle: ChampionBundle, forced_style: str | None = None) -> dict[str, bool]:
    roles = set(bundle.roles or [])
    if forced_style:
        # 已选海克斯把实际出装路线改成了另一类时，针对装必须跟着新路线走。
        return {
            "ap": forced_style in {"ap", "enchanter"},
            "tank": forced_style == "tank",
            "mage": forced_style in {"ap", "enchanter"},
            "support": "support" in roles or forced_style == "enchanter",
            "marksman": forced_style == "ad_crit" or (forced_style == "on_hit" and "marksman" in roles),
            "fighter": forced_style == "on_hit" and "marksman" not in roles,
            "assassin": forced_style in {"ad_crit", "on_hit"} and "assassin" in roles and "fighter" not in roles,
            "ad_core": forced_style in {"ad_crit", "on_hit"},
            "crit_core": forced_style in {"ad_crit", "on_hit"},
        }
    plan = meta.build_plan(bundle.id)
    core_ids = [x.id for x in plan.core] if plan else []
    core_cats = _cats(meta, core_ids)
    ap_core = "SpellDamage" in core_cats
    is_tank = "tank" in roles
    # 提莫、凯尔等既是射手/战士又走法系输出：核心装备里法强装优先视为法系。
    is_marksman = "marksman" in roles and not ap_core
    is_ap = ap_core or "mage" in roles or ("support" in roles and "tank" not in roles and "fighter" not in roles)
    return {
        "tank": is_tank,
        "mage": is_ap and not is_tank,
        "support": "support" in roles,
        "marksman": is_marksman,
        "fighter": "fighter" in roles and not is_tank,
        "assassin": "assassin" in roles,
        "ap": is_ap,
        "ad_core": "CriticalStrike" in core_cats or ("Damage" in core_cats and not ap_core),
        "crit_core": "CriticalStrike" in core_cats,
    }


def analyze_context(
    meta: MetaRepository, bundle: ChampionBundle | None, enemies: Iterable[Any],
    forced_style: str | None = None,
) -> ContextAdvice | None:
    """根据敌方英雄定位和已购装备给出透明、可解释的针对装优先级。"""
    enemies = tuple(enemies or ())
    if not enemies:
        return None
    healing: list[str] = []
    shielding: list[str] = []
    physical: list[str] = []
    magic: list[str] = []
    auto: list[str] = []
    heal_evidence: list[str] = []
    shield_evidence: list[str] = []
    crit_enemies: list[str] = []
    attack_speed_enemies: list[str] = []

    for e in enemies:
        # EnemyView 是 live_client 的冻结数据类，这里 duck-typing，便于单测直接传入。
        name = str(getattr(e, "name", "") or "未知敌方")
        roles = set(getattr(e, "roles", ()) or ())
        cid = getattr(e, "champion_id", None)
        b = meta.champion(cid) if cid is not None else None
        alias = (b.alias if b else "") or str(getattr(e, "alias", "") or "")
        if b:
            roles.update(b.roles or [])
        item_ids = tuple(int(x) for x in (getattr(e, "item_ids", ()) or ()) if x is not None)
        cats = _cats(meta, item_ids)
        heal_items = [
            meta.items_by_id[i]["name"] for i in item_ids
            if i in meta.items_by_id and ({"LifeSteal", "SpellVamp"} & set(meta.items_by_id[i].get("categories") or []) or i in {3065, 3083})
        ]
        if alias in HEALING_CHAMPIONS or heal_items:
            healing.append(name)
            if heal_items:
                heal_evidence.append(f"{name}已出{'/'.join(heal_items[:2])}")
            else:
                heal_evidence.append(f"{name}自带回复")
        if alias in SHIELD_CHAMPIONS:
            shielding.append(name)
            shield_evidence.append(name)

        ad_items = sorted(cats & PHYSICAL_ITEM_CATS)
        ap_items = sorted(cats & MAGIC_ITEM_CATS)
        # 定位是基础信号；装备成型后以实际已购装备类别继续修正。
        physical_role = bool(roles & {"marksman", "fighter", "assassin", "tank"})
        magic_role = "mage" in roles or ("support" in roles and "tank" not in roles and "fighter" not in roles)
        if alias in AP_MARTIAL_CHAMPIONS and not ad_items:
            physical_role = False
            magic_role = True
        if ad_items and not ap_items:
            physical_role = True
        if ap_items and not ad_items:
            magic_role = True
        if physical_role:
            physical.append(name)
        if magic_role:
            magic.append(name)

        is_auto = alias in AUTO_ATTACK_CHAMPIONS or "marksman" in roles or bool(cats & AUTO_ITEM_CATS)
        if is_auto:
            auto.append(name)
        crit_items = [meta.items_by_id[i]["name"] for i in item_ids
                      if i in meta.items_by_id and "CriticalStrike" in (meta.items_by_id[i].get("categories") or [])]
        if crit_items:
            crit_enemies.append(name)
        if "AttackSpeed" in cats or "OnHit" in cats:
            attack_speed_enemies.append(name)

    threat_lines: list[str] = []
    if healing:
        threat_lines.append(f"回复/吸血：{len(healing)} 人（{'、'.join(healing[:3])}{'等' if len(healing) > 3 else ''}）")
    if shielding:
        threat_lines.append(f"护盾来源：{len(shielding)} 人（{'、'.join(shielding[:3])}{'等' if len(shielding) > 3 else ''}）")
    if crit_enemies:
        threat_lines.append(f"暴击成型：{'、'.join(crit_enemies[:3])}")
    elif attack_speed_enemies:
        threat_lines.append(f"攻速/攻击特效：{'、'.join(attack_speed_enemies[:3])}")
    if len(physical) >= 2:
        threat_lines.append(f"物理输出倾向：{len(physical)} 人")
    if len(magic) >= 2:
        threat_lines.append(f"法术输出倾向：{len(magic)} 人")

    advice = ContextAdvice(
        enemy_count=len(enemies),
        physical_count=len(physical),
        magic_count=len(magic),
        healing_count=len(healing),
        shield_count=len(shielding),
        auto_count=len(auto),
        threat_lines=tuple(threat_lines),
    )
    if bundle is None:
        return advice

    arch = _my_archetype(meta, bundle, forced_style=forced_style)
    counters: list[CounterItem] = []
    seen: set[int] = set()

    def add(key: str, tag: str, why: str) -> None:
        iid, early = COUNTER_ITEMS[key]
        it = meta.items_by_id.get(iid)
        if not it or not it.get("inStore") or iid in seen:
            return
        seen.add(iid)
        counters.append(CounterItem(id=iid, name=it["name"], tag=tag, why=why, early=early))

    crit_threat = bool(crit_enemies)
    auto_threat = bool(crit_enemies or attack_speed_enemies or len(auto) >= 2)

    # 1) 回复：按我方的实际输出路线选择能施加/触发重伤的成装。
    if healing:
        why = "；".join(heal_evidence[:3]) + ("等" if len(heal_evidence) > 3 else "")
        if arch["tank"]:
            add("thornmail" if auto_threat or arch["ad_core"] else "morello", "回复", why)
        elif arch["ap"]:
            add("morello", "回复", why)
        elif arch["marksman"]:
            add("mortal", "回复", why)
        elif arch["crit_core"]:
            add("mortal", "回复", why)
        else:
            add("chainsword", "回复", why)

    # 2) 护盾：只有物理输出路线适合直接补巨蛇之牙。
    if shielding and (arch["marksman"] or arch["fighter"] or arch["assassin"] or arch["ad_core"]) and not arch["ap"]:
        add("serpent", "护盾", "敌方有明确护盾来源：" + "、".join(shield_evidence[:3]))

    # 3) 物理 / 普攻暴击：根据自身定位选择保命还是护甲成装。
    if len(physical) >= 2:
        why = f"敌方 {len(physical)} 人偏物理输出"
        if arch["tank"]:
            if crit_threat:
                add("randuin", "物理/暴击", why + "，且已出现暴击装")
            elif attack_speed_enemies:
                add("frozen_heart", "物理/攻速", why + "，需降低敌方攻速")
            else:
                add("thornmail", "物理", why)
        elif arch["mage"] or arch["support"]:
            add("zhonya", "物理", why + "，用凝滞规避集火")
        elif arch["fighter"]:
            add("deaths_dance", "物理", why + "，用减伤/回复承受持续伤害")
        elif arch["assassin"]:
            add("ga", "物理", why + "，提高进场容错")
        elif arch["marksman"]:
            add("ga", "物理", why + "，提高被切入后的容错")
        elif arch["ad_core"]:
            add("ga", "物理", why)

    # 4) 法术：按定位给一件最直接的魔抗/保命成装。
    if len(magic) >= 2:
        why = f"敌方 {len(magic)} 人偏法术输出"
        if arch["tank"]:
            add("force_nature", "法术", why)
        elif arch["fighter"] or arch["marksman"] or arch["assassin"]:
            add("maw", "法术", why + "，用饮魔刀护盾防爆发")
        elif arch["mage"] or arch["support"]:
            add("banshee", "法术", why + "，用法术护盾挡关键技能")

    notes: list[str] = []
    if shielding and not any(x.tag == "护盾" for x in counters):
        notes.append("敌方有护盾，但你当前路线没有通用的破盾成装；优先集火或留控制。")
    return ContextAdvice(
        enemy_count=advice.enemy_count,
        physical_count=advice.physical_count,
        magic_count=advice.magic_count,
        healing_count=advice.healing_count,
        shield_count=advice.shield_count,
        auto_count=advice.auto_count,
        threat_lines=advice.threat_lines,
        counter_items=tuple(counters[:4]),
        notes=tuple(notes),
    )
