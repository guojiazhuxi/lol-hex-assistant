"""读取 Riot 官方本地 Live Client Data API；LCU 仅作可选的最佳努力读取。"""
from __future__ import annotations

import base64
import os
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import requests
import urllib3

from .meta import MetaRepository

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

LIVE_BASE = "https://127.0.0.1:2999/liveclientdata"


@dataclass(frozen=True)
class EnemyView:
    """敌方玩家中与做建议有关的公开对局信息：英雄、定位和已购装备。

    不保留召唤师名、Riot ID 等身份信息。
    """
    champion_id: int | None = None
    name: str = "未知英雄"
    alias: str = ""
    roles: tuple[str, ...] = ()
    item_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class GameInfo:
    in_game: bool = False
    champion_id: int | None = None
    champion_token: str = ""
    phase: str = "idle"  # idle / loading / champ_select / in_game
    game_time: float = 0.0
    game_id: int | None = None
    source: str = ""
    detail: str = ""
    enemies: tuple[EnemyView, ...] = ()
    own_item_ids: tuple[int, ...] = ()


def _live_get(session: requests.Session, path: str, timeout: float = 0.8) -> Any | None:
    try:
        r = session.get(f"{LIVE_BASE}/{path}", timeout=(0.35, timeout), verify=False)
        if r.status_code == 200:
            return r.json()
    except (requests.RequestException, ValueError):
        return None
    return None


def match_local_player(all_players: list[dict[str, Any]], active: dict[str, Any]) -> dict[str, Any] | None:
    """在所有玩家中定位本机玩家，避免把其他九人的英雄当成本局英雄。"""
    if not isinstance(all_players, list) or not all_players:
        return None
    # 新版 Live API 在个别版本提供该字段；优先使用它。
    for p in all_players:
        if isinstance(p, dict) and p.get("isLocalPlayer") is True:
            return p
    active = active if isinstance(active, dict) else {}
    candidates = []
    for key in ("summonerName", "riotId", "riotIdGameName", "displayName"):
        val = active.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip().casefold())
    if not candidates:
        # 部分版本把标识放到 activePlayer 之外。
        return None
    for p in all_players:
        if not isinstance(p, dict):
            continue
        vals = set()
        for key in ("summonerName", "riotId", "riotIdGameName", "gameName", "displayName"):
            val = p.get(key)
            if isinstance(val, str) and val.strip():
                vals.add(val.strip().casefold())
        if vals & set(candidates):
            return p
    return None


def parse_allgamedata(
    meta: MetaRepository, data: dict[str, Any] | None
) -> tuple[GameInfo | None, str]:
    """把 allgamedata 转成仅含本局英雄和阶段的最小信息。不保存玩家名。"""
    if not isinstance(data, dict):
        return None, ""
    game = data.get("gameData") or {}
    active = data.get("activePlayer") or {}
    players = data.get("allPlayers") or []
    p = match_local_player(players if isinstance(players, list) else [], active if isinstance(active, dict) else {})
    token = ""
    if isinstance(p, dict):
        for key in ("rawChampionName", "championName"):
            val = p.get(key)
            if isinstance(val, str) and val:
                token = val
                break
    if not token and isinstance(active, dict):
        for key in ("rawChampionName", "championName"):
            val = active.get(key)
            if isinstance(val, str) and val:
                token = val
                break
    cid = meta.resolve_champion(token) if token else None
    if cid is None:
        # 某些客户端 rawChampionName 会带皮肤/本地化前缀，用玩家 raw 中独立出现的别名兜底。
        if isinstance(p, dict):
            for key in ("rawChampionName", "championName"):
                cid = meta.resolve_champion(p.get(key))
                if cid is not None:
                    token = str(p.get(key) or token)
                    break
    try:
        gt = float(game.get("gameTime") or 0.0)
    except (TypeError, ValueError):
        gt = 0.0
    own_ids = _parse_item_ids(meta, p) if isinstance(p, dict) else ()
    info = GameInfo(
        in_game=True,
        champion_id=cid,
        champion_token=token,
        phase="in_game",
        game_time=gt,
        source="live",
        detail=str(game.get("gameMode") or ""),
        enemies=_parse_enemies(meta, players if isinstance(players, list) else [], p),
        own_item_ids=own_ids,
    )
    return info, token


def _parse_enemies(
    meta: MetaRepository, players: list[Any], local_player: dict[str, Any] | None
) -> tuple[EnemyView, ...]:
    """从 allPlayers 中筛选对方五名英雄，以及其当前装备 ID。"""
    if not isinstance(local_player, dict):
        return ()
    local_team = str(local_player.get("team") or "")
    if not local_team:
        return ()
    enemies: list[EnemyView] = []
    for q in players:
        if not isinstance(q, dict) or q is local_player:
            continue
        if str(q.get("team") or "") == local_team:
            continue
        raw_token = ""
        for key in ("rawChampionName", "championName"):
            val = q.get(key)
            if isinstance(val, str) and val:
                raw_token = val
                break
        cid = meta.resolve_champion(raw_token)
        bundle = meta.champion(cid) if cid is not None else None
        item_ids = _parse_item_ids(meta, q)
        enemies.append(
            EnemyView(
                champion_id=cid,
                name=(bundle.name if bundle else (str(q.get("championName") or raw_token or "未知英雄"))),
                alias=(bundle.alias if bundle else ""),
                roles=tuple((bundle.roles if bundle else []) or []),
                item_ids=tuple(item_ids),
            )
        )
    return tuple(enemies)


def _parse_item_ids(meta: MetaRepository, player: dict[str, Any]) -> tuple[int, ...]:
    """只保留本地数据认识的有效装备 ID，忽略空槽、0 计数与未收录的魄罗佳肴等。"""
    item_ids: list[int] = []
    for it in player.get("items") or []:
        if not isinstance(it, dict):
            continue
        try:
            iid = int(it.get("itemID") or it.get("itemId") or 0)
            count = int(it.get("count", 1))
        except (TypeError, ValueError):
            continue
        if iid > 0 and count > 0 and iid in meta.items_by_id and iid not in item_ids:
            item_ids.append(iid)
    return tuple(item_ids)


class LcuReader:
    """可选：仅当客户端留下可读的本地 lockfile 时读取选人英雄。

    国服 WeGame 启动的客户端有时不暴露 lockfile，因此这里绝不影响主流程。
    """

    def __init__(self, logger=None):
        self.logger = logger
        self.auth: tuple[str, str] | None = None
        self.port: int | None = None
        self._last_discover = 0.0
        self._game_id_value: int | None = None
        self._game_id_checked_at = 0.0
        self._session = requests.Session()
        self._session.trust_env = False

    def _discover(self) -> None:
        roots: list[Path] = []
        env = os.environ
        for key in ("LOL_INSTALL_DIR",):
            if env.get(key):
                roots.append(Path(env[key]))
        for drive in "CDEFGH":
            roots.extend(
                [
                    Path(f"{drive}:\\Games\\WeGameApps\\英雄联盟"),
                    Path(f"{drive}:\\WeGameApps\\英雄联盟"),
                    Path(f"{drive}:\\Riot Games\\League of Legends"),
                    Path(f"{drive}:\\Program Files\\Riot Games\\League of Legends"),
                ]
            )
        for root in roots:
            lf = root / "LeagueClient" / "lockfile"
            try:
                if not lf.exists() or lf.stat().st_size < 20:
                    continue
                parts = lf.read_text(encoding="utf-8", errors="ignore").strip().split(":")
                if len(parts) < 5:
                    continue
                port = int(parts[2])
                token = parts[3]
                if not token:
                    continue
                self.port = port
                self.auth = ("riot", token)
                return
            except (OSError, ValueError):
                continue
        # 国服 WeGame 下 lockfile 可能为0字节；LCU 当前端口/token 可从最近 UX 启动日志取得。
        # 只用于本机只读查询，不写日志、不发网络、不读取 iCreate 日志。
        try:
            from .tencent_source import discover_lcu_auth
            auth = discover_lcu_auth(roots)
            if auth is not None:
                self.port = int(auth.port)
                self.auth = ("riot", auth.token)
                return
        except Exception:
            pass
        self.auth = None

    def _get(self, path: str, timeout: float = 0.45) -> Any | None:
        if not self.auth or not self.port:
            return None
        try:
            r = self._session.get(
                f"https://127.0.0.1:{self.port}{path}",
                auth=self.auth,
                timeout=timeout,
                verify=False,
            )
            if r.status_code == 200:
                return r.json()
        except (requests.RequestException, ValueError):
            return None
        return None

    def poll(self) -> tuple[str, int | None]:
        now = time.monotonic()
        if now - self._last_discover > 10.0 or self.auth is None:
            self._last_discover = now
            self._discover()
        if not self.auth:
            return "", None
        phase = self._get("/lol-gameflow/v1/gameflow-phase")
        if not isinstance(phase, str):
            self.auth = None
            return "", None
        if phase not in {"ChampSelect", "GameStart", "InProgress", "Reconnect"}:
            return phase, None
        if phase in {"ChampSelect", "GameStart"}:
            s = self._get("/lol-champ-select/v1/session")
            if isinstance(s, dict):
                cid = None
                local_cell = s.get("localPlayerCellId")
                if s.get("isSpectating") is False and local_cell is not None:
                    for p in s.get("myTeam") or []:
                        if p.get("cellId") == local_cell:
                            cid = p.get("championId") or p.get("championPickIntent") or None
                            break
                return phase, cid or None
        return phase, None

    def game_id(self, max_age: float = 4.0) -> int | None:
        """只读 LCU gameflow session 的对局数字ID；不可用时返回 None，不影响任何主流程。"""
        now = time.monotonic()
        if self._game_id_checked_at and now - self._game_id_checked_at <= max_age:
            return self._game_id_value
        if self.auth is None or now - self._last_discover > 10.0:
            self._last_discover = now
            self._discover()
        if not self.auth:
            self._game_id_value = None
            self._game_id_checked_at = now
            return None
        session = self._get("/lol-gameflow/v1/session", timeout=0.7)
        if not isinstance(session, dict):
            self._game_id_value = None
            self._game_id_checked_at = now
            return None
        game_data = session.get("gameData")
        raw = game_data.get("gameId") if isinstance(game_data, dict) else None
        gid = None
        if isinstance(raw, (int, str)) and not isinstance(raw, bool):
            try:
                candidate = int(raw)
                if candidate > 0:
                    gid = candidate
            except (TypeError, ValueError):
                pass
        self._game_id_value = gid
        self._game_id_checked_at = now
        return gid


class GameMonitor(threading.Thread):
    """每秒读取官方 Live API，并在可读时补充 LCU 的选人信息。"""

    def __init__(self, meta: MetaRepository, shared, stop_event: threading.Event, logger):
        super().__init__(name="game-monitor", daemon=True)
        self.meta = meta
        self.shared = shared
        self.stop_event = stop_event
        self.logger = logger
        self.session = requests.Session()
        self.session.trust_env = False
        self.lcu = LcuReader(logger)

    def run(self) -> None:
        last_sig = None
        last_live: GameInfo | None = None
        missed_live = 0
        self.logger.info("monitor: started")
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            data = _live_get(self.session, "allgamedata", timeout=0.7)
            info: GameInfo | None = None
            if data is not None:
                info, _ = parse_allgamedata(self.meta, data)
            if info is not None and info.in_game:
                try:
                    gid = self.lcu.game_id()
                    if gid is not None:
                        info = replace(info, game_id=gid)
                except Exception:
                    pass
                last_live = info
                missed_live = 0
            elif data is None and last_live is not None:
                # Live API 偶发一次超时/断开很常见：连续 3 次探测失败才认定离开对局，
                # 避免一瞬断线清空本局已选海克斯或让浮窗闪烁。
                missed_live += 1
                if missed_live < 3:
                    info = last_live
                else:
                    last_live = None
                    missed_live = 0
                    info = None
            else:
                last_live = None
                missed_live = 0
            lcu_phase, lcu_champ = ("", None)
            if info is None or not info.in_game:
                try:
                    lcu_phase, lcu_champ = self.lcu.poll()
                except Exception as exc:  # LCU 是可选信息，永不拖垮主监控。
                    self.logger.debug("lcu poll failed: %s", type(exc).__name__)
                if lcu_phase in {"ChampSelect", "GameStart"} and lcu_champ:
                    cid = self.meta.resolve_champion(lcu_champ)
                    info = GameInfo(
                        in_game=False,
                        champion_id=cid,
                        champion_token=str(lcu_champ),
                        phase="champ_select",
                        source="lcu",
                        detail=lcu_phase,
                    )
            if info is None:
                info = GameInfo(in_game=False, phase="idle", source="", detail="")
            self.shared.update_game(info)
            sig = (info.in_game, info.champion_id, info.phase, len(info.enemies), info.game_id)
            if sig != last_sig:
                self.logger.info(
                    "monitor: phase=%s in_game=%s champion_id=%s game_id=%s source=%s enemies=%s",
                    info.phase,
                    info.in_game,
                    info.champion_id,
                    info.game_id,
                    info.source,
                    len(info.enemies),
                )
                last_sig = sig
            elapsed = time.monotonic() - t0
            self.stop_event.wait(max(0.1, 0.9 - elapsed))
        self.logger.info("monitor: stopped")
