from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
import cv2

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lol_assistant.live_client import GameInfo, LcuReader, match_local_player, parse_allgamedata  # noqa: E402
from lol_assistant.live_client import EnemyView  # noqa: E402
from lol_assistant.context import analyze_context  # noqa: E402
from lol_assistant.loadout import augment_tags, build_loadout, choose_style, infer_baseline_style  # noqa: E402
from lol_assistant.meta import DATA_DIR, MetaRepository, clean_rich_text, short_effect  # noqa: E402
from lol_assistant.reroll import assess_reroll  # noqa: E402
from lol_assistant.state import SharedState  # noqa: E402
from lol_assistant.window_settings import (  # noqa: E402
    clamp_position,
    fit_window_position,
    load_position,
    save_position,
)
from lol_assistant.tencent_source import (  # noqa: E402
    TencentLogTail,
    decode_log_line,
    derive_log_key,
    is_tencent_region,
    parse_lcu_auth_text,
)
from lol_assistant.selection_auto import detect_animation_index, detect_hover_without_baseline, select_window_hover, slots_for_offer  # noqa: E402


class MetaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)

    def test_dataset_complete(self):
        self.assertEqual(self.meta.patch, "16.24")
        self.assertEqual(len(self.meta.augments_payload["data"]), 235)
        self.assertEqual(len(self.meta._champions_meta), 173)
        for c in self.meta._champions_meta:
            cid = c["id"]
            self.assertTrue((DATA_DIR / "champions" / f"{cid}.json").exists(), cid)
            self.assertIsNotNone(self.meta.build_plan(cid), cid)

    def test_champion_identifiers(self):
        cases = {
            17: 17,
            "17": 17,
            "Teemo": 17,
            "提莫": 17,
            "game_character_displayname_Teemo": 17,
            "MonkeyKing": 62,
            "RenataGlasc": 888,
            "FiddleSticks": 9,
            "Character_Aatrox_Name": 266,
            "努努和威朗普": 20,
            "伤害功能": None,
            "": None,
            None: None,
        }
        for token, expected in cases.items():
            self.assertEqual(self.meta.resolve_champion(token), expected, token)

    def test_teemo_real_stats_and_ranking(self):
        top = self.meta.top_augments(17, 5)
        self.assertEqual([a.name for a in top[:4]], ["缩小引擎", "循环往复", "虚幻武器", "大法师"])
        ranked = self.meta.rank_offer_for_champion(17, ["虚幻武器", "大法师", "缩小引擎"])
        self.assertEqual([a.name for a in ranked], ["缩小引擎", "虚幻武器", "大法师"])
        self.assertEqual([a.rank for a in ranked], [1, 3, 4])
        self.assertAlmostEqual(ranked[1].win_rate, 0.6082, places=4)
        self.assertTrue(all(a.description and "<" not in a.description for a in top))
        self.assertTrue(all(a.description for a in ranked))

    def test_global_fallback_is_explicit(self):
        known_unknown_hero = self.meta.rank_offer_for_champion(None, ["虚幻武器", "缩小引擎"])
        self.assertEqual(len(known_unknown_hero), 2)
        self.assertTrue(all("全服" in a.confidence_note for a in known_unknown_hero))

    def test_unknown_augment_ignored(self):
        self.assertEqual(self.meta.rank_offer_for_champion(17, ["不存在的海克斯"]), [])
        self.assertEqual(self.meta.rank_offer_for_champion(17, ["心灵净化"]), [])

    def test_teemo_build_plan(self):
        plan = self.meta.build_plan(17)
        self.assertIsNotNone(plan)
        self.assertEqual([x.name for x in plan.core], ["残疫", "兰德里的折磨", "黯炎火炬"])
        self.assertGreaterEqual(len(plan.extensions), 3)
        self.assertEqual(plan.boots.name, "法师之靴")
        self.assertEqual(plan.spells, ("闪现", "引燃"))
        self.assertEqual(plan.skill_text, "主Q副E")

    def test_ocr_name_normalization(self):
        self.assertEqual(self.meta.match_augment_text("【虚幻武器】")[0], 1029)
        self.assertEqual(self.meta.match_augment_text("暴击律动")[0], 1328)
        self.assertEqual(self.meta.match_augment_text("小蜜蜂!!!")[0], 3086)
        self.assertEqual(self.meta.match_augment_text("质变:棱彩阶")[0], 1238)
        self.assertIsNone(self.meta.match_augment_text("伤害功能")[0])
        self.assertIsNone(self.meta.match_augment_text("伤害")[0])
        # 一个字的 OCR 误读仍能通过长度相近的模糊匹配回到已知名称。
        matched, score = self.meta.match_augment_text("虚幻武嚣")
        self.assertEqual(matched, 1029)
        self.assertGreaterEqual(score, 0.78)

    def test_clean_rich_text(self):
        raw = "获得<attention>25%暴击</attention>。<br><br><rules>最多叠加3次。</rules>"
        self.assertEqual(clean_rich_text(raw), "获得25%暴击。\n最多叠加3次。")
        self.assertTrue(short_effect(raw).startswith("获得25%暴击"))


class LiveParsingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)

    def test_local_player_identified_not_first_player(self):
        players = [
            {"championName": "Ahri", "summonerName": "Other"},
            {"championName": "Tristana", "summonerName": "Me", "rawChampionName": "game_character_displayname_Tristana"},
        ]
        active = {"summonerName": "Me"}
        self.assertIs(match_local_player(players, active), players[1])
        flagged = [{**players[0], "isLocalPlayer": False}, {**players[1], "isLocalPlayer": True}]
        self.assertIs(match_local_player(flagged, {}), flagged[1])

    def test_parse_allgamedata(self):
        data = {
            "gameData": {"gameTime": 62.5, "gameMode": "ARAM"},
            "activePlayer": {"summonerName": "Me"},
            "allPlayers": [
                {"championName": "阿狸", "summonerName": "Other", "rawChampionName": "game_character_displayname_Ahri"},
                {"championName": "提莫", "summonerName": "Me", "rawChampionName": "game_character_displayname_Teemo"},
            ],
        }
        info, token = parse_allgamedata(self.meta, data)
        self.assertTrue(info.in_game)
        self.assertEqual(info.champion_id, 17)
        self.assertEqual(info.game_time, 62.5)
        self.assertEqual(info.source, "live")
        self.assertEqual(token, "game_character_displayname_Teemo")
        self.assertIsNone(parse_allgamedata(self.meta, None)[0])

    def test_state_clears_offer_between_games(self):
        st = SharedState()
        st.update_game(GameInfo(in_game=True, champion_id=17, phase="in_game"))
        from lol_assistant.state import OfferInfo
        import time
        st.set_offer(OfferInfo(("虚幻武器",), (1029,), (0.99,), time.time(), 100, 1))
        self.assertIsNotNone(st.offer())
        st.update_game(GameInfo())
        self.assertIsNone(st.offer())

    def test_parse_enemy_champions_and_items(self):
        data = {
            "gameData": {"gameTime": 301.0, "gameMode": "ARAM"},
            "activePlayer": {"summonerName": "Me"},
            "allPlayers": [
                {"championName": "提莫", "summonerName": "Me", "team": "ORDER",
                 "items": [{"itemID": 6655, "count": 1}, {"itemID": 3047, "count": 1}, {"itemID": 999999, "count": 1}]},
                {"championName": "拉克丝", "summonerName": "Ally", "team": "ORDER", "items": [{"itemID": 6655, "count": 1}]},
                {"championName": "蒙多医生", "summonerName": "E1", "team": "CHAOS",
                 "items": [{"itemID": 3083, "count": 1}, {"itemID": 3065, "count": 1}, {"itemID": 0, "count": 0}]},
                {"championName": "金克丝", "summonerName": "E2", "team": "CHAOS", "items": [{"itemID": 3031, "count": 1}]},
                {"championName": "索拉卡", "summonerName": "E3", "team": "CHAOS", "items": []},
                {"championName": "劫", "summonerName": "E4", "team": "CHAOS", "items": []},
                {"championName": "萨勒芬妮", "summonerName": "E5", "team": "CHAOS", "items": [{"itemID": 6655, "count": 1}]},
            ],
        }
        info, _ = parse_allgamedata(self.meta, data)
        self.assertEqual(info.champion_id, 17)
        self.assertEqual(info.own_item_ids, (6655, 3047))
        self.assertEqual(len(info.enemies), 5)
        names = [e.name for e in info.enemies]
        self.assertEqual(names, ["蒙多医生", "金克丝", "索拉卡", "劫", "萨勒芬妮"])
        self.assertEqual(info.enemies[0].item_ids, (3083, 3065))
        self.assertTrue(all(e.champion_id is not None for e in info.enemies))
        # 身份信息不保存在 EnemyView 中
        self.assertFalse(hasattr(info.enemies[0], "summoner_name"))

    def test_enemy_item_changes_bump_revision(self):
        st = SharedState()
        from lol_assistant.live_client import EnemyView
        base_enemy = EnemyView(champion_id=222, name="金克丝", alias="Jinx", roles=("marksman",), item_ids=())
        st.update_game(GameInfo(in_game=True, champion_id=17, phase="in_game", enemies=(base_enemy,)))
        r1 = st.revision()
        st.update_game(GameInfo(in_game=True, champion_id=17, phase="in_game", enemies=(base_enemy,)))
        self.assertEqual(st.revision(), r1)
        upgraded = EnemyView(champion_id=222, name="金克丝", alias="Jinx", roles=("marksman",), item_ids=(3031,))
        st.update_game(GameInfo(in_game=True, champion_id=17, phase="in_game", enemies=(upgraded,)))
        self.assertGreater(st.revision(), r1)


class ContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)

    def _enemy(self, alias, items=()):
        b = self.meta.champion(alias)
        self.assertIsNotNone(b, alias)
        return EnemyView(champion_id=b.id, name=b.name, alias=b.alias, roles=tuple(b.roles), item_ids=tuple(items))

    def _demo_enemies(self):
        return (
            self._enemy("DrMundo", (3083, 3065)),
            self._enemy("Soraka"),
            self._enemy("Jinx", (3031, 3085)),
            self._enemy("Zed"),
            self._enemy("Seraphine", (6655,)),
        )

    def test_teemo_context_counters(self):
        advice = analyze_context(self.meta, self.meta.champion(17), self._demo_enemies())
        self.assertIsNotNone(advice)
        self.assertEqual(advice.enemy_count, 5)
        self.assertEqual(advice.physical_count, 3)
        self.assertEqual(advice.magic_count, 2)
        self.assertEqual(advice.healing_count, 3)
        self.assertEqual(advice.shield_count, 1)
        self.assertGreaterEqual(advice.auto_count, 1)
        self.assertIn("回复/吸血", " ".join(advice.threat_lines))
        self.assertIn("暴击成型", " ".join(advice.threat_lines))
        names = [c.name for c in advice.counter_items]
        self.assertEqual(names, ["莫雷洛秘典", "中娅沙漏", "女妖面纱"])
        self.assertEqual(advice.counter_items[0].early, "可先出湮灭宝珠")
        # 提莫本局走法系核心，不能推荐物理专属的巨蛇之牙。
        self.assertNotIn("巨蛇之牙", names)
        self.assertTrue(any("护盾" in n for n in advice.notes))

    def test_tank_and_marksman_items_differ(self):
        enemies = self._demo_enemies()
        tank = analyze_context(self.meta, self.meta.champion("DrMundo"), enemies)
        tank_names = [c.name for c in tank.counter_items]
        self.assertIn("荆棘之甲", tank_names)
        self.assertIn("兰顿之兆", tank_names)
        self.assertIn("自然之力", tank_names)
        jinx = analyze_context(self.meta, self.meta.champion("Jinx"), enemies)
        jinx_names = [c.name for c in jinx.counter_items]
        self.assertIn("凡性的提醒", jinx_names)
        self.assertIn("巨蛇之牙", jinx_names)
        self.assertIn("玛莫提乌斯之噬", jinx_names)

    def test_context_validation_and_empty(self):
        self.assertIsNone(analyze_context(self.meta, self.meta.champion(17), ()))
        adv = analyze_context(self.meta, None, (self._enemy("Soraka"), self._enemy("Jinx")))
        self.assertIsNotNone(adv)
        self.assertEqual(adv.counter_items, ())
        for key, (iid, early) in __import__("lol_assistant.context", fromlist=["COUNTER_ITEMS"]).COUNTER_ITEMS.items():
            self.assertIn(iid, self.meta.items_by_id, key)
            self.assertTrue(self.meta.items_by_id[iid].get("inStore"), key)


class RerollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)
        cls.teemo = cls.meta.top_augments(17, limit=200)

    def test_all_bad_recommends_reroll(self):
        picks = [self.teemo[-1], self.teemo[-8], self.teemo[-15]]
        ranked = self.meta.rank_offer_for_champion(17, [a.name for a in picks])
        adv = assess_reroll("提莫", ranked, 3)
        self.assertTrue(adv.is_reroll)
        self.assertTrue(adv.should_reroll)
        self.assertIn("建议刷新", adv.headline)
        self.assertIn("没有次数", adv.detail)
        self.assertEqual(adv.detail.count("如果还有刷新机会"), 1)

    def test_top_option_keeps(self):
        picks = [self.teemo[0], self.teemo[-2], self.teemo[-3]]
        ranked = self.meta.rank_offer_for_champion(17, [a.name for a in picks])
        adv = assess_reroll("提莫", ranked, 3)
        self.assertEqual(adv.verdict, "keep")
        self.assertFalse(adv.should_reroll)

    def test_mid_option_is_acceptable(self):
        mid = next(a for a in self.teemo if a.rank_percent is not None and 0.15 < a.rank_percent <= 0.40)
        picks = [mid, self.teemo[-2], self.teemo[-3]]
        ranked = self.meta.rank_offer_for_champion(17, [a.name for a in picks])
        adv = assess_reroll("提莫", ranked, 3)
        self.assertEqual(adv.verdict, "acceptable")
        self.assertFalse(adv.should_reroll)

    def test_incomplete_or_missing_rank_abstains(self):
        picks = [self.teemo[-1], self.teemo[-8], self.teemo[-15], self.teemo[-20]]
        ranked = self.meta.rank_offer_for_champion(17, [a.name for a in picks])
        self.assertEqual(assess_reroll("提莫", ranked[:2], 2).verdict, "unknown")
        self.assertEqual(assess_reroll("", ranked, 3).verdict, "unknown")
        from dataclasses import replace
        unknown = [replace(ranked[0], rank=None, total=None), ranked[1], ranked[2]]
        self.assertEqual(assess_reroll("提莫", unknown, 3).verdict, "unknown")


class WindowSettingsTests(unittest.TestCase):
    def test_save_then_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config" / "window.json"
            self.assertIsNone(load_position(path))
            self.assertTrue(save_position(2584, 96, path))
            self.assertEqual(load_position(path), (2584, 96))
            # 再次拖动写入新坐标，后续读取必须得到最新位置。
            self.assertTrue(save_position(2072, 240, path))
            self.assertEqual(load_position(path), (2072, 240))

    def test_invalid_or_corrupt_settings_ignored(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "window.json"
            for raw in ("{broken", "[]", '{"x": true, "y": 96}', '{"x": 1}', '{"x": 1e99, "y": 96}'):
                path.write_text(raw, encoding="utf-8")
                self.assertIsNone(load_position(path), raw)
            path.write_text(json.dumps({"x": 2584, "y": 96}), encoding="utf-8")
            self.assertEqual(load_position(path), (2584, 96))

    def test_clamp_keeps_title_bar_reachable(self):
        bounds = (0, 0, 2560, 1440)
        self.assertEqual(clamp_position(-5000, -50, bounds), (-344, 0))
        self.assertEqual(clamp_position(9000, 9000, bounds), (2440, 1392))
        self.assertEqual(clamp_position(2584, 120, (2560, 0, 2560, 1440)), (2584, 120))
        # 副屏被拔掉后，恢复坐标会被收回到仍可见的主屏范围内。
        self.assertEqual(clamp_position(2584, 120, bounds), (2440, 120))
        # 1266px 高的卡牌建议窗放在 y=184 会超出1440；显示时上移到刚好可见，但不改保存落点。
        self.assertEqual(fit_window_position(2584, 184, 1266, (2560, 0, 2560, 1440)), (2584, 173))
        self.assertEqual(fit_window_position(24, 300, 700, bounds), (24, 300))


class LoadoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)

    def _enemy(self, alias, items=()):
        b = self.meta.champion(alias)
        return EnemyView(champion_id=b.id, name=b.name, alias=b.alias, roles=tuple(b.roles), item_ids=tuple(items))

    def _enemies(self):
        return (
            self._enemy("DrMundo", (3083, 3065)),
            self._enemy("Soraka"),
            self._enemy("Jinx", (3031, 3085)),
            self._enemy("Zed"),
            self._enemy("Seraphine", (6655,)),
        )

    def _id(self, name):
        from lol_assistant.meta import _norm_key
        return self.meta.augments_by_norm[_norm_key(name)]

    def test_real_match_aatrox_alias_and_tags(self):
        self.assertEqual(self.meta.resolve_champion("Character_Aatrox_Name"), 266)
        expected = {
            "超凡邪恶": {"ap"},
            "大法师": {"ap"},
            "双刀流": {"on_hit", "attack_speed"},
            "秘术冲拳": {"on_hit"},
            "急救用具": {"enchanter"},
        }
        for name, tags in expected.items():
            self.assertEqual(set(augment_tags(self.meta, self._id(name))), tags, name)
        self.assertIn("tank", augment_tags(self.meta, self._id("泰坦的坚决")))
        self.assertNotIn("tank", augment_tags(self.meta, self._id("穿针引线")))
        self.assertIn("crit", augment_tags(self.meta, self._id("珠光护手")))
        self.assertEqual(augment_tags(self.meta, self._id("闪现向前")), frozenset())
        self.assertEqual(set(augment_tags(self.meta, self._id("升级：风暴狂涌"))), {"ap"})
        self.assertEqual(set(augment_tags(self.meta, self._id("升级：无尽之刃"))), {"ad", "crit"})
        self.assertEqual(augment_tags(self.meta, self._id("命运之武器")), frozenset())

    def test_teemo_baseline_becomes_one_six_item_plan(self):
        out = build_loadout(self.meta, self.meta.champion(17), (), self._enemies())
        self.assertEqual(out.style, "ap")
        self.assertFalse(out.adjusted)
        self.assertEqual(out.evidence_text, "")
        names = [x.name for x in out.items]
        self.assertEqual(len(names), 6)
        self.assertEqual(len(set(x.id for x in out.items)), 6)
        self.assertEqual(names[:4], ["残疫", "兰德里的折磨", "黯炎火炬", "法师之靴"])
        self.assertEqual(names[4:], ["莫雷洛秘典", "中娅沙漏"])
        self.assertEqual([x.source for x in out.items], ["核心", "核心", "核心", "鞋子", "针对", "针对"])
        self.assertTrue(any(a.name == "女妖面纱" and a.source == "针对" for a in out.alternatives))
        self.assertTrue(any(a.source == "补装" for a in out.alternatives))
        self.assertEqual(out.items[4].tag, "回复")
        self.assertEqual(out.items[5].tag, "物理")
        self.assertTrue(out.items[4].early.startswith("可先出"))

    def test_all_champions_produce_valid_unique_six(self):
        for c in self.meta._champions_meta:
            out = build_loadout(self.meta, self.meta.champion(c["id"]), (), self._enemies())
            self.assertEqual(len(out.items), 6, c["name"])
            self.assertEqual(len({x.id for x in out.items}), 6, c["name"])
            self.assertTrue(all(x.id in self.meta.items_by_id for x in out.items), c["name"])

    def test_augments_can_shift_route_and_counter_items(self):
        fizz = self.meta.champion("Fizz")
        self.assertEqual(infer_baseline_style(self.meta, fizz, self.meta.build_plan(fizz.id)), "ap")
        neutral = build_loadout(self.meta, fizz, (self._id("闪现向前"),), self._enemies())
        self.assertEqual(neutral.style, "ap")
        self.assertFalse(neutral.adjusted)
        self.assertEqual(neutral.evidence_text, "")
        # 双刀流 + 秘术冲拳 -> 攻击特效/攻速路线，采用 Vayne 模板并改用 AD 的针对装。
        onhit = build_loadout(self.meta, fizz, (self._id("双刀流"), self._id("秘术冲拳")), self._enemies())
        self.assertEqual(onhit.style, "on_hit")
        self.assertTrue(onhit.adjusted)
        self.assertIn("攻击特效", onhit.evidence_text)
        self.assertEqual(onhit.baseline_style, "ap")
        names = [x.name for x in onhit.items]
        self.assertIn("鬼索的狂暴之刃", names)
        self.assertIn("巨蛇之牙", names)
        self.assertIn("凡性的提醒", names)
        self.assertNotIn("莫雷洛秘典", names)
        self.assertTrue(any("规则迁移" in n for n in onhit.notes))
        # 射手拿到两个法系标签 -> 从物理暴击切到法系模板，针对装也变成中娅/莫雷洛。
        jinx = self.meta.champion("Jinx")
        self.assertEqual(infer_baseline_style(self.meta, jinx, self.meta.build_plan(jinx.id)), "ad_crit")
        ap = build_loadout(self.meta, jinx, (self._id("大法师"), self._id("超凡邪恶")), self._enemies())
        self.assertEqual(ap.style, "ap")
        self.assertTrue(ap.adjusted)
        anames = [x.name for x in ap.items]
        self.assertIn("莫雷洛秘典", anames)
        self.assertIn("中娅沙漏", anames)
        self.assertIn("灭世者的死亡之帽", anames)

    def test_selected_state_records_and_clears_on_game_end(self):
        st = SharedState()
        st.update_game(GameInfo(in_game=True, champion_id=105, phase="in_game"))
        self.assertTrue(st.select_augment(1390))
        self.assertFalse(st.select_augment(1390))
        self.assertTrue(st.select_augment(1225))
        self.assertEqual(st.snapshot()[5], (1390, 1225))
        self.assertTrue(st.remove_selected(1390))
        self.assertEqual(st.snapshot()[5], (1225,))
        st.update_game(GameInfo(in_game=False, phase="idle"))
        self.assertEqual(st.snapshot()[5], ())
        self.assertFalse(st.select_augment(1390))
        st.update_game(GameInfo(in_game=True, champion_id=105, phase="in_game"))
        offer = __import__("lol_assistant.state", fromlist=["OfferInfo"]).OfferInfo(("超凡邪恶",), (1390,), (1.0,), 0, 1, 1)
        st.set_offer(offer)
        st.set_offer(None)
        self.assertEqual(st.snapshot()[6], offer)
        st.update_game(GameInfo(in_game=False, phase="idle"))
        self.assertIsNone(st.snapshot()[6])

    def test_item_specific_upgrade_augments_raise_priority(self):
        teemo = self.meta.champion("Teemo")
        # 升级：风暴狂涌点名风暴狂涌：即使它不在提莫默认前四补装里，也要进六件，
        # 并排在通用针对装之前；只剩一格时莫雷洛仍能进入，中娅/女妖退到备选。
        storm = build_loadout(self.meta, teemo, (self._id("升级：风暴狂涌"),), self._enemies())
        self.assertEqual(storm.style, "ap")
        storm_item = next(x for x in storm.items if x.name == "风暴狂涌")
        self.assertEqual(storm_item.source, "联动")
        self.assertEqual(storm_item.tag, "海克斯")
        self.assertTrue(any("升级：风暴狂涌 → 风暴狂涌" in s for s in storm.synergy_lines))
        self.assertIn("莫雷洛秘典", [x.name for x in storm.items])
        self.assertEqual([x.source for x in storm.items].count("联动"), 1)
        self.assertIn("中娅沙漏", [a.name for a in storm.alternatives])
        self.assertEqual(len({x.id for x in storm.items}), 6)
        # 沃格勒特任务：死亡帽和中娅都是高优先联动成装，占掉两格，通用重伤装只能备选。
        hat = build_loadout(self.meta, teemo, (self._id("沃格勒特的巫师帽"),), self._enemies())
        self.assertIn("灭世者的死亡之帽", [x.name for x in hat.items])
        self.assertIn("中娅沙漏", [x.name for x in hat.items])
        self.assertEqual([x.source for x in hat.items].count("联动"), 2)
        self.assertIn("莫雷洛秘典", [a.name for a in hat.alternatives])
        # 升级：耀光针对的是全部咒刃成装，按法系路线只点名巫妖之祸，不把散件或所有咒刃都塞进去。
        sheen = build_loadout(self.meta, teemo, (self._id("升级：耀光"),), self._enemies())
        self.assertIn("巫妖之祸", [x.name for x in sheen.items])
        self.assertNotIn("耀光", [x.name for x in sheen.items])
        self.assertTrue(any("咒刃成装" in s for s in sheen.synergy_lines))
        self.assertEqual(len({x.id for x in sheen.items}), 6)
        # 升级无尽之刃对金克丝已是核心首件：不重复占格，只把联动标明并加优先提示。
        jinx = self.meta.champion("Jinx")
        ie = build_loadout(self.meta, jinx, (self._id("升级：无尽之刃"),), self._enemies())
        self.assertEqual([x.name for x in ie.items].count("无尽之刃"), 1)
        self.assertTrue(ie.synergy_lines)
        self.assertTrue(any("无尽之刃" in n and "已在核心" in n for n in ie.notes))
        # 命运之武器：AP 提莫在演示阵容下综合判断为风暴狂涌，而不是机械照搬核心首件残疫。
        fate = build_loadout(self.meta, teemo, (self._id("命运之武器"),), self._enemies())
        self.assertIsNotNone(fate.fate)
        self.assertEqual(fate.fate.name, "风暴狂涌")
        self.assertFalse(fate.fate.already_owned)
        self.assertEqual(fate.items[0].source, "命运")
        self.assertEqual(fate.items[0].name, "风暴狂涌")
        self.assertIn("首件成装", fate.synergy_lines[0])
        self.assertTrue(any(x.name == "残疫" for x in fate.items))
        self.assertEqual(len(fate.items), 6)
        # 终极九头蛇任务需三件九头蛇：联动优先占满最后三格，鞋子让位并提示。
        aatrox = self.meta.champion("Aatrox")
        hydra = build_loadout(self.meta, aatrox, (self._id("终极九头蛇"),), self._enemies())
        self.assertEqual([x.source for x in hydra.items].count("联动"), 3)
        self.assertFalse(any(x.source == "鞋子" for x in hydra.items))
        self.assertTrue(any("未列鞋子" in n for n in hydra.notes))
        self.assertEqual(len({x.id for x in hydra.items}), 6)

    def test_purchases_override_route_for_maokai_heartsteel(self):
        maokai = self.meta.champion("Maokai")
        picked = (self._id("装甲冲击"), self._id("重量级打击手"), self._id("拯救"))
        lone = build_loadout(self.meta, maokai, picked, self._enemies(), own_item_ids=(1028,))
        self.assertEqual(lone.style, "ap")
        self.assertEqual(lone.purchase_signals, ())
        parts = build_loadout(self.meta, maokai, picked, self._enemies(), own_item_ids=(1011, 3801, 1028))
        self.assertEqual(parts.style, "tank")
        self.assertTrue(parts.adjusted)
        self.assertTrue(any("已购装备" in n for n in parts.notes))
        self.assertTrue(any("心之钢" in n or "狂徒" in n for n in parts.purchase_signals))
        names = [x.name for x in parts.items]
        self.assertIn("心之钢", names)
        self.assertIn("狂徒铠甲", names)
        self.assertNotIn("兰德里的折磨", names)
        self.assertNotIn("黯炎火炬", names)
        complete = build_loadout(self.meta, maokai, picked, self._enemies(), own_item_ids=(3084,))
        self.assertEqual(complete.style, "tank")
        owned = [x for x in complete.items if x.name == "心之钢"]
        self.assertEqual(len(owned), 1)
        self.assertEqual(owned[0].source, "已有")
        self.assertIn("无终恨意", [x.name for x in complete.items])
        self.assertNotIn("兰德里的折磨", [x.name for x in complete.items])


class TencentAutoSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = MetaRepository(DATA_DIR)

    def _enemy(self, alias, items=()):
        b = self.meta.champion(alias)
        return EnemyView(champion_id=b.id, name=b.name, alias=b.alias, roles=tuple(b.roles), item_ids=tuple(items))

    def _enemies(self):
        return (
            self._enemy("DrMundo", (3083, 3065)), self._enemy("Soraka"),
            self._enemy("Jinx", (3031, 3085)), self._enemy("Zed"), self._enemy("Seraphine", (6655,)),
        )

    def _id(self, name):
        from lol_assistant.meta import _norm_key
        return self.meta.augments_by_norm[_norm_key(name)]

    def test_auth_text_parsing(self):
        sample = (
            "LeagueClientUx --app-port=58326 --remoting-auth-token=abc_DEF-12345678 --app-protocol=https\n"
        )
        a = parse_lcu_auth_text(sample)
        self.assertIsNotNone(a)
        self.assertEqual((a.port, a.token), (58326, "abc_DEF-12345678"))
        b = parse_lcu_auth_text("x https://riot:tok_en-123456@127.0.0.1:40017 y")
        self.assertEqual((b.port, b.token), (40017, "tok_en-123456"))
        self.assertIsNone(parse_lcu_auth_text("nothing here"))
        self.assertIn("abc_DEF-12345678", repr(sample))
        self.assertNotIn("abc_DEF-12345678", repr(a))  # token 不进入 repr/日志
        self.assertTrue(is_tencent_region("TENCENT"))
        self.assertTrue(is_tencent_region("CN"))
        self.assertFalse(is_tencent_region("NA"))

    def _encrypted_line(self, key, cmd, params, form="game"):
        import json
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad
        payload = ("game-log-> " + json.dumps({"form": form, "dwSubCmd": cmd, "params": params},
                                               ensure_ascii=False, separators=(",", ":"))).encode("utf-8")
        ct = AES.new(key, AES.MODE_CBC, iv=key).encrypt(pad(payload, AES.block_size))
        return "2026-12-17 23:06:50.123 [info] " + ct.hex()

    def test_decode_only_augment_game_events(self):
        key = derive_log_key("synthetic-puuid-for-test")
        self.assertEqual(len(key), 16)
        line = self._encrypted_line(key, 693, {"astAugments": [
            {"szAugmentName": "ARAM_A"}, {"szAugmentName": "ARAM_B"}, {"szAugmentName": "ARAM_C"}, {"szAugmentName": ""},
        ]})
        ev = decode_log_line(line, key)
        self.assertEqual(ev.kind, "candidates")
        self.assertEqual(ev.keys, ("ARAM_A", "ARAM_B", "ARAM_C", ""))
        ev = decode_log_line(self._encrypted_line(key, 694, {"dwAugmentIndex": 1}), key)
        self.assertEqual((ev.kind, ev.index), ("selected", 1))
        ev = decode_log_line(self._encrypted_line(key, 696, {"astPlayerHextechAugmentSelectionList": []}), key)
        self.assertEqual(ev.kind, "owned")
        # 非 game 表单、非海克斯指令、错误密钥都不能当作选择事件。
        self.assertIsNone(decode_log_line(self._encrypted_line(key, 694, {"dwAugmentIndex": 1}, form="lcu"), key))
        self.assertIsNone(decode_log_line(self._encrypted_line(key, 637, {}), key))
        self.assertIsNone(decode_log_line(self._encrypted_line(key, 694, {"dwAugmentIndex": 1}), derive_log_key("other")))
        self.assertIsNone(decode_log_line("not a log line", key))

    def test_tail_reads_appended_and_handles_truncation(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "main.log"
            p.write_bytes(b"old line\n")
            tail = TencentLogTail(p)
            tail.seek_end()
            self.assertEqual(tail.read_new(), ([], False))
            with p.open("ab") as f:
                f.write(b"new one\nnew two\npartial")
            lines, reset = tail.read_new()
            self.assertEqual(lines, ["new one", "new two"])
            self.assertFalse(reset)
            with p.open("ab") as f:
                f.write(b" completes\n")
            lines, reset = tail.read_new()
            self.assertEqual(lines, ["partial completes"])
            p.write_bytes(b"replaced\n")
            lines, reset = tail.read_new()
            self.assertTrue(reset)
            self.assertEqual(lines, ["replaced"])

    def test_auto_select_replaces_same_round_manual_guess(self):
        st = SharedState()
        st.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game"))
        from lol_assistant.state import OfferInfo
        off = OfferInfo(("甲", "乙", "丙"), (11, 22, 33), (1.0, 1.0, 1.0), 0, 1, 3)
        st.set_offer(off)
        st.select_augment(99)   # 上一轮已选
        st.select_augment(22)   # 本轮误点/试探
        self.assertTrue(st.auto_select_augment(11))  # 日志 694 说本地选了第0张
        self.assertEqual(st.snapshot()[5], (99, 11))
        self.assertFalse(st.auto_select_augment(11))  # 同一结果重复到达不重复记录
        st.set_auto_status("自动识别：腾讯日志已连接")
        self.assertEqual(st.snapshot()[7], "自动识别：腾讯日志已连接")
        st.update_game(GameInfo(in_game=False, phase="idle"))
        self.assertEqual(st.snapshot()[5], ())
        self.assertEqual(st.snapshot()[7], "待机")

    def test_history_backfill_and_recent_restart_recovery(self):
        import json
        import os
        from lol_assistant.state import OfferInfo
        st = SharedState()
        st.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game"))
        first = OfferInfo(("甲", "乙", "丙"), (11, 12, 13), (1.0, 1.0, 1.0), 0, 1, 3)
        first_reroll = OfferInfo(("甲", "壬", "丙"), (11, 19, 13), (1.0, 1.0, 1.0), 0, 1, 3)
        second = OfferInfo(("丁", "戊", "己"), (21, 22, 23), (1.0, 1.0, 1.0), 0, 1, 3)
        st.set_offer(first)
        st.set_offer(first_reroll)
        self.assertEqual(tuple(o.ids for o in st.snapshot()[8]), ((11, 19, 13),))
        st.set_offer(None)
        st.set_offer(second)
        self.assertEqual(tuple(o.ids for o in st.snapshot()[8]), ((11, 19, 13), (21, 22, 23)))
        self.assertTrue(st.select_augment(22))
        self.assertTrue(st.select_augment(11))  # 补记更早一轮，应按实际轮次排在前面
        self.assertEqual(st.snapshot()[5], (11, 22))
        with tempfile.TemporaryDirectory() as td:
            rf = Path(td) / "runtime.json"
            st.runtime_file = rf
            st.set_offer(None)
            data = json.loads(rf.read_text(encoding="utf-8"))
            data["in_game"] = True
            rf.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.utime(rf, None)
            restored = SharedState(runtime_file=rf)
            self.assertEqual(restored.snapshot()[5], (11, 22))
            self.assertEqual(len(restored.snapshot()[8]), 2)
            restored.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game"))
            self.assertEqual(restored.snapshot()[5], (11, 22))
            restored.update_game(GameInfo(in_game=False, phase="idle"))
            self.assertEqual(restored.snapshot()[5], ())
            self.assertEqual(restored.snapshot()[8], ())

    def test_game_id_restore_validation_and_lcu_parse(self):
        import json
        import os
        from lol_assistant.state import OfferInfo
        with tempfile.TemporaryDirectory() as td:
            rf = Path(td) / "runtime.json"
            st = SharedState()
            st.runtime_file = rf
            st.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game", source="live", game_id=123456789))
            off = OfferInfo(("甲", "乙", "丙"), (11, 12, 13), (1.0, 1.0, 1.0), 0, 1, 3)
            st.set_offer(off)
            st.select_augment(12)
            old = 1_600_000_000
            os.utime(rf, (old, old))  # 远超120秒；有gameId时仍应按ID判断而不是看时间。
            restored = SharedState(runtime_file=rf)
            self.assertEqual(restored.snapshot()[5], (12,))
            self.assertEqual(restored.game().game_id, 123456789)
            # ID尚未从LCU拿到：暂存不丢；之后相等则接受。
            restored.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game", source="live", game_id=None))
            self.assertEqual(restored.snapshot()[5], (12,))
            restored.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game", source="live", game_id=123456789))
            self.assertEqual(restored.snapshot()[5], (12,))
            # 同一进程里直接换成另一个gameId，即使没经过idle也必须清空，防止跨局污染。
            restored.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game", source="live", game_id=987654321))
            self.assertEqual(restored.snapshot()[5], ())
            self.assertEqual(restored.snapshot()[8], ())
            # 陈旧runtime若是另一场对局的ID，监听到当前ID不相等时清空。
            data = json.loads(rf.read_text(encoding="utf-8"))
            data.update(in_game=True, game_id=111111111, selected_augments=[12], offer_history=[off.as_dict()])
            stale = Path(td) / "stale.json"
            stale.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.utime(stale, (old, old))
            other = SharedState(runtime_file=stale)
            self.assertEqual(other.snapshot()[5], (12,))
            other.update_game(GameInfo(in_game=True, champion_id=57, phase="in_game", source="live", game_id=222222222))
            self.assertEqual(other.snapshot()[5], ())
        reader = LcuReader()
        reader.auth = ("riot", "test-only")
        reader.port = 1
        reader._last_discover = time.monotonic() + 100
        reader._get = lambda path, timeout=0.45: {"gameData": {"gameId": 123456789}}  # type: ignore[method-assign]
        self.assertEqual(reader.game_id(), 123456789)

    def test_selection_animation_detection_and_status_priority(self):
        # 正常三卡：亮度接近，不触发。
        self.assertIsNone(detect_animation_index([37.0, 38.0, 43.9], [37.0, 38.0, 44.0]))
        # 实局采样 A：点击“不祥契约”（右），右卡仍亮，另两张变暗。
        self.assertEqual(detect_animation_index([12.0, 14.6, 57.3], [37.0, 38.0, 44.0]), 2)
        # 实局采样 B：点击“钢化你心”（左），左卡金色亮起，其余变暗。
        self.assertEqual(detect_animation_index([185.0, 53.1, 39.6], [36.0, 30.0, 31.8]), 0)
        # 重启后首帧/鼠标已停在卡上：无需历史基线，单卡对比即可识别悬停卡位。
        self.assertEqual(detect_hover_without_baseline([15.0, 178.0, 20.0]), 1)
        self.assertIsNone(detect_hover_without_baseline([37.0, 38.0, 43.9]))
        # 真实错例回放：中卡确实高亮，之后左卡的弱亮度异常只比自己的基线高约2%。
        base = [78.7, 54.3, 50.5]
        self.assertIsNone(detect_hover_without_baseline([80.3, 38.2, 32.2], base))
        self.assertIsNone(detect_hover_without_baseline([75.6, 36.7, 33.7], base))
        # 同一轮真正悬停的中卡：比自身基线高4倍以上，仍必须识别为slot1。
        self.assertEqual(detect_hover_without_baseline([40.1, 154.1, 67.7], [29.4, 37.5, 33.3]), 1)
        self.assertEqual(detect_hover_without_baseline([49.9, 186.8, 86.2], [29.4, 37.5, 33.3]), 1)
        # 2026-12-19 新错例：点击时多卡一起泛光，右槽245 vs 中槽142，卡间仅1.71，
        # 但右槽相对自身基线6.3倍，仍是真正的最后高亮。
        self.assertEqual(detect_hover_without_baseline([52.4, 142.0, 245.1], [33.2, 37.6, 38.9]), 2)
        self.assertEqual(detect_hover_without_baseline([60.2, 99.8, 169.5], [33.2, 37.6, 39.0]), 2)
        # 候选展开时底部蓝按钮模板高分；同一画面裁出底部ROI并用完整客户区尺寸缩放，得分一致。
        probe = cv2.imread(str(Path(__file__).resolve().parents[1] / "logs" / "four-card-probe-1.jpg"))
        if probe is not None:
            from lol_assistant.selection_auto import BUTTON_TEMPLATE_PATH, minimized_button_score
            tpl = cv2.imread(str(BUTTON_TEMPLATE_PATH))
            self.assertGreater(minimized_button_score(probe, tpl), 0.90)
            hh, ww = probe.shape[:2]
            roi = probe[int(hh * 0.70):int(hh * 0.86), int(ww * 0.39):int(ww * 0.61)]
            self.assertAlmostEqual(minimized_button_score(roi, tpl, client_size=(ww, hh)),
                                   minimized_button_score(probe, tpl), places=6)
            # 自动识别分辨率；1080p/4K按同一16:9布局归一化，亮度和蓝按钮匹配保持稳定。
            from lol_assistant.resolution import detect_game_resolution
            from lol_assistant.selection_auto import CAPTURE_REGION, SLOTS, measure_card_brightness
            self.assertEqual(detect_game_resolution(1920, 1080).profile, "1080p Full HD")
            self.assertEqual(detect_game_resolution(3840, 2160).profile, "4K UHD")
            self.assertTrue(detect_game_resolution(3840, 2160).supported)
            self.assertFalse(detect_game_resolution(3440, 1440).supported)
            rx, ry, rw, rh = CAPTURE_REGION

            def captured(frame, fw, fh):
                return frame[int(fh * ry):int(fh * (ry + rh)), int(fw * rx):int(fw * (rx + rw))]

            reference = measure_card_brightness(captured(probe, ww, hh), SLOTS[:3])
            for target_w, target_h, interp in ((1920, 1080, cv2.INTER_AREA), (3840, 2160, cv2.INTER_CUBIC)):
                scaled = cv2.resize(probe, (target_w, target_h), interpolation=interp)
                values = measure_card_brightness(captured(scaled, target_w, target_h), SLOTS[:3])
                self.assertLess(max(abs(a - b) for a, b in zip(reference, values)), 1.5)
                self.assertGreater(minimized_button_score(scaled, tpl), 0.90)
        # 2026-12-19 新错例：点击中卡时中卡峰值248.6、自身基线6.47倍；之后右框升到168.4，
        # 可能是光效也可能是界面关闭后地图底色（无截图不能确定）。窗口应选峰值增益最高的中卡。
        events = [
            {"at": 9.811, "index": 2, "gain": 4.150, "peak_value": 156.9},
            {"at": 11.186, "index": 0, "gain": 4.409, "peak_value": 149.5},
            {"at": 12.311, "index": 1, "gain": 6.474, "peak_value": 248.6},
            {"at": 12.436, "index": 1, "gain": 5.051, "peak_value": 193.9},
            {"at": 12.561, "index": 1, "gain": 3.103, "peak_value": 119.2},
            {"at": 12.686, "index": 2, "gain": 3.318, "peak_value": 133.4},
            {"at": 13.842, "index": 2, "gain": 4.189, "peak_value": 168.4},
        ]
        chosen, basis = select_window_hover(events, 12.9, 14.068)
        self.assertEqual(basis, "button_window")
        self.assertEqual(chosen["index"], 1)
        self.assertAlmostEqual(chosen["gain"], 6.474)
        # 蓝方块计时偶发不可用时退回最近3.5秒，仍取峰值最高的中卡。
        chosen2, basis2 = select_window_hover(events, None, 14.9)
        self.assertEqual(basis2, "recent_fallback")
        self.assertEqual(chosen2["index"], 1)
        # 四卡：按OCR四个标题中心生成等宽、互不重叠的采样框，并支持第四个卡位。
        from lol_assistant.state import OfferInfo
        off4 = OfferInfo(("甲", "乙", "丙", "丁"), (1, 2, 3, 4), (1.0,) * 4, 0, 1, 4,
                         gx=(0.23, 0.41, 0.59, 0.77))
        four = slots_for_offer(off4)
        self.assertEqual(len(four), 4)
        self.assertEqual(len({round(x[0], 4) for x in four}), 4)
        self.assertTrue(all(0 < x[0] < 1 and x[0] + x[2] <= 1 for x in four))
        self.assertEqual(detect_hover_without_baseline([34.0, 33.0, 190.0, 36.0]), 2)
        self.assertEqual(detect_animation_index([35.0, 180.0, 40.0, 42.0], [34.0, 32.0, 35.0, 36.0]), 1)
        off4_bad = OfferInfo(("甲", "乙", "丙", "丁"), (1, 2, 3, 4), (1.0,) * 4, 0, 1, 4)
        self.assertIsNone(slots_for_offer(off4_bad))

        # 逐槽真实刷新：初始三张正确，随后右→中→左依次刷新，整套tuple每帧都不同。
        # 高置信度单槽变化必须及时发布，不能保留刷新前的旧名单。
        from lol_assistant.vision import SlotConsensus
        tracker = SlotConsensus()
        tracker.reset(OfferInfo(("夜狩", "虚幻武器", "贪欲束缚"), (1326, 1029, 2077), (0.8,) * 3, 0, 1, 3))
        refined = tracker.observe(("夜狩", "虚幻武器", "坦克引擎"), (1326, 1029, 1353), (0.99, 1.0, 1.0))
        self.assertIsNotNone(refined)
        self.assertEqual(refined[0], ("夜狩", "虚幻武器", "坦克引擎"))
        self.assertEqual(refined[1], (1326, 1029, 1353))
        refined = tracker.observe(("夜狩", "闪现向前", "坦克引擎"), (1326, 1116, 1353), (0.99, 1.0, 1.0))
        self.assertEqual(refined[1], (1326, 1116, 1353))
        refined = tracker.observe(("急速之追求", "闪现向前", "坦克引擎"), (2100, 1116, 1353), (1.0, 1.0, 1.0))
        self.assertEqual(refined[0], ("急速之追求", "闪现向前", "坦克引擎"))
        self.assertEqual(refined[1], (2100, 1116, 1353))
        # 低置信度的单次变化仍要等第二帧，避免把一次误读当刷新。
        low = SlotConsensus()
        low.reset(OfferInfo(("甲", "乙", "丙"), (1, 2, 3), (1.0,) * 3, 0, 1, 3))
        self.assertIsNone(low.observe(("甲", "乙", "辛"), (1, 2, 8), (1.0, 1.0, 0.6)))
        self.assertEqual(low.observe(("甲", "乙", "辛"), (1, 2, 8), (1.0, 1.0, 0.6))[1], (1, 2, 8))
        st = SharedState()
        st.update_game(GameInfo(in_game=True, champion_id=27, phase="in_game"))
        st.set_auto_status("腾讯日志已连接，等待海克斯事件")
        st.set_auto_status("自动识别：屏幕选卡动画已确认", priority=2)
        st.set_auto_status("腾讯日志已连接但未收到海克斯事件 · 请手动标记")
        self.assertEqual(st.snapshot()[7], "自动识别：屏幕选卡动画已确认")
        st.update_game(GameInfo(in_game=False, phase="idle"))
        self.assertEqual(st.snapshot()[7], "待机")

    def test_fate_of_weapon_situational_first_items(self):
        fate_id = self._id("命运之武器")
        demo = self._enemies()
        squishy = (
            self._enemy("Lux"), self._enemy("Ahri"), self._enemy("Zed"),
            self._enemy("Jinx"), self._enemy("Sona"),
        )
        heavy_mr = (
            self._enemy("Galio", (2504, 4401, 3065)), self._enemy("Ryze", (3135, 6655)),
            self._enemy("Lux", (3089, 3118)), self._enemy("Jinx"), self._enemy("Soraka"),
        )
        # 空手时按最终路线、英雄定位、敌方阵容选择：
        for alias, expected in [
            ("Fizz", "风暴狂涌"), ("Lux", "风暴狂涌"), ("Jinx", "凡性的提醒"),
            ("Yasuo", "无穷饥渴"), ("Zed", "无穷饥渴"), ("DrMundo", "千变者贾修"),
            ("Soraka", "黎明核心"),
        ]:
            b = self.meta.champion(alias)
            out = build_loadout(self.meta, b, (fate_id,), demo)
            self.assertIsNotNone(out.fate, alias)
            self.assertEqual(out.fate.name, expected, alias)
            self.assertEqual(out.items[0].source, "命运", alias)
            self.assertEqual(out.items[0].name, expected, alias)
            self.assertEqual(len(out.items), 6, alias)
            self.assertEqual(len({x.id for x in out.items}), 6, alias)
        # 同一射手，敌方阵容不同 -> 首件不同：脆皮阵容破败，高回复阵容凡性，明显堆魔抗法师出虚空。
        jinx = self.meta.champion("Jinx")
        self.assertEqual(build_loadout(self.meta, jinx, (fate_id,), squishy).fate.name, "破败王者之刃")
        self.assertEqual(build_loadout(self.meta, jinx, (fate_id,), demo).fate.name, "凡性的提醒")
        teemo = self.meta.champion("Teemo")
        self.assertEqual(build_loadout(self.meta, teemo, (fate_id,), squishy).fate.name, "风暴狂涌")
        self.assertEqual(build_loadout(self.meta, teemo, (fate_id,), heavy_mr).fate.name, "虚空之杖")
        # 已购传说成装后海克斯锁定它：不可更换，排在首位；已购散件不算成装。
        owned = build_loadout(self.meta, self.meta.champion("Fizz"), (fate_id,), demo, own_item_ids=(6655, 3057, 3009))
        self.assertTrue(owned.fate.already_owned)
        self.assertEqual(owned.fate.name, "卢登的回声")
        self.assertEqual(owned.items[0].name, "卢登的回声")
        self.assertEqual(owned.items[0].source, "命运")
        self.assertIn("锁定", owned.fate.reason)
        component_only = build_loadout(self.meta, self.meta.champion("Fizz"), (fate_id,), demo, own_item_ids=(3057,))
        self.assertFalse(component_only.fate.already_owned)
        self.assertEqual(component_only.fate.name, "风暴狂涌")
        # 无助攻/伤害条件不在模拟器里追踪；界面明确提示必须达标参与击杀才成长。


if __name__ == "__main__":
    unittest.main(verbosity=2)
