"""3-цветный рендерер кадров 880x528 в стиле TRMNL для E-Ink HINK-E075A07-A0 (SSD1677 / GxEPD2_750c_Z90).

Формат буфера frame.bin (ровно 116 160 байт = 2 слоя по 58 080 байт):
- 1-й слой (байты 0..58079):     чёрный канал (бит 1 = чёрный, бит 0 = белый)
- 2-й слой (байты 58080..116159): красный канал (бит 1 = красный, бит 0 = белый)

Внутренне Pillow mode "1" хранит 1 = белый, 0 = чернила, поэтому при экспорте
выполняется побитовая инверсия (b ^ 0xFF) под GxEPD2::drawBitmap().
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
import hashlib
from io import BytesIO
import math
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .config import (
    FRAME_BYTES,
    MODE_LABELS,
    MODES,
    PLANE_BYTES,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    resolve_font_path,
)
from .mascot import (
    build_stats_summary,
    load_cat_sprite_3c,
    load_crown_sprite_3c,
    pick_speech_bubble,
    resolve_todo_pose,
    resolve_weather_pose,
)
from .totp import format_code, generate_totp

# Палитра 3-цветного E-Ink
BLACK = 0
WHITE = 1
RED = 2

PREVIEW_RED_RGB = (204, 32, 39)
PREVIEW_BLACK_RGB = (18, 20, 24)
PREVIEW_WHITE_RGB = (255, 255, 255)

HEADER_H = 62
FOOTER_Y = 478

WEEKDAYS_FULL_RU = (
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
)
MONTHS_GEN_RU = (
    "",
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


@dataclass(frozen=True)
class RenderedFrame:
    png_bytes: bytes
    raw_bin_bytes: bytes
    frame_hash: str
    mode: str
    refresh_mode: str  # "full" | "partial"
    rendered_at: str


@lru_cache(maxsize=64)
def _load_font(variant: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = resolve_font_path(variant)
    if path:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


_MEASURE_DRAW = ImageDraw.Draw(Image.new("L", (1, 1)))
_THRESHOLD_LUTS: dict[int, list[int]] = {}


def _get_threshold_lut(threshold: int) -> list[int]:
    lut = _THRESHOLD_LUTS.get(threshold)
    if lut is None:
        lut = [255 if i >= threshold else 0 for i in range(256)]
        _THRESHOLD_LUTS[threshold] = lut
    return lut


class TriColorCanvas:
    """Холст с двумя раздельными 1-битными слоями: чёрный (bw) и красный (red)."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.img_bw = Image.new("1", (width, height), 1)
        self.img_red = Image.new("1", (width, height), 1)
        self.draw_bw = ImageDraw.Draw(self.img_bw)
        self.draw_red = ImageDraw.Draw(self.img_red)

    def _split_color(self, color: int | None) -> tuple[int | None, int | None]:
        if color is None:
            return (None, None)
        if color == BLACK:
            return (0, 1)
        if color == RED:
            return (1, 0)
        return (1, 1)  # WHITE

    def rectangle(self, xy: Any, fill: int | None = None, outline: int | None = None, width: int = 1) -> None:
        fb, fr = self._split_color(fill)
        ob, or_ = self._split_color(outline)
        self.draw_bw.rectangle(xy, fill=fb, outline=ob, width=width)
        self.draw_red.rectangle(xy, fill=fr, outline=or_, width=width)

    def rounded_rectangle(self, xy: Any, radius: int = 0, fill: int | None = None, outline: int | None = None, width: int = 1) -> None:
        fb, fr = self._split_color(fill)
        ob, or_ = self._split_color(outline)
        self.draw_bw.rounded_rectangle(xy, radius=radius, fill=fb, outline=ob, width=width)
        self.draw_red.rounded_rectangle(xy, radius=radius, fill=fr, outline=or_, width=width)

    def ellipse(self, xy: Any, fill: int | None = None, outline: int | None = None, width: int = 1) -> None:
        fb, fr = self._split_color(fill)
        ob, or_ = self._split_color(outline)
        self.draw_bw.ellipse(xy, fill=fb, outline=ob, width=width)
        self.draw_red.ellipse(xy, fill=fr, outline=or_, width=width)

    def polygon(self, xy: Any, fill: int | None = None, outline: int | None = None, width: int = 1) -> None:
        fb, fr = self._split_color(fill)
        ob, or_ = self._split_color(outline)
        self.draw_bw.polygon(xy, fill=fb, outline=ob, width=width)
        self.draw_red.polygon(xy, fill=fr, outline=or_, width=width)

    def line(self, xy: Any, fill: int = BLACK, width: int = 1) -> None:
        fb, fr = self._split_color(fill)
        if fb == 0:
            self.draw_bw.line(xy, fill=0, width=width)
            self.draw_red.line(xy, fill=1, width=width)
        elif fr == 0:
            self.draw_bw.line(xy, fill=1, width=width)
            self.draw_red.line(xy, fill=0, width=width)
        else:
            self.draw_bw.line(xy, fill=1, width=width)
            self.draw_red.line(xy, fill=1, width=width)

    def text(self, xy: tuple[int, int], text: str, fill: int = BLACK, font: ImageFont.ImageFont | None = None) -> None:
        if not text:
            return
        bbox = _MEASURE_DRAW.textbbox((0, 0), text, font=font)
        if not bbox:
            return
        left, top, right, bottom = bbox
        pad = 2
        w = (right - left) + pad * 2
        h = (bottom - top) + pad * 2
        if w <= 0 or h <= 0:
            return

        # Рендерим с антиалиасингом в 8-битную маску и бинаризуем по порогу,
        # чтобы убрать 1-пиксельные разрывы рваного 1-битного хинтинга FreeType.
        mask_l = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask_l).text((-left + pad, -top + pad), text, fill=255, font=font)
        fsize = int(getattr(font, "size", 16) or 16)
        if fill == WHITE:
            thr = 95
        elif fsize <= 16:
            thr = 95
        elif fsize <= 24:
            thr = 102
        else:
            thr = 115
        mask = mask_l.point(_get_threshold_lut(thr))

        dst = (int(xy[0]) + left - pad, int(xy[1]) + top - pad)
        if fill == BLACK:
            self.img_bw.paste(0, dst, mask)
            self.img_red.paste(1, dst, mask)
        elif fill == RED:
            self.img_bw.paste(1, dst, mask)
            self.img_red.paste(0, dst, mask)
        else:
            self.img_bw.paste(1, dst, mask)
            self.img_red.paste(1, dst, mask)

    def textbbox(self, xy: tuple[int, int], text: str, font: ImageFont.ImageFont) -> tuple[int, int, int, int]:
        return _MEASURE_DRAW.textbbox(xy, text, font=font)

    def paste_sprite_3c(self, bw_mask: Image.Image, red_mask: Image.Image, x: int, y: int) -> None:
        """Вклеивает 3-цветный спрайт с очисткой фона под ним (белый фон)."""
        w, h = bw_mask.size
        # Слой чёрных чернил: пишем 0 туда, где 0 в bw_mask
        self.img_bw.paste(0, (x, y, x + w, y + h), bw_mask.point(lambda p: 255 if p == 0 else 0, mode="L"))
        # Стираем красный там, где чёрные чернила
        self.img_red.paste(1, (x, y, x + w, y + h), bw_mask.point(lambda p: 255 if p == 0 else 0, mode="L"))
        # Слой красных чернил: пишем 0 в red и стираем 1 в bw
        red_alpha = red_mask.point(lambda p: 255 if p == 0 else 0, mode="L")
        self.img_red.paste(0, (x, y, x + w, y + h), red_alpha)
        self.img_bw.paste(1, (x, y, x + w, y + h), red_alpha)

    def to_raw_planes(self) -> bytes:
        """Возвращает бинарный кадр [BW_plane][RED_plane] (1=чернила, 0=белый)."""
        bw_bytes = bytes(b ^ 0xFF for b in self.img_bw.tobytes())
        red_bytes = bytes(b ^ 0xFF for b in self.img_red.tobytes())
        assert len(bw_bytes) == PLANE_BYTES and len(red_bytes) == PLANE_BYTES
        raw = bw_bytes + red_bytes
        assert len(raw) == FRAME_BYTES
        return raw

    def to_preview_png(self) -> bytes:
        """Собирает чёткий 3-цветный RGB PNG для веб-эмулятора."""
        rgb = Image.new("RGB", (self.width, self.height), PREVIEW_WHITE_RGB)
        bw_alpha = self.img_bw.point(lambda p: 255 if p == 0 else 0, mode="L")
        red_alpha = self.img_red.point(lambda p: 255 if p == 0 else 0, mode="L")
        rgb.paste(PREVIEW_BLACK_RGB, (0, 0), bw_alpha)
        rgb.paste(PREVIEW_RED_RGB, (0, 0), red_alpha)
        buf = BytesIO()
        rgb.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def _text_width(cv: TriColorCanvas, text: str, font: ImageFont.ImageFont) -> int:
    bbox = cv.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


def _truncate(cv: TriColorCanvas, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    if _text_width(cv, text, font) <= max_width:
        return text
    ellipsis = "…"
    trimmed = text
    while trimmed and _text_width(cv, trimmed + ellipsis, font) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + ellipsis) if trimmed else ellipsis


def _wrap_text(cv: TriColorCanvas, text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int = 5) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        cand = f"{cur} {word}"
        if _text_width(cv, cand, font) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = word
            if len(lines) >= max_lines - 1:
                break
    remaining_idx = sum(len(ln.split()) for ln in lines)
    tail = " ".join(words[remaining_idx:])
    if tail:
        lines.append(_truncate(cv, tail, font, max_width))
    return lines[:max_lines]


def _format_temp(value: int | float | None, units: str = "C") -> str:
    if value is None:
        return "—"
    v = float(value)
    if units == "F":
        v = v * 9 / 5 + 32
    return f"{round(v)}°"


def _format_due_short(due_date: str | None) -> str:
    if not due_date or len(due_date) < 10:
        return ""
    parts = due_date[:10].split("-")
    if len(parts) != 3:
        return ""
    return f"{parts[2]}.{parts[1]}"


def _draw_cloud_shape(cv: TriColorCanvas, cx: int, cy: int, scale: float, fill: int = WHITE, outline: int = BLACK, width: int = 3) -> None:
    cv.ellipse([cx - int(32 * scale), cy - int(6 * scale), cx - int(4 * scale), cy + int(22 * scale)], fill=fill, outline=outline, width=width)
    cv.ellipse([cx - int(18 * scale), cy - int(22 * scale), cx + int(16 * scale), cy + int(12 * scale)], fill=fill, outline=outline, width=width)
    cv.ellipse([cx + int(4 * scale), cy - int(10 * scale), cx + int(34 * scale), cy + int(20 * scale)], fill=fill, outline=outline, width=width)
    cv.rectangle([cx - int(22 * scale), cy + int(2 * scale), cx + int(22 * scale), cy + int(22 * scale) - width], fill=fill)
    cv.ellipse([cx - int(28 * scale), cy - int(2 * scale), cx - int(6 * scale), cy + int(19 * scale)], fill=fill)
    cv.ellipse([cx - int(15 * scale), cy - int(18 * scale), cx + int(13 * scale), cy + int(10 * scale)], fill=fill)
    cv.ellipse([cx + int(5 * scale), cy - int(6 * scale), cx + int(30 * scale), cy + int(18 * scale)], fill=fill)
    cv.line([cx - int(22 * scale), cy + int(22 * scale) - 1, cx + int(24 * scale), cy + int(22 * scale) - 1], fill=outline, width=width)


def _draw_weather_icon(cv: TriColorCanvas, icon: str, cx: int, cy: int, size: int = 84) -> None:
    scale = size / 84.0
    lw = max(3, int(round(3.5 * scale)))

    if icon == "sun":
        r = int(17 * scale)
        cv.ellipse([cx - r, cy - r, cx + r, cy + r], fill=RED, outline=BLACK, width=max(2, lw - 1))
        for angle_deg in range(0, 360, 45):
            rad = math.radians(angle_deg)
            x1 = cx + int(math.cos(rad) * 23 * scale)
            y1 = cy + int(math.sin(rad) * 23 * scale)
            x2 = cx + int(math.cos(rad) * 34 * scale)
            y2 = cy + int(math.sin(rad) * 34 * scale)
            cv.line([x1, y1, x2, y2], fill=RED, width=lw)
    elif icon == "partly":
        sx, sy = cx - int(14 * scale), cy - int(14 * scale)
        r = int(12 * scale)
        for angle_deg in range(0, 360, 45):
            rad = math.radians(angle_deg)
            x1 = sx + int(math.cos(rad) * 16 * scale)
            y1 = sy + int(math.sin(rad) * 16 * scale)
            x2 = sx + int(math.cos(rad) * 23 * scale)
            y2 = sy + int(math.sin(rad) * 23 * scale)
            cv.line([x1, y1, x2, y2], fill=RED, width=max(2, lw - 1))
        cv.ellipse([sx - r, sy - r, sx + r, sy + r], fill=RED, outline=BLACK, width=2)
        _draw_cloud_shape(cv, cx + int(6 * scale), cy + int(6 * scale), scale * 0.85, fill=WHITE, outline=BLACK, width=lw)
    elif icon == "cloud":
        _draw_cloud_shape(cv, cx, cy, scale, fill=WHITE, outline=BLACK, width=lw)
    elif icon == "fog":
        _draw_cloud_shape(cv, cx, cy - int(8 * scale), scale * 0.85, fill=WHITE, outline=BLACK, width=lw)
        for i in range(2):
            yy = cy + int((18 + i * 9) * scale)
            cv.line([cx - int(24 * scale) + i * 6, yy, cx + int(24 * scale) - i * 4, yy], fill=BLACK, width=lw)
    elif icon == "rain":
        _draw_cloud_shape(cv, cx, cy - int(10 * scale), scale * 0.88, fill=WHITE, outline=BLACK, width=lw)
        for dx in (-16, -2, 12):
            x1 = cx + int(dx * scale)
            y1 = cy + int(16 * scale)
            cv.line([x1, y1, x1 - int(5 * scale), y1 + int(14 * scale)], fill=BLACK, width=lw)
    elif icon == "snow":
        _draw_cloud_shape(cv, cx, cy - int(10 * scale), scale * 0.88, fill=WHITE, outline=BLACK, width=lw)
        for dx, dy in ((-14, 20), (0, 26), (14, 20)):
            px = cx + int(dx * scale)
            py = cy + int(dy * scale)
            rad = max(2, int(3.5 * scale))
            cv.ellipse([px - rad, py - rad, px + rad, py + rad], fill=BLACK)
    elif icon == "storm":
        _draw_cloud_shape(cv, cx, cy - int(12 * scale), scale * 0.88, fill=WHITE, outline=BLACK, width=lw)
        bolt = [
            (cx + int(2 * scale), cy + int(8 * scale)),
            (cx - int(8 * scale), cy + int(22 * scale)),
            (cx + int(1 * scale), cy + int(22 * scale)),
            (cx - int(6 * scale), cy + int(36 * scale)),
        ]
        cv.line(bolt, fill=RED, width=max(3, lw + 1))
    else:
        _draw_cloud_shape(cv, cx, cy, scale, fill=WHITE, outline=BLACK, width=lw)


def _draw_header(cv: TriColorCanvas, title: str, now_dt: datetime) -> None:
    font_title = _load_font("bold", 28)
    font_date = _load_font("bold", 20)
    font_clock = _load_font("mono_bold", 29)

    # Фирменный красный акцент слева
    cv.rectangle([24, 16, 34, 46], fill=RED)
    cv.text((46, 12), title, fill=BLACK, font=font_title)

    clock_str = now_dt.strftime("%H:%M")
    date_str = f"{WEEKDAYS_FULL_RU[now_dt.weekday()]}, {now_dt.day} {MONTHS_GEN_RU[now_dt.month]}"
    clock_w = _text_width(cv, clock_str, font_clock)
    date_w = _text_width(cv, date_str, font_date)
    cv.text((SCREEN_WIDTH - 24 - clock_w, 15), clock_str, fill=BLACK, font=font_clock)
    cv.text((SCREEN_WIDTH - 24 - clock_w - 20 - date_w, 18), date_str, fill=BLACK, font=font_date)

    cv.line([0, HEADER_H - 3, SCREEN_WIDTH, HEADER_H - 3], fill=BLACK, width=3)


def _draw_footer(cv: TriColorCanvas, active_mode: str, state: dict[str, Any], now_dt: datetime) -> None:
    cv.line([0, FOOTER_Y, SCREEN_WIDTH, FOOTER_Y], fill=BLACK, width=3)

    font_tab = _load_font("bold", 15)
    font_meta = _load_font("bold", 15)

    x = 18
    y_top = FOOTER_Y + 9
    y_bot = SCREEN_HEIGHT - 9
    for idx, mode_key in enumerate(MODES, start=1):
        label = f"{idx} {MODE_LABELS[mode_key].upper()}"
        tw = _text_width(cv, label, font_tab)
        pill_w = tw + 18
        if mode_key == active_mode:
            pill_fill = RED if mode_key in ("focus", "2fa") else BLACK
            cv.rounded_rectangle([x, y_top, x + pill_w, y_bot], radius=6, fill=pill_fill)
            cv.text((x + 9, y_top + 6), label, fill=WHITE, font=font_tab)
        else:
            cv.rounded_rectangle([x, y_top, x + pill_w, y_bot], radius=6, fill=WHITE, outline=BLACK, width=2)
            cv.text((x + 9, y_top + 6), label, fill=BLACK, font=font_tab)
        x += pill_w + 7

    device = state.get("device") or {}
    if device.get("online"):
        rssi = device.get("rssi")
        prefix = "SIM" if device.get("is_simulator") else "ESP32"
        status_str = f"{prefix} {rssi}dBm" if rssi is not None else f"{prefix} OK"
    else:
        status_str = "ЭМУЛЯТОР"

    meta_str = f"{now_dt.strftime('%H:%M')} | {status_str}"
    mw = _text_width(cv, meta_str, font_meta)
    cv.text((SCREEN_WIDTH - 18 - mw, FOOTER_Y + 15), meta_str, fill=BLACK, font=font_meta)


def _draw_progress_bar(cv: TriColorCanvas, x: int, y: int, w: int, h: int, fraction: float, *, fill_color: int = BLACK) -> None:
    frac = max(0.0, min(1.0, fraction))
    cv.rectangle([x, y, x + w, y + h], fill=WHITE, outline=BLACK, width=2)
    fill_w = int((w - 6) * frac)
    if fill_w > 0:
        cv.rectangle([x + 3, y + 3, x + 3 + fill_w, y + h - 3], fill=fill_color)


def _paste_cat_3c(cv: TriColorCanvas, pose: str, x: int, y: int, size: int, *, has_crown: bool = False) -> None:
    sprites = load_cat_sprite_3c(pose, (size, size))
    if sprites is not None:
        cv.paste_sprite_3c(sprites[0], sprites[1], x, y)
    if has_crown and pose not in ("umbrella", "winter"):
        crown_w = max(32, int(size * 0.28))
        crown_h = max(22, int(crown_w * 0.66))
        crown = load_crown_sprite_3c((crown_w, crown_h))
        if crown is not None:
            cx = x + (size - crown_w) // 2
            cy = max(HEADER_H + 2, y + int(size * 0.01))
            cv.paste_sprite_3c(crown[0], crown[1], cx, cy)


def _draw_speech_bubble(
    cv: TriColorCanvas,
    x: int,
    y: int,
    w: int,
    h: int,
    text: str,
    font: ImageFont.ImageFont,
    *,
    tail_side: str = "top",
    max_lines: int = 3,
    line_step: int = 21,
    title: str | None = None,
    title_color: int = RED,
) -> None:
    cv.rounded_rectangle([x, y, x + w, y + h], radius=9, fill=WHITE, outline=BLACK, width=2)

    if tail_side == "top":
        tx = x + w // 2
        poly = [(tx - 9, y + 2), (tx, y - 10), (tx + 9, y + 2)]
        cv.polygon(poly, fill=WHITE)
        cv.line([poly[0], poly[1], poly[2]], fill=BLACK, width=2)
    elif tail_side == "left":
        ty = y + h // 2
        poly = [(x + 2, ty - 9), (x - 11, ty), (x + 2, ty + 9)]
        cv.polygon(poly, fill=WHITE)
        cv.line([poly[0], poly[1], poly[2]], fill=BLACK, width=2)

    pad_x = 12
    cur_y = y + 9
    if title:
        f_title = _load_font("bold", 13)
        cv.text((x + pad_x, cur_y), title, fill=title_color, font=f_title)
        cur_y += 18

    lines = _wrap_text(cv, text, font, w - pad_x * 2, max_lines=max_lines)
    if not title and len(lines) < max_lines:
        total_h = len(lines) * line_step
        cur_y = y + max(8, (h - total_h) // 2)
    for ln in lines:
        if cur_y + line_step - 4 > y + h:
            break
        cv.text((x + pad_x, cur_y), ln, fill=BLACK, font=font)
        cur_y += line_step


def _get_stats(state: dict[str, Any]) -> dict[str, Any]:
    s = state.get("stats_summary")
    if isinstance(s, dict) and "rank_title" in s:
        return s
    return build_stats_summary(state.get("stats"), state.get("todos"))


def _select_todos_for_display(state: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    display_filter = str(state.get("todo_display_filter") or "my_day_important")
    active = [t for t in (state.get("todos") or []) if not t.get("deleted")]
    if display_filter == "my_day":
        return "МОЙ ДЕНЬ", [t for t in active if t.get("my_day")]
    if display_filter == "all":
        return "ВСЕ ЗАДАЧИ", active
    if display_filter.startswith("list:"):
        target_id = display_filter[5:]
        list_title = "СПИСОК ЗАДАЧ"
        for lst in state.get("todo_lists") or []:
            if lst.get("id") == target_id and not lst.get("deleted"):
                list_title = str(lst.get("title") or "СПИСОК").upper()
                break
        return list_title, [t for t in active if t.get("list_id") == target_id]
    return "МОЙ ДЕНЬ И ВАЖНЫЕ", [t for t in active if t.get("my_day") or t.get("important") or t.get("priority") == "high"]


def _render_todo(cv: TriColorCanvas, state: dict[str, Any], weather: dict[str, Any], now_dt: datetime) -> None:
    header_title, todos = _select_todos_for_display(state)
    _draw_header(cv, header_title, now_dt)

    today_str = now_dt.strftime("%Y-%m-%d")
    total = len(todos)
    done_count = sum(1 for t in todos if t.get("done"))
    pending_count = total - done_count
    high_pending = sum(1 for t in todos if not t.get("done") and (t.get("important") or t.get("priority") == "high"))
    stats = _get_stats(state)
    pose, _ = resolve_todo_pose(todos, today_str)

    split_x = 610
    cv.line([split_x, HEADER_H + 14, split_x, FOOTER_Y - 14], fill=BLACK, width=3)

    font_item = _load_font("semibold", 22)
    font_item_bold = _load_font("bold", 22)
    font_empty = _load_font("bold", 25)
    font_empty_sub = _load_font("semibold", 18)
    font_more = _load_font("bold", 16)
    font_badge = _load_font("bold", 15)

    ordered = sorted(
        todos,
        key=lambda t: (1 if t.get("done") else 0, 0 if (t.get("important") or t.get("priority") == "high") else 1),
    )

    visible = ordered[:7]
    if not visible:
        _paste_cat_3c(cv, "chill", (split_x - 160) // 2, HEADER_H + 68, 160, has_crown=bool(stats.get("has_crown")))
        msg = "Все делюги порешаны!"
        mw = _text_width(cv, msg, font_empty)
        cv.text(((split_x - mw) // 2, HEADER_H + 244), msg, fill=BLACK, font=font_empty)
        sub = "Можно чиллить или накинуть задач в приложении"
        sw = _text_width(cv, sub, font_empty_sub)
        cv.text(((split_x - sw) // 2, HEADER_H + 284), sub, fill=RED, font=font_empty_sub)
    else:
        y = HEADER_H + 20
        row_h = 54
        for item in visible:
            done = bool(item.get("done"))
            is_high = bool(item.get("important") or item.get("priority") == "high") and not done
            due_raw = str(item.get("due_date") or "")
            is_overdue = (not done) and bool(due_raw) and due_raw[:10] < today_str
            text = str(item.get("text") or "")

            cb_x, cb_y, cb_s = 26, y + 7, 24
            if done:
                cv.rectangle([cb_x, cb_y, cb_x + cb_s, cb_y + cb_s], fill=BLACK, outline=BLACK, width=2)
                cv.line([cb_x + 4, cb_y + 12, cb_x + 10, cb_y + 18], fill=WHITE, width=3)
                cv.line([cb_x + 10, cb_y + 18, cb_x + 20, cb_y + 6], fill=WHITE, width=3)
            else:
                cv.rectangle([cb_x, cb_y, cb_x + cb_s, cb_y + cb_s], fill=WHITE, outline=(RED if is_high else BLACK), width=3)

            right_edge = split_x - 20
            meta_parts: list[str] = []
            steps = item.get("steps") or []
            if steps:
                st_done = sum(1 for s in steps if s.get("done"))
                meta_parts.append(f"{st_done}/{len(steps)}")
            due_short = _format_due_short(item.get("due_date"))
            if due_short:
                meta_parts.append(due_short)

            meta_width = 0
            if meta_parts:
                meta_str = " ".join(meta_parts)
                mw = _text_width(cv, meta_str, font_badge)
                bx = right_edge - mw - 12
                by = y + 9
                if is_overdue:
                    cv.rounded_rectangle([bx, by, right_edge, by + 23], radius=4, fill=RED)
                    cv.text((bx + 6, by + 2), meta_str, fill=WHITE, font=font_badge)
                else:
                    cv.rounded_rectangle([bx, by, right_edge, by + 23], radius=4, fill=WHITE, outline=BLACK, width=2)
                    cv.text((bx + 6, by + 2), meta_str, fill=BLACK, font=font_badge)
                meta_width = (right_edge - bx) + 10

            text_x = cb_x + cb_s + 14
            max_tw = split_x - text_x - 20 - meta_width

            if is_high:
                cv.rounded_rectangle([text_x, y + 7, text_x + 23, y + 30], radius=4, fill=RED)
                cv.text((text_x + 8, y + 6), "!", fill=WHITE, font=_load_font("bold", 18))
                text_x += 31
                max_tw -= 31

            fnt = font_item_bold if is_high else font_item
            line = _truncate(cv, text, fnt, max(80, max_tw))
            cv.text((text_x, y + 4), line, fill=BLACK, font=fnt)

            if done:
                tw = _text_width(cv, line, fnt)
                strike_y = y + 20
                cv.line([text_x, strike_y, text_x + tw, strike_y], fill=BLACK, width=2)

            sep_y = y + row_h - 10
            if sep_y < FOOTER_Y - 30:
                for sx in range(26, split_x - 20, 10):
                    cv.line([sx, sep_y, sx + 4, sep_y], fill=BLACK, width=2)
            y += row_h

        if len(ordered) > len(visible):
            extra = len(ordered) - len(visible)
            cv.text((26, FOOTER_Y - 30), f"+ ещё {extra} задач(и) в приложении", fill=RED, font=font_more)

    # Правая колонка (226px)
    rx = split_x + 22
    rw = SCREEN_WIDTH - rx - 22

    pct = int(round((done_count / total) * 100)) if total else 100
    cv.text((rx, HEADER_H + 16), "ПРОГРЕСС ДНЯ", fill=BLACK, font=_load_font("bold", 15))
    pct_str = f"{pct}%"
    pw = _text_width(cv, pct_str, _load_font("bold", 28))
    cv.text((rx + rw - pw, HEADER_H + 8), pct_str, fill=(RED if high_pending else BLACK), font=_load_font("bold", 28))
    _draw_progress_bar(cv, rx, HEADER_H + 44, rw, 16, (done_count / total) if total else 1.0, fill_color=(RED if high_pending else BLACK))
    cv.text((rx, HEADER_H + 66), f"Осталось: {pending_count} • Важн.: {high_pending}", fill=BLACK, font=_load_font("semibold", 15))

    if visible:
        cat_size = 136
        cat_x = rx + (rw - cat_size) // 2
        cat_y = HEADER_H + 92
        _paste_cat_3c(cv, pose, cat_x, cat_y, cat_size, has_crown=bool(stats.get("has_crown")))
        bubble_y = HEADER_H + 236
        bubble_h = 74
        bubble_tail = "top"
    else:
        card_y = HEADER_H + 102
        cv.rounded_rectangle([rx, card_y, rx + rw, card_y + 112], radius=8, fill=WHITE, outline=BLACK, width=3)
        cv.text((rx + 14, card_y + 14), "ЗАДАЧ В СПИСКЕ", fill=BLACK, font=_load_font("bold", 13))
        cv.text((rx + 14, card_y + 38), "0", fill=RED, font=_load_font("bold", 50))
        cv.text((rx + 78, card_y + 46), "ВСЁ", fill=BLACK, font=_load_font("bold", 21))
        cv.text((rx + 78, card_y + 72), "ЗАКРЫТО", fill=BLACK, font=_load_font("bold", 18))
        bubble_y = HEADER_H + 230
        bubble_h = 80
        bubble_tail = "none"

    phrase = pick_speech_bubble(state, weather, now_dt)
    _draw_speech_bubble(
        cv,
        rx,
        bubble_y,
        rw,
        bubble_h,
        phrase,
        _load_font("semibold", 16),
        tail_side=bubble_tail,
        max_lines=3,
        line_step=20,
    )

    rc_y = HEADER_H + 322
    rc_h = FOOTER_Y - 14 - rc_y
    cv.rounded_rectangle([rx, rc_y, rx + rw, rc_y + rc_h], radius=8, fill=BLACK)
    cv.text((rx + 13, rc_y + 11), "РАНГ БОССА", fill=WHITE, font=_load_font("bold", 13))
    lvl_badge = f"LVL {stats.get('rank_level', 1)}"
    lw_b = _text_width(cv, lvl_badge, _load_font("bold", 14))
    cv.rounded_rectangle([rx + rw - lw_b - 22, rc_y + 8, rx + rw - 10, rc_y + 30], radius=4, fill=RED)
    cv.text((rx + rw - lw_b - 16, rc_y + 10), lvl_badge, fill=WHITE, font=_load_font("bold", 14))

    rank_name = _truncate(cv, str(stats.get("rank_title") or "Стажёр"), _load_font("bold", 19), rw - 24)
    cv.text((rx + 13, rc_y + 31), rank_name, fill=WHITE, font=_load_font("bold", 19))
    streak_line = f"Серия: {stats.get('streak_days', 0)} дн. • Всего: {stats.get('total_completed', 0)}"
    cv.text((rx + 13, rc_y + rc_h - 24), _truncate(cv, streak_line, _load_font("bold", 14), rw - 24), fill=WHITE, font=_load_font("bold", 14))


def _render_weather(cv: TriColorCanvas, state: dict[str, Any], weather: dict[str, Any], now_dt: datetime) -> None:
    units = (state.get("weather") or {}).get("units", "C")
    city = weather.get("city") or (state.get("weather") or {}).get("city") or "Город"
    _draw_header(cv, f"ПОГОДА — {city.upper()}", now_dt)

    cur = weather.get("current") or {}
    split_x = 376
    cv.line([split_x, HEADER_H + 14, split_x, FOOTER_Y - 14], fill=BLACK, width=3)

    w_pose, w_advice = resolve_weather_pose(weather)
    stats = _get_stats(state)
    _paste_cat_3c(cv, w_pose, 20, HEADER_H + 14, 134, has_crown=bool(stats.get("has_crown")))

    temp_val = cur.get("temp")
    temp_color = RED if (temp_val is not None and (float(temp_val) <= 0 or float(temp_val) >= 30)) else BLACK
    temp_str = _format_temp(temp_val, units)
    cv.text((164, HEADER_H + 18), temp_str, fill=temp_color, font=_load_font("bold", 70))
    _draw_weather_icon(cv, cur.get("icon", "cloud"), 330, HEADER_H + 58, size=50)

    cond = _truncate(cv, str(cur.get("label") or "Нет данных"), _load_font("bold", 20), split_x - 184)
    cv.text((166, HEADER_H + 104), cond, fill=BLACK, font=_load_font("bold", 20))

    if weather.get("offline"):
        cv.rounded_rectangle([24, HEADER_H + 160, 236, HEADER_H + 190], radius=5, fill=RED)
        cv.text((36, HEADER_H + 165), "НЕТ СЕТИ (ОФЛАЙН)", fill=WHITE, font=_load_font("bold", 14))
    else:
        cv.rounded_rectangle([24, HEADER_H + 160, split_x - 20, HEADER_H + 194], radius=6, fill=WHITE, outline=BLACK, width=2)
        cv.text((36, HEADER_H + 167), _truncate(cv, f"Кот: {w_advice}", _load_font("bold", 15), split_x - 66), fill=BLACK, font=_load_font("bold", 15))

    feels = _format_temp(cur.get("feels_like"), units)
    wind = f"{cur['wind_ms']} м/с" if cur.get("wind_ms") is not None else "—"
    hum = f"{cur['humidity']}%" if cur.get("humidity") is not None else "—"
    pres = f"{cur['pressure_mmhg']} мм" if cur.get("pressure_mmhg") is not None else "—"
    metrics = [("ОЩУЩАЕТСЯ", feels), ("ВЕТЕР", wind), ("ВЛАЖНОСТЬ", hum), ("ДАВЛЕНИЕ", pres)]
    my_base = HEADER_H + 210
    mw, mh = 160, 82
    for idx, (lbl, val) in enumerate(metrics):
        col, row = idx % 2, idx // 2
        mx = 24 + col * (mw + 12)
        my = my_base + row * (mh + 12)
        cv.rounded_rectangle([mx, my, mx + mw, my + mh], radius=6, fill=WHITE, outline=BLACK, width=2)
        cv.text((mx + 12, my + 10), lbl, fill=RED if idx == 0 else BLACK, font=_load_font("bold", 13))
        cv.text((mx + 12, my + 34), val, fill=BLACK, font=_load_font("bold", 28))

    rx = split_x + 24
    rw = SCREEN_WIDTH - rx - 24
    cv.text((rx, HEADER_H + 18), "БЛИЖАЙШИЕ ЧАСЫ", fill=BLACK, font=_load_font("bold", 17))
    hourly = (weather.get("hourly") or [])[:4]
    slot_gap = 12
    slot_w = (rw - slot_gap * 3) // 4
    sy, sh = HEADER_H + 50, 146
    for i, item in enumerate(hourly):
        sx = rx + i * (slot_w + slot_gap)
        cv.rounded_rectangle([sx, sy, sx + slot_w, sy + sh], radius=7, fill=WHITE, outline=BLACK, width=2)
        tw = _text_width(cv, item["time"], _load_font("mono_bold", 17))
        cv.text((sx + (slot_w - tw) // 2, sy + 12), item["time"], fill=BLACK, font=_load_font("mono_bold", 17))
        _draw_weather_icon(cv, item.get("icon", "cloud"), sx + slot_w // 2, sy + 68, size=54)
        t_str = _format_temp(item.get("temp"), units)
        t_w = _text_width(cv, t_str, _load_font("bold", 26))
        cv.text((sx + (slot_w - t_w) // 2, sy + 102), t_str, fill=BLACK, font=_load_font("bold", 26))

    dy_title = HEADER_H + 216
    cv.text((rx, dy_title), "ПРОГНОЗ НА 4 ДНЯ", fill=BLACK, font=_load_font("bold", 17))
    daily = (weather.get("daily") or [])[:4]
    dy = dy_title + 30
    row_h = 41
    for idx, d_item in enumerate(daily):
        ry = dy + idx * row_h
        cv.text((rx + 4, ry + 6), d_item.get("day", ""), fill=BLACK, font=_load_font("bold", 20))
        if d_item.get("date"):
            cv.text((rx + 102, ry + 10), d_item["date"], fill=BLACK, font=_load_font("bold", 15))
        _draw_weather_icon(cv, d_item.get("icon", "cloud"), rx + 178, ry + 19, size=34)
        t_max = _format_temp(d_item.get("max"), units)
        t_min = _format_temp(d_item.get("min"), units)
        range_str = f"{t_max}/{t_min}"
        rw_t = _text_width(cv, range_str, _load_font("mono_bold", 20))
        desc_x = rx + 210
        desc_max_w = max(60, (rx + rw - rw_t - 18) - desc_x)
        desc = _truncate(cv, str(d_item.get("label") or ""), _load_font("semibold", 17), desc_max_w)
        cv.text((desc_x, ry + 8), desc, fill=BLACK, font=_load_font("semibold", 17))
        cv.text((rx + rw - rw_t - 4, ry + 6), range_str, fill=BLACK, font=_load_font("mono_bold", 20))
        if idx < len(daily) - 1:
            cv.line([rx, ry + row_h - 1, rx + rw, ry + row_h - 1], fill=BLACK, width=2)


def _render_2fa(cv: TriColorCanvas, state: dict[str, Any], now_dt: datetime, now_ts: float) -> None:
    _draw_header(cv, "2FA КОДЫ (TOTP)", now_dt)

    auto_hide = int(state.get("totp_auto_hide_sec", 60))
    changed_at = float(state.get("mode_changed_at", now_ts))
    if auto_hide > 0:
        hide_left = max(0, int(math.ceil(auto_hide - (now_ts - changed_at))))
        badge = f"Автоскрытие: {hide_left} с"
    else:
        badge = "Автоскрытие выкл."

    cv.rounded_rectangle([24, HEADER_H + 14, SCREEN_WIDTH - 24, HEADER_H + 48], radius=5, fill=RED)
    cv.text((38, HEADER_H + 20), "КОДЫ ОБНОВЛЯЮТСЯ КАЖДЫЕ 30 СЕК  •  НЕ ОСТАВЛЯЙТЕ НА ЭКРАНЕ", fill=WHITE, font=_load_font("bold", 14))
    bw = _text_width(cv, badge, _load_font("bold", 15))
    cv.text((SCREEN_WIDTH - 38 - bw, HEADER_H + 20), badge, fill=WHITE, font=_load_font("bold", 15))

    accounts = state.get("totp_accounts") or []
    if not accounts:
        cv.text((230, 240), "Нет добавленных 2FA аккаунтов", fill=BLACK, font=_load_font("bold", 26))
        cv.text((195, 282), "Добавьте ключ Base32 или otpauth:// в веб-панели", fill=BLACK, font=_load_font("semibold", 19))
        return

    visible = accounts[:6]
    cols = 2
    rows = 2 if len(visible) <= 4 else 3
    margin_x, gap_x, gap_y = 24, 20, 16
    top_y = HEADER_H + 64
    avail_h = FOOTER_Y - 16 - top_y
    card_w = (SCREEN_WIDTH - margin_x * 2 - gap_x * (cols - 1)) // cols
    card_h = (avail_h - gap_y * (rows - 1)) // rows

    for idx, acc in enumerate(visible):
        col, row = idx % cols, idx // cols
        cx = margin_x + col * (card_w + gap_x)
        cy = top_y + row * (card_h + gap_y)

        period = int(acc.get("period", 30))
        digits = int(acc.get("digits", 6))
        algo = str(acc.get("algorithm", "SHA1"))
        try:
            raw_code, remaining = generate_totp(acc["secret"], period=period, digits=digits, algorithm=algo, now=now_ts)
            code_str = format_code(raw_code)
        except Exception:  # noqa: BLE001
            code_str, remaining = "ERR OR", 0

        expiring = remaining <= 8
        cv.rounded_rectangle([cx, cy, cx + card_w, cy + card_h], radius=9, fill=WHITE, outline=(RED if expiring else BLACK), width=3)

        issuer = _truncate(cv, str(acc.get("issuer") or "Сервис"), _load_font("bold", 24 if rows == 2 else 20), card_w - 98)
        label = _truncate(cv, str(acc.get("label") or ""), _load_font("semibold", 16 if rows == 2 else 14), card_w - 98)
        cv.text((cx + 20, cy + (14 if rows == 2 else 9)), issuer, fill=BLACK, font=_load_font("bold", 24 if rows == 2 else 20))
        if label:
            cv.text((cx + 20, cy + (44 if rows == 2 else 32)), label, fill=BLACK, font=_load_font("semibold", 16 if rows == 2 else 14))

        sec_str = f"{remaining:02d}с"
        badge_w = 56
        cv.rounded_rectangle(
            [cx + card_w - badge_w - 16, cy + 14, cx + card_w - 16, cy + 42],
            radius=5,
            fill=(RED if expiring else WHITE),
            outline=(RED if expiring else BLACK),
            width=2,
        )
        sw = _text_width(cv, sec_str, _load_font("mono_bold", 16))
        cv.text((cx + card_w - badge_w - 16 + (badge_w - sw) // 2, cy + 19), sec_str, fill=(WHITE if expiring else BLACK), font=_load_font("mono_bold", 16))

        code_font = _load_font("mono_bold", 58 if rows == 2 else 44)
        cw = _text_width(cv, code_str, code_font)
        cv.text((cx + (card_w - cw) // 2, cy + (72 if rows == 2 else 48)), code_str, fill=(RED if expiring else BLACK), font=code_font)

        bar_y = cy + card_h - (24 if rows == 2 else 18)
        _draw_progress_bar(cv, cx + 20, bar_y, card_w - 40, 12 if rows == 2 else 9, remaining / max(1, period), fill_color=(RED if expiring else BLACK))


def _render_dashboard(cv: TriColorCanvas, state: dict[str, Any], weather: dict[str, Any], now_dt: datetime) -> None:
    _draw_header(cv, "ОБЗОР TRMNL 7.5\"", now_dt)

    split_x = 348
    cv.line([split_x, HEADER_H + 14, split_x, FOOTER_Y - 14], fill=BLACK, width=3)
    stats = _get_stats(state)

    clock_str = now_dt.strftime("%H:%M")
    font_clock = _load_font("bold", 82)
    cw = _text_width(cv, clock_str, font_clock)
    cv.text(((split_x - cw) // 2, HEADER_H + 14), clock_str, fill=BLACK, font=font_clock)

    date_line = f"{now_dt.day} {MONTHS_GEN_RU[now_dt.month]} • {WEEKDAYS_FULL_RU[now_dt.weekday()]}"
    dw = _text_width(cv, date_line, _load_font("semibold", 18))
    cv.text(((split_x - dw) // 2, HEADER_H + 112), date_line, fill=BLACK, font=_load_font("semibold", 18))

    cv.line([24, HEADER_H + 148, split_x - 22, HEADER_H + 148], fill=BLACK, width=2)

    units = (state.get("weather") or {}).get("units", "C")
    cur = weather.get("current") or {}
    city = weather.get("city") or "Погода"
    _draw_weather_icon(cv, cur.get("icon", "cloud"), 80, HEADER_H + 206, size=70)
    temp_val = cur.get("temp")
    cv.text((136, HEADER_H + 162), _format_temp(temp_val, units), fill=(RED if temp_val is not None and float(temp_val) <= 0 else BLACK), font=_load_font("bold", 54))
    cv.text((138, HEADER_H + 224), _truncate(cv, city, _load_font("bold", 19), 184), fill=BLACK, font=_load_font("bold", 19))
    cv.text((28, HEADER_H + 256), _truncate(cv, str(cur.get("label") or ""), _load_font("semibold", 18), split_x - 50), fill=BLACK, font=_load_font("semibold", 18))

    dev = state.get("device") or {}
    card_y = HEADER_H + 294
    card_h = FOOTER_Y - 14 - card_y
    cv.rounded_rectangle([24, card_y, split_x - 22, card_y + card_h], radius=8, fill=WHITE, outline=BLACK, width=3)
    cv.text((38, card_y + 12), f"LVL {stats.get('rank_level', 1)} • {stats.get('rank_short', 'Стажёр').upper()}", fill=RED, font=_load_font("bold", 17))
    cv.text((38, card_y + 37), f"Серия: {stats.get('streak_days', 0)} дн. • Всего: {stats.get('total_completed', 0)}", fill=BLACK, font=_load_font("bold", 14))
    cv.line([38, card_y + 62, split_x - 36, card_y + 62], fill=BLACK, width=2)
    if dev.get("online"):
        kind = "SIM" if dev.get("is_simulator") else "ESP32"
        ip = dev.get("ip") or "—"
        cv.text((38, card_y + 74), _truncate(cv, f"{kind}: {ip}", _load_font("bold", 15), split_x - 74), fill=BLACK, font=_load_font("bold", 15))
    else:
        cv.text((38, card_y + 74), "ESP32: ожидание платы", fill=BLACK, font=_load_font("bold", 15))

    rx = split_x + 24
    rw = SCREEN_WIDTH - rx - 24
    _, todos = _select_todos_for_display(state)
    pending = [t for t in todos if not t.get("done")]
    pending.sort(key=lambda t: 0 if (t.get("important") or t.get("priority") == "high") else 1)
    done_count = sum(1 for t in todos if t.get("done"))

    cv.text((rx, HEADER_H + 16), f"АКТУАЛЬНЫЕ ЗАДАЧИ ({len(pending)})", fill=BLACK, font=_load_font("bold", 17))
    done_badge = f"Готово: {done_count}/{len(todos)}"
    dbw = _text_width(cv, done_badge, _load_font("bold", 15))
    cv.text((rx + rw - dbw, HEADER_H + 17), done_badge, fill=BLACK, font=_load_font("bold", 15))

    y = HEADER_H + 50
    if not pending:
        cv.text((rx, y + 52), "Все задачи выполнены!", fill=RED, font=_load_font("bold", 25))
    else:
        for item in pending[:4]:
            is_high = bool(item.get("important") or item.get("priority") == "high")
            cv.rectangle([rx, y + 7, rx + 22, y + 29], fill=WHITE, outline=(RED if is_high else BLACK), width=3)
            tx = rx + 34
            max_tw = rw - 36
            if is_high:
                cv.rounded_rectangle([tx, y + 7, tx + 21, y + 28], radius=4, fill=RED)
                cv.text((tx + 7, y + 5), "!", fill=WHITE, font=_load_font("bold", 17))
                tx += 29
                max_tw -= 29
            fnt = _load_font("bold", 20) if is_high else _load_font("semibold", 20)
            cv.text((tx, y + 4), _truncate(cv, str(item.get("text") or ""), fnt, max_tw), fill=BLACK, font=fnt)
            cv.line([rx, y + 42, rx + rw, y + 42], fill=BLACK, width=2)
            y += 50

    pose, _ = resolve_todo_pose(todos, now_dt.strftime("%Y-%m-%d"))
    cat_sz = 128
    mascot_y = FOOTER_Y - 14 - cat_sz
    _paste_cat_3c(cv, pose, rx, mascot_y, cat_sz, has_crown=bool(stats.get("has_crown")))

    phrase = pick_speech_bubble(state, weather, now_dt)
    bx = rx + cat_sz + 16
    bw = rw - cat_sz - 16
    _draw_speech_bubble(
        cv,
        bx,
        mascot_y + 4,
        bw,
        84,
        phrase,
        _load_font("semibold", 18),
        tail_side="left",
        max_lines=2,
        line_step=23,
        title="КОТ-РЕШАЛА",
        title_color=RED,
    )
    acc_count = len(state.get("totp_accounts") or [])
    cv.text((bx + 2, mascot_y + 100), f"2FA: {acc_count}  •  Ctrl+Alt+6 Фокус", fill=BLACK, font=_load_font("bold", 15))


def _render_focus(cv: TriColorCanvas, state: dict[str, Any], now_dt: datetime, now_ts: float) -> None:
    focus = state.get("focus") or {}
    active = bool(focus.get("active", False))
    phase = str(focus.get("phase") or "work")
    work_sec = max(60, int(focus.get("work_sec") or 1500))
    break_sec = max(60, int(focus.get("break_sec") or 300))
    total_sec = break_sec if phase == "break" else work_sec
    sessions = int(focus.get("completed_sessions") or 0)

    rem_sec = max(0, int(round(float(focus["ends_at"]) - now_ts))) if (active and focus.get("ends_at")) else total_sec

    if active and phase == "break":
        header_title = "ПЕРЕРЫВ • КОФЕ-БРЕЙК"
        badge_text = "ПЕРЕРЫВ 5 МИН"
        badge_color = BLACK
        cat_pose = "coffee"
        bubble_text = "Молодец, босс! Глоток кофе и разминка."
    elif active:
        header_title = "ФОКУС • ПОМОДОРО"
        badge_text = "НЕ ОТВЛЕКАЙСЯ"
        badge_color = RED
        cat_pose = "focus"
        bubble_text = "Кот следит за тобой! Не лезь в чаты."
    else:
        header_title = "ФОКУС • ПОМОДОРО"
        badge_text = "ГОТОВ К СТАРТУ"
        badge_color = BLACK
        cat_pose = "strict"
        bubble_text = "Жми Ctrl+Alt+6 или кнопку в «Делюгах»!"

    _draw_header(cv, header_title, now_dt)
    stats = _get_stats(state)

    lx, lw = 28, 492
    b_font = _load_font("bold", 17)
    bw = _text_width(cv, badge_text, b_font) + 30
    cv.rounded_rectangle([lx, HEADER_H + 22, lx + bw, HEADER_H + 58], radius=7, fill=(badge_color if active else WHITE), outline=badge_color, width=3)
    cv.text((lx + 15, HEADER_H + 29), badge_text, fill=(WHITE if active else badge_color), font=b_font)

    sess_text = f"Сессий: {sessions}"
    stw = _text_width(cv, sess_text, _load_font("mono_bold", 17))
    cv.text((lx + lw - stw, HEADER_H + 30), sess_text, fill=BLACK, font=_load_font("mono_bold", 17))

    timer_str = f"{rem_sec // 60:02d}:{rem_sec % 60:02d}"
    t_font = _load_font("mono_bold", 128)
    tw = _text_width(cv, timer_str, t_font)
    cv.text((lx + (lw - tw) // 2, HEADER_H + 74), timer_str, fill=BLACK, font=t_font)

    elapsed_frac = 0.0 if not active else (1.0 - rem_sec / max(1, total_sec))
    _draw_progress_bar(cv, lx, HEADER_H + 236, lw, 26, elapsed_frac, fill_color=badge_color)

    tc_y = HEADER_H + 284
    tc_h = FOOTER_Y - 18 - tc_y
    cv.rounded_rectangle([lx, tc_y, lx + lw, tc_y + tc_h], radius=9, fill=WHITE, outline=BLACK, width=3)
    cv.text((lx + 18, tc_y + 13), "ТЕКУЩАЯ ДЕЛЮГА", fill=RED, font=_load_font("bold", 14))
    task_text = str(focus.get("task_text") or "").strip() or "Выбери задачу в приложении «Делюги»"
    t_lines = _wrap_text(cv, task_text, _load_font("bold", 22), lw - 36, max_lines=2)
    for i, ln in enumerate(t_lines):
        cv.text((lx + 18, tc_y + 38 + i * 28), ln, fill=BLACK, font=_load_font("bold", 22))

    cv.line([544, HEADER_H + 16, 544, FOOTER_Y - 16], fill=BLACK, width=3)

    cat_sz = 242
    cx = 564 + (SCREEN_WIDTH - 564 - 24 - cat_sz) // 2
    _paste_cat_3c(cv, cat_pose, cx, HEADER_H + 22, cat_sz, has_crown=bool(stats.get("has_crown")))

    _draw_speech_bubble(
        cv,
        566,
        HEADER_H + 280,
        SCREEN_WIDTH - 566 - 24,
        106,
        bubble_text,
        _load_font("bold", 20),
        tail_side="top",
        max_lines=3,
        line_step=27,
    )


def _render_agent(cv: TriColorCanvas, state: dict[str, Any], now_dt: datetime, now_ts: float) -> None:
    screen = state.get("agent_screen") or {}
    title = str(screen.get("title") or "MCP ЭКРАН").upper()
    _draw_header(cv, _truncate(cv, title, _load_font("bold", 28), 520), now_dt)

    pad_x = 26
    content_w = SCREEN_WIDTH - pad_x * 2
    y = HEADER_H + 14
    footer_note = str(screen.get("footer_note") or "").strip()
    max_y = FOOTER_Y - (36 if footer_note else 14)

    source = str(screen.get("source") or "MCP").upper()
    subtitle = str(screen.get("subtitle") or "").strip()
    expires_at = screen.get("expires_at")
    ttl_badge = f"Автовозврат: {max(0, int(math.ceil(float(expires_at) - now_ts)))}с" if expires_at else ""

    if source or subtitle or ttl_badge:
        font_src = _load_font("bold", 14)
        font_sub = _load_font("semibold", 18)
        sw = _text_width(cv, source, font_src) + 18
        cv.rounded_rectangle([pad_x, y, pad_x + sw, y + 27], radius=5, fill=RED)
        cv.text((pad_x + 9, y + 6), source, fill=WHITE, font=font_src)

        tw_badge = 0
        if ttl_badge:
            tw_badge = _text_width(cv, ttl_badge, font_src) + 14
            cv.rounded_rectangle([SCREEN_WIDTH - pad_x - tw_badge, y, SCREEN_WIDTH - pad_x, y + 27], radius=5, fill=WHITE, outline=BLACK, width=2)
            cv.text((SCREEN_WIDTH - pad_x - tw_badge + 7, y + 6), ttl_badge, fill=BLACK, font=font_src)

        if subtitle:
            sub_x = pad_x + sw + 14
            sub_max = content_w - sw - 14 - (tw_badge + 14 if tw_badge else 0)
            cv.text((sub_x, y + 2), _truncate(cv, subtitle, font_sub, max(80, sub_max)), fill=BLACK, font=font_sub)
        y += 38

    blocks = screen.get("blocks") or []
    font_blk_title = _load_font("bold", 15)
    font_body = _load_font("semibold", 20)
    font_tbl_h = _load_font("bold", 15)
    font_tbl_c = _load_font("semibold", 16)

    for blk in blocks:
        if y >= max_y - 26:
            break
        btype = str(blk.get("type") or "text")
        btitle = str(blk.get("title") or "").strip().upper()
        if btitle and btype != "metrics":
            cv.text((pad_x, y), btitle, fill=RED, font=font_blk_title)
            y += 24

        if btype == "metrics":
            items = (blk.get("items") or [])[:4]
            if not items or y + 72 > max_y:
                continue
            gap = 14
            card_w = (content_w - gap * (len(items) - 1)) // len(items)
            card_h = 72
            for i, it in enumerate(items):
                cx = pad_x + i * (card_w + gap)
                cv.rounded_rectangle([cx, y, cx + card_w, y + card_h], radius=7, fill=WHITE, outline=BLACK, width=2)
                lbl = _truncate(cv, str(it.get("label") or "").upper(), _load_font("bold", 13), card_w - 22)
                val = _truncate(cv, str(it.get("value") or "—"), _load_font("bold", 29), card_w - 22)
                cv.text((cx + 13, y + 8), lbl, fill=RED if i == 0 else BLACK, font=_load_font("bold", 13))
                cv.text((cx + 13, y + 29), val, fill=BLACK, font=_load_font("bold", 29))
            y += card_h + 14

        elif btype == "list":
            for it in (blk.get("items") or [])[:8]:
                if y + 31 > max_y:
                    break
                txt = str(it.get("text") if isinstance(it, dict) else it)
                cv.ellipse([pad_x + 4, y + 11, pad_x + 12, y + 19], fill=RED)
                cv.text((pad_x + 22, y + 1), _truncate(cv, txt, font_body, content_w - 26), fill=BLACK, font=font_body)
                y += 32
            y += 8

        elif btype == "checklist":
            for it in (blk.get("items") or [])[:8]:
                if y + 31 > max_y:
                    break
                done = bool(it.get("done", False)) if isinstance(it, dict) else False
                txt = str(it.get("text") if isinstance(it, dict) else it)
                bx, by, bs = pad_x + 2, y + 4, 20
                if done:
                    cv.rectangle([bx, by, bx + bs, by + bs], fill=BLACK, outline=BLACK, width=2)
                    cv.line([bx + 3, by + 10, bx + 8, by + 15], fill=WHITE, width=2)
                    cv.line([bx + 8, by + 15, bx + 16, by + 5], fill=WHITE, width=2)
                else:
                    cv.rectangle([bx, by, bx + bs, by + bs], fill=WHITE, outline=BLACK, width=2)
                line = _truncate(cv, txt, font_body, content_w - 34)
                cv.text((pad_x + 30, y + 1), line, fill=BLACK, font=font_body)
                if done:
                    lw_t = _text_width(cv, line, font_body)
                    cv.line([pad_x + 30, y + 14, pad_x + 30 + lw_t, y + 14], fill=BLACK, width=2)
                y += 30
            y += 6

        elif btype == "table":
            headers = (blk.get("headers") or [])[:4]
            rows = (blk.get("rows") or [])[:6]
            cols = max(len(headers), max((len(r) for r in rows), default=0))
            if cols == 0:
                continue
            col_w = content_w // cols
            if headers and y + 27 <= max_y:
                cv.rectangle([pad_x, y, pad_x + content_w, y + 27], fill=BLACK)
                for c_idx, h in enumerate(headers):
                    cv.text((pad_x + c_idx * col_w + 10, y + 5), _truncate(cv, str(h), font_tbl_h, col_w - 16), fill=WHITE, font=font_tbl_h)
                y += 27
            for row in rows:
                if y + 28 > max_y:
                    break
                cv.rectangle([pad_x, y, pad_x + content_w, y + 28], fill=WHITE, outline=BLACK, width=2)
                for c_idx in range(min(cols, len(row))):
                    cv.text((pad_x + c_idx * col_w + 10, y + 5), _truncate(cv, str(row[c_idx]), font_tbl_c, col_w - 16), fill=BLACK, font=font_tbl_c)
                y += 28
            y += 10

        else:
            lines = _wrap_text(cv, str(blk.get("text") or ""), font_body, content_w - 20, max_lines=5)
            box_h = max(40, len(lines) * 27 + 16)
            if y + box_h > max_y:
                avail_lines = max(1, (max_y - y - 16) // 27)
                lines = lines[:avail_lines]
                box_h = len(lines) * 27 + 16
            if lines and y + box_h <= max_y:
                cv.rounded_rectangle([pad_x, y, pad_x + content_w, y + box_h], radius=7, fill=WHITE, outline=BLACK, width=2)
                for i, ln in enumerate(lines):
                    cv.text((pad_x + 12, y + 8 + i * 27), ln, fill=BLACK, font=font_body)
                y += box_h + 12

    if footer_note:
        cv.line([pad_x, FOOTER_Y - 30, SCREEN_WIDTH - pad_x, FOOTER_Y - 30], fill=BLACK, width=2)
        cv.text((pad_x, FOOTER_Y - 24), _truncate(cv, footer_note, _load_font("bold", 14), content_w), fill=BLACK, font=_load_font("bold", 14))


def render_frame(
    state: dict[str, Any],
    weather_data: dict[str, Any],
    *,
    now: float | None = None,
    refresh_mode: str = "partial",
) -> RenderedFrame:
    """Рендерит активный экран 880x528 в 3-цветный PNG и буфер 116 160 байт (BW + RED)."""
    now_ts = time.time() if now is None else now
    now_dt = datetime.fromtimestamp(now_ts)
    mode = state.get("active_mode", "todo")
    if mode not in MODES:
        mode = "todo"

    cv = TriColorCanvas(SCREEN_WIDTH, SCREEN_HEIGHT)

    if mode == "todo":
        _render_todo(cv, state, weather_data, now_dt)
    elif mode == "weather":
        _render_weather(cv, state, weather_data, now_dt)
    elif mode == "2fa":
        _render_2fa(cv, state, now_dt, now_ts)
    elif mode == "dashboard":
        _render_dashboard(cv, state, weather_data, now_dt)
    elif mode == "agent":
        _render_agent(cv, state, now_dt, now_ts)
    elif mode == "focus":
        _render_focus(cv, state, now_dt, now_ts)

    _draw_footer(cv, mode, state, now_dt)

    raw_bin = cv.to_raw_planes()
    png_bytes = cv.to_preview_png()
    frame_hash = hashlib.sha256(raw_bin).hexdigest()[:16]
    return RenderedFrame(
        png_bytes=png_bytes,
        raw_bin_bytes=raw_bin,
        frame_hash=frame_hash,
        mode=mode,
        refresh_mode="full" if refresh_mode == "full" else "partial",
        rendered_at=now_dt.strftime("%H:%M:%S"),
    )
