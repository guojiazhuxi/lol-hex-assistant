"""只读屏幕 OCR：在游戏进行中识别海克斯三选一/四选一的卡名。"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import mss
import numpy as np
import win32gui

from .meta import MetaRepository
from .resolution import detect_game_resolution
from .state import OfferInfo, SharedState

# 卡牌标题所在的水平标题带（相对游戏客户区，按 16:9 截图实测标定）。
# 三卡与四卡标题中心都在这一带；宽高比变化时按比例缩放。
TITLE_ROI = (0.15, 0.375, 0.70, 0.065)
UPSCALE = 2
# OCR标题带统一到相近输入宽度：1440p约2倍，1080p约2.67倍，4K约1.33倍。
# 这样4K不会把已很大的文字再放大成超高分辨率拖慢CPU，1080p小字也能正常识别。
OCR_TARGET_WIDTH = 3584
MIN_COLUMNS = 2
MIN_TEXT_SCORE = 0.45
# “后续卡片标题行”证据的保守门槛：属性界面的三张标题实测OCR置信度约0.99，
# 而普通对局HUD带入标题带的零散文字置信度约0.6–0.8、位置也不成行。
OTHER_TITLE_MIN_SCORE = 0.90
OTHER_TITLE_ROW_TOLERANCE = 0.008
OTHER_TITLE_COLUMN_GAP = 0.10
OTHER_TITLE_MIN_COLUMNS = 3
OTHER_TITLE_MIN_SPAN = 0.25
# 卡牌标题行实际位于gy≈0.411–0.412；属性类型标签(gy≈0.435)、商店文字(gy≈0.420)
# 和普通HUD零散文字都不算标题证据。
OTHER_TITLE_MIN_GY = 0.400
OTHER_TITLE_MAX_GY = 0.418
# 卡牌标题是等距排列、整体关于屏幕中线对称的。实机标题相邻间距约0.191；
# 商店的“核心装备/500/100”虽然同处一带，但间距约0.317/0.129，不均匀。
OTHER_TITLE_MAX_GAP_DIFF = 0.035
OTHER_TITLE_CENTER_TOLERANCE = 0.04
# 单条标题若有高置信海克斯匹配（常见为精确/归一化命中，约1.0），按“可能仍是海克斯”
# 处理，不把它所在的一行当作后续界面证据。属性标题弱误配到「坚不可破」仅约0.82，
# 不应因此丢掉整行证据；真正的属性选项OCR置信度约0.99。
OTHER_TITLE_SUPPRESS_MATCH = 0.90


@dataclass(frozen=True)
class TitleCell:
    """标题带中一条高置信OCR文字及其整屏归一化中心。"""
    text: str
    score: float
    gx: float
    gy: float


def find_other_title_row(cells: list[TitleCell]) -> tuple[str, ...]:
    """找最上方一行完整的三列以上标题，只返回其原文，不在这里做海克斯关键词/ID判断。

    调用方只在整帧没有形成合格海克斯候选组时使用本结果。真实属性界面的
    「坚不可摧碎片」会弱匹配到海克斯「坚不可破」，所以“单条文字模糊命中字典”
    不能否决这一行证据；必须由完整候选组（至少两张不同海克斯）来否决。
    """
    confident: list[TitleCell] = []
    for cell in cells:
        if float(cell.score) < OTHER_TITLE_MIN_SCORE:
            continue
        if not (0.17 <= float(cell.gx) <= 0.83):
            continue
        if not (OTHER_TITLE_MIN_GY <= float(cell.gy) <= OTHER_TITLE_MAX_GY):
            continue
        compact = re.sub(r"\s+", "", str(cell.text))
        if sum(1 for ch in compact if ch.isalnum()) < 2:
            continue
        if not re.search(r"[\u4e00-\u9fff]", compact):
            continue
        confident.append(cell)
    confident.sort(key=lambda c: (c.gy, c.gx))
    clusters: list[list[TitleCell]] = []
    for cell in confident:
        if not clusters or abs(cell.gy - clusters[-1][0].gy) > OTHER_TITLE_ROW_TOLERANCE:
            clusters.append([cell])
        else:
            clusters[-1].append(cell)
    if not clusters:
        return ()
    # 只看最上方一行：标题在上、类型/标签在下，避免把属性标签行误当标题行。
    top = sorted(clusters[0], key=lambda c: c.gx)
    columns: list[TitleCell] = []
    for cell in top:
        if columns and cell.gx - columns[-1].gx < OTHER_TITLE_COLUMN_GAP:
            continue
        columns.append(cell)
    if len(columns) < OTHER_TITLE_MIN_COLUMNS:
        return ()
    if len({re.sub(r"\s+", "", str(c.text)) for c in columns}) < OTHER_TITLE_MIN_COLUMNS:
        return ()
    if columns[-1].gx - columns[0].gx < OTHER_TITLE_MIN_SPAN:
        return ()
    gaps = [b.gx - a.gx for a, b in zip(columns, columns[1:])]
    if max(gaps) - min(gaps) > OTHER_TITLE_MAX_GAP_DIFF:
        return ()
    if abs((columns[0].gx + columns[-1].gx) / 2.0 - 0.5) > OTHER_TITLE_CENTER_TOLERANCE:
        return ()
    return tuple(str(c.text).strip() for c in columns)


@dataclass(frozen=True)
class Observation:
    names: tuple[str, ...] = ()
    ids: tuple[int, ...] = ()
    scores: tuple[float, ...] = ()
    gx: tuple[float, ...] = ()
    ocr_ms: int = 0
    raw_texts: tuple[str, ...] = ()
    frame_size: tuple[int, int] = (0, 0)
    # 标题带中完整但不是合格海克斯候选组的一行标题；只作为“进入后续卡片界面”的证据。
    other_title_row: tuple[str, ...] = ()


class SlotConsensus:
    """逐槽更新器：每个槽位可单独刷新，整套三张未必能等到连续两帧完全一致。

    高置信度单槽新名称立即采纳；置信度较低时等同一槽位连续两次一致，抑制闪烁误读。
    """
    def __init__(self) -> None:
        self.base_ids: tuple[int, ...] = ()
        self.confirmed_names: list[str] = []
        self.confirmed_ids: list[int] = []
        self.pending_names: list[str] = []
        self.pending_counts: list[int] = []

    def reset(self, offer: OfferInfo) -> None:
        self.base_ids = tuple(offer.ids)
        self.confirmed_names = list(offer.names)
        self.confirmed_ids = list(offer.ids)
        self.pending_names = list(offer.names)
        self.pending_counts = [0] * len(offer.names)

    def observe(self, names: tuple[str, ...], ids: tuple[int, ...],
                scores: tuple[float, ...] | None = None) -> tuple[tuple[str, ...], tuple[int, ...]] | None:
        n = len(self.base_ids)
        if n < 2 or len(names) != n or len(ids) != n:
            return None
        changed = False
        for i in range(n):
            if names[i] == self.pending_names[i]:
                self.pending_counts[i] += 1
            else:
                self.pending_names[i] = names[i]
                self.pending_counts[i] = 1
            # 逐槽刷新是真实的新候选，不应被另外两槽的文字困住。
            # 高置信度单帧即可更新该槽；低置信度仍需连续两次一致。
            high_confidence = bool(scores is not None and len(scores) == n and float(scores[i]) >= 0.90)
            if (self.pending_counts[i] >= 2 or high_confidence) and names[i] != self.confirmed_names[i]:
                self.confirmed_names[i] = names[i]
                self.confirmed_ids[i] = int(ids[i])
                changed = True
        if not changed:
            return None
        return tuple(self.confirmed_names), tuple(self.confirmed_ids)


def enable_dpi_awareness() -> None:
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def find_game_client_rect() -> tuple[int, int, int, int] | None:
    """返回正在运行的游戏窗口客户区 (left, top, width, height)。"""
    found: list[tuple[int, str, int, int]] = []

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            if not re.match(r"^(League of Legends( \(TM\) Client)?|英雄联盟( \(TM\) 客户端)?)$", title.strip(), re.I):
                return True
            _, _, r, b = win32gui.GetClientRect(hwnd)
            if r < 800 or b < 500:
                return True
            # 优先包含 Client/客户端 的真正游戏窗口，而不是 LeagueClient 大厅。
            pref = 0 if ("Client" in title or "客户端" in title) else 1
            found.append((pref, title, hwnd, r * b))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        return None
    if not found:
        return None
    found.sort(key=lambda x: (x[0], -x[3]))
    _, title, hwnd, _ = found[0]
    try:
        l, t, r, b = win32gui.GetClientRect(hwnd)
        origin = win32gui.ClientToScreen(hwnd, (0, 0))
        w, h = r - l, b - t
        if w >= 800 and h >= 500:
            return int(origin[0]), int(origin[1]), int(w), int(h)
    except Exception:
        return None
    return None


class AugmentVision:
    def __init__(self, meta: MetaRepository, logger=None, debug_dir: Path | str | None = None):
        from rapidocr_onnxruntime import RapidOCR

        self.meta = meta
        self.logger = logger
        self.debug_dir = Path(debug_dir) if debug_dir else None
        # RapidOCR 默认 -1 会让 det/rec 会话各开满机20+个 ONNX 线程，持续推理时
        # 可占十几个 CPU 核心。这里限制为总共约2个推理线程，换取低占用；
        # 单次标题带 OCR 约1秒，连续两帧确认仍能在候选出现后约2秒内完成。
        cv2.setNumThreads(1)
        self.ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        self._sct = None
        self._debug_index = 0

    def _get_sct(self):
        if self._sct is None:
            try:
                self._sct = mss.MSS()
            except Exception:
                self._sct = mss.mss()
        return self._sct

    def _capture_roi(self, rect: tuple[int, int, int, int]) -> np.ndarray:
        left, top, width, height = rect
        rx, ry, rw, rh = TITLE_ROI
        region = {
            "left": int(left + width * rx),
            "top": int(top + height * ry),
            "width": max(8, int(width * rw)),
            "height": max(8, int(height * rh)),
        }
        shot = self._get_sct().grab(region)
        arr = np.asarray(shot)
        return np.ascontiguousarray(arr[:, :, :3])

    def _recognize(self, roi_bgr: np.ndarray, frame_size: tuple[int, int]) -> Observation:
        t0 = time.perf_counter()
        if roi_bgr.size == 0:
            return Observation()
        src_w, src_h = roi_bgr.shape[1], roi_bgr.shape[0]
        scale = max(1.0, min(4.0, OCR_TARGET_WIDTH / max(1, src_w)))
        up = cv2.resize(roi_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        res, _elapse = self.ocr(up, use_det=True, use_cls=False, use_rec=True)
        rows = res or []
        rx, ry, rw, rh = TITLE_ROI
        candidates = []
        raw_texts = []
        title_cells: list[TitleCell] = []
        for item in rows:
            try:
                box, text, score = item[0], str(item[1]), float(item[2])
                xs = [float(p[0]) for p in box]
                ys = [float(p[1]) for p in box]
                cx = sum(xs) / len(xs) / scale
                cy = sum(ys) / len(ys) / scale
            except Exception:
                continue
            raw_texts.append(text)
            if score < MIN_TEXT_SCORE:
                continue
            gx = rx + (cx / max(1, src_w)) * rw
            gy = ry + (cy / max(1, src_h)) * rh
            # 标题中心在卡面中间附近；排除两侧提示文字和极靠边的内容。
            if not (0.17 <= gx <= 0.83):
                continue
            title_cells.append(TitleCell(text=text, score=score, gx=gx, gy=gy))
            aid, match_score = self.meta.match_augment_text(text)
            if aid is None:
                continue
            candidates.append(
                {
                    "id": aid,
                    "text": text,
                    "gx": gx,
                    "gy": gy,
                    "score": score,
                    "match": match_score,
                }
            )

        # 标题同一水平行，而品质/标签/说明在其他行。选择匹配到最多不同海克斯的行。
        best_group: list[dict] = []
        best_key = (0, 0.0)
        for anchor in candidates:
            group = [c for c in candidates if abs(c["gy"] - anchor["gy"]) <= 0.014]
            # 同一位置/同名只保留一个。
            by_id: dict[int, dict] = {}
            for c in group:
                old = by_id.get(c["id"])
                if old is None or c["score"] > old["score"]:
                    by_id[c["id"]] = c
            key = (len(by_id), sum(c["match"] for c in by_id.values()) / max(1, len(by_id)))
            if key > best_key:
                best_key = key
                best_group = list(by_id.values())
        best_group.sort(key=lambda c: c["gx"])
        ms = int((time.perf_counter() - t0) * 1000)
        if len(best_group) < MIN_COLUMNS:
            # 没有形成“至少两张不同海克斯”的合格候选组。若此时标题带最上方是
            # 一行三列以上、高置信且互不相同的标题，把它作为后续卡片界面的证据；
            # 典型的弱误匹配（如“坚不可摧碎片”以0.82→坚不可破）不会否决这行证据。
            # 但只要有一条高置信海克斯匹配，就可能是换批次时只读出一张的候选项，保守地
            # 不作为后续界面证据。
            strong_augment = any(float(c["match"]) >= OTHER_TITLE_SUPPRESS_MATCH for c in candidates)
            other_row = () if strong_augment else find_other_title_row(title_cells)
            return Observation(ocr_ms=ms, raw_texts=tuple(raw_texts), frame_size=frame_size,
                               other_title_row=other_row)
        names = tuple(str(self.meta.augments_by_id[c["id"]]["name"]) for c in best_group)
        return Observation(
            names=names,
            ids=tuple(int(c["id"]) for c in best_group),
            scores=tuple(float(c["score"]) for c in best_group),
            gx=tuple(float(c["gx"]) for c in best_group),
            ocr_ms=ms,
            raw_texts=tuple(raw_texts),
            frame_size=frame_size,
        )

    def scan(self) -> Observation:
        rect = find_game_client_rect()
        if rect is None:
            sct = self._get_sct()
            primary = sct.monitors[1]
            rect = (primary["left"], primary["top"], primary["width"], primary["height"])
        left, top, width, height = rect
        roi = self._capture_roi(rect)
        if self.debug_dir:
            try:
                self.debug_dir.mkdir(parents=True, exist_ok=True)
                self._debug_index += 1
                cv2.imwrite(str(self.debug_dir / f"roi_{self._debug_index:04d}.png"), roi)
            except Exception:
                pass
        return self._recognize(roi, (width, height))

    def analyze_image(self, path: str | os.PathLike) -> Observation:
        """离线回放整张游戏截图（用于验证 OCR 标定）。"""
        im = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if im is None:
            raise FileNotFoundError(f"无法读取图像：{path}")
        h, w = im.shape[:2]
        rx, ry, rw, rh = TITLE_ROI
        x0, y0 = int(w * rx), int(h * ry)
        x1, y1 = int(w * (rx + rw)), int(h * (ry + rh))
        roi = np.ascontiguousarray(im[y0:y1, x0:x1])
        return self._recognize(roi, (w, h))


def vision_worker(
    shared: SharedState,
    meta: MetaRepository,
    stop_event: threading.Event,
    logger,
    debug_dir: str | None = None,
    pause_event: threading.Event | None = None,
) -> None:
    """游戏进行中循环截图 + OCR；连续两帧一致才更新候选，消失三帧后清除。"""
    # 先让窗口与监控完成启动；模型加载/首轮推理推迟到交互稳定的几秒之后。
    if stop_event.wait(1.8):
        return
    try:
        vision = AugmentVision(meta, logger, debug_dir=debug_dir)
        shared.set_vision_status("OCR 就绪")
        logger.info("vision: ready roi=%s", TITLE_ROI)
    except Exception as exc:
        shared.set_vision_status("OCR 初始化失败")
        logger.exception("vision: init failed: %s", exc)
        return

    last_raw: tuple[str, ...] | None = None
    stable = 0
    empties = 0
    suppressed: set[str] = set()
    last_log_sig = None
    last_other_log: tuple[str, ...] | None = None
    slot_consensus = SlotConsensus()
    last_frame_size: tuple[int, int] | None = None
    try:
        while not stop_event.is_set():
            if pause_event is not None and pause_event.is_set():
                shared.set_vision_status("已暂停 · 托盘可恢复")
                shared.clear_other_title_row()
                last_other_log = None
                stop_event.wait(0.15)
                continue
            game = shared.game()
            if not game.in_game:
                shared.set_offer(None)
                shared.clear_other_title_row()
                last_other_log = None
                last_raw, stable, empties = None, 0, 0
                shared.set_vision_status("待命 · 等待对局")
                stop_event.wait(0.25)
                continue
            cycle = time.perf_counter()
            try:
                obs = vision.scan()
            except Exception as exc:
                logger.warning("vision scan failed: %s", type(exc).__name__)
                shared.set_vision_status("OCR 暂时失败，重试中")
                stop_event.wait(0.6)
                continue
            if obs.frame_size and obs.frame_size != last_frame_size:
                last_frame_size = obs.frame_size
                resolution = detect_game_resolution(*obs.frame_size)
                logger.info("vision: auto-detected game client %sx%s profile=%s aspect=%s supported=%s",
                            resolution.width, resolution.height, resolution.profile,
                            resolution.aspect, resolution.supported)
            if obs.names:
                # 已形成合格海克斯候选组（包括换了一批）：后续界面证据必须作废。
                shared.clear_other_title_row()
                last_other_log = None
            elif obs.other_title_row:
                shared.set_other_title_row(obs.other_title_row)
                if obs.other_title_row != last_other_log:
                    logger.info("vision: non-augment card title row titles=%s", list(obs.other_title_row))
                    last_other_log = obs.other_title_row
            else:
                last_other_log = None
            current = shared.offer()
            if obs.names:
                observed_set = set(obs.names)
                if suppressed and observed_set <= suppressed:
                    # 已确认正在淡出的旧候选残影：等它完全消失或出现新名字。
                    last_raw, stable = None, 0
                    last_log_sig = obs.names
                    stop_event.wait(max(0.08, 0.36 - (time.perf_counter() - cycle)))
                    continue
                if suppressed and not observed_set <= suppressed:
                    suppressed.clear()
                if obs.names == last_raw:
                    stable += 1
                else:
                    last_raw = obs.names
                    stable = 1
                # 选完卡后的淡出或 OCR 偶尔漏读，可能只剩当前候选的子集；
                # 这不应被当成一次新的少量候选，按「正在消失」计数。
                fading = current is not None and set(obs.names) < set(current.names)
                if fading:
                    empties += 1
                    if empties >= 3:
                        suppressed = set(current.names)
                        shared.set_offer(None)
                        shared.set_vision_status("对局监控中")
                        logger.info("vision: faded candidates cleared")
                        last_raw, stable, empties = None, 0, 0
                else:
                    empties = 0
                    if stable >= 2 and (current is None or current.names != obs.names):
                        shared.set_offer(
                            OfferInfo(
                                names=obs.names,
                                ids=obs.ids,
                                scores=obs.scores,
                                gx=obs.gx,
                                captured_at=time.time(),
                                ocr_ms=obs.ocr_ms,
                                detected_count=len(obs.names),
                                frame_size=obs.frame_size,
                            )
                        )
                        shared.set_vision_status(f"已识别 {len(obs.names)} 张候选")
                        current = shared.offer()
                    # 逐槽更新：玩家可以连续刷新单个槽位，每次只改一张卡名，
                    # 不能要求整套三张连续两帧完全一致才发布新候选。
                    if current is not None and len(obs.names) == len(current.names) == len(obs.ids):
                        if slot_consensus.base_ids != tuple(current.ids) or len(slot_consensus.confirmed_names) != len(obs.names):
                            slot_consensus.reset(current)
                        refined = slot_consensus.observe(obs.names, obs.ids, obs.scores)
                        if refined is not None:
                            refined_names, refined_ids = refined
                            shared.set_offer(
                                OfferInfo(
                                    names=refined_names,
                                    ids=refined_ids,
                                    scores=obs.scores,
                                    gx=obs.gx if len(obs.gx) == len(obs.names) else current.gx,
                                    captured_at=time.time(),
                                    ocr_ms=obs.ocr_ms,
                                    detected_count=len(refined_names),
                                    frame_size=obs.frame_size,
                                )
                            )
                            logger.info("vision: slot candidates updated names=%s ids=%s",
                                        list(refined_names), list(refined_ids))
                            slot_consensus.reset(shared.offer())
                if obs.names != last_log_sig:
                    logger.info("vision: candidates=%s ocr_ms=%s scores=%s", list(obs.names), obs.ocr_ms, [round(s, 2) for s in obs.scores])
            else:
                last_raw, stable = None, 0
                suppressed.clear()
                if current is not None:
                    empties += 1
                    if empties >= 3:
                        shared.set_offer(None)
                        shared.set_vision_status("对局监控中")
                        logger.info("vision: candidates cleared")
                else:
                    shared.set_vision_status("对局监控中 · 等待海克斯")
            last_log_sig = obs.names
            elapsed = time.perf_counter() - cycle
            delay = max(0.08, 0.36 - elapsed)
            if current is None and obs.names == () and last_raw is None:
                # 没有候选时降低空转巡查频率；一旦出现文字，下一轮立即恢复连续确认。
                delay = max(delay, 0.65)
            stop_event.wait(delay)
    except Exception as exc:  # pragma: no cover
        logger.exception("vision worker crashed: %s", exc)
        shared.set_vision_status("OCR 线程异常")
