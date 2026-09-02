"""Visual system for the trading-terminal UI (W4 restyle).

A single QSS string plus the raw color tokens it is built from, so chart
painting code (:mod:`.chart`) and dynamic badge styling in
:mod:`.main_window` can reuse the exact same palette instead of duplicating
hex literals. Nothing here touches the engine<->UI contract — this module is
pure presentation.
"""
from __future__ import annotations

# --- tokens (design spec) -----------------------------------------------------
COLORS = {
    # light workspace
    "window_bg": "#FFFFFF",
    "panel_bg": "#F5F6F8",
    "header_bg": "#EEF0F3",
    "text_primary": "#1A1D23",
    "text_secondary": "#5A6270",
    "border": "#E2E5EA",
    "input_border": "#D7DBE2",
    # dark left rail
    "rail_bg": "#1B1F27",
    "rail_hover_bg": "#232937",
    "rail_text": "#C7CDD6",
    "rail_active_bg": "#2A3140",
    # meaning
    "negative": "#E02424",
    "positive": "#0E9F6E",
    "warning": "#B7791F",
    "accent": "#2F6FEB",
    "selection_bg": "#E7EEFD",
}

FONT_FAMILY = "Segoe UI"
MONO_FAMILY = "Consolas"


def stylesheet() -> str:
    c = COLORS
    return f"""
    * {{
        font-family: "{FONT_FAMILY}";
        font-size: 12px;
        color: {c['text_primary']};
    }}

    QWidget {{
        background: {c['window_bg']};
    }}

    QWidget#topBar {{
        background: {c['panel_bg']};
        border-bottom: 1px solid {c['border']};
    }}

    QLabel#appTitle {{
        font-size: 13px;
        font-weight: 600;
        color: {c['text_primary']};
    }}

    QLabel[role="panelTitle"] {{
        font-size: 12px;
        font-weight: 600;
        color: {c['text_primary']};
        background: {c['header_bg']};
        border-bottom: 1px solid {c['border']};
        padding: 3px 6px;
    }}

    QLabel[role="note"] {{
        color: {c['text_secondary']};
        font-size: 11px;
        padding: 2px 6px;
    }}

    QLabel[role="kv-key"] {{
        color: {c['text_secondary']};
        font-size: 11px;
    }}

    QLabel[role="kv-value"] {{
        color: {c['text_primary']};
        font-family: "{MONO_FAMILY}";
        font-size: 12px;
        font-weight: 600;
    }}

    /* --- left navigation rail ------------------------------------------- */
    QListWidget#navRail {{
        background: {c['rail_bg']};
        color: {c['rail_text']};
        border: none;
        outline: 0;
        padding: 4px 0px;
    }}
    QListWidget#navRail::item {{
        padding: 7px 6px 7px 12px;
        border-left: 3px solid transparent;
        margin: 1px 0px;
    }}
    QListWidget#navRail::item:hover {{
        background: {c['rail_hover_bg']};
    }}
    QListWidget#navRail::item:selected {{
        background: {c['rail_active_bg']};
        border-left: 3px solid {c['accent']};
        color: #FFFFFF;
    }}

    /* --- panels ----------------------------------------------------------- */
    QWidget#panel {{
        background: {c['window_bg']};
        border: 1px solid {c['border']};
    }}
    QSplitter::handle {{
        background: {c['border']};
    }}
    QSplitter::handle:horizontal {{ width: 1px; }}
    QSplitter::handle:vertical {{ height: 1px; }}

    /* --- tables ------------------------------------------------------------ */
    QTableWidget {{
        background: {c['window_bg']};
        alternate-background-color: {c['panel_bg']};
        gridline-color: {c['border']};
        border: none;
        selection-background-color: {c['selection_bg']};
        selection-color: {c['text_primary']};
    }}
    QTableWidget::item {{
        padding: 2px 6px;
        border-bottom: 1px solid {c['border']};
    }}
    QHeaderView::section {{
        background: {c['header_bg']};
        color: {c['text_secondary']};
        font-size: 11px;
        font-weight: 600;
        padding: 3px 6px;
        border: none;
        border-bottom: 1px solid {c['border']};
        border-right: 1px solid {c['border']};
    }}
    QTableCornerButton::section {{
        background: {c['header_bg']};
        border: none;
    }}

    /* --- inputs -------------------------------------------------------------*/
    QLineEdit, QComboBox {{
        background: {c['window_bg']};
        border: 1px solid {c['input_border']};
        border-radius: 2px;
        padding: 3px 6px;
        min-height: 18px;
    }}
    QLineEdit:focus, QComboBox:focus {{
        border: 1px solid {c['accent']};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 16px;
    }}

    QTextEdit {{
        background: {c['window_bg']};
        border: 1px solid {c['border']};
        font-family: "{MONO_FAMILY}";
        font-size: 11px;
    }}

    /* --- buttons -------------------------------------------------------------*/
    QPushButton {{
        background: {c['window_bg']};
        border: 1px solid {c['input_border']};
        border-radius: 2px;
        padding: 3px 10px;
        min-height: 18px;
    }}
    QPushButton:hover {{
        border: 1px solid {c['accent']};
        color: {c['accent']};
    }}
    QPushButton:pressed {{
        background: {c['header_bg']};
    }}
    QPushButton:disabled {{
        color: {c['text_secondary']};
        border-color: {c['border']};
    }}
    QPushButton#killSwitch {{
        color: {c['negative']};
        border: 1px solid {c['negative']};
        font-weight: 600;
    }}
    QPushButton#killSwitch:hover {{
        background: #FCEBEB;
        color: {c['negative']};
    }}
    QPushButton#primaryBtn {{
        border: 1px solid {c['accent']};
        color: {c['accent']};
        font-weight: 600;
    }}

    /* --- separators --------------------------------------------------------*/
    QFrame[role="hline"] {{
        background: {c['border']};
        max-height: 1px;
        min-height: 1px;
        border: none;
    }}
    QFrame[role="vline"] {{
        background: {c['border']};
        max-width: 1px;
        min-width: 1px;
        border: none;
    }}
    """
