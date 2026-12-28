"""Pure-Python WCAG 2.1 AA contrast and QSS structure tests for UI themes."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stories_app.ui import theme

MIN_AA_CONTRAST = 4.5

REQUIRED_TOKENS = {
    "bg",
    "surface",
    "surface_alt",
    "surface_hover",
    "border",
    "input_border",
    "text",
    "text_secondary",
    "text_muted",
    "primary",
    "primary_text",
    "primary_hover",
    "focus_ring",
    "primary_focus_bg",
    "primary_focus_text",
    "tint",
    "attention",
    "attention_bg",
    "danger",
    "danger_bg",
    "success",
    "success_bg",
    "scheduled",
    "scheduled_bg",
    "paused",
    "paused_bg",
    "tab_selected",
    "preview_canvas",
}

# (foreground_token, background_token, usage_context)
CONTRAST_PAIRS: list[tuple[str, str, str]] = [
    ("primary_text", "primary", "PrimaryButton default"),
    ("primary_text", "primary_hover", "PrimaryButton hover"),
    ("primary_focus_text", "primary_focus_bg", "PrimaryButton focused"),
    ("primary", "tint", "QPushButton default and QMenu::item:selected"),
    ("primary", "surface_hover", "QPushButton hover"),
    ("primary", "bg", "Framed active label on bg"),
    ("primary", "surface", "Primary accent text on surface"),
    ("primary", "surface_alt", "Queue head index on CardAlt"),
    ("text", "bg", "Primary text on window bg"),
    ("text", "surface", "Primary text on Card"),
    ("text", "surface_alt", "Primary text on CardAlt and inputs"),
    ("text", "surface_hover", "Primary text on hover surface"),
    ("text", "tab_selected", "Selected tab label"),
    ("text_secondary", "bg", "Muted label on bg"),
    ("text_secondary", "surface", "Muted label on Card"),
    (
        "text_secondary",
        "surface_alt",
        "Muted label / SKIP & offline pills on surface_alt",
    ),
    ("text_secondary", "preview_canvas", "FramingPreviewWidget fallback text"),
    ("text_muted", "bg", "Subtle label on bg"),
    ("text_muted", "surface", "Subtle label on Card"),
    ("text_muted", "surface_alt", "Subtle label on CardAlt"),
    ("success", "bg", "Success status text on bg"),
    ("success", "surface", "Success status text on Card"),
    ("success", "surface_alt", "Success status text on CardAlt"),
    ("success", "success_bg", "Success pill badge"),
    ("attention", "bg", "Warning text on bg"),
    ("attention", "surface", "Warning text on Card"),
    ("attention", "surface_alt", "Warning text on CardAlt"),
    ("attention", "attention_bg", "Attention/warning pill badge"),
    ("danger", "bg", "Diagnostics FAIL summary on bg"),
    ("danger", "surface", "ConfigTab error text on Card"),
    ("danger", "surface_alt", "Blocked media status on CardAlt"),
    ("danger", "surface_hover", "DangerButton hover"),
    ("danger", "danger_bg", "DangerButton and FAIL/failed pill badge"),
    ("scheduled", "bg", "Scheduled text on bg"),
    ("scheduled", "surface", "Scheduled text on Card"),
    ("scheduled", "scheduled_bg", "Scheduled/publishing pill badge"),
    ("paused", "surface", "Paused indicator on Card"),
    ("paused", "paused_bg", "Paused status pill badge"),
]


def _relative_luminance(hex_color: str) -> float:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    r, g, b = (int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def linearize(channel: float) -> float:
        return (
            channel / 12.92
            if channel <= 0.03928
            else ((channel + 0.055) / 1.055) ** 2.4
        )

    return 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b)


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


class ThemeContrastTests(unittest.TestCase):
    def test_module_exports_and_required_tokens(self) -> None:
        self.assertIsInstance(theme.PALETTE, dict)
        self.assertIsInstance(theme.APP_QSS, str)
        self.assertEqual(set(theme._LIGHT.keys()), set(theme._DARK.keys()))
        for name, palette in (("light", theme._LIGHT), ("dark", theme._DARK)):
            missing = REQUIRED_TOKENS - set(palette.keys())
            self.assertFalse(
                missing, f"{name} palette missing tokens: {sorted(missing)}"
            )
            for key, value in palette.items():
                self.assertRegex(
                    value, r"^#[0-9A-Fa-f]{6}$", f"{name}[{key}] invalid hex: {value!r}"
                )

    def test_wcag_aa_contrast_for_light_and_dark_palettes(self) -> None:
        for theme_name, palette in (("light", theme._LIGHT), ("dark", theme._DARK)):
            for fg_key, bg_key, context in CONTRAST_PAIRS:
                with self.subTest(
                    theme=theme_name, fg=fg_key, bg=bg_key, context=context
                ):
                    ratio = contrast_ratio(palette[fg_key], palette[bg_key])
                    self.assertGreaterEqual(
                        ratio,
                        MIN_AA_CONTRAST,
                        f"{theme_name}: {fg_key} ({palette[fg_key]}) on {bg_key} ({palette[bg_key]}) "
                        f"[{context}] has contrast {ratio:.2f}:1 < {MIN_AA_CONTRAST:.1f}:1",
                    )

    def test_card_and_card_alt_are_distinct_and_qss_selectors_exist(self) -> None:
        for theme_name, palette in (("light", theme._LIGHT), ("dark", theme._DARK)):
            with self.subTest(theme=theme_name):
                self.assertNotEqual(
                    palette["surface"],
                    palette["surface_alt"],
                    f"{theme_name}: surface and surface_alt must differ so CardAlt stands out from Card",
                )
                qss = theme._build_qss(palette)

                card_match = re.search(r"QFrame#Card,\s*QGroupBox\s*\{([^}]*)\}", qss)
                card_alt_match = re.search(r"QFrame#CardAlt\s*\{([^}]*)\}", qss)
                self.assertIsNotNone(card_match)
                self.assertIsNotNone(card_alt_match)
                self.assertIn(
                    f"background-color: {palette['surface']};", card_match.group(1)
                )
                self.assertIn(
                    f"background-color: {palette['surface_alt']};",
                    card_alt_match.group(1),
                )

                danger_match = re.search(r"QPushButton#DangerButton\s*\{([^}]*)\}", qss)
                self.assertIsNotNone(danger_match)
                self.assertIn(
                    f"background-color: {palette['danger_bg']};", danger_match.group(1)
                )
                self.assertIn(f"color: {palette['danger']};", danger_match.group(1))

                for selector in (
                    "QSlider {",
                    "QSlider:focus",
                    "QSlider::groove:horizontal",
                    "QSlider::handle:horizontal",
                    "QSlider::handle:horizontal:focus",
                    "QCalendarWidget QWidget",
                    "QCalendarWidget QAbstractItemView:enabled",
                    "QMenu {",
                    "QMenu::item:selected",
                ):
                    self.assertIn(
                        selector, qss, f"{theme_name} QSS missing selector {selector!r}"
                    )

                slider_focus = re.search(r"QSlider:focus\s*\{([^}]*)\}", qss)
                handle_focus = re.search(
                    r"QSlider::handle:horizontal:focus\s*\{([^}]*)\}", qss
                )
                self.assertIsNotNone(slider_focus)
                self.assertIsNotNone(handle_focus)
                self.assertIn(palette["primary"], slider_focus.group(1))
                self.assertIn(palette["primary"], handle_focus.group(1))

                primary_focus = re.search(
                    r"QPushButton#PrimaryButton:focus,\s*QPushButton#PrimaryButton:focus:hover\s*\{([^}]*)\}",
                    qss,
                )
                self.assertIsNotNone(primary_focus)
                self.assertIn(
                    f"background-color: {palette['primary_focus_bg']};",
                    primary_focus.group(1),
                )
                self.assertIn(
                    f"color: {palette['primary_focus_text']};",
                    primary_focus.group(1),
                )
                self.assertIn(
                    f"border: 2px solid {palette['focus_ring']};",
                    primary_focus.group(1),
                )

    def test_focus_ring_non_text_contrast_wcag_aa(self) -> None:
        for theme_name, palette in (("light", theme._LIGHT), ("dark", theme._DARK)):
            for bg_key in ("primary_focus_bg", "bg", "surface", "surface_alt"):
                with self.subTest(theme=theme_name, bg=bg_key):
                    ratio = contrast_ratio(palette["focus_ring"], palette[bg_key])
                    self.assertGreaterEqual(
                        ratio,
                        3.0,
                        f"{theme_name}: focus_ring ({palette['focus_ring']}) on {bg_key} ({palette[bg_key]}) "
                        f"has contrast {ratio:.2f}:1 < 3.0:1",
                    )

    def test_input_border_non_text_contrast_and_qss_rules(self) -> None:
        for theme_name, palette in (("light", theme._LIGHT), ("dark", theme._DARK)):
            for bg_key in ("surface", "bg", "surface_alt"):
                with self.subTest(theme=theme_name, bg=bg_key):
                    ratio = contrast_ratio(palette["input_border"], palette[bg_key])
                    self.assertGreaterEqual(
                        ratio,
                        3.0,
                        f"{theme_name}: input_border ({palette['input_border']}) on {bg_key} ({palette[bg_key]}) "
                        f"has contrast {ratio:.2f}:1 < 3.0:1",
                    )
            with self.subTest(theme=theme_name, check="qss"):
                qss = theme._build_qss(palette)
                input_rule = re.search(
                    r"QComboBox,\s*QLineEdit,\s*QDateEdit\s*\{([^}]*)\}", qss
                )
                self.assertIsNotNone(input_rule)
                assert input_rule is not None
                self.assertIn(
                    f"border: 1px solid {palette['input_border']};",
                    input_rule.group(1),
                )
                self.assertNotIn("transparent", input_rule.group(1))
                self.assertIn("padding: 7px 13px;", input_rule.group(1))

                focus_rule = re.search(
                    r"QComboBox:focus,\s*QLineEdit:focus,\s*QDateEdit:focus\s*\{([^}]*)\}",
                    qss,
                )
                self.assertIsNotNone(focus_rule)
                assert focus_rule is not None
                self.assertIn("padding: 6px 12px;", focus_rule.group(1))

                disabled_rule = re.search(
                    r"QComboBox:disabled,\s*QLineEdit:disabled,\s*QDateEdit:disabled\s*\{([^}]*)\}",
                    qss,
                )
                self.assertIsNotNone(disabled_rule)
                assert disabled_rule is not None
                self.assertIn(
                    f"border-color: {palette['border']};", disabled_rule.group(1)
                )

                spin_rule = re.search(r"QCalendarWidget QSpinBox\s*\{([^}]*)\}", qss)
                self.assertIsNotNone(spin_rule)
                assert spin_rule is not None
                self.assertIn(
                    f"border: 1px solid {palette['input_border']};",
                    spin_rule.group(1),
                )


if __name__ == "__main__":
    unittest.main()
