"""Tema visual escuro e acessível conforme DESIGN.md."""
from __future__ import annotations

PALETTE = {
    'bg': '#11121B',
    'surface': '#171823',
    'surface_alt': '#202031',
    'surface_hover': '#272838',
    'border': '#313244',
    'text': '#F4F3F9',
    'text_secondary': '#A7A6B8',
    'text_muted': '#75758C',
    'primary': '#FFD0E3',
    'primary_text': '#352135',
    'attention': '#FBD69A',
    'attention_bg': '#3C3030',
    'success': '#A6EBCD',
    'success_bg': '#1C332B',
    'scheduled': '#B9D9FF',
    'scheduled_bg': '#26354A',
    'paused_bg': '#3D2D42',
}

APP_QSS = f"""
QWidget {{
    background-color: {PALETTE['bg']};
    color: {PALETTE['text']};
    font-family: "Segoe UI", "DejaVu Sans", sans-serif;
    font-size: 10pt;
}}
QMainWindow, QDialog {{
    background-color: {PALETTE['bg']};
}}
QFrame#Card, QGroupBox {{
    background-color: {PALETTE['surface']};
    border: 1px solid {PALETTE['border']};
    border-radius: 12px;
}}
QFrame#CardAlt {{
    background-color: {PALETTE['surface_alt']};
    border: 1px solid {PALETTE['border']};
    border-radius: 12px;
}}
QLabel {{
    background-color: transparent;
}}
QLabel#Title {{
    font-size: 17pt;
    font-weight: 600;
    color: {PALETTE['text']};
}}
QLabel#SectionTitle {{
    font-size: 13pt;
    font-weight: 600;
    color: {PALETTE['text']};
}}
QLabel#Muted {{
    color: {PALETTE['text_secondary']};
}}
QLabel#Subtle {{
    color: {PALETTE['text_muted']};
    font-size: 9pt;
}}
QPushButton {{
    background-color: {PALETTE['surface_hover']};
    color: {PALETTE['text']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    padding: 8px 14px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: #323447;
}}
QPushButton:disabled {{
    color: {PALETTE['text_muted']};
    background-color: {PALETTE['surface']};
}}
QPushButton:focus, QTabBar::tab:focus, QComboBox:focus, QLineEdit:focus, QDateEdit:focus, QCheckBox:focus, QSlider:focus {{
    outline: none;
    border: 2px solid {PALETTE['primary']};
}}
QPushButton#PrimaryButton {{
    background-color: {PALETTE['primary']};
    color: {PALETTE['primary_text']};
    border: none;
    font-weight: 700;
}}
QPushButton#PrimaryButton:hover {{
    background-color: #FFE0ED;
}}
QPushButton#PrimaryButton:disabled {{
    background-color: #4A3A47;
    color: #9A8A96;
}}
QPushButton#DangerButton {{
    background-color: {PALETTE['attention_bg']};
    color: {PALETTE['attention']};
    border: 1px solid {PALETTE['attention']};
    font-weight: 600;
}}
QTabWidget::pane {{
    border: 1px solid {PALETTE['border']};
    border-radius: 12px;
    background-color: {PALETTE['surface']};
    padding: 8px;
}}
QTabBar::tab {{
    background-color: {PALETTE['surface']};
    color: {PALETTE['text_secondary']};
    border: 1px solid {PALETTE['border']};
    border-radius: 8px;
    padding: 7px 14px;
    margin-right: 6px;
    font-weight: 600;
}}
QTabBar::tab:selected {{
    background-color: {PALETTE['paused_bg']};
    color: {PALETTE['primary']};
    border-color: {PALETTE['primary']};
}}
QScrollArea {{
    border: none;
    background-color: transparent;
}}
QComboBox, QLineEdit, QDateEdit {{
    background-color: {PALETTE['surface_alt']};
    color: {PALETTE['text']};
    border: 1px solid {PALETTE['border']};
    border-radius: 7px;
    padding: 6px 10px;
}}
QProgressBar {{
    background-color: {PALETTE['surface_alt']};
    border: 1px solid {PALETTE['border']};
    border-radius: 6px;
    text-align: center;
    color: {PALETTE['text']};
}}
QProgressBar::chunk {{
    background-color: {PALETTE['primary']};
    border-radius: 5px;
}}
QCheckBox {{
    spacing: 8px;
    color: {PALETTE['text_secondary']};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 2px solid {PALETTE['border']};
    background-color: {PALETTE['surface_alt']};
}}
QCheckBox::indicator:checked {{
    border-color: {PALETTE['primary']};
    background-color: {PALETTE['primary']};
}}
QRadioButton {{
    spacing: 8px;
    color: {PALETTE['text']};
}}
QRadioButton::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 9px;
    border: 2px solid {PALETTE['text_secondary']};
    background-color: {PALETTE['surface_alt']};
}}
QRadioButton::indicator:checked {{
    border: 5px solid {PALETTE['primary']};
    background-color: {PALETTE['bg']};
}}
"""
