"""单屏精简宽面板的纯几何：检测禁区、可用工作区和安全落点。

这里不依赖 Tk/Windows，传入游戏客户区和显示器工作区即可测试。
所有坐标都是屏幕物理像素，矩形为 (left, top, right, bottom)，右下为开区间。
"""
from __future__ import annotations

from statistics import median

from .display_layout import Monitor, Rect
from .selection_auto import CAPTURE_REGION, SLOTS
from .vision import TITLE_ROI

# 单屏紧凑宽面板在 1080p 与完整竖面板同宽（464px）；实际按游戏画面高度相对 1080 缩放。
COMPACT_REFERENCE_WIDTH = 464
COMPACT_SIDE_MARGIN = 20
COMPACT_TOP_MARGIN = 6
COMPACT_SAFETY_GAP = 8
COMPACT_MIN_SCALE = 0.80
COMPACT_MAX_SCALE = 3.0

# 2026-12-19 实机四卡截图 OCR 得到的四个标题中心（整屏归一化坐标）。
# 三卡框是固定的；四卡位置由标题中心动态算，但面板避让时还没识别出新候选，
# 所以用实测四卡位置参与禁区计算，避免面板放在四卡边上的采样槽上。
FOUR_CARD_TITLE_CENTERS = (
    0.2126260071992874,
    0.4045614838600159,
    0.5956149101257324,
    0.7871975421905518,
)


def _norm_rect(game_rect: Rect, rx: float, ry: float, rw: float, rh: float) -> Rect:
    left, top, right, bottom = (int(v) for v in game_rect)
    width, height = right - left, bottom - top
    x0 = left + int(width * rx)
    y0 = top + int(height * ry)
    w = max(1, int(width * rw))
    h = max(1, int(height * rh))
    return x0, y0, x0 + w, y0 + h


def ocr_title_band(game_rect: Rect) -> Rect:
    """和 AugmentVision._capture_roi 使用同一组归一化比例。"""
    return _norm_rect(game_rect, *TITLE_ROI)


def blue_button_roi(game_rect: Rect) -> Rect:
    """和 candidate_presence / selection_auto 取同一个底部中央蓝按钮搜索区。"""
    left, top, right, bottom = (int(v) for v in game_rect)
    width, height = right - left, bottom - top
    x0, x1 = left + int(width * 0.39), left + int(width * 0.61)
    y0, y1 = top + int(height * 0.70), top + int(height * 0.86)
    return x0, y0, x1, y1


def three_card_slots(game_rect: Rect) -> tuple[Rect, ...]:
    crx, cry, crw, crh = CAPTURE_REGION
    return tuple(_norm_rect(game_rect, crx + rx * crw, cry + ry * crh, rw * crw, rh * crh)
                 for rx, ry, rw, rh in SLOTS)


def four_card_slots(game_rect: Rect, centers: tuple[float, ...] = FOUR_CARD_TITLE_CENTERS) -> tuple[Rect, ...]:
    """按 slots_for_offer 的四卡公式，用实测四卡标题中心求四个亮度采样框。"""
    crx, cry, crw, crh = CAPTURE_REGION
    cap_centers = [(float(g) - crx) / crw for g in centers]
    gaps = sorted(b - a for a, b in zip(cap_centers, cap_centers[1:]))
    spacing = median(gaps)
    width = max(0.085, min(0.151, spacing * 0.70))
    ry, rh = SLOTS[0][1], SLOTS[0][3]
    return tuple(_norm_rect(game_rect, crx + (c - width / 2.0) * crw, cry + ry * crh,
                             width * crw, rh * crh) for c in cap_centers)


def brightness_sampling_rect(game_rect: Rect) -> Rect:
    """三卡/四卡所有亮度采样槽的并集外接矩形。

    两组槽位的横区间相互衔接（并集连续），所以这里用一个保守的整块禁区；
    面板只要不碰这块区域，就不会污染任何卡位自己的亮度采样。
    """
    rects = three_card_slots(game_rect) + four_card_slots(game_rect)
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def detection_obstacles(game_rect: Rect | None) -> tuple[Rect, ...]:
    """单屏宽面板必须避开的检测区域：OCR标题带、蓝按钮ROI、亮度采样并集。"""
    if game_rect is None:
        return ()
    return (ocr_title_band(game_rect), blue_button_roi(game_rect),
            brightness_sampling_rect(game_rect))


def intersect_rect(a: Rect, b: Rect) -> Rect | None:
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    if right > left and bottom > top:
        return left, top, right, bottom
    return None


def intersect_area(a: Rect, b: Rect) -> int:
    hit = intersect_rect(a, b)
    return 0 if hit is None else (hit[2] - hit[0]) * (hit[3] - hit[1])


def expand_rect(rect: Rect, gap: int) -> Rect:
    gap = max(0, int(gap))
    return rect[0] - gap, rect[1] - gap, rect[2] + gap, rect[3] + gap


def compact_scale(monitor: Monitor, game_rect: Rect | None) -> float:
    """按游戏客户区高度相对 1080 缩放单屏宽面板，不使用系统缩放后的 Tk 点字号。"""
    height = (int(game_rect[3]) - int(game_rect[1])) if game_rect is not None else (
        int(monitor.bounds[3]) - int(monitor.bounds[1]))
    return max(COMPACT_MIN_SCALE, min(COMPACT_MAX_SCALE, float(height) / 1080.0))


def compact_width(monitor: Monitor, scale: float) -> int:
    work = monitor.work
    work_width = max(1, int(work[2]) - int(work[0]))
    side = int(round(COMPACT_SIDE_MARGIN * scale))
    return max(1, min(work_width - 2 * side, int(round(COMPACT_REFERENCE_WIDTH * scale))))


def rect_within_work(rect: Rect, work: Rect) -> bool:
    return (rect[0] >= work[0] and rect[1] >= work[1]
            and rect[2] <= work[2] and rect[3] <= work[3])


def compact_rect_safe(rect: Rect, work: Rect, obstacles: tuple[Rect, ...], gap: int = 0) -> bool:
    if not rect_within_work(rect, work):
        return False
    return not any(intersect_rect(rect, expand_rect(ob, gap)) is not None for ob in obstacles)


def nearest_safe_position(x: int, y: int, width: int, height: int, work: Rect,
                          obstacles: tuple[Rect, ...], gap: int = COMPACT_SAFETY_GAP,
                          step: int = 4) -> tuple[int, int] | None:
    """返回离期望位置最近的合法左上角；没有合法位置时返回 None。

    面板很宽，候选坐标数量有限；以少量像素为步长扫描足够轻量，只在初次布局或
    分辨率/禁区变化时调用。拖动过程中不调用此函数，避免窗口自己跳到别处。
    """
    width, height = max(1, int(width)), max(1, int(height))
    xmin, xmax = int(work[0]), int(work[2]) - width
    ymin, ymax = int(work[1]), int(work[3]) - height
    if xmax < xmin or ymax < ymin:
        return None
    preferred_x = max(xmin, min(xmax, int(x)))
    preferred_y = max(ymin, min(ymax, int(y)))
    xs = set(range(xmin, xmax + 1, max(1, int(step))))
    ys = set(range(ymin, ymax + 1, max(1, int(step))))
    xs.update((xmin, xmax, preferred_x))
    ys.update((ymin, ymax, preferred_y))
    best: tuple[int, int, int] | None = None
    for cy in sorted(ys):
        for cx in sorted(xs):
            if not compact_rect_safe((cx, cy, cx + width, cy + height), work, obstacles, gap):
                continue
            distance = (cx - preferred_x) ** 2 + (cy - preferred_y) ** 2
            if best is None or (distance, cy, cx) < best:
                best = (distance, cy, cx)
    return None if best is None else (best[2], best[1])
