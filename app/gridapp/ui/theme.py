COLORS = {
    "window_bg": "#FFFFFF",
    "panel_bg": "#F5F7FB",
    "text_primary": "#16243B",
    "text_secondary": "#526078",
    "border": "#DFE5EE",
    "input_border": "#C2CDDE",
    "rail_bg": "#14233C",
    "negative": "#C62942",
    "positive": "#007957",
    "accent": "#245FCC",
    "selection_bg": "#E5EEFF",
}

FONT_FAMILY = "Segoe UI"
MONO_FAMILY = "Consolas"


def stylesheet():
    c = COLORS
    return f"""
    * {{font-family: "{FONT_FAMILY}"; font-size: 13px; color: {c["text_primary"]};}}
    QWidget {{background:{c["window_bg"]};}}
    QWidget#board {{background:{c["border"]};}}
    QWidget#topBar, QWidget#topBar QLabel {{background:{c["rail_bg"]}; color:white; font-weight:600;}}
    QWidget#topBar QLabel#appTitle {{font-size:19px;}}
    QWidget#topBar QLabel#mode {{background:#25466A; color:#98EDDF; border-radius:4px; padding:4px 9px;}}
    QLabel#heading {{font-size:15px; font-weight:600;}}
    QLabel#price {{font-size:19px; font-weight:600;}}
    QLabel#note {{color:{c["text_secondary"]}; font-size:12px;}}
    QLabel#bid, QLabel#ask {{font-weight:600; padding:6px; border-radius:4px;}}
    QLabel#bid {{color:{c["positive"]}; background:#E3F6F0;}}
    QLabel#ask {{color:{c["negative"]}; background:#FFF0F2;}}
    QLabel#error {{color:{c["negative"]}; font-weight:600; padding:2px 10px;}}
    QTableWidget {{
        alternate-background-color:{c["panel_bg"]}; border:none;
        selection-background-color:{c["selection_bg"]};
        selection-color:{c["text_primary"]}; outline:0;
    }}
    QTableWidget::item {{padding:1px 3px; border-bottom:1px solid {c["border"]};}}
    QHeaderView::section {{
        background:{c["panel_bg"]}; color:{c["text_secondary"]}; font-size:12px;
        font-weight:600; padding:4px 2px; border:none; border-bottom:1px solid {c["border"]};
    }}
    QLineEdit, QComboBox, QPushButton {{
        border:1px solid {c["input_border"]}; border-radius:4px; padding:4px 7px; min-height:18px;
    }}
    QLineEdit:focus, QComboBox:focus,QPushButton:hover {{border:1px solid {c["accent"]};}}
    QPushButton {{font-weight:600;}}
    QPushButton:pressed {{background:{c["selection_bg"]};}}
    QPushButton#primary {{background:{c["accent"]}; color:white; border-color:{c["accent"]};}}
    QPushButton#primary:hover {{background:#184999;}}
    QPushButton:disabled, QPushButton#primary:disabled {{color:#637187; background:#EDF1F6; border-color:{c["border"]};}}
    QPushButton#kill {{background:{c["negative"]}; color:white; padding:5px 18px; border-color:#E55463;}}
    QPushButton#kill:hover {{background:#A3122D;}}
    QTabWidget::pane {{border:none; border-top:1px solid {c["border"]};}}
    QTabBar::tab {{padding:7px 15px; color:{c["text_secondary"]}; font-weight:600; border-bottom:2px solid white;}}
    QTabBar::tab:selected {{color:{c["accent"]}; border-bottom:2px solid {c["accent"]};}}
    """
