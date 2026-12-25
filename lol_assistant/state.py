"""监控线程与界面共享的最小状态（只保存在内存与本地诊断文件）。"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .live_client import GameInfo


@dataclass(frozen=True)
class OfferInfo:
    names: tuple[str, ...]
    ids: tuple[int, ...]
    scores: tuple[float, ...]
    captured_at: float
    ocr_ms: int
    detected_count: int
    frame_size: tuple[int, int] = (0, 0)
    gx: tuple[float, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "names": list(self.names),
            "ids": list(self.ids),
            "scores": [round(s, 3) for s in self.scores],
            "ocr_ms": self.ocr_ms,
            "detected_count": self.detected_count,
            "gx": [round(x, 4) for x in self.gx],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OfferInfo | None":
        try:
            names = tuple(str(x) for x in data["names"])
            ids = tuple(int(x) for x in data["ids"])
            if not names or len(names) != len(ids):
                return None
            return cls(names=names, ids=ids,
                       scores=tuple(float(x) for x in data.get("scores", [])),
                       captured_at=0.0, ocr_ms=int(data.get("ocr_ms", 0)),
                       detected_count=int(data.get("detected_count", len(ids))),
                       gx=tuple(float(x) for x in data.get("gx", []) or []))
        except (KeyError, TypeError, ValueError):
            return None


class SharedState:
    def __init__(self, runtime_file: Path | None = None, restore_recent: bool = True):
        self._lock = threading.RLock()
        self._game = GameInfo()
        self._offer: OfferInfo | None = None
        self._last_offer: OfferInfo | None = None
        self._offer_history: list[OfferInfo] = []
        # OCR最近看到的一行“非海克斯候选”的高置信卡片标题，以及看到它的单调时钟时刻。
        # 只用于佐证上一轮海克斯已完成、进入了后续卡片界面；不写入已选海克斯。
        self._other_title_row: tuple[str, ...] = ()
        self._other_title_row_at = 0.0
        self._selected: tuple[int, ...] = ()
        self._auto_status = "待机"
        self._auto_priority = 0
        self._rev = 0
        self._vision_status = "待命"
        self._started_at = time.time()
        self.runtime_file = runtime_file
        self._candidate_screen_open = False
        self._candidate_screen_score = 0.0
        self._presence_available = False
        self._expected_restore_game_id: int | None = None
        self._restore_needs_game_id = False
        if runtime_file is not None and restore_recent:
            self._restore_recent(runtime_file)

    def _restore_recent(self, runtime_file: Path) -> None:
        """重开恢复：有 gameId 时只按“对局ID相等”恢复；旧格式无ID才退回120秒判断。

        gameId 来自本机 LCU 只读 gameflow session 的 gameData.gameId。恢复是暂存的，
        GameMonitor 首次拿到当前ID后若不等会立即清空；若已经离局也立即清空。
        """
        try:
            data = json.loads(runtime_file.read_text(encoding="utf-8-sig"))
            if not data.get("in_game"):
                return
            raw_gid = data.get("game_id")
            saved_gid: int | None = None
            if isinstance(raw_gid, (int, str)) and not isinstance(raw_gid, bool):
                try:
                    g = int(raw_gid)
                    if g > 0:
                        saved_gid = g
                except (TypeError, ValueError):
                    pass
            # 兼容尚无game_id字段的旧runtime：仍只在最近两分钟内恢复。
            if saved_gid is None and time.time() - runtime_file.stat().st_mtime > 120:
                return
            self._expected_restore_game_id = saved_gid
            self._restore_needs_game_id = saved_gid is not None
            # 先放入暂存对局信息，避免启动状态写入把 runtime 覆盖成 idle 而丢掉恢复素材。
            try:
                cid = data.get("champion_id")
                cid = int(cid) if cid is not None and int(cid) > 0 else None
            except (TypeError, ValueError):
                cid = None
            self._game = GameInfo(
                in_game=True,
                champion_id=cid,
                phase="in_game",
                game_id=saved_gid,
                source="cache",
            )
            selected: list[int] = []
            for raw in data.get("selected_augments") or []:
                aid = int(raw)
                if aid > 0 and aid not in selected:
                    selected.append(aid)
            self._selected = tuple(selected)
            for raw in data.get("offer_history") or []:
                if isinstance(raw, dict):
                    off = OfferInfo.from_dict(raw)
                    if off and not any(tuple(x.ids) == tuple(off.ids) for x in self._offer_history):
                        self._offer_history.append(off)
            if isinstance(data.get("last_offer"), dict):
                off = OfferInfo.from_dict(data["last_offer"])
                if off:
                    self._last_offer = off
                    if not any(tuple(x.ids) == tuple(off.ids) for x in self._offer_history):
                        self._offer_history.append(off)
        except (OSError, ValueError, TypeError):
            self._selected = ()
            self._last_offer = None
            self._offer_history = []
            self._expected_restore_game_id = None
            self._restore_needs_game_id = False

    def update_game(self, game: GameInfo) -> None:
        emit = False
        with self._lock:
            changed = (
                game.in_game != self._game.in_game
                or game.champion_id != self._game.champion_id
                or game.phase != self._game.phase
                or game.source != self._game.source
                or game.game_id != self._game.game_id
                or game.enemies != self._game.enemies
                or game.own_item_ids != self._game.own_item_ids
            )
            if changed:
                old = self._game
                if (game.in_game and game.game_id is None and old.in_game and old.game_id is not None
                        and not self._restore_needs_game_id):
                    # LCU 偶发一次拿不到ID时保留本局已知ID；真正换局等待新ID再比较。
                    game = replace(game, game_id=old.game_id)
                self._game = game
                clear_state = False
                if not game.in_game:
                    clear_state = True
                    self._expected_restore_game_id = None
                    self._restore_needs_game_id = False
                elif self._restore_needs_game_id:
                    if game.game_id is not None:
                        expected = self._expected_restore_game_id
                        self._expected_restore_game_id = None
                        self._restore_needs_game_id = False
                        if expected is None or game.game_id != expected:
                            clear_state = True
                elif old.champion_id and old.champion_id != game.champion_id:
                    clear_state = True
                elif old.in_game and old.game_id is not None and game.game_id is not None and old.game_id != game.game_id:
                    clear_state = True
                if clear_state:
                    self._offer = None
                    self._last_offer = None
                    self._offer_history = []
                    self._other_title_row = ()
                    self._other_title_row_at = 0.0
                    self._selected = ()
                    self._auto_status = "待机"
                    self._auto_priority = 0
                    self._candidate_screen_open = False
                    self._candidate_screen_score = 0.0
                # 同一局只更新时间，不必每秒重绘界面。
                self._rev += 1
                emit = True
        if emit:
            self._write_runtime()

    def update_game_clock(self, seconds: float) -> None:
        with self._lock:
            if self._game.in_game:
                self._game = replace(self._game, game_time=seconds)

    def set_offer(self, offer: OfferInfo | None) -> None:
        with self._lock:
            if offer is None and self._offer is None:
                return
            was_active = self._offer is not None
            self._offer = offer
            if offer is not None:
                # 只要重新出现合格的海克斯候选（例如换了一批），旧的后续界面证据立即失效。
                self._other_title_row = ()
                self._other_title_row_at = 0.0
                self._last_offer = offer
                same_as_last = bool(self._offer_history and tuple(self._offer_history[-1].ids) == tuple(offer.ids))
                if was_active and self._offer_history:
                    # 同一轮里重掷/OCR 更新：覆盖本轮候选，不新建一轮。
                    self._offer_history[-1] = offer
                elif not was_active and same_as_last:
                    # 偶发 OCR 丢帧后同一组候选又出现，仍归为同一轮。
                    self._offer_history[-1] = offer
                else:
                    self._offer_history.append(offer)
                    del self._offer_history[:-12]
            self._rev += 1
        self._write_runtime()

    def select_augment(self, aug_id: int) -> bool:
        """用户在浮窗点击“我选了这张”后记录；只影响本局内存状态。"""
        with self._lock:
            if not self._game.in_game:
                return False
            try:
                aid = int(aug_id)
            except (TypeError, ValueError):
                return False
            if aid in self._selected:
                return False
            chosen = list(self._selected)
            positions: dict[int, tuple[int, int]] = {}
            for ri, off in enumerate(self._offer_history):
                for si, x in enumerate(off.ids):
                    positions.setdefault(x, (ri, si))
            mine = positions.get(aid)
            if mine is None:
                chosen.append(aid)
            else:
                insert_at = len(chosen)
                for i, x in enumerate(chosen):
                    other = positions.get(x)
                    if other is not None and other > mine:
                        insert_at = i
                        break
                chosen.insert(insert_at, aid)
            self._selected = tuple(chosen)
            self._rev += 1
        self._write_runtime()
        return True

    def remove_selected(self, aug_id: int) -> bool:
        with self._lock:
            try:
                aid = int(aug_id)
            except (TypeError, ValueError):
                return False
            if aid not in self._selected:
                return False
            self._selected = tuple(x for x in self._selected if x != aid)
            self._rev += 1
        self._write_runtime()
        return True

    def auto_select_augment(self, aug_id: int) -> bool:
        """腾讯日志确认本地选择下标后自动记录；同一轮以日志结果为准，可纠正误点。"""
        with self._lock:
            if not self._game.in_game:
                return False
            try:
                aid = int(aug_id)
            except (TypeError, ValueError):
                return False
            current_round = set(self._last_offer.ids) if self._last_offer else set()
            new = tuple(x for x in self._selected if x == aid or x not in current_round)
            if aid not in new:
                new = new + (aid,)
            if new == self._selected:
                return False
            self._selected = new
            self._rev += 1
        self._write_runtime()
        return True

    def set_auto_status(self, status: str, priority: int = 0) -> None:
        with self._lock:
            if status == self._auto_status:
                return
            # 高优先级（例如屏幕动画已直接确认）不被随后到达的腾讯日志“等待/未收到”提示覆盖。
            if priority < self._auto_priority and status != "待机":
                return
            self._auto_status = status
            self._auto_priority = priority
            self._rev += 1
        self._write_runtime()

    def set_vision_status(self, status: str) -> None:
        with self._lock:
            changed = status != self._vision_status
            self._vision_status = status
        if changed:
            self._write_runtime()

    def snapshot(self) -> tuple[int, GameInfo, OfferInfo | None, str, str, tuple[int, ...], OfferInfo | None, str,
                              tuple[OfferInfo, ...]]:
        with self._lock:
            return (self._rev, self._game, self._offer, self._vision_status,
                    self._session_phase(), self._selected, self._last_offer, self._auto_status,
                    tuple(self._offer_history))

    def revision(self) -> int:
        with self._lock:
            return self._rev

    def game(self) -> GameInfo:
        with self._lock:
            return self._game

    def offer(self) -> OfferInfo | None:
        with self._lock:
            return self._offer

    def set_other_title_row(self, titles: tuple[str, ...]) -> None:
        """发布最近一帧识别到的高置信后续卡片标题行（原始文本，不做海克斯字典匹配）。"""
        cleaned = tuple(str(x).strip() for x in titles if str(x).strip())
        with self._lock:
            if not cleaned:
                self._other_title_row = ()
                self._other_title_row_at = 0.0
                return
            self._other_title_row = cleaned
            self._other_title_row_at = time.monotonic()

    def clear_other_title_row(self) -> None:
        with self._lock:
            self._other_title_row = ()
            self._other_title_row_at = 0.0

    def other_title_row_evidence(self) -> tuple[tuple[str, ...], float]:
        """返回(最近标题行, 观察到它的time.monotonic()时刻)；没有证据时返回空元组和0。"""
        with self._lock:
            return self._other_title_row, self._other_title_row_at

    def set_presence_available(self, available: bool) -> bool:
        """蓝方块常驻检测是否可用；不可用时界面回退到OCR offer触发。"""
        with self._lock:
            available = bool(available)
            changed = available != self._presence_available
            self._presence_available = available
            if not available:
                if self._candidate_screen_open:
                    changed = True
                self._candidate_screen_open = False
                self._candidate_screen_score = 0.0
            if changed:
                self._rev += 1
        if changed:
            self._write_runtime()
        return changed

    def presence_available(self) -> bool:
        with self._lock:
            return self._presence_available

    def set_candidate_screen(self, opened: bool, score: float = 0.0) -> bool:
        """由独立的蓝方块检测线程发布候选界面是否打开，不等待OCR。"""
        with self._lock:
            opened = bool(opened)
            self._candidate_screen_score = float(score)
            changed = opened != self._candidate_screen_open
            if changed:
                self._candidate_screen_open = opened
                self._rev += 1
        if changed:
            self._write_runtime()
        return changed

    def candidate_screen_open(self) -> bool:
        with self._lock:
            return self._candidate_screen_open

    def _session_phase(self) -> str:
        return self._game.phase

    def _write_runtime(self) -> None:
        if self.runtime_file is None:
            return
        with self._lock:
            data = {
                "pid": __import__("os").getpid(),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self._started_at)),
                "in_game": self._game.in_game,
                "phase": self._game.phase,
                "champion_id": self._game.champion_id,
                "game_id": self._game.game_id,
                "source": self._game.source,
                "own_items": list(self._game.own_item_ids),
                "enemies": [
                    {"champion_id": e.champion_id, "name": e.name, "items": list(e.item_ids)}
                    for e in self._game.enemies
                ],
                "offer": self._offer.as_dict() if self._offer else None,
                "last_offer": self._last_offer.as_dict() if self._last_offer else None,
                "offer_history": [o.as_dict() for o in self._offer_history],
                "selected_augments": list(self._selected),
                "auto_detection": self._auto_status,
                "vision": self._vision_status,
                "candidate_screen_open": self._candidate_screen_open,
                "candidate_button_score": round(self._candidate_screen_score, 4),
                "presence_available": self._presence_available,
                "revision": self._rev,
            }
        try:
            self.runtime_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.runtime_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.runtime_file)
        except OSError:
            pass
