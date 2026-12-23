"""1-битный рендерер кадров 800x480 в стиле TRMNL для дисплея 7.5" E-Ink.

Важно о формате буфера:
- Pillow mode "1": бит 1 = белый (255), бит 0 = чёрный (0).
- GxEPD2 drawBitmap(0, 0, buf, 800, 480, GxEPD_BLACK, GxEPD_WHITE):
  бит 1 = передний план (чёрный), бит 0 = фон (белый).
Поэтому при формировании raw_bin_bytes (ровно 48 000 байт) выполняется
побитовая инверсия: b ^ 0xFF.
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
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    resolve_font_path,
)
from .totp import format_code, generate_totp

BLACK = 0
WHITE = 1

HEADER_H = 56
FOOTER_Y = 434
CONTENT_TOP = HEADER_H
CONTENT_BOTTOM = FOOTER_Y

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


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0]


def _text_height(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[3] - bbox[1]


def _truncate(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    if _text_width(draw, text, font) <= max_width:
        return text
    ellipsis = "…"
    trimmed = text
    while trimmed and _text_width(draw, trimmed + ellipsis, font) > max_width:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip() + ellipsis) if trimmed else ellipsis


def _format_temp(value: int | float | None, units: str = "C") -> str:
    if value is None:
        return "—"
    v = float(value)
    if units == "F":
        v = v * 9 / 5 + 32
    return f"{round(v)}°"


def _draw_cloud_shape(draw: ImageDraw.ImageDraw, cx: int, cy: int, scale: float, fill: int = WHITE, outline: int = BLACK, width: int = 3) -> None:
    """Рисует аккуратное облако из нескольких окружностей и плоского низа."""
    w = int(42 * scale)
    h = int(16 * scale)
    # Белая заливка контура
    draw.ellipse([cx - int(32 * scale), cy - int(6 * scale), cx - int(4 * scale), cy + int(22 * scale)], fill=fill, outline=outline, width=width)
    draw.ellipse([cx - int(18 * scale), cy - int(22 * scale), cx + int(16 * scale), cy + int(12 * scale)], fill=fill, outline=outline, width=width)
    draw.ellipse([cx + int(4 * scale), cy - int(10 * scale), cx + int(34 * scale), cy + int(20 * scale)], fill=fill, outline=outline, width=width)
    # Зачистка внутренних линий
    draw.rectangle([cx - int(22 * scale), cy + int(2 * scale), cx + int(22 * scale), cy + int(22 * scale) - width], fill=fill)
    draw.ellipse([cx - int(28 * scale), cy - int(2 * scale), cx - int(6 * scale), cy + int(19 * scale)], fill=fill)
    draw.ellipse([cx - int(15 * scale), cy - int(18 * scale), cx + int(13 * scale), cy + int(10 * scale)], fill=fill)
    draw.ellipse([cx + int(5 * scale), cy - int(6 * scale), cx + int(30 * scale), cy + int(18 * scale)], fill=fill)
    # Нижняя линия с перекрытием, чтобы не было зазора справа/слева
    draw.line([cx - int(22 * scale), cy + int(22 * scale) - 1, cx + int(24 * scale), cy + int(22 * scale) - 1], fill=outline, width=width)
    _ = (w, h)


def _draw_weather_icon(draw: ImageDraw.ImageDraw, icon: str, cx: int, cy: int, size: int = 84) -> None:
    """Рисует чёткую 1-битную векторную иконку погоды."""
    scale = size / 84.0
    lw = max(2, int(round(3 * scale)))

    if icon == "sun":
        r = int(17 * scale)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BLACK, outline=BLACK)
        inner_r = int(12 * scale)
        draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=WHITE)
        for angle_deg in range(0, 360, 45):
            rad = math.radians(angle_deg)
            x1 = cx + int(math.cos(rad) * 23 * scale)
            y1 = cy + int(math.sin(rad) * 23 * scale)
            x2 = cx + int(math.cos(rad) * 34 * scale)
            y2 = cy + int(math.sin(rad) * 34 * scale)
            draw.line([x1, y1, x2, y2], fill=BLACK, width=lw)
    elif icon == "partly":
        sx, sy = cx - int(14 * scale), cy - int(14 * scale)
        r = int(12 * scale)
        for angle_deg in range(0, 360, 45):
            rad = math.radians(angle_deg)
            x1 = sx + int(math.cos(rad) * 16 * scale)
            y1 = sy + int(math.sin(rad) * 16 * scale)
            x2 = sx + int(math.cos(rad) * 23 * scale)
            y2 = sy + int(math.sin(rad) * 23 * scale)
            draw.line([x1, y1, x2, y2], fill=BLACK, width=max(2, lw - 1))
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=WHITE, outline=BLACK, width=lw)
        _draw_cloud_shape(draw, cx + int(6 * scale), cy + int(6 * scale), scale * 0.85, fill=WHITE, outline=BLACK, width=lw)
    elif icon == "cloud":
        _draw_cloud_shape(draw, cx, cy, scale, fill=WHITE, outline=BLACK, width=lw)
    elif icon == "fog":
        _draw_cloud_shape(draw, cx, cy - int(8 * scale), scale * 0.85, fill=WHITE, outline=BLACK, width=lw)
        for i in range(2):
            yy = cy + int((18 + i * 9) * scale)
            draw.line([cx - int(24 * scale) + i * 6, yy, cx + int(24 * scale) - i * 4, yy], fill=BLACK, width=lw)
    elif icon == "rain":
        _draw_cloud_shape(draw, cx, cy - int(10 * scale), scale * 0.88, fill=WHITE, outline=BLACK, width=lw)
        for dx in (-16, -2, 12):
            x1 = cx + int(dx * scale)
            y1 = cy + int(16 * scale)
            draw.line([x1, y1, x1 - int(5 * scale), y1 + int(14 * scale)], fill=BLACK, width=lw)
    elif icon == "snow":
        _draw_cloud_shape(draw, cx, cy - int(10 * scale), scale * 0.88, fill=WHITE, outline=BLACK, width=lw)
        for dx, dy in ((-14, 20), (0, 26), (14, 20)):
            px = cx + int(dx * scale)
            py = cy + int(dy * scale)
            rad = max(2, int(3 * scale))
            draw.ellipse([px - rad, py - rad, px + rad, py + rad], fill=BLACK)
    elif icon == "storm":
        _draw_cloud_shape(draw, cx, cy - int(12 * scale), scale * 0.88, fill=WHITE, outline=BLACK, width=lw)
        bolt = [
            (cx + int(2 * scale), cy + int(8 * scale)),
            (cx - int(8 * scale), cy + int(22 * scale)),
            (cx + int(1 * scale), cy + int(22 * scale)),
            (cx - int(6 * scale), cy + int(36 * scale)),
        ]
        draw.line(bolt, fill=BLACK, width=max(2, lw + 1))
    else:
        _draw_cloud_shape(draw, cx, cy, scale, fill=WHITE, outline=BLACK, width=lw)


def _draw_header(draw: ImageDraw.ImageDraw, title: str, now_dt: datetime) -> None:
    """Верхняя шапка TRMNL (y=0..56)."""
    font_title = _load_font("bold", 25)
    font_date = _load_font("regular", 18)
    font_clock = _load_font("mono_bold", 26)

    # Левый акцентный квадратик + заголовок
    draw.rectangle([22, 16, 30, 40], fill=BLACK)
    draw.text((40, 11), title, fill=BLACK, font=font_title)

    # Справа дата и время
    clock_str = now_dt.strftime("%H:%M")
    date_str = f"{WEEKDAYS_FULL_RU[now_dt.weekday()]}, {now_dt.day} {MONTHS_GEN_RU[now_dt.month]}"
    clock_w = _text_width(draw, clock_str, font_clock)
    date_w = _text_width(draw, date_str, font_date)
    draw.text((SCREEN_WIDTH - 22 - clock_w, 13), clock_str, fill=BLACK, font=font_clock)
    draw.text((SCREEN_WIDTH - 22 - clock_w - 18 - date_w, 16), date_str, fill=BLACK, font=font_date)

    # Разделительная линия (двойной акцент)
    draw.line([0, HEADER_H - 2, SCREEN_WIDTH, HEADER_H - 2], fill=BLACK, width=2)


def _draw_footer(draw: ImageDraw.ImageDraw, active_mode: str, state: dict[str, Any], now_dt: datetime) -> None:
    """Нижний статус-бар TRMNL (y=434..480) с 5 вкладками."""
    draw.line([0, FOOTER_Y, SCREEN_WIDTH, FOOTER_Y], fill=BLACK, width=2)

    font_tab = _load_font("bold", 14)
    font_meta = _load_font("mono", 13)

    x = 16
    y_top = FOOTER_Y + 9
    y_bot = SCREEN_HEIGHT - 9
    for idx, mode_key in enumerate(MODES, start=1):
        label = f"{idx} {MODE_LABELS[mode_key].upper()}"
        tw = _text_width(draw, label, font_tab)
        pill_w = tw + 16
        if mode_key == active_mode:
            draw.rounded_rectangle([x, y_top, x + pill_w, y_bot], radius=5, fill=BLACK)
            draw.text((x + 8, y_top + 5), label, fill=WHITE, font=font_tab)
        else:
            draw.rounded_rectangle([x, y_top, x + pill_w, y_bot], radius=5, fill=WHITE, outline=BLACK, width=2)
            draw.text((x + 8, y_top + 5), label, fill=BLACK, font=font_tab)
        x += pill_w + 7

    device = state.get("device") or {}
    if device.get("online"):
        rssi = device.get("rssi")
        prefix = "SIM" if device.get("is_simulator") else "ESP32"
        status_str = f"{prefix} {rssi}dBm" if rssi is not None else f"{prefix} OK"
    else:
        status_str = "ЭМУЛЯТОР"

    meta_str = f"ОБН {now_dt.strftime('%H:%M:%S')} | {status_str}"
    mw = _text_width(draw, meta_str, font_meta)
    draw.text((SCREEN_WIDTH - 16 - mw, FOOTER_Y + 15), meta_str, fill=BLACK, font=font_meta)


def _draw_progress_bar(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, fraction: float) -> None:
    frac = max(0.0, min(1.0, fraction))
    draw.rectangle([x, y, x + w, y + h], fill=WHITE, outline=BLACK, width=2)
    fill_w = int((w - 4) * frac)
    if fill_w > 0:
        draw.rectangle([x + 2, y + 2, x + 2 + fill_w, y + h - 2], fill=BLACK)


def _select_todos_for_display(state: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Отбирает не удалённые задачи согласно фильтру показа на E-Ink."""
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
    # По умолчанию: Мой день + Важные
    return "МОЙ ДЕНЬ И ВАЖНЫЕ", [t for t in active if t.get("my_day") or t.get("important") or t.get("priority") == "high"]


def _format_due_short(due_date: str | None) -> str:
    if not due_date or len(due_date) < 10:
        return ""
    parts = due_date[:10].split("-")
    if len(parts) != 3:
        return ""
    return f"{parts[2]}.{parts[1]}"


def _render_todo(draw: ImageDraw.ImageDraw, state: dict[str, Any], now_dt: datetime) -> None:
    header_title, todos = _select_todos_for_display(state)
    _draw_header(draw, header_title, now_dt)

    total = len(todos)
    done_count = sum(1 for t in todos if t.get("done"))
    pending_count = total - done_count
    high_pending = sum(1 for t in todos if not t.get("done") and (t.get("important") or t.get("priority") == "high"))

    # Левая колонка: список задач
    split_x = 556
    draw.line([split_x, HEADER_H + 14, split_x, FOOTER_Y - 14], fill=BLACK, width=2)

    font_item = _load_font("regular", 20)
    font_item_bold = _load_font("bold", 20)
    font_empty = _load_font("regular", 22)
    font_more = _load_font("bold", 15)
    font_badge = _load_font("mono_bold", 13)

    # Сортировка: сначала невыполненные важные, затем невыполненные, затем выполненные
    ordered = sorted(
        todos,
        key=lambda t: (1 if t.get("done") else 0, 0 if (t.get("important") or t.get("priority") == "high") else 1),
    )

    visible = ordered[:7]
    if not visible:
        draw.text((40, 195), "В этом списке пока нет задач", fill=BLACK, font=font_empty)
    else:
        y = HEADER_H + 22
        row_h = 49
        for item in visible:
            done = bool(item.get("done"))
            is_high = bool(item.get("important") or item.get("priority") == "high") and not done
            text = str(item.get("text") or "")

            # Чекбокс
            cb_x, cb_y, cb_s = 26, y + 5, 22
            if done:
                draw.rectangle([cb_x, cb_y, cb_x + cb_s, cb_y + cb_s], fill=BLACK, outline=BLACK, width=2)
                draw.line([cb_x + 4, cb_y + 11, cb_x + 9, cb_y + 16], fill=WHITE, width=3)
                draw.line([cb_x + 9, cb_y + 16, cb_x + 18, cb_y + 6], fill=WHITE, width=3)
            else:
                draw.rectangle([cb_x, cb_y, cb_x + cb_s, cb_y + cb_s], fill=WHITE, outline=BLACK, width=2)

            # Компактные мета-метки справа (шаги 1/2, срок 23.12)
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
                mw = _text_width(draw, meta_str, font_badge)
                bx = right_edge - mw - 10
                by = y + 8
                draw.rounded_rectangle([bx, by, right_edge, by + 20], radius=3, fill=WHITE, outline=BLACK, width=1)
                draw.text((bx + 5, by + 2), meta_str, fill=BLACK, font=font_badge)
                meta_width = (right_edge - bx) + 10

            text_x = cb_x + cb_s + 14
            max_tw = split_x - text_x - 22 - meta_width

            if is_high:
                # Плашка приоритета "!"
                draw.rounded_rectangle([text_x, y + 6, text_x + 20, y + 26], radius=3, fill=BLACK)
                draw.text((text_x + 7, y + 5), "!", fill=WHITE, font=_load_font("bold", 16))
                text_x += 28
                max_tw -= 28

            fnt = font_item_bold if is_high else font_item
            line = _truncate(draw, text, fnt, max(80, max_tw))
            draw.text((text_x, y + 2), line, fill=BLACK, font=fnt)

            if done:
                tw = _text_width(draw, line, fnt)
                strike_y = y + 17
                draw.line([text_x, strike_y, text_x + tw, strike_y], fill=BLACK, width=2)

            # Пунктирная / тонкая линия-разделитель между строками
            sep_y = y + row_h - 9
            if sep_y < FOOTER_Y - 30:
                for sx in range(26, split_x - 22, 8):
                    draw.line([sx, sep_y, sx + 3, sep_y], fill=BLACK, width=1)
            y += row_h

        if len(ordered) > len(visible):
            extra = len(ordered) - len(visible)
            draw.text((26, FOOTER_Y - 28), f"+ ещё {extra} задач(и) в приложении", fill=BLACK, font=font_more)

    # Правая колонка: сводка дня
    rx = split_x + 22
    rw = SCREEN_WIDTH - rx - 22

    font_sec = _load_font("bold", 15)
    font_big = _load_font("bold", 54)
    font_sub = _load_font("regular", 18)
    font_stat = _load_font("bold", 26)
    font_hint = _load_font("mono", 14)

    draw.text((rx, HEADER_H + 22), "ПРОГРЕСС ДНЯ", fill=BLACK, font=font_sec)
    pct = int(round((done_count / total) * 100)) if total else 100
    draw.text((rx, HEADER_H + 46), f"{pct}%", fill=BLACK, font=font_big)
    draw.text((rx, HEADER_H + 112), f"Выполнено: {done_count} из {total}", fill=BLACK, font=font_sub)

    _draw_progress_bar(draw, rx, HEADER_H + 146, rw, 18, (done_count / total) if total else 1.0)

    # Мини-карточки счётчиков
    card_y = HEADER_H + 186
    half_w = (rw - 12) // 2
    draw.rounded_rectangle([rx, card_y, rx + half_w, card_y + 78], radius=6, fill=WHITE, outline=BLACK, width=2)
    draw.text((rx + 12, card_y + 8), "ОСТАЛОСЬ", fill=BLACK, font=_load_font("bold", 12))
    draw.text((rx + 12, card_y + 28), str(pending_count), fill=BLACK, font=font_stat)

    c2x = rx + half_w + 12
    draw.rounded_rectangle([c2x, card_y, c2x + half_w, card_y + 78], radius=6, fill=BLACK if high_pending else WHITE, outline=BLACK, width=2)
    fg = WHITE if high_pending else BLACK
    draw.text((c2x + 12, card_y + 8), "ВАЖНЫХ", fill=fg, font=_load_font("bold", 12))
    draw.text((c2x + 12, card_y + 28), str(high_pending), fill=fg, font=font_stat)

    # Подсказка хоткеев
    hy = HEADER_H + 288
    draw.line([rx, hy - 10, rx + rw, hy - 10], fill=BLACK, width=1)
    draw.text((rx, hy), "ГОРЯЧИЕ КЛАВИШИ", fill=BLACK, font=_load_font("bold", 13))
    draw.text((rx, hy + 24), "Ctrl+Alt+1  Задачи", fill=BLACK, font=font_hint)
    draw.text((rx, hy + 44), "Ctrl+Alt+2  Погода", fill=BLACK, font=font_hint)
    draw.text((rx, hy + 64), "Ctrl+Alt+3  2FA коды", fill=BLACK, font=font_hint)


def _render_weather(draw: ImageDraw.ImageDraw, state: dict[str, Any], weather: dict[str, Any], now_dt: datetime) -> None:
    units = (state.get("weather") or {}).get("units", "C")
    city = weather.get("city") or (state.get("weather") or {}).get("city") or "Город"
    title = f"ПОГОДА — {city.upper()}"
    _draw_header(draw, title, now_dt)

    cur = weather.get("current") or {}
    split_x = 342
    draw.line([split_x, HEADER_H + 14, split_x, FOOTER_Y - 14], fill=BLACK, width=2)

    # Левая карточка: текущая погода
    _draw_weather_icon(draw, cur.get("icon", "cloud"), 96, HEADER_H + 86, size=92)
    temp_str = _format_temp(cur.get("temp"), units)
    draw.text((160, HEADER_H + 34), temp_str, fill=BLACK, font=_load_font("bold", 82))

    cond = _truncate(draw, str(cur.get("label") or "Нет данных"), _load_font("bold", 22), split_x - 44)
    draw.text((26, HEADER_H + 150), cond, fill=BLACK, font=_load_font("bold", 22))

    if weather.get("offline"):
        draw.rounded_rectangle([26, HEADER_H + 186, 220, HEADER_H + 212], radius=4, fill=BLACK)
        draw.text((36, HEADER_H + 189), "НЕТ СЕТИ (КЕШ/ОФЛАЙН)", fill=WHITE, font=_load_font("bold", 13))

    # Метрики 2x2
    feels = _format_temp(cur.get("feels_like"), units)
    wind = f"{cur['wind_ms']} м/с" if cur.get("wind_ms") is not None else "—"
    hum = f"{cur['humidity']}%" if cur.get("humidity") is not None else "—"
    pres = f"{cur['pressure_mmhg']} мм" if cur.get("pressure_mmhg") is not None else "—"

    metrics = [
        ("ОЩУЩАЕТСЯ", feels),
        ("ВЕТЕР", wind),
        ("ВЛАЖНОСТЬ", hum),
        ("ДАВЛЕНИЕ", pres),
    ]
    my_base = HEADER_H + 226
    mw = 144
    mh = 64
    for idx, (lbl, val) in enumerate(metrics):
        col = idx % 2
        row = idx // 2
        mx = 26 + col * (mw + 10)
        my = my_base + row * (mh + 10)
        draw.rounded_rectangle([mx, my, mx + mw, my + mh], radius=5, fill=WHITE, outline=BLACK, width=2)
        draw.text((mx + 10, my + 7), lbl, fill=BLACK, font=_load_font("bold", 12))
        draw.text((mx + 10, my + 26), val, fill=BLACK, font=_load_font("bold", 24))

    # Правая часть: ближайшие часы (сверху)
    rx = split_x + 22
    rw = SCREEN_WIDTH - rx - 22
    draw.text((rx, HEADER_H + 18), "БЛИЖАЙШИЕ ЧАСЫ", fill=BLACK, font=_load_font("bold", 15))

    hourly = (weather.get("hourly") or [])[:4]
    slot_gap = 10
    slot_w = (rw - slot_gap * 3) // 4
    sy = HEADER_H + 46
    sh = 132
    for i, item in enumerate(hourly):
        sx = rx + i * (slot_w + slot_gap)
        draw.rounded_rectangle([sx, sy, sx + slot_w, sy + sh], radius=6, fill=WHITE, outline=BLACK, width=2)
        tw = _text_width(draw, item["time"], _load_font("mono_bold", 15))
        draw.text((sx + (slot_w - tw) // 2, sy + 10), item["time"], fill=BLACK, font=_load_font("mono_bold", 15))
        _draw_weather_icon(draw, item.get("icon", "cloud"), sx + slot_w // 2, sy + 62, size=50)
        t_str = _format_temp(item.get("temp"), units)
        t_w = _text_width(draw, t_str, _load_font("bold", 24))
        draw.text((sx + (slot_w - t_w) // 2, sy + 92), t_str, fill=BLACK, font=_load_font("bold", 24))

    # Правая часть: прогноз на 4 дня (снизу)
    dy_title = HEADER_H + 196
    draw.text((rx, dy_title), "ПРОГНОЗ НА 4 ДНЯ", fill=BLACK, font=_load_font("bold", 15))
    daily = (weather.get("daily") or [])[:4]
    dy = dy_title + 26
    row_h = 37
    for idx, d_item in enumerate(daily):
        ry = dy + idx * row_h
        draw.text((rx + 4, ry + 5), d_item.get("day", ""), fill=BLACK, font=_load_font("bold", 18))
        if d_item.get("date"):
            draw.text((rx + 96, ry + 8), d_item["date"], fill=BLACK, font=_load_font("mono", 14))
        _draw_weather_icon(draw, d_item.get("icon", "cloud"), rx + 166, ry + 17, size=32)
        t_max = _format_temp(d_item.get("max"), units)
        t_min = _format_temp(d_item.get("min"), units)
        range_str = f"{t_max}/{t_min}"
        rw_t = _text_width(draw, range_str, _load_font("mono_bold", 18))
        desc_x = rx + 194
        desc_max_w = max(60, (rx + rw - rw_t - 18) - desc_x)
        desc = _truncate(draw, str(d_item.get("label") or ""), _load_font("regular", 15), desc_max_w)
        draw.text((desc_x, ry + 7), desc, fill=BLACK, font=_load_font("regular", 15))
        draw.text((rx + rw - rw_t - 4, ry + 5), range_str, fill=BLACK, font=_load_font("mono_bold", 18))
        if idx < len(daily) - 1:
            draw.line([rx, ry + row_h - 1, rx + rw, ry + row_h - 1], fill=BLACK, width=1)


def _render_2fa(draw: ImageDraw.ImageDraw, state: dict[str, Any], now_dt: datetime, now_ts: float) -> None:
    _draw_header(draw, "2FA КОДЫ (TOTP)", now_dt)

    auto_hide = int(state.get("totp_auto_hide_sec", 60))
    changed_at = float(state.get("mode_changed_at", now_ts))
    if auto_hide > 0:
        hide_left = max(0, int(math.ceil(auto_hide - (now_ts - changed_at))))
        badge = f"Автоскрытие: {hide_left} с"
    else:
        badge = "Автоскрытие выкл."

    # Информационная полоса безопасности
    draw.rounded_rectangle([24, HEADER_H + 14, SCREEN_WIDTH - 24, HEADER_H + 46], radius=4, fill=BLACK)
    draw.text((38, HEADER_H + 19), "КОДЫ ОБНОВЛЯЮТСЯ КАЖДЫЕ 30 СЕК  •  НЕ ОСТАВЛЯЙТЕ НА ЭКРАНЕ", fill=WHITE, font=_load_font("bold", 13))
    bw = _text_width(draw, badge, _load_font("mono_bold", 14))
    draw.text((SCREEN_WIDTH - 38 - bw, HEADER_H + 19), badge, fill=WHITE, font=_load_font("mono_bold", 14))

    accounts = state.get("totp_accounts") or []
    if not accounts:
        draw.text((220, 220), "Нет добавленных 2FA аккаунтов", fill=BLACK, font=_load_font("bold", 24))
        draw.text((190, 258), "Добавьте ключ Base32 или otpauth:// в веб-панели", fill=BLACK, font=_load_font("regular", 18))
        return

    visible = accounts[:6]
    cols = 2
    rows = 2 if len(visible) <= 4 else 3
    margin_x = 24
    gap_x = 18
    gap_y = 14
    top_y = HEADER_H + 60
    avail_h = FOOTER_Y - 14 - top_y
    card_w = (SCREEN_WIDTH - margin_x * 2 - gap_x * (cols - 1)) // cols
    card_h = (avail_h - gap_y * (rows - 1)) // rows

    for idx, acc in enumerate(visible):
        col = idx % cols
        row = idx // cols
        cx = margin_x + col * (card_w + gap_x)
        cy = top_y + row * (card_h + gap_y)

        period = int(acc.get("period", 30))
        digits = int(acc.get("digits", 6))
        algo = str(acc.get("algorithm", "SHA1"))
        try:
            raw_code, remaining = generate_totp(acc["secret"], period=period, digits=digits, algorithm=algo, now=now_ts)
            code_str = format_code(raw_code)
        except Exception:  # noqa: BLE001
            code_str = "ERR OR"
            remaining = 0

        draw.rounded_rectangle([cx, cy, cx + card_w, cy + card_h], radius=8, fill=WHITE, outline=BLACK, width=3)

        issuer = _truncate(draw, str(acc.get("issuer") or "Сервис"), _load_font("bold", 22 if rows == 2 else 19), card_w - 92)
        label = _truncate(draw, str(acc.get("label") or ""), _load_font("regular", 15 if rows == 2 else 13), card_w - 92)

        draw.text((cx + 18, cy + (14 if rows == 2 else 8)), issuer, fill=BLACK, font=_load_font("bold", 22 if rows == 2 else 19))
        if label:
            draw.text((cx + 18, cy + (41 if rows == 2 else 30)), label, fill=BLACK, font=_load_font("regular", 15 if rows == 2 else 13))

        # Счётчик секунд справа сверху
        sec_str = f"{remaining:02d}с"
        badge_w = 52
        draw.rounded_rectangle(
            [cx + card_w - badge_w - 14, cy + 12, cx + card_w - 14, cy + 38],
            radius=4,
            fill=BLACK if remaining <= 6 else WHITE,
            outline=BLACK,
            width=2,
        )
        sw = _text_width(draw, sec_str, _load_font("mono_bold", 15))
        draw.text(
            (cx + card_w - badge_w - 14 + (badge_w - sw) // 2, cy + 17),
            sec_str,
            fill=WHITE if remaining <= 6 else BLACK,
            font=_load_font("mono_bold", 15),
        )

        # Крупный моноширинный код
        code_font = _load_font("mono_bold", 54 if rows == 2 else 40)
        cw = _text_width(draw, code_str, code_font)
        code_y = cy + (66 if rows == 2 else 44)
        draw.text((cx + (card_w - cw) // 2, code_y), code_str, fill=BLACK, font=code_font)

        # Прогресс-бар оставшегося времени
        bar_y = cy + card_h - (22 if rows == 2 else 16)
        _draw_progress_bar(draw, cx + 18, bar_y, card_w - 36, 10 if rows == 2 else 8, remaining / max(1, period))


def _render_dashboard(draw: ImageDraw.ImageDraw, state: dict[str, Any], weather: dict[str, Any], now_dt: datetime) -> None:
    _draw_header(draw, "ОБЗОР TRMNL 7.5\"", now_dt)

    split_x = 318
    draw.line([split_x, HEADER_H + 14, split_x, FOOTER_Y - 14], fill=BLACK, width=2)

    # Левая колонка: большие часы + компактная погода
    clock_str = now_dt.strftime("%H:%M")
    font_clock = _load_font("bold", 78)
    cw = _text_width(draw, clock_str, font_clock)
    draw.text(((split_x - cw) // 2, HEADER_H + 16), clock_str, fill=BLACK, font=font_clock)

    date_line = f"{now_dt.day} {MONTHS_GEN_RU[now_dt.month]} • {WEEKDAYS_FULL_RU[now_dt.weekday()]}"
    dw = _text_width(draw, date_line, _load_font("regular", 17))
    draw.text(((split_x - dw) // 2, HEADER_H + 108), date_line, fill=BLACK, font=_load_font("regular", 17))

    draw.line([24, HEADER_H + 146, split_x - 22, HEADER_H + 146], fill=BLACK, width=2)

    units = (state.get("weather") or {}).get("units", "C")
    cur = weather.get("current") or {}
    city = weather.get("city") or "Погода"
    _draw_weather_icon(draw, cur.get("icon", "cloud"), 78, HEADER_H + 206, size=72)
    draw.text((132, HEADER_H + 164), _format_temp(cur.get("temp"), units), fill=BLACK, font=_load_font("bold", 54))
    draw.text((134, HEADER_H + 226), _truncate(draw, city, _load_font("bold", 17), 166), fill=BLACK, font=_load_font("bold", 17))
    draw.text((28, HEADER_H + 258), _truncate(draw, str(cur.get("label") or ""), _load_font("regular", 17), split_x - 50), fill=BLACK, font=_load_font("regular", 17))

    # Нижняя карточка: статус ESP32
    dev = state.get("device") or {}
    card_y = HEADER_H + 296
    draw.rounded_rectangle([24, card_y, split_x - 22, FOOTER_Y - 18], radius=6, fill=BLACK if dev.get("online") else WHITE, outline=BLACK, width=2)
    fg = WHITE if dev.get("online") else BLACK
    draw.text((38, card_y + 9), "УСТРОЙСТВО ESP32", fill=fg, font=_load_font("bold", 12))
    if dev.get("online"):
        kind = "Симулятор" if dev.get("is_simulator") else "Онлайн"
        ip = dev.get("ip") or "—"
        draw.text((38, card_y + 28), f"{kind}: {ip}", fill=fg, font=_load_font("mono_bold", 15))
    else:
        draw.text((38, card_y + 28), "Ожидание платы / тест", fill=fg, font=_load_font("bold", 15))

    # Правая колонка: топ-5 активных задач (с учётом фильтра экрана)
    rx = split_x + 24
    rw = SCREEN_WIDTH - rx - 24
    _, todos = _select_todos_for_display(state)
    pending = [t for t in todos if not t.get("done")]
    pending.sort(key=lambda t: 0 if (t.get("important") or t.get("priority") == "high") else 1)
    done_count = sum(1 for t in todos if t.get("done"))

    draw.text((rx, HEADER_H + 20), f"АКТУАЛЬНЫЕ ЗАДАЧИ ({len(pending)})", fill=BLACK, font=_load_font("bold", 16))
    done_badge = f"Готово: {done_count}/{len(todos)}"
    dbw = _text_width(draw, done_badge, _load_font("mono_bold", 14))
    draw.text((rx + rw - dbw, HEADER_H + 22), done_badge, fill=BLACK, font=_load_font("mono_bold", 14))

    y = HEADER_H + 56
    if not pending:
        draw.text((rx, y + 60), "Все задачи выполнены!", fill=BLACK, font=_load_font("bold", 22))
    else:
        for item in pending[:5]:
            is_high = item.get("priority") == "high"
            draw.rectangle([rx, y + 6, rx + 20, y + 26], fill=WHITE, outline=BLACK, width=2)
            tx = rx + 32
            max_tw = rw - 34
            if is_high:
                draw.rounded_rectangle([tx, y + 7, tx + 18, y + 25], radius=3, fill=BLACK)
                draw.text((tx + 6, y + 5), "!", fill=WHITE, font=_load_font("bold", 15))
                tx += 26
                max_tw -= 26
            fnt = _load_font("bold", 19) if is_high else _load_font("regular", 19)
            draw.text((tx, y + 2), _truncate(draw, str(item.get("text") or ""), fnt, max_tw), fill=BLACK, font=fnt)
            draw.line([rx, y + 40, rx + rw, y + 40], fill=BLACK, width=1)
            y += 50

    # Счётчик 2FA аккаунтов внизу справа
    acc_count = len(state.get("totp_accounts") or [])
    tip_y = FOOTER_Y - 56
    draw.rounded_rectangle([rx, tip_y, rx + rw, FOOTER_Y - 18], radius=5, fill=WHITE, outline=BLACK, width=2)
    draw.text((rx + 14, tip_y + 9), f"2FA аккаунтов: {acc_count}  •  Ctrl+Alt+3 показать коды", fill=BLACK, font=_load_font("bold", 15))


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int = 5) -> list[str]:
    """Переносит текст по словам под заданную ширину (с троеточием на последней строке)."""
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        cand = f"{cur} {word}"
        if _text_width(draw, cand, font) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = word
            if len(lines) >= max_lines - 1:
                break
    remaining_idx = sum(len(ln.split()) for ln in lines)
    tail = " ".join(words[remaining_idx:])
    if tail:
        lines.append(_truncate(draw, tail, font, max_width))
    return lines[:max_lines]


def _render_agent(draw: ImageDraw.ImageDraw, state: dict[str, Any], now_dt: datetime, now_ts: float) -> None:
    """5-й экран [5] АГЕНТ — произвольные карточки, метрики, списки и таблицы от MCP/AI."""
    screen = state.get("agent_screen") or {}
    title = str(screen.get("title") or "АГЕНТ TRMNL").upper()
    _draw_header(draw, _truncate(draw, title, _load_font("bold", 25), 480), now_dt)

    pad_x = 24
    content_w = SCREEN_WIDTH - pad_x * 2
    y = HEADER_H + 12

    footer_note = str(screen.get("footer_note") or "").strip()
    max_y = FOOTER_Y - (34 if footer_note else 12)

    # Инфо-строка: плашка источника + подзаголовок + TTL
    source = str(screen.get("source") or "MCP").upper()
    subtitle = str(screen.get("subtitle") or "").strip()
    expires_at = screen.get("expires_at")
    ttl_badge = ""
    if expires_at:
        left = max(0, int(math.ceil(float(expires_at) - now_ts)))
        ttl_badge = f"Автовозврат: {left}с"

    if source or subtitle or ttl_badge:
        font_src = _load_font("mono_bold", 13)
        font_sub = _load_font("regular", 16)
        sw = _text_width(draw, source, font_src) + 16
        draw.rounded_rectangle([pad_x, y, pad_x + sw, y + 24], radius=4, fill=BLACK)
        draw.text((pad_x + 8, y + 5), source, fill=WHITE, font=font_src)

        tw_badge = 0
        if ttl_badge:
            tw_badge = _text_width(draw, ttl_badge, font_src) + 12
            draw.rounded_rectangle([SCREEN_WIDTH - pad_x - tw_badge, y, SCREEN_WIDTH - pad_x, y + 24], radius=4, fill=WHITE, outline=BLACK, width=2)
            draw.text((SCREEN_WIDTH - pad_x - tw_badge + 6, y + 5), ttl_badge, fill=BLACK, font=font_src)

        if subtitle:
            sub_x = pad_x + sw + 12
            sub_max = content_w - sw - 12 - (tw_badge + 12 if tw_badge else 0)
            draw.text((sub_x, y + 2), _truncate(draw, subtitle, font_sub, max(80, sub_max)), fill=BLACK, font=font_sub)
        y += 32

    blocks = screen.get("blocks") or []
    font_blk_title = _load_font("bold", 14)
    font_body = _load_font("regular", 18)
    font_tbl_h = _load_font("bold", 14)
    font_tbl_c = _load_font("regular", 15)

    for blk in blocks:
        if y >= max_y - 24:
            break
        btype = str(blk.get("type") or "text")
        btitle = str(blk.get("title") or "").strip().upper()
        if btitle and btype != "metrics":
            draw.text((pad_x, y), btitle, fill=BLACK, font=font_blk_title)
            y += 22

        if btype == "metrics":
            items = (blk.get("items") or [])[:4]
            if not items or y + 64 > max_y:
                continue
            gap = 12
            card_w = (content_w - gap * (len(items) - 1)) // len(items)
            card_h = 64
            for i, it in enumerate(items):
                cx = pad_x + i * (card_w + gap)
                draw.rounded_rectangle([cx, y, cx + card_w, y + card_h], radius=6, fill=WHITE, outline=BLACK, width=2)
                lbl = _truncate(draw, str(it.get("label") or "").upper(), _load_font("bold", 12), card_w - 20)
                val = _truncate(draw, str(it.get("value") or "—"), _load_font("bold", 26), card_w - 20)
                draw.text((cx + 12, y + 7), lbl, fill=BLACK, font=_load_font("bold", 12))
                draw.text((cx + 12, y + 25), val, fill=BLACK, font=_load_font("bold", 26))
            y += card_h + 10

        elif btype == "list":
            items = (blk.get("items") or [])[:8]
            for it in items:
                if y + 28 > max_y:
                    break
                txt = str(it.get("text") if isinstance(it, dict) else it)
                draw.ellipse([pad_x + 4, y + 10, pad_x + 11, y + 17], fill=BLACK)
                draw.text((pad_x + 20, y + 1), _truncate(draw, txt, font_body, content_w - 24), fill=BLACK, font=font_body)
                y += 29
            y += 8

        elif btype == "checklist":
            items = (blk.get("items") or [])[:8]
            for it in items:
                if y + 28 > max_y:
                    break
                done = bool(it.get("done", False)) if isinstance(it, dict) else False
                txt = str(it.get("text") if isinstance(it, dict) else it)
                bx, by, bs = pad_x + 2, y + 4, 18
                if done:
                    draw.rectangle([bx, by, bx + bs, by + bs], fill=BLACK, outline=BLACK, width=2)
                    draw.line([bx + 3, by + 9, bx + 7, by + 13], fill=WHITE, width=2)
                    draw.line([bx + 7, by + 13, bx + 15, by + 5], fill=WHITE, width=2)
                else:
                    draw.rectangle([bx, by, bx + bs, by + bs], fill=WHITE, outline=BLACK, width=2)
                line = _truncate(draw, txt, font_body, content_w - 30)
                draw.text((pad_x + 28, y + 1), line, fill=BLACK, font=font_body)
                if done:
                    lw_t = _text_width(draw, line, font_body)
                    draw.line([pad_x + 28, y + 13, pad_x + 28 + lw_t, y + 13], fill=BLACK, width=2)
                y += 26
            y += 6

        elif btype == "table":
            headers = (blk.get("headers") or [])[:4]
            rows = (blk.get("rows") or [])[:6]
            cols = max(len(headers), max((len(r) for r in rows), default=0))
            if cols == 0:
                continue
            col_w = content_w // cols
            if headers and y + 24 <= max_y:
                draw.rectangle([pad_x, y, pad_x + content_w, y + 24], fill=BLACK)
                for c_idx, h in enumerate(headers):
                    draw.text((pad_x + c_idx * col_w + 8, y + 4), _truncate(draw, str(h), font_tbl_h, col_w - 14), fill=WHITE, font=font_tbl_h)
                y += 24
            for r_idx, row in enumerate(rows):
                if y + 25 > max_y:
                    break
                draw.rectangle([pad_x, y, pad_x + content_w, y + 25], fill=WHITE, outline=BLACK, width=1)
                for c_idx in range(min(cols, len(row))):
                    draw.text((pad_x + c_idx * col_w + 8, y + 4), _truncate(draw, str(row[c_idx]), font_tbl_c, col_w - 14), fill=BLACK, font=font_tbl_c)
                y += 25
            y += 8

        else:  # text
            lines = _wrap_text(draw, str(blk.get("text") or ""), font_body, content_w - 16, max_lines=5)
            box_h = max(36, len(lines) * 25 + 14)
            if y + box_h > max_y:
                avail_lines = max(1, (max_y - y - 14) // 25)
                lines = lines[:avail_lines]
                box_h = len(lines) * 25 + 14
            if lines and y + box_h <= max_y:
                draw.rounded_rectangle([pad_x, y, pad_x + content_w, y + box_h], radius=6, fill=WHITE, outline=BLACK, width=2)
                for i, ln in enumerate(lines):
                    draw.text((pad_x + 10, y + 7 + i * 25), ln, fill=BLACK, font=font_body)
                y += box_h + 12

    if footer_note:
        draw.line([pad_x, FOOTER_Y - 28, SCREEN_WIDTH - pad_x, FOOTER_Y - 28], fill=BLACK, width=1)
        fn_font = _load_font("mono", 13)
        draw.text((pad_x, FOOTER_Y - 23), _truncate(draw, footer_note, fn_font, content_w), fill=BLACK, font=fn_font)


def render_frame(
    state: dict[str, Any],
    weather_data: dict[str, Any],
    *,
    now: float | None = None,
    refresh_mode: str = "partial",
) -> RenderedFrame:
    """Рендерит активный экран в 1-битный PNG и сырой буфер 48 000 байт для GxEPD2."""
    now_ts = time.time() if now is None else now
    now_dt = datetime.fromtimestamp(now_ts)
    mode = state.get("active_mode", "todo")
    if mode not in MODES:
        mode = "todo"

    img = Image.new("1", (SCREEN_WIDTH, SCREEN_HEIGHT), WHITE)
    draw = ImageDraw.Draw(img)

    if mode == "todo":
        _render_todo(draw, state, now_dt)
    elif mode == "weather":
        _render_weather(draw, state, weather_data, now_dt)
    elif mode == "2fa":
        _render_2fa(draw, state, now_dt, now_ts)
    elif mode == "dashboard":
        _render_dashboard(draw, state, weather_data, now_dt)
    elif mode == "agent":
        _render_agent(draw, state, now_dt, now_ts)

    _draw_footer(draw, mode, state, now_dt)

    # Сырой буфер для GxEPD2: инверсия битов (1=чёрный, 0=белый)
    pillow_bytes = img.tobytes()
    raw_bin = bytes(b ^ 0xFF for b in pillow_bytes)
    assert len(raw_bin) == FRAME_BYTES, f"Ожидалось {FRAME_BYTES} байт, получено {len(raw_bin)}"

    png_buf = BytesIO()
    img.save(png_buf, format="PNG", optimize=True)
    png_bytes = png_buf.getvalue()

    frame_hash = hashlib.sha256(raw_bin).hexdigest()[:16]
    return RenderedFrame(
        png_bytes=png_bytes,
        raw_bin_bytes=raw_bin,
        frame_hash=frame_hash,
        mode=mode,
        refresh_mode="full" if refresh_mode == "full" else "partial",
        rendered_at=now_dt.strftime("%H:%M:%S"),
    )
