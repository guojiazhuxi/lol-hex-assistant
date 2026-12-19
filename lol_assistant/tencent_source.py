"""可选的国服自动已选识别：只读腾讯 iCreate 组件日志（非 Riot 官方 API）。

安全性约定：
- 只在内存里使用 LCU token 和 PUUID 派生日志密钥，不写日志、不发网络；
- 不解密其他无关游戏日志，只解析 `form=game` 的 693/694/696 海克斯事件；
- 不注入、不读取进程内存、不模拟键鼠、不修改任何文件；
- 任何失败都回退到原有 OCR + 手动「我选了这张」。

格式依据公开项目 valkia/aramgg_client 的文档与实测（icreate-pc-lol 0.7.0），
属于未公开、可能随腾讯组件更新而失效的本地通道。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import requests
import urllib3
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from .meta import MetaRepository
from .state import SharedState

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

TENCENT_BIZ = "10014"
MAX_LINE = 256 * 1024
MAX_READ = 256 * 1024
EVENT_FRESH_MS = 15_000
CANDIDATE_MAX_AGE_MS = 60_000


@dataclass(frozen=True)
class LcuAuth:
    port: int
    token: str = field(repr=False)


@dataclass(frozen=True)
class PlayerIdentity:
    region: str
    puuid: str = field(default="", repr=False)


@dataclass(frozen=True)
class TencentAugmentEvent:
    kind: str                 # candidates / selected / owned
    at_ms: int
    keys: tuple[str, ...] = ()
    index: int | None = None


def is_tencent_region(region: Any) -> bool:
    return isinstance(region, str) and bool(re.match(r"^(TENCENT|CN|CHINA)$", region, re.I))


def derive_log_key(puuid: str) -> bytes:
    """与观测到的 icreate-pc-lol 0.7.0 行为一致；返回值只在内存使用。"""
    digest = hashlib.sha256((TENCENT_BIZ + puuid).encode("utf-8")).hexdigest()
    return digest[:16].encode("ascii")


def parse_lcu_auth_text(text: str) -> LcuAuth | None:
    """从 LCU 启动日志/命令行提取 app-port 与 remoting-auth-token。"""
    if not text:
        return None
    ports = re.findall(r"--app-port(?:=|\s+)\"?(\d{2,5})", text)
    tokens = re.findall(r"--remoting-auth-token(?:=|\s+)\"?([A-Za-z0-9_-]{8,256})", text)
    if ports and tokens:
        port = int(ports[-1])
        if 1024 <= port <= 65535:
            return LcuAuth(port=port, token=tokens[-1])
    urls = re.findall(r"https?://riot:([^@\s]+)@127\.0\.0\.1:(\d+)", text)
    if urls:
        token, port_s = urls[-1]
        port = int(port_s)
        if 1024 <= port <= 65535 and token:
            return LcuAuth(port=port, token=unquote(token))
    return None


def _candidate_install_dirs() -> list[Path]:
    roots: list[Path] = []
    override = os.environ.get("LOL_INSTALL_DIR")
    if override:
        roots.append(Path(override))
    local = os.environ.get("LOCALAPPDATA")
    # 本机实际路径优先，同时保留常见盘符目录供其他机器使用。
    roots.append(Path(r"D:\Games\WeGameApps\英雄联盟"))
    for drive in "CDEFGH":
        roots.extend([
            Path(f"{drive}:\\Games\\WeGameApps\\英雄联盟"),
            Path(f"{drive}:\\WeGameApps\\英雄联盟"),
            Path(f"{drive}:\\Riot Games\\League of Legends"),
            Path(f"{drive}:\\Program Files\\Riot Games\\League of Legends"),
        ])
    seen: set[str] = set()
    out: list[Path] = []
    for p in roots:
        key = str(p).casefold()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _parse_lockfile(port_pid_token: str) -> LcuAuth | None:
    parts = port_pid_token.strip().split(":")
    if len(parts) < 5 or not parts[2].isdigit() or not parts[3]:
        return None
    port = int(parts[2])
    if not (1024 <= port <= 65535):
        return None
    return LcuAuth(port=port, token=parts[3])


def discover_lcu_auth(install_dirs: list[Path] | None = None) -> LcuAuth | None:
    """先试 lockfile，再从最近更新的 LeagueClientUx 日志读取启动参数。"""
    roots = install_dirs or _candidate_install_dirs()
    for root in roots:
        for lf in (root / "LeagueClient" / "lockfile", root / "lockfile"):
            try:
                if lf.exists() and lf.stat().st_size > 20:
                    auth = _parse_lockfile(lf.read_text(encoding="utf-8", errors="ignore"))
                    if auth:
                        return auth
            except OSError:
                pass
    logs: list[Path] = []
    for root in roots:
        client_dir = root / "LeagueClient"
        try:
            if client_dir.is_dir():
                logs.extend(client_dir.glob("*_LeagueClientUx.log"))
        except OSError:
            pass
    logs.sort(key=lambda p: p.stat().st_mtime_ns if p.exists() else 0, reverse=True)
    for path in logs[:5]:
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as f:
                text = f.read(4 * 1024 * 1024)
            auth = parse_lcu_auth_text(text)
            if auth:
                return auth
        except OSError:
            continue
    return None


def fetch_player_identity(auth: LcuAuth, timeout: float = 3.0) -> PlayerIdentity | None:
    """先检查地区；仅腾讯服继续读取当前召唤师 PUUID。绝不记录 token/PUUID。"""
    s = requests.Session()
    s.trust_env = False
    base = f"https://127.0.0.1:{auth.port}"
    try:
        r = s.get(base + "/riotclient/region-locale", auth=("riot", auth.token), verify=False, timeout=timeout)
        if r.status_code != 200:
            return None
        region = (r.json() or {}).get("region")
        if not isinstance(region, str) or not region:
            return None
        if not is_tencent_region(region):
            return PlayerIdentity(region=region, puuid="")
        s2 = s.get(base + "/lol-summoner/v1/current-summoner", auth=("riot", auth.token), verify=False, timeout=timeout)
        if s2.status_code != 200:
            return None
        puuid = (s2.json() or {}).get("puuid")
        if not isinstance(puuid, str) or not re.match(r"^[A-Za-z0-9_-]{5,128}$", puuid):
            return None
        return PlayerIdentity(region=region, puuid=puuid)
    except (requests.RequestException, ValueError):
        return None


def _augment_key(value: Any) -> str | None:
    return value if isinstance(value, str) and re.match(r"^[A-Za-z0-9_]{0,128}$", value) else None


def decode_log_line(line: str, key: bytes) -> TencentAugmentEvent | None:
    """只返回海克斯事件，不保留整段解密文本或其他业务日志。"""
    if not line or len(line) > MAX_LINE:
        return None
    ts = re.search(r"\b(20\d\d-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\b", line)
    cipher_hex = re.search(r"(?:^|\s)([a-fA-F0-9]{32,})\s*$", line)
    if not ts or not cipher_hex or len(cipher_hex.group(1)) % 32 != 0:
        return None
    try:
        at_ms = int(datetime.strptime(ts.group(1), "%Y-%m-%d %H:%M:%S.%f").timestamp() * 1000)
        encrypted = bytes.fromhex(cipher_hex.group(1))
        decrypted = unpad(AES.new(key, AES.MODE_CBC, iv=key).decrypt(encrypted), AES.block_size)
        text = decrypted.decode("utf-8")
        marker = text.find("game-log-> ")
        if marker < 0:
            return None
        data = json.loads(text[marker + len("game-log-> "):])
        if not isinstance(data, dict) or data.get("form") != "game" or not isinstance(data.get("dwSubCmd"), int):
            return None
        params = data.get("params")
        if not isinstance(params, dict):
            return None
        cmd = data["dwSubCmd"]
        if cmd == 693:
            arr = params.get("astAugments")
            if not isinstance(arr, list) or not (3 <= len(arr) <= 5):
                return None
            keys = []
            for item in arr:
                k = _augment_key(item.get("szAugmentName")) if isinstance(item, dict) else None
                if k is None:
                    return None
                keys.append(k)
            return TencentAugmentEvent(kind="candidates", at_ms=at_ms, keys=tuple(keys))
        if cmd == 694:
            idx = params.get("dwAugmentIndex")
            if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx <= 4:
                return TencentAugmentEvent(kind="selected", at_ms=at_ms, index=idx)
            return None
        if cmd == 696:
            arr = params.get("astPlayerHextechAugmentSelectionList")
            if isinstance(arr, list) and len(arr) <= 10:
                return TencentAugmentEvent(kind="owned", at_ms=at_ms)
            return None
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return None


class TencentLogTail:
    """只读、增量、从启动时文件末尾开始的有界 tail。"""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._identity: tuple[int, int] | None = None
        self.offset = 0
        self.anchor = b""
        self.partial = b""
        self.discard_first_partial = False

    def seek_end(self) -> None:
        st = self.path.stat()
        self._identity = (int(st.st_dev), int(st.st_ino))
        self.offset = int(st.st_size)
        self.anchor = b""
        self.partial = b""
        self.discard_first_partial = False

    def read_new(self) -> tuple[list[str], bool]:
        reset = False
        with self.path.open("rb") as f:
            st = os.fstat(f.fileno())
            identity = (int(st.st_dev), int(st.st_ino))
            size = int(st.st_size)
            if self._identity is None:
                self._identity = identity
                self.offset = size
                return [], False
            if identity != self._identity or size < self.offset:
                reset = True
                self._identity = identity
                self.offset = 0
                self.anchor = b""
                self.partial = b""
                self.discard_first_partial = False
            elif self.anchor:
                check_len = len(self.anchor)
                if self.offset < check_len:
                    reset = True
                else:
                    f.seek(self.offset - check_len)
                    if f.read(check_len) != self.anchor:
                        reset = True
            if reset and self.offset:
                # Anchor mismatch意味着文件被改写过；从头读当前有界窗口。
                self.offset = 0
                self.anchor = b""
                self.partial = b""
            if size - self.offset > MAX_READ:
                self.offset = size - MAX_READ
                self.anchor = b""
                self.partial = b""
                self.discard_first_partial = True
                reset = True
            f.seek(self.offset)
            chunk = f.read(min(MAX_READ, max(0, size - self.offset)))
            self.offset += len(chunk)
            if len(chunk) >= 64:
                self.anchor = chunk[-64:]
            data = self.partial + chunk
            raw_lines = data.split(b"\n")
            self.partial = raw_lines.pop() if raw_lines else b""
            if self.discard_first_partial and raw_lines:
                raw_lines.pop(0)
                self.discard_first_partial = False
            if len(self.partial) > MAX_LINE:
                self.partial = b""
                self.discard_first_partial = True
                reset = True
            lines = [x.decode("ascii", errors="ignore").rstrip("\r") for x in raw_lines if x.strip()]
            return lines, reset


def default_tencent_log_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    p = Path(local) / "icreate-sdk" / "lol" / "iCreateLogs" / "main.log"
    return p if p.exists() else None


class TencentAutoDetector(threading.Thread):
    """游戏进行中自动读取候选 key 和本地选择下标；失败只回退，不影响 OCR/手动标记。"""

    def __init__(self, meta: MetaRepository, shared: SharedState, stop_event: threading.Event, logger,
                 log_path: Path | str | None = None):
        super().__init__(name="tencent-auto-augment", daemon=True)
        self.meta = meta
        self.shared = shared
        self.stop_event = stop_event
        self.logger = logger
        self._configured_path = Path(log_path) if log_path else None
        self._last_identity = ""

    def _status(self, status: str) -> None:
        self.shared.set_auto_status(status)

    def run(self) -> None:
        key: bytes | None = None
        tail: TencentLogTail | None = None
        was_in_game = False
        last_nonempty: tuple[int, tuple[str, ...]] | None = None
        next_try = 0.0
        last_fail_reason = ""
        heard_augment_event = False
        self._status("待机")
        while not self.stop_event.is_set():
            game = self.shared.game()
            if not game.in_game:
                if was_in_game:
                    self.logger.info("tencent-auto: left game; tail stopped")
                was_in_game = False
                key = None
                tail = None
                last_nonempty = None
                heard_augment_event = False
                next_try = 0.0
                self._status("待机")
                self.stop_event.wait(0.25)
                continue
            if not was_in_game:
                was_in_game = True
                last_nonempty = None
                next_try = 0.0
                self._status("正在连接腾讯日志自动识别…")
            now = time.monotonic()
            if key is None:
                if now < next_try:
                    self.stop_event.wait(min(0.5, max(0.05, next_try - now)))
                    continue
                next_try = now + 15.0
                try:
                    auth = discover_lcu_auth()
                    ident = fetch_player_identity(auth) if auth else None
                except Exception:
                    auth, ident = None, None
                reason = ""
                if not auth:
                    reason = "未找到可读的 LCU 认证"
                elif not ident:
                    reason = "LCU 查询当前召唤师失败"
                elif not is_tencent_region(ident.region):
                    reason = f"非腾讯服（{ident.region}）"
                elif not ident.puuid:
                    reason = "未取得玩家标识"
                if reason:
                    if reason != last_fail_reason:
                        self.logger.info("tencent-auto: unavailable: %s; fallback manual/OCR", reason)
                        last_fail_reason = reason
                    self._status("自动识别不可用 · 可手动标记")
                    self.stop_event.wait(0.5)
                    continue
                key = derive_log_key(ident.puuid)
                path = self._configured_path or default_tencent_log_path()
                if path is None or not path.exists():
                    self.logger.info("tencent-auto: log unavailable; fallback manual/OCR")
                    self._status("自动识别不可用 · 可手动标记")
                    key = None
                    self.stop_event.wait(0.5)
                    continue
                try:
                    tail = TencentLogTail(path)
                    tail.seek_end()
                except OSError:
                    self.logger.info("tencent-auto: cannot open log; fallback manual/OCR")
                    self._status("自动识别不可用 · 可手动标记")
                    key = None
                    tail = None
                    self.stop_event.wait(0.5)
                    continue
                last_nonempty = None
                connected_at = time.monotonic()
                last_fail_reason = ""
                self.logger.info("tencent-auto: connected region=%s log_readable=true", ident.region)
                self._status("自动识别：腾讯日志已连接，等待海克斯事件")
            elif tail is not None:
                try:
                    lines, reset = tail.read_new()
                except OSError:
                    self.logger.info("tencent-auto: log read failed; retry")
                    key, tail = None, None
                    next_try = now + 5.0
                    self._status("自动识别暂时断开 · 可手动标记")
                    self.stop_event.wait(0.5)
                    continue
                if reset:
                    last_nonempty = None
                now_ms = int(time.time() * 1000)
                for line in lines:
                    ev = decode_log_line(line, key)
                    if ev is None:
                        continue
                    if ev.at_ms < now_ms - EVENT_FRESH_MS or ev.at_ms > now_ms + 3000:
                        continue
                    if ev.kind == "candidates":
                        if any(ev.keys):
                            last_nonempty = (ev.at_ms, ev.keys)
                        heard_augment_event = True
                        self._status("自动识别：腾讯日志已收到海克斯事件")
                        self.logger.info("tencent-auto: candidates count=%s", sum(bool(k) for k in ev.keys))
                    elif ev.kind == "selected" and ev.index is not None:
                        idx = ev.index
                        mapped_id: int | None = None
                        how = ""
                        if last_nonempty is not None and 0 <= ev.at_ms - last_nonempty[0] <= CANDIDATE_MAX_AGE_MS:
                            keys = last_nonempty[1]
                            if idx < len(keys) and keys[idx]:
                                mapped_id = self.meta.augment_ids_by_key.get(keys[idx])
                                if mapped_id is not None:
                                    how = "log-key"
                        if mapped_id is None:
                            # 日志刚开始/候选事件缺失时，用 OCR 已确认的候选顺序兜底。
                            snap = self.shared.snapshot()
                            offer = snap[2] or snap[6]
                            if offer is not None and idx < len(offer.ids):
                                mapped_id = int(offer.ids[idx])
                                how = "ocr-slot"
                        if mapped_id is not None:
                            changed = self.shared.auto_select_augment(mapped_id)
                            heard_augment_event = True
                            self._status("自动识别：腾讯日志已确认选择")
                            self.logger.info("tencent-auto: selected index=%s id=%s how=%s new=%s",
                                             idx, mapped_id, how, changed)
                        else:
                            heard_augment_event = True
                            self._status("腾讯日志已触发选择但映射失败 · 请手动标记")
                            self.logger.info("tencent-auto: selected index=%s mapping-unavailable", idx)
                        last_nonempty = None
                if not heard_augment_event and time.monotonic() - connected_at > 45.0:
                    self._status("腾讯日志已连接但未收到海克斯事件 · 请手动标记")
                self.stop_event.wait(0.2)
            else:
                self.stop_event.wait(0.25)
        self.logger.info("tencent-auto: stopped")
