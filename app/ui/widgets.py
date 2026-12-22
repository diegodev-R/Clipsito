"""Piezas de interfaz con el lenguaje visual de Clipsito."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def fmt_size(num_bytes: float) -> str:
    value = float(num_bytes or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


# ---------------------------------------------------------------- estructura

class SectionLabel(QLabel):
    def __init__(self, text: str, parent=None):
        super().__init__(text.upper(), parent)
        self.setObjectName("SectionLabel")


class Divider(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Divider")
        self.setFixedHeight(1)


class Card(QFrame):
    """Tarjeta con titulo y acciones a la derecha."""

    def __init__(self, title: str = "", subtitle: str = "", parent=None, flat: bool = False):
        super().__init__(parent)
        self.setObjectName("CardFlat" if flat else "Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        self.header = QHBoxLayout()
        self.header.setSpacing(10)
        self.title_label: QLabel | None = None
        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("CardTitle")
            self.header.addWidget(self.title_label)
        self.header.addStretch(1)
        outer.addLayout(self.header)

        self.body = QVBoxLayout()
        self.body.setSpacing(9)
        outer.addLayout(self.body)

        if subtitle:
            hint = QLabel(subtitle)
            hint.setObjectName("Hint")
            hint.setWordWrap(True)
            self.body.addWidget(hint)

    def add(self, widget: QWidget, stretch: int = 0):
        self.body.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout):
        self.body.addLayout(layout)
        return layout

    def add_action(self, widget: QWidget):
        self.header.addWidget(widget)
        return widget


class Pill(QLabel):
    def __init__(self, text: str = "Listo", parent=None):
        super().__init__(text, parent)
        self.setObjectName("StatusPill")
        self.setAlignment(Qt.AlignCenter)
        self.set_state("ok", text)

    def set_state(self, kind: str, text: str):
        self.setObjectName(
            {"ok": "StatusPill", "off": "StatusPillOff", "warn": "StatusPillWarn"}.get(kind, "StatusPillOff")
        )
        self.setText(text)
        self.style().unpolish(self)
        self.style().polish(self)


def stat_block(value: str, label: str) -> tuple[QWidget, QLabel]:
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(1)
    big = QLabel(value)
    big.setObjectName("Stat")
    small = QLabel(label.upper())
    small.setObjectName("StatLabel")
    layout.addWidget(big)
    layout.addWidget(small)
    return holder, big


# ---------------------------------------------------------------- lienzo

class Timeline(QWidget):
    """Onda + regiones de momentos; clic para moverse."""

    seeked = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(78)
        self.setMouseTracking(True)
        self.wave: list[float] = []
        self.moments: list[dict] = []
        self.duration = 0.0
        self.position = 0.0

    def set_data(self, wave, moments, duration):
        self.wave = wave or []
        self.moments = moments or []
        self.duration = max(0.0001, duration or 0)
        self.update()

    def set_position(self, value: float):
        self.position = value
        self.update()

    def mousePressEvent(self, event):
        if self.duration > 0 and event.position().x() >= 0:
            ratio = min(1.0, max(0.0, event.position().x() / max(1, self.width())))
            self.position = ratio * self.duration
            self.seeked.emit(self.position)
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(0, 4, 0, -4)

        bg = QPainterPath()
        bg.addRoundedRect(QRectF(rect), 8, 8)
        painter.fillPath(bg, QColor(theme.PANEL_2))
        painter.setClipPath(bg)

        if self.duration <= 0:
            painter.setPen(QColor(theme.DIM))
            painter.drawText(rect, Qt.AlignCenter, "Carga un vídeo para ver la onda")
            return

        for moment in self.moments:
            x1 = rect.width() * moment["start"] / self.duration
            x2 = rect.width() * moment["end"] / self.duration
            painter.fillRect(
                int(rect.left() + x1), rect.top(), max(2, int(x2 - x1)), rect.height(),
                QColor(232, 71, 90, 42),
            )
            painter.setPen(QPen(QColor(theme.ACCENT), 1))
            painter.drawRect(
                int(rect.left() + x1), rect.top(), max(2, int(x2 - x1) - 1), rect.height() - 1
            )

        if self.wave:
            painter.setPen(QPen(QColor(theme.ACCENT_2).lighter(115), 1))
            mid = rect.center().y()
            half = rect.height() / 2 - 5
            count = len(self.wave)
            step = rect.width() / max(1, count)
            for i, value in enumerate(self.wave):
                x = rect.left() + i * step
                h = max(1.0, value * half)
                painter.drawLine(int(x), int(mid - h), int(x), int(mid + h))

        x = rect.left() + rect.width() * (self.position / self.duration)
        painter.setPen(QPen(QColor("#ffffff"), 2))
        painter.drawLine(int(x), rect.top(), int(x), rect.bottom())

    def mouseMoveEvent(self, event):
        if self.duration > 0:
            ratio = min(1.0, max(0.0, event.position().x() / max(1, self.width())))
            self.setToolTip(fmt_time(ratio * self.duration))
        super().mouseMoveEvent(event)


class Preview(QFrame):
    """Reproductor de fotogramas con arrastrar y soltar."""

    dropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Preview")
        self.setAcceptDrops(True)
        self.setMinimumSize(320, 250)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._pix: QPixmap | None = None
        self.label = QLabel(self)
        self.label.setObjectName("PreviewHint")
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        self.label.setText(
            "Arrastra un vídeo aquí\n\nMP4 · MKV · MOV · TS · enlace de Twitch / Kick / YouTube"
        )
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.addWidget(self.label)

    def _local_path(self, event) -> str:
        if not event.mimeData().hasUrls():
            return ""
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path:
                return path
        return ""

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setProperty("drag", True)
            self.style().unpolish(self)
            self.style().polish(self)

    def dragLeaveEvent(self, event):
        self.setProperty("drag", False)
        self.style().unpolish(self)
        self.style().polish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.setProperty("drag", False)
        self.style().unpolish(self)
        self.style().polish(self)
        path = self._local_path(event)
        if path:
            self.dropped.emit(path)
            event.acceptProposedAction()

    def set_frame(self, data: bytes, caption: str = ""):
        pix = QPixmap()
        if pix.loadFromData(data):
            self._pix = pix
            self.label.setText("")
            self._render()

    def clear_frame(self, text: str = ""):
        self._pix = None
        self.label.setPixmap(QPixmap())
        self.label.setText(text or "Arrastra un vídeo aquí\n\nMP4 · MKV · MOV · TS · enlace de Twitch / Kick / YouTube")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render()

    def _render(self):
        if not self._pix:
            return
        area = self.size() - QSize(24, 24)
        if area.width() < 8 or area.height() < 8:
            return
        self.label.setPixmap(
            self._pix.scaled(area, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )


# ---------------------------------------------------------------- maqueta 9:16

def _draw_text(painter: QPainter, x: float, y: float, text: str, font: QFont,
               color: str, outline: float = 0.0, opacity: float = 1.0):
    path = QPainterPath()
    path.addText(0, 0, font, text)
    bounds = path.boundingRect()
    painter.save()
    painter.translate(x - bounds.width() / 2 - bounds.left(), y)
    painter.setOpacity(opacity)
    if outline > 0:
        painter.setPen(QPen(QColor("#000000"), outline, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(QColor(color))
        painter.drawPath(path)
    else:
        painter.fillPath(path, QColor(color))
    painter.restore()
    return bounds.width()


class MockPreview(QWidget):
    """Vista previa instantanea de la plantilla, el encuadre y los subtitulos."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.st = None
        self.setMinimumSize(230, 360)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_settings(self, st):
        self.st = st
        self.update()

    def refresh(self):
        self.update()

    def paintEvent(self, _event):
        st = self.st
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.fillRect(self.rect(), QColor(theme.BG))

        margin = 10
        vh = self.height() - margin * 2
        vw = vh * 9 / 16
        if vw > self.width() - margin * 2:
            vw = self.width() - margin * 2
            vh = vw * 16 / 9
        rect = QRectF((self.width() - vw) / 2, (self.height() - vh) / 2, vw, vh)

        clip = QPainterPath()
        clip.addRoundedRect(rect, 14, 14)
        painter.save()
        painter.setClipPath(clip)

        if st is not None and st.reframe == "fit" and getattr(st, "bg_mode", "blur") == "color":
            painter.fillRect(rect, QColor(st.bg_color))
        else:
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            grad.setColorAt(0.0, QColor("#241b22"))
            grad.setColorAt(0.55, QColor("#141418"))
            grad.setColorAt(1.0, QColor("#0c0c10"))
            painter.fillRect(rect, grad)

        zoom = max(1.0, min(2.0, float(getattr(st, "zoom", 1.0) or 1.0))) if st else 1.0
        # "video" simulado: banda 16:9 centrada, con zoom
        band_h = rect.height() * 0.34 * zoom
        band_w = min(rect.width() * 1.35 * zoom, rect.width() * 1.6)
        band = QRectF(
            rect.center().x() - band_w / 2,
            rect.center().y() - band_h / 2,
            band_w,
            band_h,
        )
        band_grad = QLinearGradient(band.topLeft(), band.topRight())
        band_grad.setColorAt(0.0, QColor("#3a2a33"))
        band_grad.setColorAt(0.5, QColor("#5a4150"))
        band_grad.setColorAt(1.0, QColor("#2c2029"))
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        painter.setBrush(band_grad)
        painter.drawRoundedRect(band, 6, 6)

        # rejilla sutil para que se lea como un fotograma
        painter.setPen(QPen(QColor(255, 255, 255, 10), 1))
        for i in range(1, 4):
            x = band.left() + band.width() * i / 4
            painter.drawLine(int(x), int(band.top()), int(x), int(band.bottom()))

        painter.setPen(QPen(QColor(255, 255, 255, 8), 1))
        painter.drawLine(int(rect.center().x()), int(rect.top()), int(rect.center().x()), int(rect.bottom()))

        if st is not None:
            # plantilla: marcador
            if st.template == "scoreboard":
                box = QRectF(rect.left() + rect.width() * .06, rect.top() + rect.height() * .05,
                             rect.width() * .88, rect.height() * .09)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(0, 0, 0, 90))
                painter.drawRoundedRect(box, 4, 4)
                painter.setPen(QPen(QColor(255, 255, 255, 216), max(1.0, vw * 0.006)))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(box, 4, 4)

            # gancho
            hook = (getattr(st, "hook_text", "") or "").strip()
            if st.template == "hook" and hook:
                size = max(9, rect.height() * float(getattr(st, "hook_size_pct", 5.8)) / 100)
                font = QFont(st.sub_font, 1)
                font.setPixelSize(int(size))
                font.setBold(True)
                top = st.hook_position == "top"
                y = rect.top() + rect.height() * (0.085 if top else 0.86)
                fm = QFontMetricsF(font)
                if getattr(st, "hook_box", True):
                    tw = min(rect.width() * .94, fm.horizontalAdvance(hook) * 1.05)
                    box = QRectF(rect.center().x() - tw / 2, y - fm.ascent() - size * .22,
                                 tw, fm.height() + size * .4)
                    painter.setPen(Qt.NoPen)
                    color = QColor(getattr(st, "hook_bg", "#000000"))
                    color.setAlpha(150)
                    painter.setBrush(color)
                    painter.drawRoundedRect(box, 5, 5)
                _draw_text(
                    painter, rect.center().x(), y, hook[:34], font,
                    getattr(st, "hook_color", "#FFFFFF"),
                    max(1.5, size * 0.14),
                )

            # subtitulos
            if st.subtitles:
                text = "ESTE ES EL MOMENTO" if getattr(st, "sub_uppercase", False) else "Este es el momento"
                words = text.split()
                size = max(8.0, rect.height() * float(st.sub_size_pct) / 100)
                font = QFont(st.sub_font, 1)
                font.setPixelSize(int(size))
                font.setBold(True)
                if st.sub_position == "top":
                    y = rect.top() + rect.height() * .15
                elif st.sub_position == "center":
                    y = rect.center().y() + size
                else:
                    y = rect.top() + rect.height() * .84
                fm = QFontMetricsF(font)
                left = words[: len(words) // 2]
                right = words[len(words) // 2:]
                first, second = " ".join(left) + " ", " ".join(right)
                total = fm.horizontalAdvance(first) + fm.horizontalAdvance(second)
                x0 = rect.center().x() - total / 2
                outline = max(1.0, size * float(st.sub_outline) / 12.0)
                if getattr(st, "sub_box", False):
                    box = QRectF(x0 - size * .25, y - fm.ascent() - size * .2,
                                 total + size * .5, fm.height() + size * .35)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(0, 0, 0, 165))
                    painter.drawRoundedRect(box, 4, 4)
                path1 = QPainterPath()
                path1.addText(0, 0, font, first)
                w1 = path1.boundingRect().width()
                _draw_text(painter, x0 + w1 / 2, y, first, font, st.sub_color, outline)
                _draw_text(painter, x0 + w1 + fm.horizontalAdvance(second) / 2, y,
                           second, font, st.sub_hl, outline)

        painter.restore()
        painter.setPen(QPen(QColor(255, 255, 255, 26), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, 14, 14)

        painter.setPen(QColor(theme.DIM))
        small = QFont(theme.BODY_FONT, 1)
        small.setPixelSize(10)
        painter.setFont(small)
        painter.drawText(
            QRectF(rect.left(), rect.bottom() + 2, rect.width(), 10),
            Qt.AlignCenter,
            "VISTA PREVIA · 1080 × 1920",
        )


# ---------------------------------------------------------------- tarjetas

class ClipCard(QFrame):
    play = Signal(str)
    reveal = Signal(str)

    def __init__(self, path: Path, thumb: bytes | None = None, meta: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("ClipCard")
        self.path = str(path)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 8, 8, 8)
        row.setSpacing(10)

        self.thumb = QLabel()
        self.thumb.setObjectName("Thumb")
        self.thumb.setFixedSize(58, 96)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setText("9:16")
        if thumb:
            pix = QPixmap()
            if pix.loadFromData(thumb):
                scaled = pix.scaled(
                    self.thumb.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
                )
                x = max(0, (scaled.width() - self.thumb.width()) // 2)
                y = max(0, (scaled.height() - self.thumb.height()) // 2)
                self.thumb.setPixmap(scaled.copy(x, y, self.thumb.width(), self.thumb.height()))
        row.addWidget(self.thumb)

        col = QVBoxLayout()
        col.setSpacing(3)
        self.name = QLabel(Path(path).stem)
        self.name.setObjectName("Value")
        self.name.setToolTip(str(path))
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        col.addWidget(self.name)

        info = QLabel(meta or fmt_size(Path(path).stat().st_size if Path(path).exists() else 0))
        info.setObjectName("Hint")
        col.addWidget(info)
        col.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        btn_play = QPushButton("▶ Ver")
        btn_play.setObjectName("Link")
        btn_play.clicked.connect(lambda: self.play.emit(self.path))
        btn_dir = QPushButton("Carpeta")
        btn_dir.setObjectName("Link")
        btn_dir.clicked.connect(lambda: self.reveal.emit(self.path))
        buttons.addWidget(btn_play)
        buttons.addWidget(btn_dir)
        buttons.addStretch(1)
        col.addLayout(buttons)
        row.addLayout(col, 1)

    def elide(self, width: int):
        fm = self.name.fontMetrics()
        self.name.setText(fm.elidedText(Path(self.path).stem, Qt.ElideMiddle, max(40, width - 90)))


class FavRow(QFrame):
    toggled = Signal(str, bool)
    removed = Signal(str)
    activated = Signal(str)

    def __init__(self, fav: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("FavRow")
        self.url = fav.get("url", "")
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 4, 4, 4)
        row.setSpacing(7)

        self.dot = QLabel("●")
        self.dot.setObjectName("FavDotOff")
        row.addWidget(self.dot)

        col = QVBoxLayout()
        col.setSpacing(0)
        self.name = QLabel(fav.get("name") or self.url)
        self.name.setObjectName("FavName")
        self.name.setToolTip(self.url)
        self.url_label = QLabel(self.url.replace("https://", "").replace("http://", ""))
        self.url_label.setObjectName("FavUrl")
        col.addWidget(self.name)
        col.addWidget(self.url_label)
        row.addLayout(col, 1)

        self.check = QCheckBox()
        self.check.setObjectName("Mini")
        self.check.setChecked(bool(fav.get("auto", True)))
        self.check.setToolTip("Grabar cuando esté en directo")
        self.check.toggled.connect(lambda value: self.toggled.emit(self.url, value))
        row.addWidget(self.check)

        btn = QPushButton("×")
        btn.setObjectName("FavMore")
        btn.setFixedWidth(20)
        btn.setToolTip("Quitar canal")
        btn.clicked.connect(lambda: self.removed.emit(self.url))
        row.addWidget(btn)

    def set_live(self, live: bool):
        self.dot.setObjectName("FavDot" if live else "FavDotOff")
        self.dot.style().unpolish(self.dot)
        self.dot.style().polish(self.dot)

    def mousePressEvent(self, event):
        self.activated.emit(self.url)
        super().mousePressEvent(event)


# ---------------------------------------------------------------- registro

class LogDialog(QDialog):
    def __init__(self, parent=None, text: str = ""):
        super().__init__(parent)
        self.setObjectName("LogDialog")
        self.setWindowTitle("Registro de clipsitord")
        self.resize(780, 540)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        row = QHBoxLayout()
        title = QLabel("Registro")
        title.setObjectName("PageTitle")
        row.addWidget(title)
        row.addStretch(1)
        btn_copy = QPushButton("Copiar todo")
        btn_copy.setObjectName("Ghost")
        btn_copy.clicked.connect(self._copy)
        btn_close = QPushButton("Cerrar")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_copy)
        row.addWidget(btn_close)
        layout.addLayout(row)

        self.view = QPlainTextEdit(objectName="Log")
        self.view.setReadOnly(True)
        self.view.setPlainText(text)
        layout.addWidget(self.view, 1)

    def set_text(self, text: str):
        self.view.setPlainText(text)
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _copy(self):
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.view.toPlainText())
