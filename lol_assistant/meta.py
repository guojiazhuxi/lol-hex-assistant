"""aramgg 16.24 客户端接口的本地数据与推荐规则。

本模块只做本地数据处理，不发送任何对局信息。
"""
from __future__ import annotations

import html
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .paths import bundle_root

ROOT = bundle_root()


def _find_data_dir() -> Path:
    override = os.environ.get("LOL_COACH_DATA_DIR")
    if override:
        return Path(override)
    candidates = [p for p in (ROOT / "data").glob("aramgg-*") if (p / "manifest.json").exists()]
    if not candidates:
        return ROOT / "data" / "aramgg-16.24.2"
    return max(candidates, key=lambda p: (p / "manifest.json").stat().st_mtime)


DATA_DIR = _find_data_dir()

RARITY_STYLE = {
    "silver": {"label": "白银", "fg": "#DCE6F2", "bg": "#2A3545", "border": "#708095"},
    "gold": {"label": "黄金", "fg": "#FFD36B", "bg": "#3D2D12", "border": "#D9A441"},
    "prismatic": {"label": "棱彩", "fg": "#8FF3EB", "bg": "#12383D", "border": "#4FCBC4"},
}

TIER_LABEL = {1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5"}


def clean_rich_text(text: str | None) -> str:
    """把接口里的富文本描述清成一行适合显示的纯文本。"""
    if not text:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    s = re.sub(r"</?[^>]+>", "", s)
    s = html.unescape(s)
    s = s.replace("\r", "")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n+", "\n", s).strip()
    return s


def short_effect(text: str, limit: int = 88) -> str:
    """取描述开头的一到两句，避免情报面板被长段落淹没。"""
    s = clean_rich_text(text).replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    # 优先在句末断开；否则在最后一个完整分句处断开。
    for sep in ("。", "；", "，", " "):
        pos = cut.rfind(sep)
        if pos >= int(limit * 0.55):
            end = pos + (1 if sep in "。；" else 0)
            return cut[:end].rstrip("，； ") + ("…" if end < len(s) and sep not in "。；" else "")
    return cut.rstrip() + "…"


def _norm_key(text: str) -> str:
    """OCR / API 名称统一归一化：只保留中英文和数字，忽略大小写。"""
    token = html.unescape(str(text or "")).strip().lower()
    token = re.sub(r"game_character_displayname_", "", token)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", token)


def _title_key(text: str) -> str:
    """保留标点差异的标题键：NFKC统一全/半角，忽略空白和大小写。

    用于区分「罪恶快感」与「罪恶快感！」这两个真实存在的不同海克斯；
    不能使用会删除所有标点的_norm_key作为唯一索引。
    """
    token = unicodedata.normalize("NFKC", html.unescape(str(text or ""))).strip().lower()
    return re.sub(r"\s+", "", token)


def pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


@dataclass(frozen=True)
class ItemView:
    id: int
    name: str
    pick_rate: float | None = None
    win_rate: float | None = None
    is_boots: bool = False


@dataclass(frozen=True)
class BuildPlan:
    core: tuple[ItemView, ...] = ()
    extensions: tuple[ItemView, ...] = ()
    boots: ItemView | None = None
    spells: tuple[str, ...] = ()
    skill_text: str = ""
    source_tier: str = ""


@dataclass(frozen=True)
class RankedAugment:
    id: int
    name: str
    rarity_name: str
    rarity_label: str
    rarity_fg: str
    rarity_bg: str
    rank: int | None
    total: int | None
    win_rate: float | None
    pick_rate: float | None
    games: int | None
    tier: int | None
    description: str
    confidence_note: str = ""
    is_offer: bool = False

    @property
    def tier_label(self) -> str:
        return TIER_LABEL.get(self.tier, "—")

    @property
    def rank_text(self) -> str:
        if self.rank is None:
            return "样本不足"
        return f"本命榜 #{self.rank}/{self.total or '—'}"

    @property
    def rank_fraction(self) -> float | None:
        """在本命适配榜中的位置：0 最好，1 最差；仅统计有排名的条目。"""
        if self.rank is None or not self.total or self.total <= 1:
            return None
        return max(0.0, min(1.0, (self.rank - 1) / (self.total - 1)))

    @property
    def rank_percent(self) -> float | None:
        """rank/total，用于「前 40%」这类直观阈值。"""
        if self.rank is None or not self.total:
            return None
        return self.rank / self.total

    @property
    def short_stats(self) -> str:
        bits: list[str] = []
        if self.win_rate is not None:
            bits.append(f"胜率 {pct(self.win_rate)}")
        if self.pick_rate is not None:
            bits.append(f"选取 {pct(self.pick_rate)}")
        return " · ".join(bits)


@dataclass
class ChampionBundle:
    id: int
    name: str
    title: str
    alias: str
    roles: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


class MetaRepository:
    """一次性加载全局字典；英雄详情按需从已下载的本地缓存读取。"""

    def __init__(self, data_dir: Path | str = DATA_DIR):
        self.data_dir = Path(data_dir)
        self.manifest = self._load("manifest.json")
        self.augments_payload = self._load("augments.json")
        self.champions_payload = self._load("champions.json")
        self.items_payload = self._load("items.json")
        self.spells_payload = self._load("summoner-spells.json")
        self.patch = self.manifest.get("gamePatch") or self.augments_payload.get("gamePatch") or "16.24"
        self.data_version = self.manifest.get("dataVersion") or "16.24.2"
        self.generated_at = self.manifest.get("generatedAt") or ""

        self.items_by_id: dict[int, dict[str, Any]] = {
            int(x["id"]): x for x in self.items_payload.get("data", [])
        }
        self.spells_by_id: dict[int, str] = {
            int(x["id"]): x.get("name", str(x["id"])) for x in self.spells_payload.get("data", [])
        }
        self.augments_by_id: dict[int, dict[str, Any]] = {
            int(x["id"]): x for x in self.augments_payload.get("data", [])
        }
        self.augments_by_norm: dict[str, int] = {}
        self.augments_by_exact: dict[str, int] = {}
        self.augment_ids_by_key: dict[str, int] = {}
        for aug in self.augments_by_id.values():
            name = aug.get("name", "")
            key = _norm_key(name)
            title_key = _title_key(name)
            aid = int(aug["id"])
            if title_key:
                self.augments_by_exact[title_key] = aid
            if key:
                # 去标点后的键冲突时优先保留“标题本身就没有额外标点”的条目：
                # 罪恶快感→1322，带感叹号的罪恶快感！仍通过精确标题索引→3004。
                if key not in self.augments_by_norm or title_key == key:
                    self.augments_by_norm[key] = aid
            raw_key = aug.get("key")
            if isinstance(raw_key, str) and raw_key:
                self.augment_ids_by_key[raw_key] = int(aug["id"])

        self._champions_meta: list[dict[str, Any]] = list(self.champions_payload.get("data", []))
        self._lookup: dict[str, int] = {}
        for c in self._champions_meta:
            cid = int(c["id"])
            tokens = {str(cid), c.get("alias", ""), c.get("name", ""), c.get("title", "")}
            for tok in tokens:
                k = _norm_key(tok)
                if k:
                    self._lookup.setdefault(k, cid)
        # Riot 接口与腾讯展示名的少数差异。
        for raw, cid in {
            "renataglasc": 888,
            "monkeyking": 62,
            "wukong": 62,
            "nunuandwillump": 20,
            "fiddlesticks": 9,
            "reksai": 421,
            "ksante": 897,
            "belveth": 200,
            "chogath": 31,
            "velkoz": 161,
            "khazix": 121,
            "jarvaniv": 59,
        }.items():
            self._lookup.setdefault(raw, cid)
        self._champion_cache: dict[int, ChampionBundle] = {}

    def _load(self, name: str) -> Any:
        path = self.data_dir / name
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    # ---------- Champion ----------
    def resolve_champion(self, value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if self.champion_meta(value) else None
        raw = str(value).strip()
        if not raw:
            return None
        if raw.isdigit():
            n = int(raw)
            return n if self.champion_meta(n) else None
        # rawChampionName: game_character_displayname_Teemo / game_character_displayname_提莫
        candidates = [raw]
        # 实局里部分皮肤/英雄的 rawChampionName 采用 Character_<Alias>_Name，
        # 例如 Aatrox 返回 Character_Aatrox_Name，而其他英雄返回 game_character_displayname_*。
        m = re.match(r"^character_(.+)_name$", raw, flags=re.I)
        if m:
            candidates.append(m.group(1))
        if "_" in raw:
            candidates.append(raw.rsplit("_", 1)[-1])
        if "游戏角色名_" in raw:
            candidates.append(raw.rsplit("_", 1)[-1])
        for token in candidates:
            k = _norm_key(token)
            if k in self._lookup:
                return self._lookup[k]
        # 仅对明确包含独立英雄别名的原始标识做最后尝试。
        k = _norm_key(raw)
        for alias, cid in sorted(self._lookup.items(), key=lambda it: -len(it[0])):
            if len(alias) >= 4 and (k == alias or k.endswith(alias)):
                return cid
        return None

    def champion_meta(self, champion_id: int) -> dict[str, Any] | None:
        try:
            cid = int(champion_id)
        except (TypeError, ValueError):
            return None
        for c in self._champions_meta:
            if int(c["id"]) == cid:
                return c
        return None

    def champion(self, champion_id: int | str) -> ChampionBundle | None:
        cid = self.resolve_champion(champion_id)
        if cid is None:
            return None
        if cid in self._champion_cache:
            return self._champion_cache[cid]
        path = self.data_dir / "champions" / f"{cid}.json"
        if not path.exists():
            return None
        raw = self._load(f"champions/{cid}.json")
        if isinstance(raw.get("data"), dict):
            raw = raw["data"]
        c = raw.get("champion") or self.champion_meta(cid) or {}
        cid2 = int(c.get("id") or raw.get("championId") or cid)
        meta = self.champion_meta(cid2) or {}
        bundle = ChampionBundle(
            id=cid2,
            name=c.get("name") or meta.get("name") or str(cid2),
            title=c.get("title") or meta.get("title") or "",
            alias=c.get("alias") or meta.get("alias") or "",
            roles=c.get("roles") or meta.get("roles") or [],
            stats=c.get("stats") or meta.get("stats") or {},
            raw=raw,
        )
        self._champion_cache[cid] = bundle
        return bundle

    # ---------- Augments ----------
    def _augment_view_from_stats(
        self,
        aug_id: int,
        stats: dict[str, Any] | None,
        source: dict[str, Any] | None,
        is_offer: bool = False,
        note: str = "",
    ) -> RankedAugment | None:
        base = self.augments_by_id.get(int(aug_id)) or {}
        source = source or {}
        # 英雄详情里的条目主要是统计；名称/品质/效果描述以全局字典为准，
        # 缺失时再用传入条目补齐。
        g = dict(base)
        for key in ("name", "rarityName", "rarityDisplayName", "description", "tooltip"):
            if not g.get(key) and source.get(key):
                g[key] = source[key]
        if not g:
            return None
        stats = dict(stats or {})
        rarity = g.get("rarityName") or "silver"
        style = RARITY_STYLE.get(rarity, RARITY_STYLE["silver"])
        desc = g.get("description") or g.get("tooltip") or ""
        return RankedAugment(
            id=int(g.get("id", aug_id)),
            name=g.get("name") or stats.get("name") or f"海克斯 #{aug_id}",
            rarity_name=rarity,
            rarity_label=g.get("rarityDisplayName") or style["label"],
            rarity_fg=style["fg"],
            rarity_bg=style["bg"],
            rank=self._as_int(stats.get("rank")),
            total=self._as_int(stats.get("total")),
            win_rate=self._as_float(stats.get("winRate")),
            pick_rate=self._as_float(stats.get("pickRate")),
            games=self._as_int(stats.get("games")),
            tier=self._as_int(stats.get("tier")),
            description=short_effect(desc),
            confidence_note=note,
            is_offer=is_offer,
        )

    @staticmethod
    def _as_int(v: Any) -> int | None:
        try:
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _as_float(v: Any) -> float | None:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    def global_augment(self, aug_id: int, is_offer: bool = False) -> RankedAugment | None:
        g = self.augments_by_id.get(int(aug_id))
        if not g:
            return None
        return self._augment_view_from_stats(int(aug_id), g.get("stats"), g, is_offer=is_offer)

    def top_augments(self, champion_id: int, limit: int = 5) -> list[RankedAugment]:
        bundle = self.champion(champion_id)
        if not bundle:
            return []
        rows: list[RankedAugment] = []
        for ent in bundle.raw.get("augments", []):
            aid = self._as_int(ent.get("id"))
            if aid is None:
                continue
            stats = ent.get("stats") or {}
            view = self._augment_view_from_stats(aid, stats, ent)
            if view:
                rows.append(view)
        rows.sort(key=self._rank_key)
        return rows[:limit]

    def _rank_key(self, a: RankedAugment) -> tuple:
        # aramgg 的英雄适配榜 rank 是主要依据；rank 缺失时用段位和胜率兜底。
        has_rank = a.rank is not None
        return (
            0 if has_rank else 1,
            a.rank if has_rank else 9999,
            a.tier if a.tier is not None else 99,
            -(a.win_rate or 0.0),
        )

    def rank_offer_for_champion(
        self, champion_id: int | None, names_or_ids: list[str | int]
    ) -> list[RankedAugment]:
        bundle = self.champion(champion_id) if champion_id is not None else None
        hero_map: dict[int, dict[str, Any]] = {}
        if bundle:
            for ent in bundle.raw.get("augments", []):
                aid = self._as_int(ent.get("id"))
                if aid is not None:
                    hero_map[aid] = ent
        results: list[RankedAugment] = []
        seen: set[int] = set()
        for token in names_or_ids:
            aid: int | None = None
            if isinstance(token, int):
                aid = token if token in self.augments_by_id else None
            else:
                # 优先保留标点差异，例如 罪恶快感(id1322) 与 罪恶快感！(id3004)。
                aid = self.augments_by_exact.get(_title_key(token))
                if aid is None:
                    aid = self.augments_by_norm.get(_norm_key(token))
            if aid is None or aid in seen:
                continue
            seen.add(aid)
            hero_entry = hero_map.get(aid)
            if hero_entry and (hero_entry.get("stats") or {}).get("rank") is not None:
                view = self._augment_view_from_stats(
                    aid, hero_entry.get("stats"), hero_entry, is_offer=True
                )
            else:
                global_view = self.augments_by_id.get(aid) or {}
                gstats = dict(global_view.get("stats") or {})
                note = "本命样本不足，按全服数据参考" if bundle else "未识别英雄，按全服数据参考"
                view = self._augment_view_from_stats(
                    aid, gstats, global_view, is_offer=True, note=note
                )
            if view:
                results.append(view)
        results.sort(key=self._rank_key)
        return results

    def match_augment_text(self, text: str) -> tuple[int | None, float]:
        """把 OCR 标题匹配到已知海克斯；返回 (id, 匹配分)。"""
        # 先按保留标点的完整标题精确匹配；否则“罪恶快感”会被去标点索引误映射到
        # “罪恶快感！”。全角/半角感叹号先经NFKC统一。
        exact_title = self.augments_by_exact.get(_title_key(text))
        if exact_title is not None:
            return exact_title, 1.0
        k = _norm_key(text)
        if not k:
            return None, 0.0
        exact = self.augments_by_norm.get(k)
        if exact is not None:
            return exact, 1.0
        # 名称长度至少 3 才允许包含 / 模糊匹配，避免把标签短词误认成异名海克斯。
        if len(k) < 3:
            return None, 0.0
        # 四字及以上标题中，OCR偶尔把一个形近字认成另一个字，例如
        # 2026-12-25实局「生机迸发」置信度0.999却被读成「生机进发」。
        # 等长且只差一个字时，仅当字典里恰好只有一个候选才校正；若有两个
        # （如三重射击/多重射击），无法判断原字，交回原有模糊逻辑，避免乱猜。
        if len(k) >= 4:
            single_glyph = [
                aid for name_norm, aid in self.augments_by_norm.items()
                if len(name_norm) == len(k) and sum(a != b for a, b in zip(k, name_norm)) == 1
            ]
            if len(single_glyph) == 1:
                return single_glyph[0], 0.80
            if len(single_glyph) > 1:
                return None, 0.0
        best_id: int | None = None
        best_score = 0.0
        try:
            from rapidfuzz import fuzz
        except Exception:  # pragma: no cover
            fuzz = None
        for name_norm, aid in self.augments_by_norm.items():
            if len(name_norm) < 3:
                continue
            if name_norm in k and len(k) - len(name_norm) <= 2:
                score = 0.98 - 0.03 * (len(k) - len(name_norm))
            elif k in name_norm and len(name_norm) - len(k) <= 1:
                score = 0.9
            elif fuzz is not None:
                score = float(fuzz.ratio(k, name_norm)) / 100.0
                # 特别长的名字允许子串部分比。
                partial = float(fuzz.partial_ratio(k, name_norm)) / 100.0
                if len(k) >= 4 and partial > score:
                    score = partial * 0.96
                # 三个字的标题要求更严，降低把两个不同短名混淆的概率。
                min_score = 0.80 if len(k) >= 4 else 0.88
                if score < min_score:
                    continue
                # 模糊匹配还要求长度接近，防止长名称包含短名称时误匹配。
                if min(len(k), len(name_norm)) / max(len(k), len(name_norm)) < 0.65:
                    continue
            else:
                continue
            if score > best_score:
                best_score = score
                best_id = aid
        if best_id is None or best_score < 0.78:
            return None, 0.0
        return best_id, best_score

    # ---------- Build ----------
    def build_plan(self, champion_id: int | None) -> BuildPlan | None:
        bundle = self.champion(champion_id) if champion_id is not None else None
        if not bundle:
            return None
        raw = bundle.raw
        builds = raw.get("builds") or []
        build = builds[0] if builds and isinstance(builds[0], dict) else (raw.get("build") or {})
        item_stats: dict[int, dict[str, Any]] = {}
        for it in raw.get("items", []):
            iid = self._as_int(it.get("id"))
            if iid is not None:
                item_stats[iid] = it

        def view(iid: int, st: dict[str, Any] | None = None) -> ItemView | None:
            g = self.items_by_id.get(iid)
            if not g and not st:
                return None
            st = st or {}
            return ItemView(
                id=iid,
                name=(g or {}).get("name") or f"装备 #{iid}",
                pick_rate=self._as_float(st.get("pickRate")),
                win_rate=self._as_float(st.get("winRate")),
                is_boots=bool((item_stats.get(iid) or {}).get("isBoots")),
            )

        core: list[ItemView] = []
        core_ids: set[int] = set()
        for ent in build.get("coreItems") or []:
            for iid in ent.get("itemIds") or []:
                try:
                    n = int(iid)
                except (TypeError, ValueError):
                    continue
                if n in core_ids:
                    continue
                v = view(n, ent if len(ent.get("itemIds") or []) == 1 else None)
                if v:
                    core.append(v)
                    core_ids.add(n)
        # 旧版数据把整组装备放进 fullItems；只在没有 coreItems 时使用。
        if not core:
            for ent in (build.get("fullItems") or build.get("itemExtensions") or [])[:1]:
                for iid in ent.get("itemIds") or []:
                    try:
                        n = int(iid)
                    except (TypeError, ValueError):
                        continue
                    if n not in core_ids:
                        v = view(n, ent if len(ent.get("itemIds") or []) == 1 else None)
                        if v:
                            core.append(v)
                            core_ids.add(n)

        sit = list(build.get("situationalItems") or [])
        ext_candidates: list[tuple[int, ItemView]] = []
        boots: list[tuple[int, ItemView]] = []
        for ent in sit:
            iid = self._as_int(ent.get("id"))
            if iid is None or iid in core_ids:
                continue
            v = view(iid, ent)
            if not v:
                continue
            if v.is_boots:
                boots.append((iid, v))
            else:
                ext_candidates.append((iid, v))
        # 补装按选取率排序，选前 4 件不重复的推荐。
        ext_candidates.sort(key=lambda x: (-(x[1].pick_rate or 0.0), -(x[1].win_rate or 0.0)))
        extensions: list[ItemView] = []
        seen_ext: set[int] = set(core_ids)
        for iid, v in ext_candidates:
            if iid in seen_ext:
                continue
            extensions.append(v)
            seen_ext.add(iid)
            if len(extensions) >= 4:
                break
        boots.sort(key=lambda x: (-(x[1].pick_rate or 0.0), -(x[1].win_rate or 0.0)))
        boot = boots[0][1] if boots else None
        if boot is None:
            # 若本命补装里没有鞋子数据，则从英雄物品统计里的鞋子兜底。
            boot_opts = [
                v
                for iid, st in item_stats.items()
                if st.get("isBoots")
                for v in [view(iid, st)]
                if v is not None
            ]
            boot_opts.sort(key=lambda v: (-(v.pick_rate or 0.0), -(v.win_rate or 0.0)))
            boot = boot_opts[0] if boot_opts else None

        spells: list[str] = []
        for sp in sorted(
            build.get("summonerSpells") or [],
            key=lambda x: (-(self._as_float(x.get("pickRate")) or 0.0)),
        )[:1]:
            for sid in sp.get("summonerSpellIds") or []:
                try:
                    nm = self.spells_by_id.get(int(sid))
                except (TypeError, ValueError):
                    nm = None
                if nm and nm not in spells:
                    spells.append(nm)
        skill_text = ""
        orders = build.get("skillOrders") or build.get("skillOrder") or []
        if orders:
            best_order = sorted(orders, key=lambda x: (-(self._as_float(x.get("pickRate")) or 0.0)))[0]
            keys = best_order.get("skillKeys") or best_order.get("skillOrder") or []
            clean_keys = [str(k) for k in keys if str(k) in {"Q", "W", "E", "R"}]
            counts = {k: clean_keys.count(k) for k in "QWE"}
            # 18 级样例里三个基础技能最终都可能是 5 级（另有 3 级大招），
            # 所以「主/副」应看谁最先升到 5 级，而不是看最终点数。
            reach5 = {}
            for k in "QWE":
                pos = [i for i, sk in enumerate(clean_keys) if sk == k]
                reach5[k] = pos[4] if len(pos) >= 5 else 999 + (5 - len(pos)) * 10
            ranked = sorted("QWE", key=lambda k: reach5[k])
            if counts[ranked[0]] > 0:
                skill_text = f"主{ranked[0]}副{ranked[1]}"
        return BuildPlan(
            core=tuple(core),
            extensions=tuple(extensions),
            boots=boot,
            spells=tuple(spells),
            skill_text=skill_text,
            source_tier=TIER_LABEL.get(self._as_int(bundle.stats.get("tier")), ""),
        )

    def data_footer(self) -> str:
        return f"数据 aramgg {self.patch} / {self.data_version} · 统计仅供参考"
