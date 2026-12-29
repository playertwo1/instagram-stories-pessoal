"""Tema visual: neutro, claro ou escuro conforme o Windows, com azul de sistema como único destaque.

Linguagem inspirada nas diretrizes de interface da Apple: superfícies agrupadas e arredondadas,
campos preenchidos sem contorno pesado, abas em pílula, cor só onde há significado.
Defina STORIES_THEME=light ou dark para forçar um dos modos.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_LIGHT = {
    "bg": "#F2F2F7",
    "surface": "#FFFFFF",
    "surface_alt": "#ECECF2",
    "surface_hover": "#E4E4EC",
    "border": "#D8D8E0",
    "input_border": "#76767E",
    "text": "#1C1C1E",
    "text_secondary": "#57575C",
    "text_muted": "#636368",
    "primary": "#005FCC",
    "primary_text": "#FFFFFF",
    "primary_hover": "#004CA6",
    "focus_ring": "#000000",
    "primary_focus_bg": "#005FCC",
    "primary_focus_text": "#FFFFFF",
    "tint": "#E5F0FF",
    "attention": "#9A4D00",
    "attention_bg": "#FFF1DC",
    "danger": "#C41E22",
    "danger_bg": "#FDE8E8",
    "success": "#167530",
    "success_bg": "#E2F6E8",
    "scheduled": "#0B5BBF",
    "scheduled_bg": "#E3EEFF",
    "paused": "#5B34A3",
    "paused_bg": "#EEE7FA",
    "tab_selected": "#FFFFFF",
    "preview_canvas": "#E5E5EC",
}
_DARK = {
    "bg": "#0E0E10",
    "surface": "#1C1C1E",
    "surface_alt": "#262629",
    "surface_hover": "#36363A",
    "border": "#323236",
    "input_border": "#76767E",
    "text": "#F5F5F7",
    "text_secondary": "#B0B0B6",
    "text_muted": "#9A9AA0",
    "primary": "#6CB4FF",
    "primary_text": "#0B1220",
    "primary_hover": "#8AC4FF",
    "focus_ring": "#FFFFFF",
    "primary_focus_bg": "#1B63B8",
    "primary_focus_text": "#FFFFFF",
    "tint": "#0F2A47",
    "attention": "#FFB340",
    "attention_bg": "#3A2A0B",
    "danger": "#FF7870",
    "danger_bg": "#3D1518",
    "success": "#38D962",
    "success_bg": "#10301B",
    "scheduled": "#70B5FF",
    "scheduled_bg": "#10294A",
    "paused": "#C7A6FF",
    "paused_bg": "#2B2140",
    "tab_selected": "#36363A",
    "preview_canvas": "#11121B",
}


def system_is_dark() -> bool:
    forced = os.environ.get("STORIES_THEME", "").strip().lower()
    if forced in ("light", "dark"):
        return forced == "dark"
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            pass
    return True


IS_DARK = system_is_dark()
PALETTE = dict(_DARK if IS_DARK else _LIGHT)


def _asset_dir() -> Path:
    d = (
        Path(tempfile.gettempdir())
        / "stories_pessoal_ui"
        / ("dark" if IS_DARK else "light")
    )
    d.mkdir(parents=True, exist_ok=True)
    return d


def _make_check_icons() -> dict[str, str]:
    """Gera os ícones do marcador (círculo com visto) usados pelo QSS."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

    out: dict[str, str] = {}
    size = 44  # desenhado em 2x e reduzido pelo QSS
    specs = {
        "check_on": (PALETTE["primary"], PALETTE["primary"], True),
        "check_off": (None, PALETTE["text_muted"], False),
    }
    for name, (fill, ring, tick) in specs.items():
        path = _asset_dir() / f"{name}.png"
        img = QImage(size, size, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if fill:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(fill))
            p.drawEllipse(2, 2, size - 4, size - 4)
        else:
            pen = QPen(QColor(ring))
            pen.setWidthF(3.0)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(3, 3, size - 6, size - 6)
        if tick:
            pen = QPen(QColor(PALETTE["primary_text"]))
            pen.setWidthF(4.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(
                QPolygonF([QPointF(13, 23), QPointF(19.5, 29.5), QPointF(31, 15.5)])
            )
        p.end()
        img.save(str(path))
        out[name] = path.as_posix()
    return out


try:
    _ICONS = _make_check_icons()
except Exception:  # noqa: BLE001  # fallback: sem ícones, o marcador cai no estilo padrão do Qt
    _ICONS = {}


def _build_qss(palette: dict[str, str] | None = None) -> str:
    c = palette if palette is not None else PALETTE
    check = ""
    if _ICONS:
        check = f"""
QCheckBox::indicator, QRadioButton::indicator {{
    width: 22px; height: 22px; border: none; background: transparent;
    image: url({_ICONS["check_off"]});
}}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
    image: url({_ICONS["check_on"]});
}}
"""
    return f"""
QWidget {{
    background-color: {c["bg"]};
    color: {c["text"]};
    font-family: "SF Pro Text", "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10.5pt;
}}
QMainWindow, QDialog {{ background-color: {c["bg"]}; }}
QLabel {{ background-color: transparent; }}

QFrame#Card, QGroupBox {{
    background-color: {c["surface"]};
    border: 1px solid {c["border"]};
    border-radius: 14px;
}}
QFrame#CardAlt {{
    background-color: {c["surface_alt"]};
    border: 1px solid {c["border"]};
    border-radius: 14px;
}}
QFrame#Hairline {{ background-color: {c["border"]}; border: none; max-height: 1px; min-height: 1px; }}
QFrame#Card QLabel, QFrame#CardAlt QLabel, QFrame#Card QCheckBox, QFrame#CardAlt QCheckBox,
QFrame#Card QWidget#Row, QFrame#CardAlt QWidget#Row {{ background-color: transparent; }}

QLabel#Title {{ font-size: 21pt; font-weight: 700; letter-spacing: -0.3px; color: {c["text"]}; }}
QLabel#SectionTitle {{ font-size: 13pt; font-weight: 600; color: {c["text"]}; }}
QLabel#Muted {{ color: {c["text_secondary"]}; }}
QLabel#Subtle {{ color: {c["text_muted"]}; font-size: 9pt; }}
QLabel#GroupTitle {{
    color: {c["text_secondary"]}; font-size: 9pt; font-weight: 600; padding: 6px 4px 0 4px;
}}

QPushButton {{
    background-color: {c["tint"]};
    color: {c["primary"]};
    border: 2px solid transparent;
    border-radius: 10px;
    padding: 6px 14px;
    font-weight: 600;
}}
QPushButton:hover {{ background-color: {c["surface_hover"]}; }}
QPushButton:pressed {{ background-color: {c["surface_hover"]}; }}
QPushButton:disabled {{ color: {c["text_muted"]}; background-color: {c["surface_alt"]}; }}
QPushButton:focus {{ outline: none; border: 2px solid {c["primary"]}; }}
QPushButton#PrimaryButton {{
    background-color: {c["primary"]};
    color: {c["primary_text"]};
    font-weight: 600;
}}
QPushButton#PrimaryButton:hover {{ background-color: {c["primary_hover"]}; }}
QPushButton#PrimaryButton:focus, QPushButton#PrimaryButton:focus:hover {{
    outline: none;
    border: 2px solid {c["focus_ring"]};
    background-color: {c["primary_focus_bg"]};
    color: {c["primary_focus_text"]};
}}
QPushButton#PrimaryButton:disabled {{ background-color: {c["surface_hover"]}; color: {c["text_muted"]}; }}
QPushButton#DangerButton {{
    background-color: {c["danger_bg"]};
    color: {c["danger"]};
    font-weight: 600;
}}
QPushButton#DangerButton:hover {{ background-color: {c["surface_hover"]}; }}

QTabWidget::pane {{ border: none; background-color: transparent; padding: 0; margin-top: 8px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background-color: transparent;
    color: {c["text_secondary"]};
    border: 2px solid transparent;
    border-radius: 9px;
    padding: 5px 14px;
    margin: 0 2px 0 0;
    font-weight: 600;
}}
QTabBar::tab:hover {{ background-color: {c["surface_alt"]}; }}
QTabBar::tab:selected {{ background-color: {c["tab_selected"]}; color: {c["text"]}; }}
QTabBar::tab:focus {{ border: 2px solid {c["primary"]}; }}

QScrollArea {{ border: none; background-color: transparent; }}
QScrollArea > QWidget > QWidget {{ background-color: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c["surface_hover"]}; border-radius: 4px; min-height: 28px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {c["surface_hover"]}; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

QComboBox, QLineEdit, QDateEdit {{
    background-color: {c["surface_alt"]};
    color: {c["text"]};
    border: 1px solid {c["input_border"]};
    border-radius: 10px;
    padding: 7px 13px;
    selection-background-color: {c["primary"]};
    selection-color: {c["primary_text"]};
}}
QComboBox:focus, QLineEdit:focus, QDateEdit:focus {{ border: 2px solid {c["primary"]}; padding: 6px 12px; }}
QComboBox[invalid="true"], QLineEdit[invalid="true"] {{ border: 2px solid {c["danger"]}; padding: 6px 12px; }}
QComboBox:disabled, QLineEdit:disabled, QDateEdit:disabled {{ color: {c["text_muted"]}; border-color: {c["border"]}; }}

QProgressBar {{
    background-color: {c["surface_alt"]};
    border: none;
    border-radius: 4px;
    max-height: 8px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{ background-color: {c["primary"]}; border-radius: 4px; }}

QSlider {{
    border: 2px solid transparent;
    border-radius: 6px;
    padding: 2px 0;
}}
QSlider:focus {{
    outline: none;
    border: 2px solid {c["primary"]};
}}
QSlider::groove:horizontal {{
    height: 6px;
    background-color: {c["border"]};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background-color: {c["primary"]};
    border-radius: 3px;
}}
QSlider::add-page:horizontal {{
    background-color: {c["border"]};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    width: 18px;
    height: 18px;
    margin: -6px 0;
    border-radius: 9px;
    background-color: {c["primary"]};
    border: 2px solid {c["surface"]};
}}
QSlider::handle:horizontal:hover {{ background-color: {c["primary_hover"]}; }}
QSlider::handle:horizontal:focus {{
    background-color: {c["primary_hover"]};
    border: 2px solid {c["primary"]};
}}
QSlider::handle:horizontal:disabled {{ background-color: {c["text_muted"]}; }}
QSlider::sub-page:horizontal:disabled {{ background-color: {c["surface_hover"]}; }}

QCalendarWidget QWidget {{
    background-color: {c["surface"]};
    color: {c["text"]};
    alternate-background-color: {c["surface_alt"]};
}}
QCalendarWidget QWidget#qt_calendar_navigationbar {{
    background-color: {c["surface_alt"]};
    border-bottom: 1px solid {c["border"]};
}}
QCalendarWidget QToolButton {{
    background-color: transparent;
    color: {c["text"]};
    border: none;
    border-radius: 6px;
    padding: 4px 8px;
    font-weight: 600;
}}
QCalendarWidget QToolButton:hover {{ background-color: {c["surface_hover"]}; }}
QCalendarWidget QSpinBox {{
    background-color: {c["surface_alt"]};
    color: {c["text"]};
    border: 1px solid {c["input_border"]};
    border-radius: 6px;
    padding: 2px 6px;
}}
QCalendarWidget QAbstractItemView:enabled {{
    background-color: {c["surface"]};
    color: {c["text"]};
    selection-background-color: {c["primary"]};
    selection-color: {c["primary_text"]};
}}
QCalendarWidget QAbstractItemView:disabled {{ color: {c["text_muted"]}; }}

QMenu {{
    background-color: {c["surface"]};
    color: {c["text"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    background-color: transparent;
    color: {c["text"]};
    padding: 6px 18px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background-color: {c["tint"]};
    color: {c["primary"]};
}}
QMenu::item:disabled {{ color: {c["text_muted"]}; }}
QMenu::separator {{
    height: 1px;
    background-color: {c["border"]};
    margin: 4px 8px;
}}

QCheckBox, QRadioButton {{
    spacing: 10px;
    color: {c["text"]};
    background: transparent;
    border: 2px solid transparent;
    border-radius: 6px;
    padding: 2px 4px;
}}
QCheckBox:focus, QRadioButton:focus {{
    outline: none;
    border: 2px solid {c["primary"]};
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {c["text_muted"]};
}}
{check}
QToolTip {{
    background-color: {c["surface"]}; color: {c["text"]};
    border: 1px solid {c["border"]}; border-radius: 8px; padding: 6px 8px;
}}
QMessageBox QLabel {{ color: {c["text"]}; }}
"""


APP_QSS = _build_qss()
