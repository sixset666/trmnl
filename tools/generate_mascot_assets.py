"""Генератор спрайтов маскота «Деловой кот-решала» для TRMNL 7.5" E-Ink и приложения «Делюги».

Генерирует:
1. Высококонтрастные монохромные PNG (256x256 grayscale) для 1-битного E-Ink:
   server/assets/cat/{strict,coffee,chill,focus,umbrella,winter,sunny,cozy}.png
   server/assets/cat/crown.png (96x64)
2. Цветные PNG с прозрачным фоном (256x256 RGBA) для интерфейса «Делюги»:
   app/ui/cat/{chill,search,focus}.png
3. Превью-лист (включая 1-битный предпросмотр после threshold=165) в указанную папку scratch.
"""

from __future__ import annotations

from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

BASE_DIR = Path(__file__).resolve().parent.parent
EINK_DIR = BASE_DIR / "server" / "assets" / "cat"
UI_DIR = BASE_DIR / "app" / "ui" / "cat"
SCRATCH_DIR = Path(r"C:\Users\BtAdmin\.gemini\antigravity\brain\2db7fe37-c29d-4ea8-8920-5c04cbffa8dc\scratch")

EINK_DIR.mkdir(parents=True, exist_ok=True)
UI_DIR.mkdir(parents=True, exist_ok=True)
SCRATCH_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Общие SVG-блоки для монохромного 1-битного E-Ink (строго #000000 и #FFFFFF)
# ---------------------------------------------------------------------------
def _wrap_eink(body: str, viewbox: str = "0 0 256 256") -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{viewbox}" width="256" height="256">'
        f'<rect width="256" height="256" fill="#FFFFFF"/>'
        f"{body}</svg>"
    )


def _eink_base_suit() -> str:
    return """
    <!-- Пиджак и галстук -->
    <path d="M36 258 C40 202, 74 182, 128 182 C182 182, 216 202, 220 258 Z"
          fill="#000000" stroke="#000000" stroke-width="6" stroke-linejoin="round"/>
    <path d="M98 183 L128 246 L158 183 Z" fill="#FFFFFF" stroke="#000000" stroke-width="5" stroke-linejoin="round"/>
    <path d="M117 198 L139 198 L135 213 L121 213 Z" fill="#000000"/>
    <path d="M121 213 L135 213 L143 258 L113 258 Z" fill="#000000"/>
    <!-- Белые лацканы-линии -->
    <path d="M84 187 L68 222 L102 252" fill="none" stroke="#FFFFFF" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="M172 187 L188 222 L154 252" fill="none" stroke="#FFFFFF" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
    """


def _eink_head_ears(shift_y: int = 0) -> str:
    return f"""
    <g transform="translate(0 {shift_y})">
      <!-- Уши -->
      <path d="M62 112 L52 44 L108 78 Z" fill="#FFFFFF" stroke="#000000" stroke-width="8" stroke-linejoin="round"/>
      <path d="M72 100 L66 64 L96 82 Z" fill="#000000"/>
      <path d="M194 112 L204 44 L148 78 Z" fill="#FFFFFF" stroke="#000000" stroke-width="8" stroke-linejoin="round"/>
      <path d="M184 100 L190 64 L160 82 Z" fill="#000000"/>
      <!-- Голова -->
      <path d="M46 138 C46 88, 78 68, 128 68 C178 68, 210 88, 210 138 C210 182, 176 198, 128 198 C80 198, 46 182, 46 138 Z"
            fill="#FFFFFF" stroke="#000000" stroke-width="8"/>
      <!-- Полоски на лбу -->
      <path d="M112 72 L117 94" stroke="#000000" stroke-width="7" stroke-linecap="round"/>
      <path d="M128 70 L128 98" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
      <path d="M144 72 L139 94" stroke="#000000" stroke-width="7" stroke-linecap="round"/>
    </g>
    """


def _eink_sunglasses(shift_y: int = 0) -> str:
    return f"""
    <g transform="translate(0 {shift_y})">
      <line x1="48" y1="115" x2="208" y2="115" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
      <path d="M58 110 L118 110 C120 136, 108 150, 88 150 C68 150, 56 136, 58 110 Z"
            fill="#000000" stroke="#000000" stroke-width="5" stroke-linejoin="round"/>
      <path d="M138 110 L198 110 C200 136, 188 150, 168 150 C148 150, 136 136, 138 110 Z"
            fill="#000000" stroke="#000000" stroke-width="5" stroke-linejoin="round"/>
      <path d="M116 118 Q128 110 140 118" fill="none" stroke="#000000" stroke-width="7" stroke-linecap="round"/>
      <!-- Чёткие белые блики -->
      <path d="M70 117 L83 117 L71 141 L64 136 Z" fill="#FFFFFF"/>
      <path d="M150 117 L163 117 L151 141 L144 136 Z" fill="#FFFFFF"/>
    </g>
    """


def _eink_muzzle(smile: str = "smirk", shift_y: int = 0) -> str:
    if smile == "strict":
        mouth = '<path d="M106 174 Q128 160 150 174" fill="none" stroke="#000000" stroke-width="6" stroke-linecap="round"/>'
    elif smile == "flat":
        mouth = '<line x1="108" y1="170" x2="148" y2="170" stroke="#000000" stroke-width="6" stroke-linecap="round"/>'
    elif smile == "chill":
        mouth = (
            '<path d="M102 166 Q116 180 128 168 Q140 180 154 166" fill="none" '
            'stroke="#000000" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    else:
        mouth = (
            '<path d="M128 160 L128 168" stroke="#000000" stroke-width="5" stroke-linecap="round"/>'
            '<path d="M104 170 Q116 178 128 168 Q140 179 154 164" fill="none" '
            'stroke="#000000" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    return f"""
    <g transform="translate(0 {shift_y})">
      <path d="M119 152 Q128 147 137 152 L128 162 Z" fill="#000000"/>
      {mouth}
      <!-- Усы -->
      <path d="M26 154 L66 159" stroke="#000000" stroke-width="5" stroke-linecap="round"/>
      <path d="M30 172 L68 168" stroke="#000000" stroke-width="5" stroke-linecap="round"/>
      <path d="M230 154 L190 159" stroke="#000000" stroke-width="5" stroke-linecap="round"/>
      <path d="M226 172 L188 168" stroke="#000000" stroke-width="5" stroke-linecap="round"/>
    </g>
    """


EINK_SVGS: dict[str, str] = {
    "cozy": _wrap_eink(
        _eink_base_suit() + _eink_head_ears() + _eink_sunglasses() + _eink_muzzle("smirk")
    ),
    "strict": _wrap_eink(
        _eink_base_suit()
        + _eink_head_ears()
        + _eink_sunglasses()
        + """
        <!-- Сердитые брови над очками -->
        <path d="M64 94 L112 106" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
        <path d="M192 94 L144 106" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
        """
        + _eink_muzzle("strict")
        + """
        <!-- Секундомер / дедлайн сбоку вместо двусмысленной лапы -->
        <g transform="translate(178 154)">
          <rect x="20" y="0" width="20" height="8" rx="3" fill="#000000"/>
          <circle cx="30" cy="36" r="26" fill="#FFFFFF" stroke="#000000" stroke-width="7"/>
          <circle cx="30" cy="36" r="3.5" fill="#000000"/>
          <line x1="30" y1="36" x2="30" y2="20" stroke="#000000" stroke-width="6" stroke-linecap="round"/>
          <line x1="30" y1="36" x2="43" y2="41" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        </g>
        <!-- Знак восклицания в углу -->
        <g transform="translate(22 24)">
          <rect x="0" y="0" width="38" height="48" rx="8" fill="#000000"/>
          <rect x="15" y="9" width="8" height="20" rx="4" fill="#FFFFFF"/>
          <circle cx="19" cy="38" r="4.5" fill="#FFFFFF"/>
        </g>
        """
    ),
    "coffee": _wrap_eink(
        _eink_base_suit()
        + _eink_head_ears(-2)
        + _eink_sunglasses(-2)
        + _eink_muzzle("chill", -2)
        + """
        <!-- Кружка кофе в лапе -->
        <g transform="translate(162 164)">
          <!-- Пар -->
          <path d="M18 -6 Q12 -18 20 -30 Q26 -40 18 -50" fill="none" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
          <path d="M38 -4 Q32 -16 40 -26 Q46 -36 38 -46" fill="none" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
          <!-- Ручка -->
          <path d="M56 16 C78 16, 78 52, 56 52" fill="none" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
          <!-- Тело кружки -->
          <rect x="4" y="4" width="54" height="62" rx="9" fill="#FFFFFF" stroke="#000000" stroke-width="7"/>
          <rect x="10" y="10" width="42" height="10" fill="#000000"/>
          <!-- Кофейное зерно / значок -->
          <path d="M22 36 Q31 28 40 36 Q31 48 22 36 Z" fill="#000000"/>
          <!-- Лапа обхватывает -->
          <ellipse cx="4" cy="40" rx="14" ry="18" fill="#FFFFFF" stroke="#000000" stroke-width="7"/>
        </g>
        """
    ),
    "chill": _wrap_eink(
        _eink_base_suit()
        + _eink_head_ears(4)
        + _eink_sunglasses(4)
        + _eink_muzzle("chill", 4)
        + """
        <!-- Палец вверх / галочка одобрения -->
        <g transform="translate(182 146)">
          <circle cx="30" cy="30" r="28" fill="#000000"/>
          <path d="M16 31 L26 42 L45 19" fill="none" stroke="#FFFFFF" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
        </g>
        <!-- Zzz -->
        <text x="16" y="54" font-family="Segoe UI, Arial, sans-serif" font-weight="900" font-size="38" fill="#000000">Z</text>
        <text x="44" y="36" font-family="Segoe UI, Arial, sans-serif" font-weight="900" font-size="26" fill="#000000">z</text>
        <text x="64" y="24" font-family="Segoe UI, Arial, sans-serif" font-weight="900" font-size="18" fill="#000000">z</text>
        """
    ),
    "focus": _wrap_eink(
        _eink_base_suit()
        + _eink_head_ears()
        + """
        <!-- Внимательные глаза НАД приспущенными очками -->
        <ellipse cx="89" cy="109" rx="19" ry="15" fill="#FFFFFF" stroke="#000000" stroke-width="6"/>
        <ellipse cx="167" cy="109" rx="19" ry="15" fill="#FFFFFF" stroke="#000000" stroke-width="6"/>
        <circle cx="89" cy="110" r="8.5" fill="#000000"/>
        <circle cx="92" cy="107" r="2.8" fill="#FFFFFF"/>
        <circle cx="167" cy="110" r="8.5" fill="#000000"/>
        <circle cx="170" cy="107" r="2.8" fill="#FFFFFF"/>
        <!-- Строгие брови -->
        <path d="M62 88 L112 96" stroke="#000000" stroke-width="7.5" stroke-linecap="round"/>
        <path d="M194 88 L144 96" stroke="#000000" stroke-width="7.5" stroke-linecap="round"/>
        <!-- Приспущенные очки ниже глаз -->
        <g transform="translate(0 18)">
          <line x1="48" y1="115" x2="208" y2="115" stroke="#000000" stroke-width="7" stroke-linecap="round"/>
          <path d="M58 110 L118 110 C120 132, 108 144, 88 144 C68 144, 56 132, 58 110 Z"
                fill="#000000" stroke="#000000" stroke-width="4" stroke-linejoin="round"/>
          <path d="M138 110 L198 110 C200 132, 188 144, 168 144 C148 144, 136 132, 138 110 Z"
                fill="#000000" stroke="#000000" stroke-width="4" stroke-linejoin="round"/>
          <path d="M116 118 Q128 111 140 118" fill="none" stroke="#000000" stroke-width="6.5" stroke-linecap="round"/>
          <path d="M70 116 L81 116 L71 136 L65 132 Z" fill="#FFFFFF"/>
          <path d="M150 116 L161 116 L151 136 L145 132 Z" fill="#FFFFFF"/>
        </g>
        """
        + _eink_muzzle("flat", 6)
    ),
    "umbrella": _wrap_eink(
        """
        <!-- Дождь -->
        <line x1="22" y1="24" x2="10" y2="54" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        <line x1="234" y1="28" x2="222" y2="58" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        <line x1="24" y1="112" x2="14" y2="142" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        <line x1="238" y1="118" x2="228" y2="148" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        <line x1="36" y1="190" x2="26" y2="218" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        <line x1="228" y1="194" x2="218" y2="222" stroke="#000000" stroke-width="5.5" stroke-linecap="round"/>
        <!-- Ручка зонта -->
        <line x1="194" y1="54" x2="194" y2="232" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
        <path d="M194 232 C194 248, 174 248, 174 232" fill="none" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
        """
        + _eink_base_suit().replace('transform="', 'transform="')
        + '<g transform="translate(-8 20) scale(0.92)">'
        + _eink_head_ears()
        + _eink_sunglasses()
        + _eink_muzzle("flat")
        + "</g>"
        + """
        <!-- Большой чёрный купол зонта -->
        <path d="M22 86 C36 16, 220 16, 234 86 Q200 72 172 86 Q128 70 84 86 Q56 72 22 86 Z"
              fill="#000000" stroke="#000000" stroke-width="6" stroke-linejoin="round"/>
        <path d="M128 18 L128 8" stroke="#000000" stroke-width="8" stroke-linecap="round"/>
        <!-- Белые рёбра зонта -->
        <path d="M128 24 Q90 48 84 82" fill="none" stroke="#FFFFFF" stroke-width="5" stroke-linecap="round"/>
        <path d="M128 24 Q166 48 172 82" fill="none" stroke="#FFFFFF" stroke-width="5" stroke-linecap="round"/>
        """
    ),
    "winter": _wrap_eink(
        """
        <!-- Снежинки -->
        <circle cx="24" cy="40" r="5" fill="#000000"/>
        <circle cx="230" cy="36" r="5.5" fill="#000000"/>
        <circle cx="34" cy="186" r="4.5" fill="#000000"/>
        <circle cx="224" cy="196" r="5" fill="#000000"/>
        <g stroke="#000000" stroke-width="4" stroke-linecap="round">
          <line x1="226" y1="114" x2="226" y2="138"/>
          <line x1="214" y1="126" x2="238" y2="126"/>
          <line x1="218" y1="118" x2="234" y2="134"/>
          <line x1="234" y1="118" x2="218" y2="134"/>
          <line x1="26" y1="114" x2="26" y2="134"/>
          <line x1="16" y1="124" x2="36" y2="124"/>
        </g>
        """
        + _eink_base_suit()
        + """
        <!-- Голова (уши спрятаны под ушанкой) -->
        <path d="M46 144 C46 96, 78 78, 128 78 C178 78, 210 96, 210 144 C210 186, 176 202, 128 202 C80 202, 46 186, 46 144 Z"
              fill="#FFFFFF" stroke="#000000" stroke-width="8"/>
        """
        + _eink_sunglasses(6)
        + _eink_muzzle("smirk", 8)
        + """
        <!-- Шапка-ушанка -->
        <path d="M50 100 C48 48, 84 30, 128 30 C172 30, 208 48, 206 100 Z"
              fill="#000000" stroke="#000000" stroke-width="6" stroke-linejoin="round"/>
        <!-- Меховой козырёк -->
        <rect x="44" y="84" width="168" height="30" rx="14" fill="#FFFFFF" stroke="#000000" stroke-width="7"/>
        <!-- Кокарда-звёздочка -->
        <polygon points="128,89 131,96 139,96 133,101 135,108 128,104 121,108 123,101 117,96 125,96" fill="#000000"/>
        <!-- Уши шапки -->
        <rect x="24" y="102" width="32" height="72" rx="14" fill="#000000" stroke="#000000" stroke-width="5"/>
        <rect x="200" y="102" width="32" height="72" rx="14" fill="#000000" stroke="#000000" stroke-width="5"/>
        <rect x="30" y="112" width="20" height="52" rx="9" fill="#FFFFFF"/>
        <rect x="206" y="112" width="20" height="52" rx="9" fill="#FFFFFF"/>
        <!-- Тёплый полосатый шарф -->
        <rect x="52" y="188" width="152" height="32" rx="14" fill="#FFFFFF" stroke="#000000" stroke-width="7"/>
        <rect x="78" y="191" width="14" height="26" fill="#000000"/>
        <rect x="116" y="191" width="14" height="26" fill="#000000"/>
        <rect x="154" y="191" width="14" height="26" fill="#000000"/>
        <rect x="158" y="216" width="30" height="42" rx="8" fill="#FFFFFF" stroke="#000000" stroke-width="7"/>
        <rect x="161" y="232" width="24" height="9" fill="#000000"/>
        """
    ),
    "sunny": _wrap_eink(
        """
        <!-- Солнечные лучи на фоне -->
        <g stroke="#000000" stroke-width="7" stroke-linecap="round">
          <line x1="128" y1="8" x2="128" y2="34"/>
          <line x1="48" y1="24" x2="66" y2="44"/>
          <line x1="208" y1="24" x2="190" y2="44"/>
          <line x1="10" y1="82" x2="36" y2="90"/>
          <line x1="246" y1="82" x2="220" y2="90"/>
          <line x1="12" y1="138" x2="34" y2="136"/>
          <line x1="244" y1="138" x2="222" y2="136"/>
        </g>
        """
        + _eink_base_suit()
        + _eink_head_ears(6)
        + _eink_sunglasses(6)
        + _eink_muzzle("chill", 6)
        + """
        <!-- Искорка крутизны -->
        <path d="M224 38 L229 52 L243 57 L229 62 L224 76 L219 62 L205 57 L219 52 Z" fill="#000000"/>
        """
    ),
}

EINK_CROWN_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 64" width="96" height="64">
  <rect width="96" height="64" fill="#FFFFFF"/>
  <path d="M12 52 L8 18 L30 34 L48 10 L66 34 L88 18 L84 52 Z"
        fill="#000000" stroke="#000000" stroke-width="5" stroke-linejoin="round"/>
  <rect x="12" y="46" width="72" height="10" rx="3" fill="#FFFFFF" stroke="#000000" stroke-width="4"/>
  <circle cx="8" cy="14" r="5" fill="#000000"/>
  <circle cx="48" cy="8" r="6" fill="#000000"/>
  <circle cx="88" cy="14" r="5" fill="#000000"/>
</svg>"""


# ---------------------------------------------------------------------------
# Цветные SVG-иллюстрации для интерфейса «Делюги» (прозрачный фон)
# ---------------------------------------------------------------------------
def _color_cat_head_body(glasses_offset_y: int = 0, smile: str = "smirk", show_eyes_above: bool = False) -> str:
    eyes_block = ""
    if show_eyes_above:
        eyes_block = """
        <ellipse cx="92" cy="112" rx="18" ry="14" fill="#FFFFFF" stroke="#14171D" stroke-width="5"/>
        <ellipse cx="164" cy="112" rx="18" ry="14" fill="#FFFFFF" stroke="#14171D" stroke-width="5"/>
        <circle cx="92" cy="114" r="8" fill="#14171D"/>
        <circle cx="95" cy="111" r="2.6" fill="#FFFFFF"/>
        <circle cx="164" cy="114" r="8" fill="#14171D"/>
        <circle cx="167" cy="111" r="2.6" fill="#FFFFFF"/>
        <path d="M68 92 L114 99" stroke="#14171D" stroke-width="6.5" stroke-linecap="round"/>
        <path d="M188 92 L142 99" stroke="#14171D" stroke-width="6.5" stroke-linecap="round"/>
        """
    if smile == "chill":
        mouth = '<path d="M104 170 Q116 182 128 170 Q140 182 152 170" fill="none" stroke="#14171D" stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>'
    elif smile == "flat":
        mouth = '<line x1="110" y1="173" x2="146" y2="173" stroke="#14171D" stroke-width="5.5" stroke-linecap="round"/>'
    else:
        mouth = '<path d="M106 172 Q117 179 128 170 Q139 180 152 168" fill="none" stroke="#14171D" stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>'
    return f"""
    <!-- Мягкий ореол -->
    <circle cx="128" cy="138" r="102" fill="#2564CF" opacity="0.10"/>
    <!-- Пиджак -->
    <path d="M40 248 C46 198, 76 182, 128 182 C180 182, 210 198, 216 248 Z"
          fill="#1E2532" stroke="#14171D" stroke-width="6" stroke-linejoin="round"/>
    <path d="M98 184 L128 240 L158 184 Z" fill="#F7F4EC" stroke="#14171D" stroke-width="5" stroke-linejoin="round"/>
    <path d="M118 197 L138 197 L134 210 L122 210 Z" fill="#D93832" stroke="#14171D" stroke-width="4" stroke-linejoin="round"/>
    <path d="M122 210 L134 210 L141 248 L115 248 Z" fill="#E6423B" stroke="#14171D" stroke-width="4" stroke-linejoin="round"/>
    <!-- Уши -->
    <path d="M62 112 L54 44 L110 78 Z" fill="#F29638" stroke="#14171D" stroke-width="6" stroke-linejoin="round"/>
    <path d="M72 100 L66 64 L96 82 Z" fill="#F7C2B0"/>
    <path d="M194 112 L202 44 L146 78 Z" fill="#F29638" stroke="#14171D" stroke-width="6" stroke-linejoin="round"/>
    <path d="M184 100 L190 64 L160 82 Z" fill="#F7C2B0"/>
    <!-- Голова -->
    <path d="M48 138 C48 88, 80 68, 128 68 C176 68, 208 88, 208 138 C208 182, 174 198, 128 198 C82 198, 48 182, 48 138 Z"
          fill="#F5A142" stroke="#14171D" stroke-width="6"/>
    <path d="M78 154 C78 136, 102 128, 128 128 C154 128, 178 136, 178 154 C178 179, 156 194, 128 194 C100 194, 78 179, 78 154 Z"
          fill="#FBF7EE"/>
    <!-- Полоски -->
    <path d="M112 72 L117 94" stroke="#C86D1F" stroke-width="7" stroke-linecap="round"/>
    <path d="M128 70 L128 97" stroke="#C86D1F" stroke-width="8" stroke-linecap="round"/>
    <path d="M144 72 L139 94" stroke="#C86D1F" stroke-width="7" stroke-linecap="round"/>
    {eyes_block}
    <!-- Очки -->
    <g transform="translate(0 {glasses_offset_y})">
      <line x1="50" y1="115" x2="206" y2="115" stroke="#14171D" stroke-width="6.5" stroke-linecap="round"/>
      <path d="M60 110 L118 110 C120 134, 108 147, 89 147 C70 147, 58 134, 60 110 Z"
            fill="#14171D" stroke="#14171D" stroke-width="4.5" stroke-linejoin="round"/>
      <path d="M138 110 L196 110 C198 134, 186 147, 167 147 C148 147, 136 134, 138 110 Z"
            fill="#14171D" stroke="#14171D" stroke-width="4.5" stroke-linejoin="round"/>
      <path d="M116 118 Q128 111 140 118" fill="none" stroke="#14171D" stroke-width="6" stroke-linecap="round"/>
      <path d="M72 116 L83 116 L71 138 L65 133 Z" fill="#FFFFFF" opacity="0.9"/>
      <path d="M150 116 L161 116 L149 138 L143 133 Z" fill="#FFFFFF" opacity="0.9"/>
    </g>
    <!-- Нос и рот -->
    <path d="M119 156 Q128 151 137 156 L128 166 Z" fill="#E87A82" stroke="#14171D" stroke-width="3.5" stroke-linejoin="round"/>
    {mouth}
    <!-- Усы -->
    <path d="M32 156 L68 161" stroke="#14171D" stroke-width="4.5" stroke-linecap="round"/>
    <path d="M36 174 L70 170" stroke="#14171D" stroke-width="4.5" stroke-linecap="round"/>
    <path d="M224 156 L188 161" stroke="#14171D" stroke-width="4.5" stroke-linecap="round"/>
    <path d="M220 174 L186 170" stroke="#14171D" stroke-width="4.5" stroke-linecap="round"/>
    """


UI_SVGS: dict[str, str] = {
    "chill": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">'
        + _color_cat_head_body(0, "chill", False)
        + """
        <!-- Жёлтый стикер-бейдж -->
        <g transform="translate(206 58) rotate(12)">
          <rect x="-26" y="-26" width="52" height="52" rx="10" fill="#FFD13B" stroke="#14171D" stroke-width="5"/>
          <path d="M-12 1 L-3 11 L14 -10" fill="none" stroke="#14171D" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>
        </g>
        <!-- Кружка кофе -->
        <g transform="translate(154 168)">
          <path d="M18 -4 Q12 -14 19 -24" fill="none" stroke="#656E7B" stroke-width="4.5" stroke-linecap="round"/>
          <path d="M34 -2 Q29 -12 35 -21" fill="none" stroke="#656E7B" stroke-width="4.5" stroke-linecap="round"/>
          <path d="M50 14 C68 14, 68 44, 50 44" fill="none" stroke="#14171D" stroke-width="6" stroke-linecap="round"/>
          <rect x="4" y="4" width="48" height="52" rx="8" fill="#FFFFFF" stroke="#14171D" stroke-width="5.5"/>
          <rect x="8" y="9" width="40" height="8" fill="#6F4E37"/>
          <circle cx="28" cy="34" r="7" fill="#2564CF"/>
          <path d="M24 34 L27 37 L33 30" fill="none" stroke="#FFFFFF" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
          <ellipse cx="4" cy="34" rx="12" ry="15" fill="#F5A142" stroke="#14171D" stroke-width="5"/>
        </g>
        </svg>"""
    ),
    "search": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">'
        + _color_cat_head_body(0, "flat", False)
        + """
        <!-- Лупа -->
        <g transform="translate(148 134)">
          <line x1="56" y1="56" x2="88" y2="88" stroke="#14171D" stroke-width="14" stroke-linecap="round"/>
          <line x1="56" y1="56" x2="86" y2="86" stroke="#8A4B08" stroke-width="6" stroke-linecap="round"/>
          <circle cx="34" cy="34" r="32" fill="#DCE9FC" fill-opacity="0.72" stroke="#14171D" stroke-width="7"/>
          <path d="M18 22 Q24 12 36 14" fill="none" stroke="#FFFFFF" stroke-width="5" stroke-linecap="round"/>
        </g>
        <!-- Знак вопроса -->
        <g transform="translate(26 30) rotate(-10)">
          <rect x="0" y="0" width="44" height="44" rx="10" fill="#FFD13B" stroke="#14171D" stroke-width="5"/>
          <text x="22" y="33" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-weight="900" font-size="30" fill="#14171D">?</text>
        </g>
        </svg>"""
    ),
    "focus": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">'
        + _color_cat_head_body(18, "flat", True)
        + "</svg>"
    ),
}


def render_svg(svg_text: str, out_path: Path, width: int, height: int, *, grayscale: bool = False) -> Image.Image:
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    if not renderer.isValid():
        raise RuntimeError(f"Invalid SVG: {out_path.name}")
    qimg = QImage(width, height, QImage.Format.Format_ARGB32)
    qimg.fill(QColor(255, 255, 255, 255) if grayscale else QColor(0, 0, 0, 0))
    painter = QPainter(qimg)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, width, height))
    painter.end()
    qimg.save(str(out_path), "PNG")
    im = Image.open(out_path)
    if grayscale:
        gray = im.convert("L")
        gray.save(out_path, "PNG", optimize=True)
        return gray
    rgba = im.convert("RGBA")
    rgba.save(out_path, "PNG", optimize=True)
    return rgba


def build_preview(eink_imgs: dict[str, Image.Image], crown_img: Image.Image, ui_imgs: dict[str, Image.Image]) -> Path:
    W, H = 1360, 820
    sheet = Image.new("RGB", (W, H), (242, 244, 247))
    d = ImageDraw.Draw(sheet)
    try:
        f_head = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", 26)
        f_lbl = ImageFont.truetype(r"C:\Windows\Fonts\consolab.ttf", 14)
    except OSError:
        f_head = f_lbl = ImageFont.load_default()

    d.text((28, 18), "1-bit E-Ink спрайты кота (128x128)", fill=(20, 24, 30), font=f_head)

    order = ["cozy", "strict", "coffee", "chill", "focus", "umbrella", "winter", "sunny"]
    for idx, name in enumerate(order):
        col = idx % 4
        row = idx // 4
        x = 28 + col * 184
        y = 66 + row * 188
        d.rounded_rectangle([x, y, x + 166, y + 172], radius=10, fill=(255, 255, 255), outline=(190, 198, 210), width=2)
        bw = eink_imgs[name].resize((128, 128), Image.Resampling.LANCZOS).point(lambda p: 255 if p >= 165 else 0, mode="1")
        sheet.paste(bw.convert("RGB"), (x + 19, y + 10))
        d.text((x + 19, y + 146), name, fill=(30, 35, 42), font=f_lbl)

    # Корона + цветные UI-иллюстрации справа
    d.text((796, 18), "Корона и цветные UI-иллюстрации", fill=(20, 24, 30), font=f_head)
    d.rounded_rectangle([796, 66, 976, 200], radius=10, fill=(255, 255, 255), outline=(190, 198, 210), width=2)
    cbw = crown_img.resize((96, 64), Image.Resampling.LANCZOS).point(lambda p: 255 if p >= 165 else 0, mode="1")
    sheet.paste(cbw.convert("RGB"), (836, 94))
    d.text((820, 172), "crown (1-bit)", fill=(30, 35, 42), font=f_lbl)

    ui_y = 226
    for name, im in ui_imgs.items():
        d.rounded_rectangle([796, ui_y, 1320, ui_y + 176], radius=10, fill=(255, 255, 255), outline=(190, 198, 210), width=2)
        thumb = im.resize((148, 148), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (818, ui_y + 14), thumb)
        d.text((990, ui_y + 76), f"app/ui/cat/{name}.png", fill=(30, 35, 42), font=f_lbl)
        ui_y += 190

    # Имитация тёмного фона для UI-спрайтов (внизу слева)
    d.text((28, 466), "Тест цветных спрайтов на тёмной теме (#1C1F24)", fill=(20, 24, 30), font=f_head)
    d.rounded_rectangle([28, 512, 748, 766], radius=14, fill=(28, 31, 36))
    for i, name in enumerate(["chill", "search", "focus"]):
        thumb = ui_imgs[name].resize((180, 180), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (66 + i * 224, 536), thumb)
        d.text((126 + i * 224, 728), name, fill=(220, 226, 234), font=f_lbl)

    out = SCRATCH_DIR / "mascot_sprites_preview.png"
    sheet.save(out, "PNG", optimize=True)
    return out


def main() -> None:
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    eink_imgs: dict[str, Image.Image] = {}
    for name, svg in EINK_SVGS.items():
        im = render_svg(svg, EINK_DIR / f"{name}.png", 256, 256, grayscale=True)
        eink_imgs[name] = im
        print(f"[E-Ink] {name}.png")

    crown_img = render_svg(EINK_CROWN_SVG, EINK_DIR / "crown.png", 96, 64, grayscale=True)
    print("[E-Ink] crown.png")

    ui_imgs: dict[str, Image.Image] = {}
    for name, svg in UI_SVGS.items():
        im = render_svg(svg, UI_DIR / f"{name}.png", 256, 256, grayscale=False)
        ui_imgs[name] = im
        print(f"[UI]    {name}.png")

    preview = build_preview(eink_imgs, crown_img, ui_imgs)
    print(f"[Preview] {preview}")


if __name__ == "__main__":
    main()
