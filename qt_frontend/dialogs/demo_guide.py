"""Backward-compatibility re-export for the in-app User Guide dialog."""

from qt_frontend.dialogs.help_guide import (
    GUIDE_SECTIONS,
    SAMPLE_SUMMARY,
    STEPS,
    DemoGuide,
    HelpGuideDialog,
)

__all__ = ["DemoGuide", "GUIDE_SECTIONS", "HelpGuideDialog", "SAMPLE_SUMMARY", "STEPS"]
