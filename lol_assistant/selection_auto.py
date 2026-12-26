"""自动确认已选海克斯：OCR逐槽识别候选，亮度与蓝按钮时序定位最终选择的卡位。

2026-12-18 实局/录像校准：
- 卡片发光是鼠标“悬停”效果，本身绝不等于选中；光标滑过不同卡会先后发光。
- 选卡后候选界面会整体关闭，OCR 约再滞后 1.6–2.8 秒才判定 cleared。
- 对四轮保存的真实画面回放：关闭前最后悬停卡位依次为右、左、中、中；
  与已确认的前三轮实际选择完全一致，第四轮待用户确认。
因此本检测器只做三阶段：
1. 候选稳定显示期间只记录最后悬停卡位（用于定位，不用来确认）；
2. OCR 报告候选消失后，反复在底部中央匹配“最小化后持续显示的蓝绿色按钮”模板；
   只要检测到该按钮，立即判定为玩家收起界面并丢弃，绝不记录；
3. 按钮不存在且候选缺席稳定约0.8秒后，才用关闭时最终候选表把最后高亮卡位映射成ID。
真正的位置来自关闭前最后悬停；候选ID来自最终稳定OCR，而不是悬停早期的旧ID。
低置信度不写入，仍可手动点选；自动记错可点 ✕ 撤销。

只读游戏客户区画面；不读取鼠标键盘、不注入、不读取游戏进程内存。
"""
from __future__ import annotations

import json
import os
import statistics
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
import mss
import numpy as np

from .resolution import detect_game_resolution
from .paths import app_home, bundle_root
from .state import OfferInfo, SharedState
from .vision import enable_dpi_awareness, find_game_client_rect

# 相对候选采集区域的归一化框：三卡实机标定的内部图标/文字区域。
# 四卡不套用这些框，而是按OCR标题中心动态计算（见 slots_for_offer）。
SLOTS = (
    (0.2087, 0.1579, 0.1510, 0.5263),
    (0.4241, 0.1579, 0.1510, 0.5263),
    (0.6394, 0.1579, 0.1510, 0.5263),
)
CAPTURE_REGION = (0.06, 0.16, 0.88, 0.66)
CAPTURE_INTERVAL = 0.125
# OCR cleared 可能由动画/短暂丢帧引起；候选缺席持续这么久才确认为真正关闭。
# OCR 已连续多帧读不到候选后才报告清空；清空后再观察约0.8秒即可。
# 真正最小化时蓝按钮从第一次检查起就存在并立即否决，不依赖这段等待。
CLOSE_SETTLE_SECONDS = 0.8
BUTTON_TEMPLATE_PATH = bundle_root() / "data" / "minimized_augment_button.png"
BUTTON_SCORE_THRESHOLD = 0.50
HOVER_MIN_VALUE = 38.0
HOVER_MIN_RATIO = 2.0
# 已有正常基线时，真正点亮应明显高于该卡自己的基线。
# 2026-12-19 实局错例：真实高亮约2.1秒后，左卡出现80.3的弱亮度异常，当时左卡
# 自身基线已升到78.7，当前值仅1.02倍；它靠卡间2.05倍越过了下限，错误覆盖中卡。
# 仅有数值日志，无法断定异常来自动画、地图光照还是界面变化；按自身基线判断不依赖成因。
HOVER_MIN_BASELINE_GAIN = 1.5
# 点击/悬停有时让多张卡一起泛光，卡间比值不到2.0，但目标卡相对自身基线仍暴涨。
# 这种高自身增益且绝对亮度高的帧同样应记录为最后高亮卡位。
HOVER_STRONG_SELF_GAIN = 2.5
HOVER_STRONG_MIN_VALUE = 100.0
# 蓝方块消失时刻即真正完成选择；只信任它消失前最后1秒内的高亮。
# OCR清空约滞后2秒，不能把更早的悬停卡位拿来提交。
HOVER_CONFIRM_WINDOW = 1.0
BUTTON_LOST_CONFIRM_CHECKS = 2
# 候选展开期间底部按钮会随动画明暗变化：实局仍展开时低分约0.40–0.48，高分约0.997；
# 真正选完后通常0.10–0.30。活动监测用较低阈值识别“仍存在”，提交后的否决仍用0.50。
ACTIVE_BUTTON_PRESENT_THRESHOLD = 0.36
# 已确认消失后，不能再用0.36附近的一次弱反弹恢复“按钮仍存在”：关闭动画/背景可能瞬间匹配到
# 0.37–0.41，从而覆盖真正点击时的lost_at，并让最后1秒窗口错过正确悬停。恢复必须达到原否决门槛；
# 弱反弹只记诊断，不重置首次消失时间。真实短暂回到0.99的轮次仍可恢复。
BUTTON_RESTORE_THRESHOLD = BUTTON_SCORE_THRESHOLD
HOVER_FALLBACK_MAX_AGE = 3.5
# OCR读到后续卡片标题行时，用它确认上一轮已选完；只接受本轮海克斯开始之后、
# 且足够新的证据。OCR清空确认需连续数帧，故窗口覆盖最后几帧的观察时间。
OTHER_SCREEN_EVIDENCE_MAX_AGE = 3.0
DEBUG_LOG_PATH = app_home() / "logs" / "selection-debug.jsonl"


class SelectionDebugLog:
    """本机结构化诊断；只记录亮度/候选ID/卡位/判定，不记录屏幕或账号信息。"""
    def __init__(self, path: Path = DEBUG_LOG_PATH, max_bytes: int = 3 * 1024 * 1024):
        self.path = path
        try:
            if path.exists() and path.stat().st_size > max_bytes:
                old = path.with_suffix(".jsonl.1")
                if old.exists():
                    old.unlink()
                path.replace(old)
        except OSError:
            pass

    def emit(self, event: str, **fields) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            row = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                   "pid": os.getpid(), "event": event, **fields}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except (OSError, TypeError, ValueError):
            pass


def minimized_button_score(frame_bgr: np.ndarray, template_bgr: np.ndarray,
                           client_size: tuple[int, int] | None = None) -> float:
    """底部中央蓝绿色按钮模板得分；0..1。

    client_size=None时frame_bgr是完整游戏客户区；传入(width,height)时frame_bgr
    可以只是底部搜索ROI，模板仍按完整客户区尺寸缩放。
    """
    if client_size is None:
        fh, fw = frame_bgr.shape[:2]
        x0, x1 = int(fw * 0.39), int(fw * 0.61)
        y0, y1 = int(fh * 0.70), int(fh * 0.86)
        roi = frame_bgr[y0:y1, x0:x1]
    else:
        fw, fh = int(client_size[0]), int(client_size[1])
        roi = frame_bgr
    th, tw = template_bgr.shape[:2]
    # 模板采自 2560×1440 实机；其他 16:9 分辨率按比例缩放。
    tw2 = max(8, int(round(tw * fw / 2560.0)))
    th2 = max(8, int(round(th * fh / 1440.0)))
    t = template_bgr if (tw2, th2) == (tw, th) else cv2.resize(template_bgr, (tw2, th2), interpolation=cv2.INTER_AREA)
    if roi.shape[0] < th2 or roi.shape[1] < tw2:
        return 0.0
    result = cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED)
    _, maximum, _, _ = cv2.minMaxLoc(result)
    return float(maximum) if np.isfinite(maximum) else 0.0


def slots_for_offer(offer: OfferInfo) -> tuple[tuple[float, float, float, float], ...] | None:
    """按本轮候选数返回卡位内部采样框（归一化到2252×950采集区域）。

    三卡使用实机标定的固定框；四卡按OCR给出的四个标题中心动态计算等宽框，
    不把三卡坐标硬套四卡。缺少可信位置时返回None，宁可不自动识别。
    """
    n = len(offer.ids)
    if n == 3:
        return SLOTS
    if n == 4 and len(offer.gx) == 4:
        gx = [float(x) for x in offer.gx]
        if not all(0.10 < x < 0.90 for x in gx) or any(b - a < 0.06 for a, b in zip(gx, gx[1:])):
            return None
        # 标题中心从整屏归一化坐标换到采集区域坐标。
        centers = [(g - CAPTURE_REGION[0]) / CAPTURE_REGION[2] for g in gx]
        gaps = sorted(b - a for a, b in zip(centers, centers[1:]))
        spacing = gaps[len(gaps) // 2]
        width = max(0.085, min(0.151, spacing * 0.70))
        ry, rh = SLOTS[0][1], SLOTS[0][3]
        return tuple((c - width / 2, ry, width, rh) for c in centers)
    return None


def measure_card_brightness(frame_bgr: np.ndarray,
                            slots: tuple[tuple[float, float, float, float], ...] = SLOTS) -> list[float]:
    """各卡内部区域下采样后的 HSV-V 均值。只转换小样本，避免全核CPU热点。"""
    h, w = frame_bgr.shape[:2]
    values: list[float] = []
    for rx, ry, rw, rh in slots:
        x0, x1 = int(w * rx), int(w * (rx + rw))
        y0, y1 = int(h * ry), int(h * (ry + rh))
        # 采样密度按目标网格自适应：1440p大约每4像素取一点，共约125×85点；
        # 1080p约3像素、4K约6像素，各分辨率都取约1万个点，均值阈值才可直接比较。
        sx = max(1, int(round((x1 - x0) / 85.0)))
        sy = max(1, int(round((y1 - y0) / 125.0)))
        sampled = np.ascontiguousarray(frame_bgr[y0:y1:sy, x0:x1:sx])
        if sampled.size:
            small = cv2.cvtColor(sampled, cv2.COLOR_BGR2HSV)
            values.append(float(small[:, :, 2].mean()))
        else:
            values.append(0.0)
    return values


def detect_animation_index(values: list[float], baseline: list[float]) -> int | None:
    """检测当前哪张卡处于高亮脉冲（仅卡位指针，不是选中确认；支持三/四卡）。"""
    n = len(values)
    if n < 2 or len(baseline) != n:
        return None
    chosen = max(range(n), key=lambda i: values[i])
    v = values[chosen]
    other = max(values[i] for i in range(n) if i != chosen)
    base_c = baseline[chosen]
    if v < 50.0 or base_c <= 1.0:
        return None
    if v < 2.5 * (other + 1.0) or v < 1.20 * base_c:
        return None
    brighter = v >= 1.45 * base_c
    others_dim = all(values[i] <= 0.60 * baseline[i] for i in range(n) if i != chosen)
    return chosen if brighter or others_dim else None


def detect_hover_without_baseline(values: list[float], baseline: list[float] | None = None) -> int | None:
    """首帧也能判断：只要一张卡明显压过另外两张，就是已悬停，不需要正常基线。

    修复重启后OCR较慢、鼠标已停在卡上时基线被高亮污染而漏识别的问题。
    """
    n = len(values)
    if n < 2:
        return None
    chosen = max(range(n), key=lambda i: values[i])
    v = values[chosen]
    other = max(values[i] for i in range(n) if i != chosen)
    # 不同稀有度/卡面底色会使高亮均值波动；关键是一张明显压过另外两张。
    # 今天4轮正常基线最高/次高约1.04–1.28倍，最弱一次真实悬停峰值仍为2.525倍；
    # 下限取38/2.0，为较暗卡面或动画上升沿留余量，同时仍远高于自然卡面差异。
    if v < HOVER_MIN_VALUE:
        return None
    if baseline is not None and len(baseline) == n and baseline[chosen] > 1.0:
        gain = v / baseline[chosen]
        dominant = v >= HOVER_MIN_RATIO * (other + 1.0)
        # 防止画面整体/局部亮度漂移时，某张卡只因其他卡变暗而“相对最亮”被误判。
        if dominant and gain >= HOVER_MIN_BASELINE_GAIN:
            return chosen
        # 2026-12-19新错例：右槽245.1/自身基线38.9=6.3倍，中槽也泛光到142，
        # 卡间仅1.71倍。高自身增益+高绝对亮度明确说明右槽被点亮，不能漏掉。
        if v >= HOVER_STRONG_MIN_VALUE and gain >= HOVER_STRONG_SELF_GAIN:
            return chosen
        return None
    return chosen if v >= HOVER_MIN_RATIO * (other + 1.0) else None


def select_window_hover(events, lost_at: float | None, now: float) -> tuple[dict | None, str]:
    """从已接受高亮中选最终卡位：优先蓝方块消失前1秒窗口，取自身基线增益最高的峰值。

    不能取窗口里最后更新的帧：点击后的画面变化（卡面光效，或界面消失后露出的地图底色，
    无截图时不能确定是哪一种）可能让其他框后来更高；选中卡在点击瞬间通常已有更高的
    相对自身基线峰值（例如6.47倍 vs 4.19倍）。
    """
    if lost_at is not None:
        start = float(lost_at) - HOVER_CONFIRM_WINDOW
        eligible = [e for e in events if start <= e["at"] <= lost_at]
        basis = "button_window"
    else:
        eligible = [e for e in events if now - e["at"] <= HOVER_FALLBACK_MAX_AGE]
        basis = "recent_fallback"
    if not eligible:
        return None, basis
    return max(eligible, key=lambda e: (float(e.get("gain", 0.0)), float(e.get("peak_value", 0.0)))), basis


def update_button_presence(state: dict, score: float, now: float) -> str | None:
    """用滞回门槛更新候选界面的蓝按钮状态，返回 seen/reappeared/disappeared/weak-rebound/None。

    展开期间允许0.36以上的低分保持“仍存在”；首次消失需连续两次低分。
    已消失后，只有达到0.50的强匹配才能撤销lost_at，0.36–0.50的弱反弹不清除首次消失时间。
    """
    score = float(score)
    if score >= ACTIVE_BUTTON_PRESENT_THRESHOLD:
        if state.get("seen_at") is None:
            state.update({"seen_at": now, "lost_at": None, "low_checks": 0})
            return "seen"
        if state.get("lost_at") is not None:
            if score >= BUTTON_RESTORE_THRESHOLD:
                state.update({"lost_at": None, "seen_at": now, "low_checks": 0})
                return "reappeared"
            # 关闭动画/背景的弱匹配：保留第一次真实消失的时刻，不重新开放悬停采样窗口。
            return "weak-rebound"
        state.update({"seen_at": now, "low_checks": 0})
        return None
    if state.get("seen_at") is not None and state.get("lost_at") is None:
        low_checks = int(state.get("low_checks", 0)) + 1
        state["low_checks"] = low_checks
        if low_checks >= BUTTON_LOST_CONFIRM_CHECKS:
            state["lost_at"] = now
            return "disappeared"
    return None


def other_screen_evidence_fresh(titles: tuple[str, ...], observed_at: float,
                                round_started: float, now: float) -> bool:
    """后续卡片标题行是否足以佐证本轮已结束：非空、属于本轮、观察时间足够新。"""
    if not titles:
        return False
    try:
        at = float(observed_at)
        started = float(round_started)
        current = float(now)
    except (TypeError, ValueError):
        return False
    return at >= started and current - at <= OTHER_SCREEN_EVIDENCE_MAX_AGE


def reset_incompatible_baseline(history, slot_count: int) -> bool:
    """候选数量(亮度列数)变化时清掉不兼容基线，返回是否清理。

    实局2026-12-26：三卡基线只有3列，OCR短暂把它当成4张后，旧代码用x[3]取基线
    直接IndexError杀死整个自动选卡线程。四卡→三卡也必须清，否则会拿四列位置算出的
    基线套在三列位置上。同数量时保留正常基线，不改变原有判定。
    """
    if not history:
        return False
    try:
        count = int(slot_count)
        incompatible = any(len(row) != count for row in history)
    except (TypeError, ValueError):
        incompatible = True
    if not incompatible:
        return False
    history.clear()
    return True


class SelectionAnimationDetector(threading.Thread):
    def __init__(self, shared: SharedState, stop_event: threading.Event, logger,
                 pause_event: threading.Event | None = None):
        super().__init__(name="selection-animation", daemon=True)
        self.shared = shared
        self.stop_event = stop_event
        self.logger = logger
        self.pause_event = pause_event
        self._button_template = cv2.imread(str(BUTTON_TEMPLATE_PATH), cv2.IMREAD_COLOR)

    def run(self) -> None:
        """线程入口：单帧/采样异常只记录并重启采样循环，不把整局自动选卡线程带走。"""
        while not self.stop_event.is_set():
            try:
                self._run_loop()
            except Exception as exc:
                self.logger.exception("selection-auto: sampling loop failed: %s: %s; restarting in 0.3s",
                                      type(exc).__name__, exc)
                try:
                    SelectionDebugLog().emit("worker-restart", error=f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
                self.stop_event.wait(0.3)

    def _run_loop(self) -> None:
        enable_dpi_awareness()
        try:
            sct = mss.MSS()
        except Exception:
            sct = mss.mss()
        baseline_history: deque[list[float]] = deque(maxlen=9)
        round_key: tuple[int, ...] | None = None
        # 本轮第一次悬停出现时冻结的候选；高亮/淡出期间 OCR 可能改名，绝不能用那时的ID映射。
        frozen_ids: tuple[int, ...] | None = None
        frozen_names: tuple[str, ...] = ()
        last_hover: dict | None = None
        pending: dict | None = None
        cached_rect: tuple[int, int, int, int] | None = None
        rect_checked_at = 0.0
        next_try = 0.0
        last_hover_log: tuple | None = None
        last_values: list[float] | None = None
        best_contrast = 0.0
        debug = SelectionDebugLog()
        round_seq = 0
        round_started = 0.0
        round_samples: deque[dict] = deque(maxlen=160)
        round_offer_updates: list[dict] = []
        round_max_ratio = 0.0
        round_max_ratio_slot: int | None = None
        last_offer_sig: tuple | None = None
        last_resolution_sig: tuple[int, int] | None = None
        button_state = {"seen_at": None, "lost_at": None, "last_score": None,
                        "low_checks": 0, "checks": 0}
        hover_events: deque[dict] = deque(maxlen=256)
        def reset_button_tracking() -> None:
            button_state.update({"seen_at": None, "lost_at": None, "last_score": None,
                                 "low_checks": 0, "checks": 0})
            hover_events.clear()
        self.logger.info("selection-auto: armed (deferred hover -> close confirmation)")
        debug.emit("armed", hover_min_value=HOVER_MIN_VALUE, hover_min_ratio=HOVER_MIN_RATIO, close_settle_s=CLOSE_SETTLE_SECONDS,
                   button_threshold=BUTTON_SCORE_THRESHOLD, template=str(BUTTON_TEMPLATE_PATH.name),
                   confirm_window_s=HOVER_CONFIRM_WINDOW)
        while not self.stop_event.is_set():
            if self.pause_event is not None and self.pause_event.is_set():
                # 暂停期间不采样、不提交、不猜测；待确认状态一并作废，恢复后重新观察候选。
                round_key, frozen_ids, frozen_names, last_hover, pending = None, None, (), None, None
                baseline_history.clear()
                reset_button_tracking()
                last_hover_log = None
                best_contrast = 0.0
                self.stop_event.wait(0.12)
                continue
            if not self.shared.game().in_game:
                if round_key is not None:
                    debug.emit("round-abandoned", round=round_seq, reason="left_game_or_state_reset")
                round_key, frozen_ids, frozen_names, last_hover, pending = None, None, (), None, None
                baseline_history.clear()
                last_offer_sig = None
                reset_button_tracking()
                self.stop_event.wait(0.18)
                continue
            now = time.monotonic()
            offer: OfferInfo | None = self.shared.offer()
            if offer is None:
                # 从最近有效高亮中选最终卡位：蓝方块消失前1秒窗口内取最高相对基线峰值，
                # 不是取窗口里最后更新的卡。点击瞬间选中卡峰值最高；之后其他框变亮不覆盖它。
                lost_at = button_state.get("lost_at")
                if pending is None and round_key is not None:
                    chosen_hover, basis = select_window_hover(hover_events, lost_at, now)
                    if chosen_hover is not None:
                        last_hover = chosen_hover
                    else:
                        if hover_events:
                            latest = max(hover_events, key=lambda e: e["at"])
                            age = (float(lost_at) - float(latest["at"])) if lost_at is not None else now - float(latest["at"])
                            self.logger.info("selection-auto: stale hover rejected; no candidate in window basis=%s newest_slot=%s newest_age_ms=%s",
                                             basis, latest["index"], int(age * 1000))
                            debug.emit("stale-hover-rejected", round=round_seq, basis=basis,
                                       newest_slot=latest["index"], newest_age_ms=int(age * 1000),
                                       window_ms=int(HOVER_CONFIRM_WINDOW * 1000),
                                       newest_values=latest.get("values"))
                        last_hover = None
                # OCR 刚报告候选消失：暂存窗口峰值卡位，观察界面是否真的保持关闭。
                if pending is None and last_hover is not None:
                    # 卡位来自窗口峰值；名称/ID必须用界面关闭时最后一次稳定候选表。
                    # 实局反例：中间位初读为“巨人杀手1195”，重掷/OCR修正后终读为
                    # “炼狱导管1045”。只用悬停早期快照会把正确卡位映射成旧ID。
                    snap = self.shared.snapshot()
                    final_offer = snap[6] or snap[2]
                    ids_final = tuple(int(x) for x in final_offer.ids) if final_offer is not None else last_hover["ids"]
                    names_final = tuple(final_offer.names) if final_offer is not None else last_hover["names"]
                    pending = {"started": now, **last_hover, "ids": ids_final, "names": names_final,
                               "hover_snapshot_ids": list(last_hover["ids"]),
                               "selection_basis": basis, "button_lost_at": lost_at,
                               "indicator_checks": 0, "last_indicator_score": 0.0}
                    win_start = (float(lost_at) - HOVER_CONFIRM_WINDOW) if lost_at is not None else now - HOVER_FALLBACK_MAX_AGE
                    win_end = float(lost_at) if lost_at is not None else now
                    window_events = [{"t_ms": int((e["at"] - round_started) * 1000), "slot": e["index"],
                                      "gain": round(float(e["gain"]), 3), "peak_value": round(float(e["peak_value"]), 1)}
                                     for e in hover_events if win_start <= e["at"] <= win_end]
                    self.logger.info("selection-auto: close-observed pending slot=%s augment=%s age_ms=%s basis=%s peak_gain=%.2f",
                                     pending["index"], pending["ids"][pending["index"]] if pending["index"] < len(pending["ids"]) else "?",
                                     int((now - pending["at"]) * 1000), basis, float(pending.get("gain", 0.0)))
                    debug.emit("pending", round=round_seq, slot=pending["index"],
                               final_ids=list(pending["ids"]), final_names=list(pending["names"]),
                               hover_snapshot_ids=pending.get("hover_snapshot_ids"),
                               hover_age_ms=int((now - pending["at"]) * 1000),
                               hover_values=pending.get("values"), offer_updates=round_offer_updates,
                               sampled_frames=len(round_samples),
                               peak_ratio=round(round_max_ratio, 3), peak_ratio_slot=round_max_ratio_slot,
                               hover_candidate_samples=sorted(round_samples, key=lambda x: -x["ratio"])[:8],
                               last_samples=list(round_samples)[-4:],
                               button_score_last=button_state.get("last_score"),
                               selection_basis=basis,
                               button_lost_ms=(int((float(lost_at) - round_started) * 1000) if lost_at is not None else None),
                               peak_gain=round(float(last_hover.get("gain", 0.0)), 3),
                               window_hover_events=window_events)
                elif pending is None and round_key is not None and last_hover is None:
                    self.logger.info("selection-auto: close-without-hover last_values=%s best_intercard_ratio=%.2f",
                                     last_values, best_contrast)
                    debug.emit("close-without-hover", round=round_seq, last_values=last_values,
                               best_intercard_ratio=round(best_contrast, 3), sampled_frames=len(round_samples),
                               max_top_brightness=max((max(x["values"]) for x in round_samples), default=None),
                               best_ratio_slot=round_max_ratio_slot,
                               top_samples=sorted(round_samples, key=lambda x: -x["ratio"])[:8],
                               last_samples=list(round_samples)[-5:], offer_updates=round_offer_updates)
                if pending is not None:
                    # 候选消失后，OCR若已读到另一组高置信卡片标题，说明上一轮已结束并
                    # 进入后续界面（例如属性锻造器）。此时蓝按钮仍可能高分，不能再用它
                    # 否决；优先提交刚才的待提交卡位。正常的蓝按钮下降路径保持不变。
                    evidence_titles, evidence_at = self.shared.other_title_row_evidence()
                    if (not pending.get("other_title_row")
                            and other_screen_evidence_fresh(evidence_titles, evidence_at, round_started, now)):
                        pending["other_title_row"] = tuple(evidence_titles)
                        pending["other_title_evidence_at"] = evidence_at
                        self.logger.info("selection-auto: other card title row observed titles=%s; confirming previous selection",
                                         list(evidence_titles))
                    # 蓝色按钮出现＝玩家只是收起了候选界面，绝不是选中，立即否决并忘掉本轮。
                    if (not pending.get("other_title_row")
                            and now >= pending.get("next_indicator_check", 0.0) and self._button_template is not None):
                        pending["next_indicator_check"] = now + 0.14
                        if cached_rect is None:
                            cached_rect = find_game_client_rect()
                        if cached_rect is not None:
                            l, t, w, h = cached_rect
                            try:
                                full = np.asarray(sct.grab({"left": l, "top": t, "width": w, "height": h}))
                                full_bgr = np.ascontiguousarray(full[:, :, :3])
                                score = minimized_button_score(full_bgr, self._button_template)
                                pending["last_indicator_score"] = round(score, 3)
                                debug.emit("indicator-check", round=round_seq, elapsed_ms=int((now - pending["started"]) * 1000),
                                           score=round(score, 4), threshold=BUTTON_SCORE_THRESHOLD,
                                           minimized=score >= BUTTON_SCORE_THRESHOLD)
                                if score >= BUTTON_SCORE_THRESHOLD:
                                    self.logger.info("selection-auto: MINIMIZED indicator detected score=%.3f; discard slot=%s (not selected)",
                                                     score, pending["index"])
                                    debug.emit("minimized-veto", round=round_seq, slot=pending["index"],
                                               score=round(score, 4), threshold=BUTTON_SCORE_THRESHOLD,
                                               final_ids=list(pending["ids"]), final_names=list(pending["names"]),
                                               hover_values=pending.get("values"),
                                               hover_age_ms=int((now - pending["at"]) * 1000))
                                    pending, last_hover, frozen_ids, frozen_names, round_key = None, None, None, (), None
                                    baseline_history.clear()
                                    reset_button_tracking()
                                    self.stop_event.wait(0.08)
                                    continue
                                pending["indicator_checks"] += 1
                            except Exception:
                                pass
                    other_confirmed = bool(pending.get("other_title_row"))
                    if other_confirmed or (now - pending["started"] >= CLOSE_SETTLE_SECONDS
                                           and pending.get("indicator_checks", 0) >= 3):
                        ids = pending["ids"]
                        idx = int(pending["index"])
                        if 0 <= idx < len(ids):
                            aid = int(ids[idx])
                            changed = self.shared.auto_select_augment(aid)
                            self.shared.set_auto_status("自动识别：屏幕卡位已确认", priority=2)
                            confirmation = "other-title-row" if other_confirmed else "button-closed"
                            self.logger.info("selection-auto: COMMIT slot=%s augment=%s name=%s final_ids=%s hover_snapshot_ids=%s hover_age_ms=%s min_button_score=%s confirmation=%s new=%s",
                                             idx, aid, pending["names"][idx] if idx < len(pending["names"]) else "?",
                                             list(ids), pending.get("hover_snapshot_ids"),
                                             int((pending["started"] - pending["at"]) * 1000),
                                             pending.get("last_indicator_score"), confirmation, changed)
                            debug.emit("commit", round=round_seq, slot=idx, augment_id=aid,
                                       augment_name=pending["names"][idx] if idx < len(pending["names"]) else "?",
                                       final_ids=list(ids), final_names=list(pending["names"]),
                                       hover_snapshot_ids=pending.get("hover_snapshot_ids"),
                                       hover_values=pending.get("values"), hover_age_ms=int((pending["started"] - pending["at"]) * 1000),
                                       indicator_checks=pending.get("indicator_checks"),
                                       min_button_score=pending.get("last_indicator_score"),
                                       sampled_frames=len(round_samples),
                                       peak_ratio=round(round_max_ratio, 3), peak_ratio_slot=round_max_ratio_slot,
                                       confirmation=confirmation,
                                       other_title_row=list(pending.get("other_title_row") or ()), new=changed)
                            if other_confirmed:
                                self.shared.clear_other_title_row()
                        pending, last_hover, frozen_ids, frozen_names, round_key = None, None, None, (), None
                        baseline_history.clear()
                        reset_button_tracking()
                        last_hover_log = None
                        best_contrast = 0.0
                    self.stop_event.wait(0.07)
                    continue
                # 没有待提交的悬停，离局/候选未出现：清空本轮临时状态。
                round_key, frozen_ids, frozen_names, last_hover = None, None, (), None
                baseline_history.clear()
                reset_button_tracking()
                last_hover_log = None
                best_contrast = 0.0
                self.stop_event.wait(0.06)
                continue

            if pending is not None:
                # OCR 之前误报 cleared，候选界面其实还在：取消，不写入。
                self.logger.info("selection-auto: pending canceled; candidates reappeared")
                debug.emit("pending-cancel", round=round_seq, reason="candidates_reappeared",
                           pending_slot=pending.get("index"), indicator_checks=pending.get("indicator_checks"))
                pending, last_hover, frozen_ids, frozen_names, round_key = None, None, None, (), None
                baseline_history.clear()
                reset_button_tracking()
            key = tuple(int(x) for x in offer.ids)
            if round_key is None:
                round_key = key
                round_seq += 1
                round_started = now
                round_samples.clear()
                round_offer_updates = [{"t_ms": 0, "names": list(offer.names), "ids": list(offer.ids)}]
                round_max_ratio = 0.0
                round_max_ratio_slot = None
                last_offer_sig = (tuple(offer.names), key)
                baseline_history.clear()
                last_hover = None
                last_hover_log = None
                best_contrast = 0.0
                reset_button_tracking()
                debug.emit("round-start", round=round_seq, champion_id=self.shared.game().champion_id,
                           names=list(offer.names), ids=list(offer.ids))
            elif (tuple(offer.names), key) != last_offer_sig:
                last_offer_sig = (tuple(offer.names), key)
                update = {"t_ms": int((now - round_started) * 1000), "names": list(offer.names), "ids": list(offer.ids)}
                round_offer_updates.append(update)
                debug.emit("offer-update", round=round_seq, **update)
            slots = slots_for_offer(offer)
            if slots is None:
                self.stop_event.wait(0.06)
                continue

            if now < next_try:
                self.stop_event.wait(min(0.03, next_try - now))
                continue
            next_try = now + CAPTURE_INTERVAL
            if cached_rect is None or now - rect_checked_at >= 1.0:
                cached_rect = find_game_client_rect()
                rect_checked_at = now
            if cached_rect is None:
                continue
            l, t, w, h = cached_rect
            if (w, h) != last_resolution_sig:
                last_resolution_sig = (w, h)
                resolution = detect_game_resolution(w, h)
                self.logger.info("selection-auto: auto-detected game client %sx%s profile=%s aspect=%s supported=%s",
                                 w, h, resolution.profile, resolution.aspect, resolution.supported)
                debug.emit("resolution-detected", **resolution.as_dict())
            rx, ry, rw, rh = CAPTURE_REGION
            region = {"left": int(l + w * rx), "top": int(t + h * ry),
                      "width": max(16, int(w * rw)), "height": max(16, int(h * rh))}
            try:
                shot = np.asarray(sct.grab(region))
                frame = np.ascontiguousarray(shot[:, :, :3])
                values = measure_card_brightness(frame, slots)
            except Exception:
                continue
            # 候选展开期间蓝方块持续可见；它的消失时刻才是真正选择完成。
            # 只取底部小条模板匹配，不额外全屏截图，也不用它来判断选中了哪张。
            if self._button_template is not None:
                bx0, bx1 = int(w * 0.39), int(w * 0.61)
                by0, by1 = int(h * 0.70), int(h * 0.86)
                try:
                    broi = np.asarray(sct.grab({"left": l + bx0, "top": t + by0,
                                                "width": bx1 - bx0, "height": by1 - by0}))
                    bgr = np.ascontiguousarray(broi[:, :, :3])
                    bscore = minimized_button_score(bgr, self._button_template, client_size=(w, h))
                    button_state["checks"] += 1
                    button_state["last_score"] = round(bscore, 3)
                    button_event = update_button_presence(button_state, bscore, now)
                    if button_event == "seen":
                        self.logger.info("selection-auto: active blue button seen score=%.3f", bscore)
                        debug.emit("button-seen", round=round_seq, score=round(bscore, 4),
                                   t_ms=int((now - round_started) * 1000))
                    elif button_event == "reappeared":
                        # 只有强匹配才撤销“消失”；继续正常采样。
                        debug.emit("button-reappeared", round=round_seq, score=round(bscore, 4),
                                   t_ms=int((now - round_started) * 1000))
                    elif button_event == "weak-rebound":
                        # 不改变lost_at；记录证据便于以后回放调参。
                        lost_at = button_state.get("lost_at")
                        debug.emit("button-weak-rebound", round=round_seq, score=round(bscore, 4),
                                   t_ms=int((now - round_started) * 1000),
                                   restore_threshold=BUTTON_RESTORE_THRESHOLD,
                                   retained_lost_ms=(int((lost_at - round_started) * 1000)
                                                     if lost_at is not None else None))
                    elif button_event == "disappeared":
                        self.logger.info("selection-auto: active blue button disappeared score=%.3f; hover_window_start=%sms",
                                         bscore, int((now - HOVER_CONFIRM_WINDOW - round_started) * 1000))
                        debug.emit("button-disappeared", round=round_seq, score=round(bscore, 4),
                                   t_ms=int((now - round_started) * 1000),
                                   window_ms=int(HOVER_CONFIRM_WINDOW * 1000),
                                   last_hover_slot=(last_hover or {}).get("index"),
                                   last_hover_age_ms=(int((now - last_hover["at"]) * 1000) if last_hover else None))
                except Exception:
                    pass
            last_values = [round(x, 1) for x in values]
            top_values = sorted(values, reverse=True)
            frame_ratio = top_values[0] / (top_values[1] + 1.0)
            frame_top_slot = max(range(len(values)), key=lambda i: values[i])
            baseline_reset = reset_incompatible_baseline(baseline_history, len(values))
            if baseline_reset:
                self.logger.info("selection-auto: card count changed; reset brightness baseline values=%s slots=%s",
                                 last_values, len(values))
                debug.emit("baseline-reset", round=round_seq, slots=len(values), values=last_values)
                # 不同卡位的悬停历史不能混用；旧布局的候选卡位不能拿来映射新布局。
                hover_events.clear()
                last_hover = None
                last_hover_log = None
                frozen_ids, frozen_names = None, ()
            best_contrast = max(best_contrast, frame_ratio)
            if frame_ratio > round_max_ratio:
                round_max_ratio = frame_ratio
                round_max_ratio_slot = frame_top_slot
            diag_baseline = ([round(float(statistics.median(x[i] for x in baseline_history)), 1) for i in range(len(values))]
                             if baseline_history else None)
            round_samples.append({"t_ms": int((now - round_started) * 1000), "values": last_values,
                                  "ratio": round(frame_ratio, 3), "top_slot": frame_top_slot,
                                  "baseline": diag_baseline,
                                  "offer_ids": list(key)})
            hover: int | None = None
            if len(baseline_history) >= 2:
                baseline = [float(statistics.median(x[i] for x in baseline_history)) for i in range(len(values))]
                hover = detect_animation_index(values, baseline)
            if hover is None:
                # 首轮/重启后：基线可能还没建立，或鼠标一开始就悬停在卡上；
                # 直接用卡与卡之间的亮度对比判断，高亮帧绝不进入基线。
                hover = detect_hover_without_baseline(values, diag_baseline)
            if hover is not None and button_state.get("lost_at") is None:
                if frozen_ids is None:
                    # 首次悬停前的 offer 快照；仅用于旧ID诊断，最终映射使用关闭时稳定候选。
                    frozen_ids, frozen_names = key, tuple(offer.names)
                gain = (values[hover] / diag_baseline[hover]
                        if diag_baseline and diag_baseline[hover] > 1.0 else frame_ratio)
                event = {"at": now, "index": hover, "ids": frozen_ids, "names": frozen_names,
                         "values": [round(x, 1) for x in values],
                         "gain": float(gain), "peak_value": float(values[hover])}
                hover_events.append(event)
                last_hover = event
                sig = (hover, tuple(last_values))
                if sig != last_hover_log:
                    last_hover_log = sig
                    self.logger.info("selection-auto: hover-observed slot=%s values=%s baseline=%s",
                                     hover, last_values,
                                     [round(float(statistics.median(x[i] for x in baseline_history)), 1)
                                       for i in range(len(values))] if baseline_history else None)
                debug.emit("hover-pass", round=round_seq, slot=hover, values=last_values,
                           ratio=round(frame_ratio, 3), baseline=diag_baseline, offer_ids=list(key),
                           baseline_gain=(round(values[hover] / diag_baseline[hover], 3)
                                          if diag_baseline and diag_baseline[hover] > 0 else None),
                           t_ms=int((now - round_started) * 1000))
                # 悬停帧不进入正常基线。
                self.stop_event.wait(0.02)
                continue
            baseline_history.append(values)
        self.logger.info("selection-auto: stopped")
