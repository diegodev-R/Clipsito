"""Tema visual de clipsitord.

Mismo lenguaje visual que Clipsito: negro tinta, un unico rojo (el del
logo) en degradado, verde solo para "en directo"/"listo", tarjetas de 16 px
y Poppins en la marca.
"""
from __future__ import annotations

from pathlib import Path
from string import Template

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)

# ---------------------------------------------------------------- tokens
BG = "#0b0b0e"
SIDE = "#0e0e12"
PANEL = "#141418"
PANEL_2 = "#1b1b21"
PANEL_3 = "#25252c"
LINE = "#1f1f26"
LINE_2 = "#2a2a33"
TEXT = "#f4f1ee"
MUTED = "#9b9ba6"
DIM = "#62626d"
ACCENT = "#E8475A"
ACCENT_2 = "#F2855A"
ACCENT_SOFT = "rgba(232,71,90,46)"
ACCENT_LINE = "rgba(232,71,90,115)"
OK = "#5BD07A"
WARN = "#f0b44c"
BLUE = "#8aa9e6"
WHITE = "#ffffff"

# compatibilidad con el tema anterior
ACCENT_LEGACY = ACCENT

ROOT = Path(__file__).resolve().parent.parent.parent
ASSETS = ROOT / "assets"
FONTS_DIR = ASSETS / "fonts"
ICONS = ASSETS / "icons"

BRAND_FONT = "Poppins"
BODY_FONT = "Segoe UI"


# ---------------------------------------------------------------- fuentes
def install_fonts() -> list[str]:
    """Carga Poppins desde assets/fonts (si esta) y devuelve las familias."""
    families: list[str] = []
    if not FONTS_DIR.is_dir():
        return families
    for path in sorted(FONTS_DIR.glob("*.ttf")):
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id >= 0:
            families.extend(QFontDatabase.applicationFontFamilies(font_id))
    return sorted(set(families))


def brand_font(size: int, weight: int = QFont.Weight.Bold) -> QFont:
    font = QFont(BRAND_FONT, size)
    font.setWeight(weight)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.2)
    return font


# ---------------------------------------------------------------- iconos
def _ensure_icon(name: str, drawer) -> Path:
    ICONS.mkdir(parents=True, exist_ok=True)
    path = ICONS / name
    if not path.exists():
        pm = QPixmap(28, 28)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        drawer(painter, pm)
        painter.end()
        pm.save(str(path))
    return path


def _chevron(down: bool):
    def draw(painter: QPainter, pm: QPixmap):
        painter.setPen(QPen(QColor(MUTED), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        w, h = pm.width(), pm.height()
        if down:
            painter.drawPolyline(QPolygonF([_pt(w * .34, h * .42), _pt(w * .5, h * .58), _pt(w * .66, h * .42)]))
        else:
            painter.drawPolyline(QPolygonF([_pt(w * .34, h * .58), _pt(w * .5, h * .42), _pt(w * .66, h * .58)]))
    return draw


def _pt(x: float, y: float):
    from PySide6.QtCore import QPointF

    return QPointF(x, y)


def ensure_icons() -> dict[str, str]:
    """Genera los iconos que usa el QSS (flechas de combo y spinbox)."""
    down = _ensure_icon("chevron_down.png", _chevron(True))
    up = _ensure_icon("chevron_up.png", _chevron(False))
    return {"down": down.as_posix(), "up": up.as_posix()}


# ---------------------------------------------------------------- marca
# Versión libre: icono pequeño sin watermark.
def logo_mark(size: int = 32) -> QPixmap:
    """Icono por defecto (sin marca de agua)."""
    pm = QPixmap(max(1, size), max(1, size))
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    # Cuadrado simple en el centro
    painter.setPen(QPen(theme.TEXT, 2))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(size // 4, size // 4, size // 2, size // 2)
    painter.drawText(size // 4, size // 4, size // 2, size // 2, Qt.AlignCenter, "A")
    painter.end()
    return pm


def gradient_pixmap(width: int, height: int) -> QPixmap:
    pm = QPixmap(max(1, width), max(1, height))
    painter = QPainter(pm)
    gradient = QLinearGradient(0, 0, width, height)
    gradient.setColorAt(0.0, QColor(ACCENT_2))
    gradient.setColorAt(1.0, QColor(ACCENT))
    painter.fillRect(0, 0, width, height, gradient)
    painter.end()
    return pm


# ---------------------------------------------------------------- hoja
_TEMPLATE = Template(
    """
* { font-family: "$body", "Inter", "Segoe UI", sans-serif; font-size: 13px; color: $text; }
QWidget { outline: none; }
QMainWindow, QWidget#Root, QDialog { background: $bg; }
QToolTip {
    background: $panel2; color: $text; border: 1px solid $line2;
    border-radius: 8px; padding: 6px 9px; font-size: 12px;
}

/* ---------- barra superior ---------- */
QFrame#Header { background: $side; border-bottom: 1px solid $line; }
QLabel#Brand { color: $text; }
QLabel#BrandAccent { color: $accent; }
QLabel#HeaderPage { color: $muted; font-size: 12.5px; }
QLabel#StatusPill {
    background: rgba(91,208,122,.12); color: $ok; border: 1px solid rgba(91,208,122,.35);
    border-radius: 11px; padding: 4px 11px; font-size: 11.5px; font-weight: 600;
}
QLabel#StatusPillOff {
    background: $panel2; color: $muted; border: 1px solid $line2;
    border-radius: 11px; padding: 4px 11px; font-size: 11.5px;
}
QLabel#StatusPillWarn {
    background: rgba(240,180,76,.12); color: $warn; border: 1px solid rgba(240,180,76,.35);
    border-radius: 11px; padding: 4px 11px; font-size: 11.5px; font-weight: 600;
}

/* ---------- navegacion ---------- */
QFrame#Nav { background: $bg; border-bottom: 1px solid $line; }
QPushButton#NavItem {
    background: transparent; border: 1px solid transparent; border-radius: 999px;
    padding: 7px 16px; color: $muted; font-weight: 600; font-size: 12.5px;
}
QPushButton#NavItem:hover { background: $panel2; color: $text; }
QPushButton#NavItem:checked { background: rgba(232,71,90,.14); border-color: $accentline; color: $text; }

/* ---------- barra lateral ---------- */
QFrame#Side { background: $side; border-right: 1px solid $line; }
QLabel#SectionLabel {
    color: $dim; font-size: 10.5px; font-weight: 700; letter-spacing: 1.1px;
}
QFrame#FavRow { background: transparent; border-radius: 9px; }
QFrame#FavRow:hover { background: $panel2; }
QLabel#FavName { font-size: 12.5px; }
QLabel#FavUrl { color: $dim; font-size: 10.5px; }
QLabel#SessItem {
    background: $panel; border: 1px solid $line2; border-radius: 9px;
    padding: 7px 9px; font-size: 12px; color: $muted;
}
QLabel#SessItem:hover { border-color: $accentline; color: $text; }

/* ---------- tarjetas ---------- */
QFrame#Card { background: $panel; border: 1px solid $line2; border-radius: 16px; }
QFrame#CardFlat { background: $panel; border: 1px solid $line; border-radius: 14px; }
QFrame#Hero {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #17141a, stop:1 #141418);
    border: 1px solid $accentline; border-radius: 18px;
}
QFrame#Row { background: transparent; border: 0; }
QFrame#Divider { background: $line; border: 0; }
QLabel#CardTitle { font-size: 14.5px; font-weight: 700; }
QLabel#PageTitle { font-size: 23px; font-weight: 800; letter-spacing: -.4px; }
QLabel#HeroTitle { font-size: 30px; font-weight: 800; letter-spacing: -.7px; }
QLabel#HeroSub { color: $muted; font-size: 14px; }
QLabel#Sub { color: $muted; font-size: 12.5px; }
QLabel#Hint { color: $dim; font-size: 12px; }
QLabel#Field { color: $muted; font-size: 12px; }
QLabel#Value { font-weight: 600; font-size: 12.5px; }
QLabel#Err { color: #ff8a9a; font-size: 12px; }
QLabel#Ok { color: $ok; font-size: 12px; }

/* ---------- botones ---------- */
QPushButton {
    background: $panel2; border: 1px solid $line2; border-radius: 10px;
    padding: 8px 14px; color: $text; font-weight: 600;
}
QPushButton:hover { background: $panel3; }
QPushButton:pressed { background: #202027; }
QPushButton:disabled { color: $dim; background: #131317; border-color: $line; }
QPushButton#Primary {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 $accent2, stop:1 $accent);
    border: 0; color: #ffffff; font-weight: 700; padding: 9px 16px;
}
QPushButton#Primary:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #ff9a72, stop:1 #ef5468); }
QPushButton#Primary:disabled { background: #2b2024; color: #7b6167; }
QPushButton#Ghost { background: transparent; border: 1px solid $line2; color: $muted; }
QPushButton#Ghost:hover { color: $text; border-color: #3a3a45; background: $panel; }
QPushButton#Link { background: transparent; border: 0; color: $accent2; padding: 2px 4px; font-weight: 600; }
QPushButton#Link:hover { color: #ffb08c; }
QPushButton#Icon {
    background: transparent; border: 0; color: $dim; padding: 2px 7px;
    font-size: 15px; font-weight: 700;
}
QPushButton#Icon:hover { color: $accent; }
QPushButton#Chip {
    background: $panel2; border: 1px solid $line2; border-radius: 999px;
    padding: 6px 13px; color: $muted; font-size: 12px; font-weight: 600;
}
QPushButton#Chip:checked { background: rgba(232,71,90,.13); border-color: $accentline; color: $text; }
QPushButton#Chip:hover { color: $text; }

/* ---------- entradas ---------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
    background: #101014; border: 1px solid $line2; border-radius: 10px;
    padding: 7px 10px; selection-background-color: $accent; selection-color: white;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: $accentline; }
QLineEdit:disabled, QComboBox:disabled { color: $dim; }
QComboBox::drop-down { border: 0; width: 26px; }
QComboBox::down-arrow { image: url($chev_down); width: 12px; height: 12px; }
QComboBox QAbstractItemView {
    background: $panel; border: 1px solid $line2; border-radius: 10px;
    padding: 4px; selection-background-color: rgba(232,71,90,.18); outline: 0;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border; subcontrol-position: top right;
    width: 20px; border: 0; background: transparent; image: url($chev_up);
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: bottom right;
    width: 20px; border: 0; background: transparent; image: url($chev_down);
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url($chev_up); width: 10px; height: 10px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url($chev_down); width: 10px; height: 10px; }

/* ---------- check / toggle ---------- */
QCheckBox { spacing: 9px; color: $text; font-size: 12.5px; }
QCheckBox::indicator {
    width: 34px; height: 18px; border-radius: 9px;
    background: $panel3; border: 1px solid #34343f;
}
QCheckBox::indicator:hover { border-color: #45454f; }
QCheckBox::indicator:checked { background: $accent; border-color: $accent; }
QCheckBox::indicator:disabled { background: #17171b; border-color: $line2; }
QRadioButton { spacing: 8px; }

/* ---------- slider ---------- */
QSlider::groove:horizontal { height: 4px; background: $panel3; border-radius: 2px; }
QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $accent2, stop:1 $accent);
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #ffffff; width: 14px; height: 14px; margin: -6px 0;
    border-radius: 7px; border: 2px solid $accent;
}
QSlider::handle:horizontal:hover { background: #ffe6e1; }

/* ---------- listas ---------- */
QListWidget { background: transparent; border: 0; }
QListWidget::item {
    background: $panel; border: 1px solid $line; border-radius: 11px;
    padding: 8px 10px; margin: 3px 0;
}
QListWidget::item:hover { border-color: #34343f; }
QListWidget::item:selected {
    background: rgba(232,71,90,.10); border-color: $accentline; color: $text;
}

/* ---------- scroll ---------- */
QScrollArea { background: transparent; border: 0; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #2a2e38; border-radius: 5px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #3a3f4b; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #2a2e38; border-radius: 5px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

/* ---------- progreso ---------- */
QProgressBar {
    background: $panel3; border: 0; border-radius: 3px; height: 6px; text-align: center;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 $accent2, stop:1 $accent);
    border-radius: 3px;
}

/* ---------- ventanas ---------- */
QMessageBox { background: $panel; }
QMessageBox QLabel { color: $text; }
QMenu { background: $panel; border: 1px solid $line2; border-radius: 10px; padding: 5px; }
QMenu::item { padding: 7px 18px; border-radius: 7px; }
QMenu::item:selected { background: rgba(232,71,90,.16); }
QSplitter::handle { background: transparent; }
QFrame#StatusBar { background: $side; border-top: 1px solid $line; }
QPlainTextEdit#Log {
    background: #08080b; border: 1px solid $line; border-radius: 10px;
    font-family: "Consolas", "Cascadia Mono", monospace; font-size: 11.5px; color: #b9b9c4;
}

/* ---------- estudio / piezas nuevas ---------- */
QLabel#PreviewHint { color: $dim; font-size: 13px; }
QFrame#Preview {
    background: #08080b; border: 1px dashed $line2; border-radius: 14px;
}
QFrame#Preview[drag="true"] { border: 1px solid $accent; background: #120e12; }
QFrame#ClipCard {
    background: $panel2; border: 1px solid $line; border-radius: 12px;
}
QFrame#ClipCard:hover { border-color: #3a3a45; background: $panel3; }
QLabel#Thumb { background: #08080b; border: 0; border-radius: 8px; color: $dim; font-size: 10px; }
QLabel#Tag {
    background: rgba(232,71,90,.14); border: 1px solid $accentline; color: $accent2;
    border-radius: 8px; padding: 2px 8px; font-size: 10px; font-weight: 700;
}
QLabel#TagOk {
    background: rgba(91,208,122,.12); border: 1px solid rgba(91,208,122,.35); color: $ok;
    border-radius: 8px; padding: 2px 8px; font-size: 10px; font-weight: 700;
}
QLabel#Stat { font-size: 21px; font-weight: 800; letter-spacing: -.4px; }
QLabel#StatLabel { color: $dim; font-size: 10.5px; font-weight: 700; letter-spacing: .7px; }
QFrame#FavRow { background: transparent; border: 1px solid transparent; border-radius: 9px; }
QFrame#FavRow:hover { background: $panel2; border-color: $line; }
QLabel#FavDot { color: $ok; font-size: 13px; }
QLabel#FavDotOff { color: #3a3a45; font-size: 13px; }
QPushButton#Danger { background: transparent; border: 1px solid #4a2a30; color: #ff8a9a; }
QPushButton#Danger:hover { background: rgba(232,71,90,.12); border-color: $accentline; color: #ffb1bc; }
QPushButton#FavMore {
    background: transparent; border: 0; color: $dim; padding: 0 4px; font-size: 14px;
}
QPushButton#FavMore:hover { color: $accent; }
QDialog#LogDialog { background: $bg; }
QFrame#RecRow { background: $panel2; border: 1px solid $line; border-radius: 10px; }
QLabel#BigValue { font-size: 26px; font-weight: 800; color: $text; }
QLabel#Mono { font-family: "Consolas", "Cascadia Mono", monospace; font-size: 11px; color: $muted; }
QCheckBox#Mini { spacing: 0; }
QCheckBox#Mini::indicator { width: 30px; height: 16px; border-radius: 8px; }
QLabel#HeroBadge {
    background: rgba(232,71,90,.12); border: 1px solid $accentline; color: $accent2;
    border-radius: 999px; padding: 4px 12px; font-size: 10.5px; font-weight: 700; letter-spacing: .9px;
}
"""
)


def qss() -> str:
    icons = ensure_icons()
    return _TEMPLATE.substitute(
        body=BODY_FONT,
        bg=BG,
        side=SIDE,
        panel=PANEL,
        panel2=PANEL_2,
        panel3=PANEL_3,
        line=LINE,
        line2=LINE_2,
        text=TEXT,
        muted=MUTED,
        dim=DIM,
        accent=ACCENT,
        accent2=ACCENT_2,
        accentline=ACCENT_LINE,
        ok=OK,
        warn=WARN,
        chev_down=icons["down"],
        chev_up=icons["up"],
    )


# QSS se construye en caliente desde main.py, despues de crear QApplication
# (generar los iconos requiere una aplicacion Qt viva).
