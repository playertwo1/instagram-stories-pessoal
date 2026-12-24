"""Re-exporta ConfigTab e DiagnosticsTab por compatibilidade de importação."""

from __future__ import annotations

from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.diagnostics_tab import DiagnosticsTab

__all__ = ["ConfigTab", "DiagnosticsTab"]
