"""Логика маскота «Деловой кот-решала»: позы, реплики, ранги, стрик и загрузка 1-bit спрайтов."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image

ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "cat"

# (мин. кол-во выполненных, уровень, полное название, короткое название, корона)
RANKS: tuple[tuple[int, int, str, str, bool], ...] = (
    (0, 1, "Стажёр по делюгам", "Стажёр", False),
    (5, 2, "Темщик", "Темщик", False),
    (20, 3, "Решала", "Решала", False),
    (50, 4, "Кот-директор", "Директор", True),
    (100, 5, "Крёстный кот", "Крёстный", True),
)

_PHRASES_OVERDUE = (
    "Дедлайны горят, босс. Пора решать!",
    "Срок прошёл — кот осуждающе смотрит.",
    "Просроченные делюги сами не закроются.",
)
_PHRASES_IMPORTANT = (
    "Важные горят. Начни с главной!",
    "Сначала серьёзные дела, потом кофе.",
    "Очки поправил — жму на фокус.",
)
_PHRASES_DONE = (
    "Все делюги порешаны. Можно чиллить!",
    "Красавчик! Кот официально одобряет.",
    "Чистый список — кайф для души.",
)
_PHRASES_EMPTY = (
    "Пусто? Накинь делюг или отдыхай.",
    "Ни одной задачи. Режим босса!",
    "Тишина и покой. Кот пьёт кофе.",
)
_PHRASES_PROGRESS = (
    "Половина за бортом, так держать!",
    "Темп отличный, дожимаем остаток.",
    "Хорошо идёшь. Глоток кофе — и вперёд.",
)
_PHRASES_MORNING = (
    "Доброе утро! Пора делать делюги.",
    "Кофе заварен, план на столе.",
    "Утро создано для чётких решений.",
)
_PHRASES_DAY = (
    "Фокус на главном, без суеты.",
    "Один шаг за раз — и всё закроем.",
    "Деловой настрой активирован.",
)
_PHRASES_EVENING = (
    "Вечер близко — добей пару мелочей.",
    "Хороший день, подводим итоги.",
    "Не забудь похвалить себя за день.",
)
_PHRASES_NIGHT = (
    "Поздно уже. Кот велит спать!",
    "Ночной режим: лучше отдыхать.",
    "Запиши на завтра и ложись спать.",
)


def _pick_by_hash(phrases: tuple[str, ...], seed: int) -> str:
    return phrases[abs(seed) % len(phrases)]


def compute_streak(completed_dates: list[str] | set[str], today: date | None = None) -> int:
    """Считает непрерывную серию дней с >=1 выполненной задачей."""
    today_d = today or date.today()
    valid: set[date] = set()
    for raw in completed_dates or ():
        try:
            valid.add(date.fromisoformat(str(raw)[:10]))
        except ValueError:
            continue
    if not valid:
        return 0

    if today_d in valid:
        cursor = today_d
    elif (today_d - timedelta(days=1)) in valid:
        cursor = today_d - timedelta(days=1)
    else:
        return 0

    streak = 0
    while cursor in valid:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def resolve_rank(total_completed: int) -> dict[str, Any]:
    """Определяет текущий ранг босса и цель до следующего."""
    total = max(0, int(total_completed))
    current = RANKS[0]
    next_rank = None
    for idx, r in enumerate(RANKS):
        if total >= r[0]:
            current = r
            next_rank = RANKS[idx + 1] if idx + 1 < len(RANKS) else None
    return {
        "rank_level": current[1],
        "rank_title": current[2],
        "rank_short": current[3],
        "has_crown": current[4],
        "next_rank_at": next_rank[0] if next_rank else None,
        "next_rank_title": next_rank[2] if next_rank else None,
    }


def build_stats_summary(
    stats_raw: dict[str, Any] | None,
    todos: list[dict[str, Any]] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Собирает готовую сводку статистики, серии и ранга для E-Ink и клиентов."""
    today_d = today or date.today()
    today_str = today_d.isoformat()
    raw = stats_raw or {}
    completed_dates_raw = [str(d)[:10] for d in (raw.get("completed_dates") or []) if d]
    # Уникальные отсортированные даты
    unique_dates = sorted(set(completed_dates_raw))

    active_done_count = sum(1 for t in (todos or []) if not t.get("deleted") and t.get("done"))
    total_completed = max(int(raw.get("total_completed") or 0), active_done_count)
    streak = compute_streak(unique_dates, today=today_d)
    best_streak = max(int(raw.get("best_streak") or 0), streak)
    rank = resolve_rank(total_completed)

    completed_today = sum(
        1
        for t in (todos or [])
        if not t.get("deleted") and t.get("done") and str(t.get("completed_at") or "").startswith(today_str)
    )
    if completed_today == 0 and today_str in unique_dates:
        completed_today = 1

    return {
        "total_completed": total_completed,
        "streak_days": streak,
        "best_streak": best_streak,
        "completed_today": completed_today,
        "completed_dates": unique_dates[-365:],
        **rank,
    }


def resolve_todo_pose(todos: list[dict[str, Any]], today_str: str | None = None) -> tuple[str, str]:
    """Подбирает позу кота и короткую метку состояния для экрана задач."""
    today_s = today_str or date.today().isoformat()
    total = len(todos)
    if total == 0:
        return ("chill", "ВСЕ ПОРЕШАНЫ")

    done_count = sum(1 for t in todos if t.get("done"))
    pending = total - done_count
    if pending == 0:
        return ("chill", "ВСЕ ПОРЕШАНЫ")

    has_overdue = any(
        (not t.get("done")) and t.get("due_date") and str(t.get("due_date"))[:10] < today_s
        for t in todos
    )
    high_pending = sum(
        1 for t in todos if (not t.get("done")) and (t.get("important") or t.get("priority") == "high")
    )

    if has_overdue or (high_pending > 0 and done_count == 0):
        return ("strict", "РЕШАЙ ДАВАЙ!")
    if done_count > 0 and (done_count / total) >= 0.4:
        return ("coffee", "КОФЕ-БРЕЙК")
    if high_pending > 0:
        return ("strict", "ВАЖНЫЕ ГОРЯТ")
    return ("cozy", "КОТ НА ПОСТУ")


def resolve_weather_pose(weather: dict[str, Any] | None) -> tuple[str, str]:
    """Подбирает погодную позу кота и короткий совет для экрана погоды."""
    cur = (weather or {}).get("current") or {}
    icon = str(cur.get("icon") or "cloud").lower()
    temp = cur.get("temp")

    if icon in ("rain", "storm"):
        return ("umbrella", "Зонт не забудь, босс")
    if icon == "snow" or (temp is not None and float(temp) <= 0):
        return ("winter", "Ушанку надел — вперёд!")
    if icon in ("sun", "partly") and (temp is None or float(temp) > 0):
        return ("sunny", "Очки на месте, погода топ")
    return ("cozy", "Нормально для делюг")


def pick_speech_bubble(
    state: dict[str, Any],
    weather: dict[str, Any] | None = None,
    now_dt: datetime | None = None,
) -> str:
    """Выбирает короткую остроумную реплику кота (стабильную в пределах часа/события)."""
    dt = now_dt or datetime.now()
    today_s = dt.strftime("%Y-%m-%d")

    active_todos = [t for t in (state.get("todos") or []) if not t.get("deleted")]
    focus = state.get("focus") or {}
    if focus.get("active"):
        if focus.get("phase") == "break":
            return "Перерыв 5 мин — налей кофе!"
        return "Не отвлекайся, кот следит!"

    total = len(active_todos)
    done_count = sum(1 for t in active_todos if t.get("done"))
    pending = total - done_count
    overdue_count = sum(
        1
        for t in active_todos
        if (not t.get("done")) and t.get("due_date") and str(t.get("due_date"))[:10] < today_s
    )
    high_pending = sum(
        1
        for t in active_todos
        if (not t.get("done")) and (t.get("important") or t.get("priority") == "high")
    )

    seed = dt.timetuple().tm_yday * 31 + dt.hour + done_count * 7 + pending * 3

    if total == 0:
        return _pick_by_hash(_PHRASES_EMPTY, seed)
    if pending == 0:
        return _pick_by_hash(_PHRASES_DONE, seed)
    if overdue_count > 0:
        return _pick_by_hash(_PHRASES_OVERDUE, seed)
    if high_pending > 0 and done_count == 0:
        return _pick_by_hash(_PHRASES_IMPORTANT, seed)

    # Погодный комментарий в утренние/дневные часы, если нет пожара по задачам
    cur = (weather or {}).get("current") or {}
    w_icon = str(cur.get("icon") or "")
    if dt.hour % 3 == 0 and w_icon in ("rain", "storm"):
        return "Там льёт — бери зонт!"
    if dt.hour % 3 == 0 and w_icon == "snow":
        return "Снег за окном, чай в кружке."

    if done_count > 0 and (done_count / total) >= 0.4:
        return _pick_by_hash(_PHRASES_PROGRESS, seed)

    h = dt.hour
    if 6 <= h < 12:
        return _pick_by_hash(_PHRASES_MORNING, seed)
    if 12 <= h < 18:
        return _pick_by_hash(_PHRASES_DAY, seed)
    if 18 <= h < 23:
        return _pick_by_hash(_PHRASES_EVENING, seed)
    return _pick_by_hash(_PHRASES_NIGHT, seed)


def _split_sprite_3c(path: Path, size: tuple[int, int]) -> tuple[Image.Image, Image.Image] | None:
    """Раскладывает RGB-спрайт на 2 маски mode='1' (0=чернила, 1=прозрачно): (bw_mask, red_mask)."""
    if not path.exists():
        return None
    try:
        im = Image.open(path).convert("RGB")
        if im.size != size:
            im = im.resize(size, Image.Resampling.LANCZOS)
        w, h = im.size
        bw = Image.new("1", (w, h), 1)
        red = Image.new("1", (w, h), 1)
        src = im.load()
        bw_px = bw.load()
        red_px = red.load()
        for y in range(h):
            for x in range(w):
                r, g, b = src[x, y]
                if r > 155 and g < 110 and b < 110:
                    red_px[x, y] = 0
                elif (r * 0.299 + g * 0.587 + b * 0.114) < 155:
                    bw_px[x, y] = 0
        return bw, red
    except OSError:
        return None


@lru_cache(maxsize=64)
def load_cat_sprite_3c(pose: str, size: tuple[int, int] = (136, 136)) -> tuple[Image.Image, Image.Image] | None:
    """Загружает 3-цветный спрайт кота и возвращает маски (bw_mask, red_mask)."""
    path = ASSETS_DIR / f"{pose}.png"
    if not path.exists():
        path = ASSETS_DIR / "cozy.png"
    return _split_sprite_3c(path, size)


@lru_cache(maxsize=8)
def load_crown_sprite_3c(size: tuple[int, int] = (40, 26)) -> tuple[Image.Image, Image.Image] | None:
    """Загружает 3-цветную корону босса (красная с чёрным контуром)."""
    return _split_sprite_3c(ASSETS_DIR / "crown.png", size)


@lru_cache(maxsize=64)
def load_cat_sprite(pose: str, size: tuple[int, int] = (124, 124), threshold: int = 165) -> Image.Image | None:
    """Загружает монохромный спрайт кота и переводит его в чёткий 1-bit ('1')."""
    path = ASSETS_DIR / f"{pose}.png"
    if not path.exists():
        path = ASSETS_DIR / "cozy.png"
    if not path.exists():
        return None
    try:
        im = Image.open(path).convert("L")
        if im.size != size:
            im = im.resize(size, Image.Resampling.LANCZOS)
        return im.point(lambda p: 255 if p >= threshold else 0, mode="1")
    except OSError:
        return None


@lru_cache(maxsize=8)
def load_crown_sprite(size: tuple[int, int] = (34, 22), threshold: int = 165) -> Image.Image | None:
    """Загружает мини-корону для высоких рангов (уровень 4–5)."""
    path = ASSETS_DIR / "crown.png"
    if not path.exists():
        return None
    try:
        im = Image.open(path).convert("L")
        if im.size != size:
            im = im.resize(size, Image.Resampling.LANCZOS)
        return im.point(lambda p: 255 if p >= threshold else 0, mode="1")
    except OSError:
        return None
