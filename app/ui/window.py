"""Ventana principal de clipsitord (misma piel que Clipsito)."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import media, sessions
from ..settings import Settings
from . import theme
from .widgets import (
    Card,
    ClipCard,
    Divider,
    FavRow,
    LogDialog,
    MockPreview,
    Pill,
    Preview,
    SectionLabel,
    Timeline,
    fmt_size,
    fmt_time,
)
from .workers import (
    AnalyzeWorker,
    AutoClipWorker,
    ExportWorker,
    LoadWorker,
    PreviewWorker,
    PublishWorker,
    SessionWorker,
    Worker,
)

PAGES = ["Inicio", "Subtítulos", "Vertical", "Plantilla", "Directos", "Publicar"]


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings):
        super().__init__()
        self.st = settings

        # estado del proyecto
        self.source: str | None = None
        self.info: dict = {}
        self.transcript: dict = {}
        self.moments: list[dict] = []
        self.wave: list[float] = []
        self.recordings: dict[str, dict] = {}
        self.live_state: dict[str, bool] = {}

        # tareas
        self.worker: Worker | None = None
        self.session_worker: SessionWorker | None = None
        self.preview_worker: PreviewWorker | None = None
        self.auto_workers: list[Worker] = []
        self._closing = False

        # ui
        self.mocks: list[MockPreview] = []
        self.fav_rows: list[FavRow] = []
        self.fav_boxes: list[QVBoxLayout] = []
        self.log_lines: list[str] = []
        self.log_dialog: LogDialog | None = None
        self._thumbs: dict[str, bytes] = {}
        self._clip_meta: dict[str, str] = {}
        self._publish_buttons: list[QPushButton] = []

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._flush_settings)

        self.setWindowTitle("clipsitord · cortes verticales")
        self.setWindowIcon(QIcon(theme.logo_mark(64)))
        self.resize(1460, 920)
        self.setMinimumSize(1180, 760)

        self._build()
        self._cleanup_orphans()
        self._load_favorites()
        self._refresh_sessions()
        self._refresh_storage()
        self._refresh_clips()
        self._refresh_publish_clips()
        self._refresh_recent_recordings()
        self._refresh_pill()

        self._log(f"clipsitord listo · ffmpeg: {media.FFMPEG}")
        self._log(f"Encoder: {media.pick_encoder(self.st.encoder)} · {self.st.v_width}×{self.st.v_height}")
        if self.st.use_sound_ai and self.st.sound_model:
            self._log(f"IA de sonidos (YAMNet): {Path(self.st.sound_model).name}")
        if not Path(self.st.face_model).exists():
            self._log("Sin modelo de caras: el encuadre seguirá el centro")

    # ============================================================ estructura
    def _build(self):
        root = QWidget(objectName="Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._header())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._sidebar())
        body.addWidget(self._content(), 1)
        outer.addLayout(body, 1)
        outer.addWidget(self._statusbar())

    def _header(self) -> QWidget:
        bar = QFrame(objectName="Header")
        bar.setFixedHeight(64)
        row = QHBoxLayout(bar)
        row.setContentsMargins(18, 8, 18, 8)
        row.setSpacing(11)

        mark = QLabel()
        mark.setPixmap(theme.logo_mark(34))
        mark.setFixedSize(34, 34)
        row.addWidget(mark)

        brand = QLabel("clipsitord")
        brand.setObjectName("Brand")
        brand.setFont(theme.brand_font(15, QFont.Weight.Bold))
        row.addWidget(brand)

        dot = QLabel("·")
        dot.setFont(theme.brand_font(18, QFont.Weight.Bold))
        dot.setStyleSheet(f"color:{theme.ACCENT};")
        row.addWidget(dot)

        local = QLabel("LOCAL")
        local.setObjectName("Tag")
        row.addWidget(local)

        self.header_page = QLabel("/ Inicio")
        self.header_page.setObjectName("HeaderPage")
        row.addSpacing(4)
        row.addWidget(self.header_page)
        row.addStretch(1)

        btn_folder = QPushButton("Abrir carpeta")
        btn_folder.setObjectName("Ghost")
        btn_folder.clicked.connect(self._open_output)
        row.addWidget(btn_folder)

        self.pill = Pill("Listo")
        row.addWidget(self.pill)
        return bar

    def _sidebar(self) -> QWidget:
        side = QFrame(objectName="Side")
        side.setFixedWidth(262)
        shell = QVBoxLayout(side)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(14, 14, 14, 10)
        col.setSpacing(11)

        self.btn_new = QPushButton("＋  Nuevo clip")
        self.btn_new.setObjectName("Primary")
        self.btn_new.setFixedHeight(38)
        self.btn_new.clicked.connect(self._new_project)
        col.addWidget(self.btn_new)
        col.addSpacing(4)

        col.addWidget(SectionLabel("Canales favoritos"))
        add_row = QHBoxLayout()
        add_row.addStretch(1)
        link = QPushButton("Añadir")
        link.setObjectName("Link")
        link.clicked.connect(self._focus_favorites)
        add_row.addWidget(link)
        col.addLayout(add_row)

        fav_wrap = QWidget()
        self.side_fav_box = QVBoxLayout(fav_wrap)
        self.side_fav_box.setContentsMargins(0, 0, 0, 0)
        self.side_fav_box.setSpacing(2)
        self.fav_boxes.append(self.side_fav_box)
        col.addWidget(fav_wrap)

        col.addSpacing(3)
        col.addWidget(SectionLabel("Sesiones"))
        sess_wrap = QWidget()
        self.side_sess_box = QVBoxLayout(sess_wrap)
        self.side_sess_box.setContentsMargins(0, 0, 0, 0)
        self.side_sess_box.setSpacing(4)
        col.addWidget(sess_wrap)

        col.addSpacing(3)
        col.addWidget(Divider())
        col.addWidget(SectionLabel("Espacio y exportación"))
        self.storage_label = QLabel("Calculando…")
        self.storage_label.setObjectName("Hint")
        self.storage_label.setWordWrap(True)
        col.addWidget(self.storage_label)

        out_row = QHBoxLayout()
        out_row.setSpacing(5)
        self.side_out = QLabel()
        self.side_out.setObjectName("Mono")
        self.side_out.setToolTip(self.st.output_dir)
        out_row.addWidget(self.side_out, 1)
        btn_out = QPushButton("…")
        btn_out.setObjectName("Ghost")
        btn_out.setFixedWidth(28)
        btn_out.setToolTip("Cambiar carpeta de salida")
        btn_out.clicked.connect(self._pick_output)
        out_row.addWidget(btn_out)
        col.addLayout(out_row)

        self.side_encoder = QLabel()
        self.side_encoder.setObjectName("Hint")
        self.side_encoder.setWordWrap(True)
        col.addWidget(self.side_encoder)

        subs_row = QHBoxLayout()
        subs_lbl = QLabel("Subtítulos")
        subs_lbl.setObjectName("Value")
        subs_row.addWidget(subs_lbl)
        subs_row.addStretch(1)
        self.ck_subs_side = QCheckBox()
        self.ck_subs_side.setObjectName("Mini")
        self.ck_subs_side.setChecked(self.st.subtitles)
        self.ck_subs_side.toggled.connect(self._toggle_subs_quick)
        subs_row.addWidget(self.ck_subs_side)
        col.addLayout(subs_row)

        col.addStretch(1)
        ver = QLabel("clipsitord 1.0 · local")
        ver.setObjectName("Hint")
        col.addWidget(ver)

        scroll.setWidget(holder)
        shell.addWidget(scroll, 1)
        return side

    def _content(self) -> QWidget:
        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        nav = QFrame(objectName="Nav")
        nav.setFixedHeight(52)
        nav_row = QHBoxLayout(nav)
        nav_row.setContentsMargins(18, 7, 18, 7)
        nav_row.setSpacing(6)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[QPushButton] = []
        for index, name in enumerate(PAGES):
            btn = QPushButton(name)
            btn.setObjectName("NavItem")
            btn.setCheckable(True)
            btn.setChecked(index == 0)
            btn.setCursor(Qt.PointingHandCursor)
            self.nav_group.addButton(btn, index)
            self.nav_buttons.append(btn)
            nav_row.addWidget(btn)
        nav_row.addStretch(1)
        self.nav_group.idClicked.connect(self._go)
        col.addWidget(nav)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._page_home())
        self.stack.addWidget(self._page_subs())
        self.stack.addWidget(self._page_vertical())
        self.stack.addWidget(self._page_template())
        self.stack.addWidget(self._page_sessions())
        self.stack.addWidget(self._page_publish())
        self.stack.currentChanged.connect(self._on_page_changed)
        col.addWidget(self.stack, 1)
        return holder

    def _statusbar(self) -> QWidget:
        bar = QFrame(objectName="StatusBar")
        bar.setFixedHeight(34)
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 4, 16, 4)
        row.setSpacing(10)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(190, 6)
        row.addWidget(self.progress)

        self.status_msg = QLabel("Listo")
        self.status_msg.setObjectName("Hint")
        row.addWidget(self.status_msg, 1)

        self.version_label = QLabel(f"v1.0 · {self.st.v_width}×{self.st.v_height}")
        self.version_label.setObjectName("Hint")
        row.addWidget(self.version_label)

        btn_log = QPushButton("Registro")
        btn_log.setObjectName("Link")
        btn_log.clicked.connect(self._open_log)
        row.addWidget(btn_log)
        return bar

    # ============================================================ utilidades ui
    def _scroll_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(14)
        scroll.setWidget(page)
        return scroll, layout

    def _mock(self, width: int = 300, height: int = 440) -> MockPreview:
        mock = MockPreview()
        mock.setFixedWidth(width)
        mock.setMinimumHeight(height)
        mock.set_settings(self.st)
        self.mocks.append(mock)
        return mock

    def _field(self, label: str, widget: QWidget, width: int = 150) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel(label)
        lbl.setObjectName("Field")
        lbl.setFixedWidth(width)
        row.addWidget(lbl)
        row.addWidget(widget, 1)
        return row

    def _slider_row(self, slider: QSlider, value_label: QLabel) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(slider, 1)
        value_label.setObjectName("Value")
        value_label.setFixedWidth(56)
        value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(value_label)
        return row

    def _color_button(self, name: str, width: int = 108) -> QPushButton:
        btn = QPushButton()
        btn.setFixedWidth(width)
        self._paint_color_button(btn, getattr(self.st, name))
        btn.clicked.connect(lambda: self._pick_color(name, btn))
        return btn

    def _paint_color_button(self, button: QPushButton, value: str):
        button.setText(value.upper())
        color = QColor(value)
        if not color.isValid():
            color = QColor("#000000")
        lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
        fg = "#111111" if lum > 150 else "#ffffff"
        button.setStyleSheet(
            f"background:{color.name()}; color:{fg}; font-weight:700; "
            f"border:1px solid rgba(255,255,255,.25); border-radius:10px; padding:7px 8px;"
        )

    def _go(self, index: int):
        index = max(0, min(len(PAGES) - 1, int(index)))
        self.stack.setCurrentIndex(index)
        if 0 <= index < len(self.nav_buttons):
            self.nav_buttons[index].setChecked(True)
        self.header_page.setText(f"/ {PAGES[index]}")

    def _on_page_changed(self, index: int):
        self.header_page.setText(f"/ {PAGES[index]}")
        if index == 0:
            self._refresh_clips()
        elif index in (4, 5):
            self._refresh_storage()
            if index == 4:
                self._refresh_recent_recordings()
            else:
                self._refresh_publish_clips()

    def _sync_previews(self):
        for mock in self.mocks:
            mock.set_settings(self.st)

    # ============================================================ pagina: inicio
    def _page_home(self) -> QWidget:
        scroll, col = self._scroll_page()

        hero = QFrame(objectName="Hero")
        hero_row = QHBoxLayout(hero)
        hero_row.setContentsMargins(24, 22, 22, 22)
        hero_row.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(9)

        badge = QLabel("CORTES VERTICALES AUTOMÁTICOS")
        badge.setObjectName("HeroBadge")
        badge.setFixedHeight(24)
        left.addWidget(badge, 0, Qt.AlignLeft)

        title = QLabel("Convierte cualquier live\nen cortes virales")
        title.setObjectName("HeroTitle")
        left.addWidget(title)

        sub = QLabel("Rápido. Local. Sin límite de minutos.")
        sub.setObjectName("HeroSub")
        left.addWidget(sub)

        row = QHBoxLayout()
        row.setSpacing(8)
        btn_start = QPushButton("Empezar con un enlace")
        btn_start.setObjectName("Primary")
        btn_start.clicked.connect(self._focus_source)
        btn_file = QPushButton("Elegir un vídeo del ordenador")
        btn_file.setObjectName("Ghost")
        btn_file.clicked.connect(self._pick_file)
        row.addWidget(btn_start)
        row.addWidget(btn_file)
        row.addStretch(1)
        left.addLayout(row)

        steps = QHBoxLayout()
        steps.setSpacing(22)
        for value, label in [("1", "Graba"), ("2", "Detecta"), ("3", "Exporta")]:
            block, _ = self._stat(value, label)
            steps.addWidget(block)
        steps.addStretch(1)
        left.addSpacing(2)
        left.addLayout(steps)

        hero_row.addLayout(left, 1)
        hero_row.addWidget(self._mock(200, 360))
        col.addWidget(hero)

        source = Card("Fuente", "Arrastra un archivo o pega un enlace de Twitch, Kick o YouTube.")
        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://twitch.tv/tucanal · C:\\ruta\\video.mp4")
        self.url_edit.returnPressed.connect(self._load_source)
        self.btn_file = QPushButton("Archivo…")
        self.btn_file.setObjectName("Ghost")
        self.btn_file.clicked.connect(self._pick_file)
        self.btn_load = QPushButton("Cargar")
        self.btn_load.setObjectName("Primary")
        self.btn_load.clicked.connect(self._load_source)
        src_row.addWidget(self.url_edit, 1)
        src_row.addWidget(self.btn_file)
        src_row.addWidget(self.btn_load)
        source.add_layout(src_row)

        self.info_label = QLabel("Sin fuente cargada. Se admiten MP4, MKV, MOV, TS, WebM, FLV y enlaces.")
        self.info_label.setObjectName("Hint")
        self.info_label.setWordWrap(True)
        source.add(self.info_label)
        col.addWidget(source)

        studio = Card("Estudio")
        studio_row = QHBoxLayout()
        studio_row.setSpacing(14)
        self.preview = Preview()
        self.preview.dropped.connect(self._load_path)
        studio_row.addWidget(self.preview, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        moments_head = QHBoxLayout()
        moments_head.addWidget(SectionLabel("Momentos"))
        moments_head.addStretch(1)
        self.moment_count = QLabel("0")
        self.moment_count.setObjectName("Tag")
        moments_head.addWidget(self.moment_count)
        right.addLayout(moments_head)

        self.moment_list = QListWidget()
        self.moment_list.itemClicked.connect(self._moment_clicked)
        self.moment_list.setMinimumWidth(320)
        right.addWidget(self.moment_list, 1)

        self.moment_hint = QLabel("Analiza el vídeo para detectar los mejores momentos.")
        self.moment_hint.setObjectName("Hint")
        self.moment_hint.setWordWrap(True)
        right.addWidget(self.moment_hint)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_analyze = QPushButton("Analizar")
        self.btn_analyze.setObjectName("Primary")
        self.btn_analyze.clicked.connect(self._analyze)
        self.btn_export = QPushButton("Exportar clips")
        self.btn_export.setObjectName("Ghost")
        self.btn_export.clicked.connect(self._export)
        actions.addWidget(self.btn_analyze)
        actions.addWidget(self.btn_export)
        right.addLayout(actions)
        studio_row.addLayout(right)
        studio.add_layout(studio_row)

        self.timeline = Timeline()
        self.timeline.seeked.connect(self._seek)
        studio.add(self.timeline)

        transport = QHBoxLayout()
        transport.setSpacing(8)
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setObjectName("Hint")
        transport.addWidget(self.time_label)
        transport.addStretch(1)
        btn_play = QPushButton("Reproducir original")
        btn_play.setObjectName("Link")
        btn_play.clicked.connect(self._play_source)
        btn_clip = QPushButton("Ver corte")
        btn_clip.setObjectName("Link")
        btn_clip.clicked.connect(self._play_clip)
        btn_preview = QPushButton("Vista previa real")
        btn_preview.setObjectName("Link")
        btn_preview.clicked.connect(self._preview_real)
        transport.addWidget(btn_preview)
        transport.addWidget(btn_clip)
        transport.addWidget(btn_play)
        studio.add_layout(transport)
        col.addWidget(studio)

        clips_card = Card("Clips exportados", "Los MP4 se guardan en la carpeta de salida, una subcarpeta por vídeo.")
        btn_refresh = QPushButton("Actualizar")
        btn_refresh.setObjectName("Ghost")
        btn_refresh.clicked.connect(self._refresh_clips)
        clips_card.add_action(btn_refresh)
        btn_open = QPushButton("Abrir carpeta")
        btn_open.setObjectName("Ghost")
        btn_open.clicked.connect(self._open_output)
        clips_card.add_action(btn_open)

        self.clips_grid = QGridLayout()
        self.clips_grid.setSpacing(10)
        clips_card.add_layout(self.clips_grid)
        self.clips_empty = QLabel("Todavía no hay clips. Analiza un vídeo y pulsa «Exportar clips».")
        self.clips_empty.setObjectName("Hint")
        clips_card.add(self.clips_empty)
        col.addWidget(clips_card)
        col.addStretch(1)
        return scroll

    def _stat(self, value: str, label: str):
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        big = QLabel(value)
        big.setObjectName("Stat")
        small = QLabel(label.upper())
        small.setObjectName("StatLabel")
        lay.addWidget(big)
        lay.addWidget(small)
        return holder, big

    # ============================================================ pagina: subtitulos
    def _page_subs(self) -> QWidget:
        scroll, col = self._scroll_page()
        row = QHBoxLayout()
        row.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)

        card = Card("Subtítulos", "Se queman en el MP4, con karaoke palabra a palabra.")
        self.ck_subs = QCheckBox("Quemar subtítulos en los clips")
        self.ck_subs.setChecked(self.st.subtitles)
        self.ck_subs.toggled.connect(self._toggle_subs_quick)
        card.add(self.ck_subs)

        self.cb_font = QComboBox()
        fonts = ["Poppins", "Segoe UI", "Arial", "Impact", "Verdana", "Tahoma"]
        self.cb_font.addItems(fonts)
        self.cb_font.setCurrentText(self.st.sub_font if self.st.sub_font in fonts else "Segoe UI")
        self.cb_font.currentTextChanged.connect(lambda v: self._set("sub_font", v))
        card.add_layout(self._field("Fuente", self.cb_font))

        self.sp_sub_size = QDoubleSpinBox(minimum=2.0, maximum=12.0, singleStep=0.5,
                                          value=self.st.sub_size_pct, suffix=" %")
        self.sp_sub_size.valueChanged.connect(lambda v: self._set("sub_size_pct", v))
        card.add_layout(self._field("Tamaño", self.sp_sub_size))

        self.cb_sub_pos = QComboBox()
        for key, text in [("bottom", "Abajo"), ("center", "Centro"), ("top", "Arriba")]:
            self.cb_sub_pos.addItem(text, key)
        self.cb_sub_pos.setCurrentIndex(max(0, self.cb_sub_pos.findData(self.st.sub_position)))
        self.cb_sub_pos.currentIndexChanged.connect(
            lambda i: self._set("sub_position", self.cb_sub_pos.itemData(i)))
        card.add_layout(self._field("Altura en el vídeo", self.cb_sub_pos))

        self.sp_sub_words = QSpinBox(minimum=1, maximum=8, value=self.st.sub_max_words)
        self.sp_sub_words.valueChanged.connect(lambda v: self._set("sub_max_words", v))
        card.add_layout(self._field("Palabras por línea", self.sp_sub_words))

        self.sp_outline = QSpinBox(minimum=0, maximum=10, value=self.st.sub_outline)
        self.sp_outline.valueChanged.connect(lambda v: self._set("sub_outline", v))
        card.add_layout(self._field("Grosor del contorno", self.sp_outline))

        self.cb_anim = QComboBox()
        for key, text in [("none", "Sin animación"), ("pop", "Pop (crece al decirse)"),
                          ("bounce", "Rebote")]:
            self.cb_anim.addItem(text, key)
        self.cb_anim.setCurrentIndex(max(0, self.cb_anim.findData(self.st.sub_anim)))
        self.cb_anim.currentIndexChanged.connect(
            lambda i: self._set("sub_anim", self.cb_anim.itemData(i)))
        card.add_layout(self._field("Animación", self.cb_anim))

        self.ck_upper = QCheckBox("En MAYÚSCULAS")
        self.ck_upper.setChecked(self.st.sub_uppercase)
        self.ck_upper.toggled.connect(lambda v: self._set("sub_uppercase", v))
        card.add(self.ck_upper)

        self.ck_box = QCheckBox("Fondo detrás de la frase")
        self.ck_box.setChecked(self.st.sub_box)
        self.ck_box.toggled.connect(lambda v: self._set("sub_box", v))
        card.add(self.ck_box)

        colors = QHBoxLayout()
        colors.setSpacing(10)
        colors.addWidget(QLabel("Texto"))
        self.btn_color = self._color_button("sub_color")
        colors.addWidget(self.btn_color)
        colors.addSpacing(8)
        colors.addWidget(QLabel("Resaltado"))
        self.btn_hl = self._color_button("sub_hl")
        colors.addWidget(self.btn_hl)
        colors.addStretch(1)
        card.add_layout(colors)
        left.addWidget(card)

        buttons = QHBoxLayout()
        btn_save = QPushButton("Guardar estilo")
        btn_save.setObjectName("Primary")
        btn_save.clicked.connect(self._save)
        btn_test = QPushButton("Vista previa real")
        btn_test.setObjectName("Ghost")
        btn_test.clicked.connect(self._preview_real)
        buttons.addWidget(btn_save)
        buttons.addWidget(btn_test)
        buttons.addStretch(1)
        left.addLayout(buttons)
        left.addStretch(1)

        row.addLayout(left, 1)
        row.addWidget(self._mock(), 0)
        col.addLayout(row)
        return scroll

    # ============================================================ pagina: vertical
    def _page_vertical(self) -> QWidget:
        scroll, col = self._scroll_page()
        row = QHBoxLayout()
        row.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)

        card = Card("Encuadre", "El clip sale siempre en vertical 1080 × 1920.")
        self.cb_reframe = QComboBox()
        for key, text in [
            ("faces", "Seguir caras (UltraFace)"),
            ("center", "Centro"),
            ("manual", "Manual"),
            ("fit", "Encaje con fondo"),
        ]:
            self.cb_reframe.addItem(text, key)
        self.cb_reframe.setCurrentIndex(max(0, self.cb_reframe.findData(self.st.reframe)))
        self.cb_reframe.currentIndexChanged.connect(self._reframe_changed)
        card.add_layout(self._field("Encuadre", self.cb_reframe))

        self.sl_manual = QSlider(Qt.Horizontal)
        self.sl_manual.setRange(0, 100)
        self.sl_manual.setValue(int(self.st.manual_x * 100))
        self.manual_label = QLabel(f"{int(self.st.manual_x * 100)} %")
        self.sl_manual.valueChanged.connect(self._manual_changed)
        card.add_layout(self._field("Posición manual", self._slider_wrap(self.sl_manual, self.manual_label)))

        self.sl_zoom = QSlider(Qt.Horizontal)
        self.sl_zoom.setRange(100, 180)
        self.sl_zoom.setValue(int(self.st.zoom * 100))
        self.zoom_label = QLabel(f"{int(self.st.zoom * 100)} %")
        self.sl_zoom.valueChanged.connect(self._zoom_changed)
        card.add_layout(self._field("Zoom", self._slider_wrap(self.sl_zoom, self.zoom_label)))

        self.cb_bg = QComboBox()
        self.cb_bg.addItem("Vídeo desenfocado", "blur")
        self.cb_bg.addItem("Un color", "color")
        self.cb_bg.setCurrentIndex(max(0, self.cb_bg.findData(self.st.bg_mode)))
        self.cb_bg.currentIndexChanged.connect(self._bg_changed)
        self.bg_row_widget = QWidget()
        bg_lay = QVBoxLayout(self.bg_row_widget)
        bg_lay.setContentsMargins(0, 0, 0, 0)
        bg_lay.addLayout(self._field("Fondo (encaje)", self.cb_bg))
        color_row = self._field("Color del fondo", self._color_button("bg_color"))
        self.bg_color_button = color_row.itemAt(1).widget()
        bg_lay.addLayout(color_row)
        card.add(self.bg_row_widget)
        left.addWidget(card)

        enc = Card("Codificación")
        self.cb_encoder = QComboBox()
        for key, text in [("auto", "Automático"), ("qsv", "Intel Quick Sync"),
                          ("nvenc", "NVIDIA NVENC"), ("amf", "AMD AMF"), ("x264", "CPU (x264)")]:
            self.cb_encoder.addItem(text, key)
        self.cb_encoder.setCurrentIndex(max(0, self.cb_encoder.findData(self.st.encoder)))
        self.cb_encoder.currentIndexChanged.connect(self._encoder_changed)
        enc.add_layout(self._field("Encoder", self.cb_encoder))

        self.sp_quality = QSpinBox(minimum=14, maximum=34, value=self.st.quality)
        self.sp_quality.valueChanged.connect(lambda v: self._set("quality", v))
        enc.add_layout(self._field("Calidad (menor = mejor)", self.sp_quality, 168))

        self.cb_fps = QComboBox()
        for value in (24, 30, 60):
            self.cb_fps.addItem(f"{value} fps", value)
        self.cb_fps.setCurrentIndex(max(0, self.cb_fps.findData(self.st.fps)))
        self.cb_fps.currentIndexChanged.connect(
            lambda i: self._set("fps", self.cb_fps.itemData(i)))
        enc.add_layout(self._field("Fotogramas", self.cb_fps))

        self.ck_voice = QCheckBox("Limpiar voz (150 Hz – 5 kHz) y normalizar")
        self.ck_voice.setChecked(self.st.voice_clear)
        self.ck_voice.toggled.connect(lambda v: self._set("voice_clear", v))
        enc.add(self.ck_voice)

        self.encoder_info = QLabel()
        self.encoder_info.setObjectName("Hint")
        self.encoder_info.setWordWrap(True)
        enc.add(self.encoder_info)
        left.addWidget(enc)

        buttons = QHBoxLayout()
        btn_save = QPushButton("Guardar ajustes")
        btn_save.setObjectName("Primary")
        btn_save.clicked.connect(self._save)
        btn_test = QPushButton("Vista previa real")
        btn_test.setObjectName("Ghost")
        btn_test.clicked.connect(self._preview_real)
        buttons.addWidget(btn_save)
        buttons.addWidget(btn_test)
        buttons.addStretch(1)
        left.addLayout(buttons)
        left.addStretch(1)

        row.addLayout(left, 1)
        row.addWidget(self._mock(), 0)
        col.addLayout(row)
        self._reframe_changed(self.cb_reframe.currentIndex())
        self._encoder_changed(self.cb_encoder.currentIndex())
        return scroll

    def _slider_wrap(self, slider: QSlider, label: QLabel) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(slider, 1)
        label.setObjectName("Value")
        label.setFixedWidth(52)
        label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(label)
        return holder

    def _reframe_changed(self, _index: int):
        mode = self.cb_reframe.currentData()
        self._set("reframe", mode)
        self.sl_manual.setEnabled(mode == "manual")
        self.bg_row_widget.setVisible(mode == "fit")

    def _manual_changed(self, value: int):
        self.manual_label.setText(f"{value} %")
        self._set("manual_x", value / 100.0)

    def _zoom_changed(self, value: int):
        self.zoom_label.setText(f"{value} %")
        self._set("zoom", value / 100.0)

    def _bg_changed(self, _index: int):
        self._set("bg_mode", self.cb_bg.currentData())

    def _encoder_changed(self, _index: int):
        self._set("encoder", self.cb_encoder.currentData())
        enc = media.pick_encoder(self.st.encoder)
        self.encoder_info.setText(f"Se usará «{enc}» con tope de 10 Mb/s.")
        self.side_encoder.setText(f"Encoder: {enc}")
        self._refresh_pill()

    # ============================================================ pagina: plantilla
    def _page_template(self) -> QWidget:
        scroll, col = self._scroll_page()
        row = QHBoxLayout()
        row.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)

        card = Card("Plantilla del clip", "El gancho se dibuja en los primeros segundos del corte.")
        self.cb_template = QComboBox()
        for key, text in [("none", "Sin plantilla"), ("hook", "Gancho de texto"),
                          ("scoreboard", "Marcador")]:
            self.cb_template.addItem(text, key)
        self.cb_template.setCurrentIndex(max(0, self.cb_template.findData(self.st.template)))
        self.cb_template.currentIndexChanged.connect(self._template_changed)
        card.add_layout(self._field("Plantilla", self.cb_template))

        self.ed_hook = QLineEdit(self.st.hook_text)
        self.ed_hook.setMaxLength(60)
        self.ed_hook.textChanged.connect(lambda v: self._set("hook_text", v))
        card.add_layout(self._field("Texto del gancho", self.ed_hook))

        self.cb_hook_pos = QComboBox()
        self.cb_hook_pos.addItem("Arriba", "top")
        self.cb_hook_pos.addItem("Abajo", "bottom")
        self.cb_hook_pos.setCurrentIndex(max(0, self.cb_hook_pos.findData(self.st.hook_position)))
        self.cb_hook_pos.currentIndexChanged.connect(
            lambda i: self._set("hook_position", self.cb_hook_pos.itemData(i)))
        card.add_layout(self._field("Posición", self.cb_hook_pos))

        self.sp_hook_size = QDoubleSpinBox(minimum=3.0, maximum=10.0, singleStep=0.2,
                                           value=self.st.hook_size_pct, suffix=" %")
        self.sp_hook_size.valueChanged.connect(lambda v: self._set("hook_size_pct", v))
        card.add_layout(self._field("Tamaño", self.sp_hook_size))

        hook_colors = QHBoxLayout()
        hook_colors.setSpacing(10)
        hook_colors.addWidget(QLabel("Texto"))
        hook_colors.addWidget(self._color_button("hook_color"))
        hook_colors.addWidget(QLabel("Fondo"))
        hook_colors.addWidget(self._color_button("hook_bg"))
        self.ck_hook_box = QCheckBox("Con fondo")
        self.ck_hook_box.setChecked(self.st.hook_box)
        self.ck_hook_box.toggled.connect(lambda v: self._set("hook_box", v))
        hook_colors.addWidget(self.ck_hook_box)
        hook_colors.addStretch(1)
        card.add_layout(hook_colors)
        left.addWidget(card)

        brand = Card("Marca de agua", "Logo PNG con transparencia, arriba a la derecha.")
        logo_row = QHBoxLayout()
        self.btn_logo = QPushButton(Path(self.st.brand_logo).name if self.st.brand_logo else "Elegir logo…")
        self.btn_logo.setObjectName("Ghost")
        self.btn_logo.clicked.connect(self._pick_logo)
        btn_clear = QPushButton("Quitar")
        btn_clear.setObjectName("Danger")
        btn_clear.clicked.connect(self._clear_logo)
        logo_row.addWidget(self.btn_logo, 1)
        logo_row.addWidget(btn_clear)
        brand.add_layout(logo_row)

        self.sp_logo_size = QDoubleSpinBox(minimum=3.0, maximum=25.0, singleStep=0.5,
                                           value=self.st.logo_size_pct, suffix=" %")
        self.sp_logo_size.valueChanged.connect(lambda v: self._set("logo_size_pct", v))
        brand.add_layout(self._field("Tamaño", self.sp_logo_size))

        self.sl_logo_op = QSlider(Qt.Horizontal)
        self.sl_logo_op.setRange(10, 100)
        self.sl_logo_op.setValue(int(round(self.st.logo_opacity * 100)))
        self.logo_op_label = QLabel(f"{int(round(self.st.logo_opacity * 100))} %")
        self.sl_logo_op.valueChanged.connect(self._logo_opacity_changed)
        brand.add_layout(self._field("Opacidad", self._slider_wrap(self.sl_logo_op, self.logo_op_label)))
        left.addWidget(brand)

        buttons = QHBoxLayout()
        btn_save = QPushButton("Guardar plantilla")
        btn_save.setObjectName("Primary")
        btn_save.clicked.connect(self._save)
        btn_reset = QPushButton("Restablecer")
        btn_reset.setObjectName("Ghost")
        btn_reset.clicked.connect(self._reset_template)
        buttons.addWidget(btn_save)
        buttons.addWidget(btn_reset)
        buttons.addStretch(1)
        left.addLayout(buttons)
        left.addStretch(1)

        row.addLayout(left, 1)
        row.addWidget(self._mock(), 0)
        col.addLayout(row)
        self._template_changed(self.cb_template.currentIndex())
        return scroll

    def _template_changed(self, _index: int):
        self._set("template", self.cb_template.currentData())

    def _logo_opacity_changed(self, value: int):
        self.logo_op_label.setText(f"{value} %")
        self._set("logo_opacity", value / 100.0)

    _reset_defaults = {
        "template": "none", "hook_text": "MIRA ESTO", "hook_position": "top",
        "hook_size_pct": 5.8, "hook_color": "#FFFFFF", "hook_box": True,
        "hook_bg": "#000000", "brand_logo": "", "logo_size_pct": 10.0, "logo_opacity": 1.0,
    }

    def _reset_template(self):
        for key, value in self._reset_defaults.items():
            setattr(self.st, key, value)
        self.cb_template.setCurrentIndex(max(0, self.cb_template.findData(self.st.template)))
        self.ed_hook.setText(self.st.hook_text)
        self.cb_hook_pos.setCurrentIndex(max(0, self.cb_hook_pos.findData(self.st.hook_position)))
        self.sp_hook_size.setValue(self.st.hook_size_pct)
        self.sp_logo_size.setValue(self.st.logo_size_pct)
        self.sl_logo_op.setValue(int(self.st.logo_opacity * 100))
        self.btn_logo.setText("Elegir logo…")
        self._flush_settings()
        self._sync_previews()
        self._log("Plantilla restablecida")

    # ============================================================ pagina: directos
    def _page_sessions(self) -> QWidget:
        scroll, col = self._scroll_page()

        fav_card = Card("Canales favoritos", "La app comprueba si están en directo y graba sola.")
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.ed_channel = QLineEdit()
        self.ed_channel.setPlaceholderText("https://twitch.tv/tucanal · https://kick.com/tucanal · YouTube")
        self.ed_channel.returnPressed.connect(self._add_favorite)
        btn_add = QPushButton("Añadir")
        btn_add.setObjectName("Primary")
        btn_add.clicked.connect(self._add_favorite)
        add_row.addWidget(self.ed_channel, 1)
        add_row.addWidget(btn_add)
        fav_card.add_layout(add_row)

        page_fav_wrap = QWidget()
        self.page_fav_box = QVBoxLayout(page_fav_wrap)
        self.page_fav_box.setContentsMargins(0, 0, 0, 0)
        self.page_fav_box.setSpacing(3)
        self.fav_boxes.append(self.page_fav_box)
        fav_card.add(page_fav_wrap)
        col.addWidget(fav_card)

        watch = Card("Vigilancia")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_watch = QPushButton("Vigilar canales")
        self.btn_watch.setObjectName("Primary")
        self.btn_watch.clicked.connect(self._toggle_watch)
        self.btn_cut = QPushButton("Cortar ahora")
        self.btn_cut.setObjectName("Ghost")
        self.btn_cut.clicked.connect(self._cut_now)
        btn_recs = QPushButton("Abrir grabaciones")
        btn_recs.setObjectName("Ghost")
        btn_recs.clicked.connect(self._open_recordings)
        row.addWidget(self.btn_watch)
        row.addWidget(self.btn_cut)
        row.addWidget(btn_recs)
        row.addStretch(1)
        watch.add_layout(row)

        self.session_status = QLabel("Sin vigilancia activa")
        self.session_status.setObjectName("Hint")
        self.session_status.setWordWrap(True)
        watch.add(self.session_status)

        opts = QHBoxLayout()
        opts.setSpacing(18)
        self.ck_auto_record = QCheckBox("Grabar cuando esté en directo")
        self.ck_auto_record.setChecked(self.st.auto_record)
        self.ck_auto_record.toggled.connect(lambda v: self._set("auto_record", v))
        self.ck_auto_clip = QCheckBox("Cortar el directo al terminar")
        self.ck_auto_clip.setChecked(self.st.auto_clip)
        self.ck_auto_clip.toggled.connect(lambda v: self._set("auto_clip", v))
        opts.addWidget(self.ck_auto_record)
        opts.addWidget(self.ck_auto_clip)
        opts.addStretch(1)
        watch.add_layout(opts)

        interval = QHBoxLayout()
        interval.setSpacing(8)
        interval.addWidget(QLabel("Comprobar cada"))
        self.sp_interval = QSpinBox(minimum=20, maximum=900, value=self.st.watch_interval, suffix=" s")
        self.sp_interval.valueChanged.connect(lambda v: self._set("watch_interval", v))
        interval.addWidget(self.sp_interval)
        interval.addSpacing(16)
        interval.addWidget(QLabel("Grabar a"))
        self.cb_rec_height = QComboBox()
        for value in (720, 1080, 1440, 2160):
            self.cb_rec_height.addItem(f"{value}p", value)
        self.cb_rec_height.setCurrentIndex(max(0, self.cb_rec_height.findData(self.st.record_height)))
        self.cb_rec_height.currentIndexChanged.connect(
            lambda i: self._set("record_height", self.cb_rec_height.itemData(i)))
        interval.addWidget(self.cb_rec_height)
        interval.addStretch(1)
        watch.add_layout(interval)
        col.addWidget(watch)

        rec_card = Card("Grabaciones en curso")
        self.rec_box = QVBoxLayout()
        self.rec_box.setSpacing(4)
        rec_card.add_layout(self.rec_box)
        self.rec_empty = QLabel("Ningún directo grabándose ahora mismo.")
        self.rec_empty.setObjectName("Hint")
        rec_card.add(self.rec_empty)
        col.addWidget(rec_card)

        recent = Card("Directos grabados", "Puedes cortar un directo ya cerrado cuando quieras.")
        btn_scan = QPushButton("Actualizar")
        btn_scan.setObjectName("Ghost")
        btn_scan.clicked.connect(self._refresh_recent_recordings)
        recent.add_action(btn_scan)
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(4)
        recent.add_layout(self.recent_box)
        col.addWidget(recent)
        col.addStretch(1)
        return scroll

    def _refresh_rec_box(self):
        while self.rec_box.count():
            item = self.rec_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.rec_empty.setVisible(not self.recordings)
        for data in self.recordings.values():
            row = QFrame(objectName="RecRow")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(10, 6, 8, 6)
            name = QLabel(data.get("name") or "directo")
            name.setObjectName("Value")
            lay.addWidget(name)
            elapsed = float(data.get("elapsed") or 0)
            meta = QLabel(f"{fmt_time(elapsed)} · {float(data.get('size_mb') or 0):.1f} MB")
            meta.setObjectName("Hint")
            lay.addWidget(meta)
            lay.addStretch(1)
            btn = QPushButton("Cortar")
            btn.setObjectName("Link")
            path = data.get("path", "")
            label = data.get("name", "")
            btn.clicked.connect(lambda _=False, p=path, n=label: self._auto_clip(p, n))
            lay.addWidget(btn)
            self.rec_box.addWidget(row)

    def _refresh_recent_recordings(self):
        if not hasattr(self, "recent_box"):
            return
        while self.recent_box.count():
            item = self.recent_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        folder = sessions._record_dir(self.st)
        files: list[Path] = []
        if folder.exists():
            files = sorted(folder.glob("*.ts"), key=lambda p: p.stat().st_mtime, reverse=True)[:6]
        if not files:
            hint = QLabel("Todavía no hay directos grabados.")
            hint.setObjectName("Hint")
            self.recent_box.addWidget(hint)
            return
        for path in files:
            row = QFrame(objectName="RecRow")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(10, 6, 8, 6)
            name = QLabel(path.stem)
            name.setObjectName("Value")
            name.setToolTip(str(path))
            lay.addWidget(name)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            meta = QLabel(fmt_size(size))
            meta.setObjectName("Hint")
            lay.addWidget(meta)
            lay.addStretch(1)
            btn_cut = QPushButton("Cortar")
            btn_cut.setObjectName("Link")
            btn_cut.clicked.connect(lambda _=False, p=str(path): self._auto_clip(p, path.stem))
            btn_open = QPushButton("Abrir")
            btn_open.setObjectName("Link")
            btn_open.clicked.connect(lambda _=False, p=str(path): self._reveal_file(p))
            lay.addWidget(btn_cut)
            lay.addWidget(btn_open)
            self.recent_box.addWidget(row)

    # ============================================================ pagina: publicar
    def _page_publish(self) -> QWidget:
        scroll, col = self._scroll_page()

        clip_card = Card("Clip a publicar", "Elige un MP4 exportado y revisa el título antes de subirlo.")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.cb_clips = QComboBox()
        self.cb_clips.setMinimumWidth(300)
        btn_refresh = QPushButton("Actualizar")
        btn_refresh.setObjectName("Ghost")
        btn_refresh.clicked.connect(self._refresh_publish_clips)
        btn_open = QPushButton("Abrir carpeta")
        btn_open.setObjectName("Ghost")
        btn_open.clicked.connect(self._open_output)
        row.addWidget(self.cb_clips, 1)
        row.addWidget(btn_refresh)
        row.addWidget(btn_open)
        clip_card.add_layout(row)

        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText("Título del corte")
        clip_card.add_layout(self._field("Título", self.ed_title))

        self.ed_desc = QPlainTextEdit()
        self.ed_desc.setPlaceholderText("Descripción y hashtags (opcional)")
        self.ed_desc.setFixedHeight(84)
        clip_card.add_layout(self._field("Descripción", self.ed_desc))

        tools = QHBoxLayout()
        btn_copy = QPushButton("Copiar título y descripción")
        btn_copy.setObjectName("Ghost")
        btn_copy.clicked.connect(self._copy_meta)
        btn_more = QPushButton("Generar ideas")
        btn_more.setObjectName("Ghost")
        btn_more.clicked.connect(self._generate_ideas)
        tools.addWidget(btn_copy)
        tools.addWidget(btn_more)
        tools.addStretch(1)
        clip_card.add_layout(tools)
        self.publish_hint = QLabel("")
        self.publish_hint.setObjectName("Hint")
        self.publish_hint.setWordWrap(True)
        clip_card.add(self.publish_hint)
        col.addWidget(clip_card)

        row2 = QHBoxLayout()
        row2.setSpacing(14)

        yt = Card("YouTube Shorts", "Necesita tu propia app de Google (OAuth).")
        self.ed_yt_id = QLineEdit(self.st.yt_client_id)
        self.ed_yt_id.setPlaceholderText("ID de cliente")
        self.ed_yt_id.textChanged.connect(lambda v: self._set("yt_client_id", v))
        yt.add_layout(self._field("client_id", self.ed_yt_id, 110))

        self.ed_yt_secret = QLineEdit(self.st.yt_client_secret)
        self.ed_yt_secret.setEchoMode(QLineEdit.Password)
        self.ed_yt_secret.setPlaceholderText("Secreto del cliente")
        self.ed_yt_secret.textChanged.connect(lambda v: self._set("yt_client_secret", v))
        yt.add_layout(self._field("client_secret", self.ed_yt_secret, 110))

        self.ed_yt_token = QLineEdit(self.st.yt_refresh_token)
        self.ed_yt_token.setEchoMode(QLineEdit.Password)
        self.ed_yt_token.setPlaceholderText("refresh_token")
        self.ed_yt_token.textChanged.connect(lambda v: self._set("yt_refresh_token", v))
        yt.add_layout(self._field("refresh_token", self.ed_yt_token, 110))

        self.cb_privacy = QComboBox()
        for key, text in [("private", "Privado"), ("unlisted", "Oculto"),
                          ("public", "Público")]:
            self.cb_privacy.addItem(text, key)
        self.cb_privacy.setCurrentIndex(max(0, self.cb_privacy.findData(self.st.yt_privacy)))
        self.cb_privacy.currentIndexChanged.connect(
            lambda i: self._set("yt_privacy", self.cb_privacy.itemData(i)))
        yt.add_layout(self._field("Privacidad", self.cb_privacy, 110))

        self.btn_yt = QPushButton("Subir a YouTube")
        self.btn_yt.setObjectName("Primary")
        self.btn_yt.clicked.connect(lambda: self._publish("youtube"))
        self._publish_buttons.append(self.btn_yt)
        yt.add(self.btn_yt)
        self.yt_status = QLabel("Sin conectar")
        self.yt_status.setObjectName("Hint")
        yt.add(self.yt_status)

        tt = Card("TikTok", "Sube como borrador con tu access_token.")
        self.ed_tt = QLineEdit(self.st.tiktok_access_token)
        self.ed_tt.setEchoMode(QLineEdit.Password)
        self.ed_tt.setPlaceholderText("access_token")
        self.ed_tt.textChanged.connect(lambda v: self._set("tiktok_access_token", v))
        tt.add_layout(self._field("access_token", self.ed_tt, 110))

        self.btn_tt = QPushButton("Enviar a TikTok")
        self.btn_tt.setObjectName("Primary")
        self.btn_tt.clicked.connect(lambda: self._publish("tiktok"))
        self._publish_buttons.append(self.btn_tt)
        tt.add(self.btn_tt)
        self.tt_status = QLabel("Sin conectar")
        self.tt_status.setObjectName("Hint")
        tt.add(self.tt_status)
        tt.body.addStretch(1)

        row2.addWidget(yt, 1)
        row2.addWidget(tt, 1)
        col.addLayout(row2)

        hint = QLabel(
            "YouTube y TikTok exigen credenciales propias aprobadas por cada plataforma. "
            "Sin ellas puedes exportar el MP4 y subirlo a mano: la app lo deja listo en 1080 × 1920."
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        col.addWidget(hint)
        col.addStretch(1)
        self._sync_publish_status()
        return scroll

    def _sync_publish_status(self):
        yt = bool(self.st.yt_client_id and self.st.yt_client_secret and self.st.yt_refresh_token)
        self.yt_status.setText("Credenciales configuradas" if yt else "Sin conectar · faltan credenciales")
        self.yt_status.setObjectName("Ok" if yt else "Hint")
        self.yt_status.style().unpolish(self.yt_status)
        self.yt_status.style().polish(self.yt_status)
        tt = bool(self.st.tiktok_access_token)
        self.tt_status.setText("Token configurado" if tt else "Sin conectar · falta access_token")
        self.tt_status.setObjectName("Ok" if tt else "Hint")
        self.tt_status.style().unpolish(self.tt_status)
        self.tt_status.style().polish(self.tt_status)

    def _refresh_publish_clips(self):
        if not hasattr(self, "cb_clips"):
            return
        current = self.cb_clips.currentData()
        self.cb_clips.clear()
        for path in self._all_clips()[:60]:
            self.cb_clips.addItem(f"{path.parent.name} / {path.name}", str(path))
        if current:
            index = self.cb_clips.findData(current)
            if index >= 0:
                self.cb_clips.setCurrentIndex(index)
        elif self.cb_clips.count():
            self.cb_clips.setCurrentIndex(self.cb_clips.count() - 1)
        self._sync_clip_fields()

    def _sync_clip_fields(self):
        path = self.cb_clips.currentData() if hasattr(self, "cb_clips") else None
        if not path:
            return
        if not self.ed_title.text().strip() or getattr(self, "_title_for", None) != path:
            self.ed_title.setText(Path(path).stem)
            self._title_for = path
        if not self.ed_desc.toPlainText().strip():
            self.ed_desc.setPlainText(f"{Path(path).stem}\n\n#shorts #clips")

    # ============================================================ galeria
    def _all_clips(self) -> list[Path]:
        root = Path(self.st.output_dir)
        if not root.exists():
            return []
        files: list[Path] = []
        for folder in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0,
                             reverse=True)[:12]:
            if not folder.is_dir() or folder.name in ("descargas", "directos", "vista_previa"):
                continue
            try:
                files.extend(sorted(folder.glob("*.mp4"),
                                    key=lambda p: p.stat().st_mtime, reverse=True))
            except OSError:
                continue
        files = [f for f in files if not f.name.startswith("_preview")]
        return files

    def _thumb_bytes(self, path: Path) -> bytes | None:
        cached = self._thumbs.get(str(path))
        if cached is not None:
            return cached or None
        try:
            data = media.frame_jpeg(str(path), 0.4, 220)
        except Exception:
            data = b""
        self._thumbs[str(path)] = data
        return data or None

    def _refresh_clips(self):
        if not hasattr(self, "clips_grid"):
            return
        while self.clips_grid.count():
            item = self.clips_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        clips = self._all_clips()[:12]
        self.clips_empty.setVisible(not clips)
        for index, path in enumerate(clips):
            key = str(path)
            meta = self._clip_meta.get(key)
            if meta is None:
                try:
                    info = media.probe(key)
                    meta = f"{fmt_time(info.get('duration', 0))} · {fmt_size(path.stat().st_size)}"
                except Exception:
                    meta = fmt_size(path.stat().st_size if path.exists() else 0)
                self._clip_meta[key] = meta
            card = ClipCard(path, self._thumb_bytes(path), meta)
            card.play.connect(self._open_path)
            card.reveal.connect(self._reveal_file)
            self.clips_grid.addWidget(card, index // 2, index % 2)

    def _refresh_sessions(self):
        if not hasattr(self, "side_sess_box"):
            return
        while self.side_sess_box.count():
            item = self.side_sess_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        root = Path(self.st.output_dir)
        folders: list[Path] = []
        if root.exists():
            try:
                folders = [p for p in root.iterdir()
                           if p.is_dir() and p.name not in ("descargas", "directos", "vista_previa")]
                folders.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            except OSError:
                folders = []
        if not folders:
            hint = QLabel("Aún no hay sesiones.")
            hint.setObjectName("Hint")
            self.side_sess_box.addWidget(hint)
            return
        for folder in folders[:6]:
            try:
                count = len(list(folder.glob("*.mp4")))
                stamp = dt.datetime.fromtimestamp(folder.stat().st_mtime).strftime("%d/%m")
            except OSError:
                count, stamp = 0, "--/--"
            btn = QPushButton(f"{folder.name[:22]}  ·  {count} clips")
            btn.setObjectName("SessItem")
            btn.setToolTip(f"{folder}\n{stamp}")
            btn.clicked.connect(lambda _=False, p=str(folder): self._open_path(p))
            self.side_sess_box.addWidget(btn)

    def _refresh_storage(self):
        if not hasattr(self, "storage_label"):
            return
        root = Path(self.st.output_dir)
        try:
            root.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(str(root))
            free = fmt_size(usage.free)
            total = fmt_size(usage.total)
            self.storage_label.setText(f"{free} libres de {total} · {root.name}")
        except Exception as exc:  # noqa: BLE001
            self.storage_label.setText(f"No se pudo leer el disco: {exc}")
        self.side_out.setText(self._elide_path(self.st.output_dir))
        self.side_out.setToolTip(self.st.output_dir)
        if hasattr(self, "side_encoder"):
            self.side_encoder.setText(f"Encoder: {media.pick_encoder(self.st.encoder)}")
        self.version_label.setText(f"v1.0 · {self.st.v_width}×{self.st.v_height}")

    def _elide_path(self, path: str) -> str:
        text = str(path)
        if len(text) <= 26:
            return text
        return "…" + text[-25:]

    # ============================================================ registro
    def _log(self, text: str):
        line = f"{dt.datetime.now().strftime('%H:%M:%S')}  {text}"
        self.log_lines.append(line)
        if len(self.log_lines) > 600:
            self.log_lines = self.log_lines[-600:]
        if hasattr(self, "status_msg"):
            self.status_msg.setText(text)
            self.status_msg.setToolTip(text)
        if self.log_dialog is not None and self.log_dialog.isVisible():
            self.log_dialog.set_text("\n".join(self.log_lines))

    def _open_log(self):
        if self.log_dialog is None:
            self.log_dialog = LogDialog(self, "\n".join(self.log_lines))
        else:
            self.log_dialog.set_text("\n".join(self.log_lines))
        self.log_dialog.show()
        self.log_dialog.raise_()
        self.log_dialog.activateWindow()

    def _refresh_pill(self):
        if not hasattr(self, "pill"):
            return
        if self.session_worker and self.session_worker.isRunning():
            self.pill.set_state("warn", "● Grabando / vigilando")
        elif (self.worker and self.worker.isRunning()) or (self.preview_worker and self.preview_worker.isRunning()):
            self.pill.set_state("warn", "Trabajando…")
        else:
            self.pill.set_state("ok", "Listo")

    # ============================================================ ajustes
    def _set(self, name: str, value):
        setattr(self.st, name, value)
        self._save_timer.start()
        self._sync_previews()
        if name in ("yt_client_id", "yt_client_secret", "yt_refresh_token", "tiktok_access_token"):
            self._sync_publish_status()
        if name == "subtitles":
            self._sync_subs_check()

    def _sync_subs_check(self):
        for widget in (getattr(self, "ck_subs", None), getattr(self, "ck_subs_side", None)):
            if widget is not None and widget.isChecked() != self.st.subtitles:
                widget.blockSignals(True)
                widget.setChecked(self.st.subtitles)
                widget.blockSignals(False)

    def _toggle_subs_quick(self, value: bool):
        self._set("subtitles", value)
        self._sync_subs_check()

    def _flush_settings(self):
        try:
            self.st.save()
        except Exception as exc:  # noqa: BLE001
            self._log(f"No se pudieron guardar los ajustes: {exc}")

    def _save(self):
        self._save_timer.stop()
        self._flush_settings()
        self._sync_previews()
        self._refresh_storage()
        self._refresh_pill()
        self._log("Ajustes guardados")

    def _pick_color(self, name: str, button: QPushButton):
        from PySide6.QtWidgets import QColorDialog

        color = QColorDialog.getColor(QColor(getattr(self.st, name)), self, "Elegir color")
        if color.isValid():
            value = color.name()
            self._paint_color_button(button, value)
            self._set(name, value)

    # ============================================================ fuente
    def _new_project(self):
        self.source = None
        self.info = {}
        self.transcript = {}
        self.moments = []
        self.wave = []
        self.url_edit.clear()
        self.moment_list.clear()
        self.moment_count.setText("0")
        self.moment_hint.setText("Analiza el vídeo para detectar los mejores momentos.")
        self.timeline.set_data([], [], 0)
        self.preview.clear_frame()
        self.info_label.setText("Sin fuente cargada. Se admiten MP4, MKV, MOV, TS, WebM, FLV y enlaces.")
        self.time_label.setText("00:00 / 00:00")
        self.progress.setValue(0)
        self._go(0)
        self.url_edit.setFocus()
        self._log("Proyecto nuevo")

    def _focus_source(self):
        self._go(0)
        self.url_edit.setFocus()
        self.url_edit.selectAll()

    def _focus_favorites(self):
        self._go(4)
        self.ed_channel.setFocus()

    def _pick_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Elegir vídeo", str(Path.home()),
            "Vídeo (*.mp4 *.mkv *.mov *.webm *.avi *.ts *.flv);;Todos (*.*)")
        if path:
            self._load_path(path)

    def _load_source(self):
        text = self.url_edit.text().strip()
        if not text:
            return
        from .. import stream

        if not stream.is_url(text):
            self._load_path(text)
            return
        self._go(0)
        if self._start(LoadWorker(text, str(Path(self.st.output_dir) / "descargas"))):
            self.worker.done.connect(lambda p: self._load_path(str(p)))

    def _load_path(self, path: str):
        if not path:
            return
        if not Path(path).exists():
            QMessageBox.warning(self, "clipsitord", f"No existe el archivo:\n{path}")
            return
        self.source = str(path)
        self.url_edit.setText(self.source)
        self.moment_list.clear()
        self.moments = []
        self.transcript = {}
        self.wave = []
        self._go(0)
        try:
            self.info = media.probe(self.source)
            self.info_label.setText(
                f"{Path(self.source).name}  ·  {self.info['width']}×{self.info['height']}  ·  "
                f"{fmt_time(self.info['duration'])}  ·  {self.info['codec']}"
            )
            self.timeline.set_data([], [], self.info["duration"])
            self._preview_at(min(0.5, max(0.0, self.info["duration"] / 2)))
            self.time_label.setText(f"00:00 / {fmt_time(self.info['duration'])}")
            self.moment_hint.setText("Pulsa «Analizar» para transcribir y elegir los mejores momentos.")
            self._log(f"Cargado: {self.source}")
        except Exception as exc:  # noqa: BLE001
            self._log(f"Error leyendo el vídeo: {exc}")
            QMessageBox.warning(self, "clipsitord", f"No pude leer el vídeo:\n{exc}")

    def _analyze(self):
        if not self.source:
            QMessageBox.information(self, "clipsitord", "Primero abre un vídeo o carga un enlace.")
            return
        self.moment_list.clear()
        self.moment_count.setText("0")
        if not self._start(AnalyzeWorker(self.source, self.st)):
            return
        self.btn_analyze.setEnabled(False)
        self.worker.done.connect(self._analysis_done)

    def _analysis_done(self, payload: dict):
        self.btn_analyze.setEnabled(True)
        self.transcript = payload.get("transcript", {})
        self.moments = payload.get("moments", [])
        self.wave = payload.get("waveform", [])
        self.info = payload.get("info", self.info)
        duration = self.info.get("duration", 0)
        self.timeline.set_data(self.wave, self.moments, duration)
        self.moment_list.clear()
        for index, moment in enumerate(self.moments, 1):
            item = QListWidgetItem(
                f"#{index}   {fmt_time(moment['start'])} → {fmt_time(moment['end'])}"
                f"   ·   {moment['duration']:.0f} s   ·   score {moment.get('score', 0)}"
            )
            item.setData(Qt.UserRole, moment)
            text = moment.get("text") or moment.get("reason")
            if text:
                item.setToolTip(str(text))
            self.moment_list.addItem(item)
        self.moment_count.setText(str(len(self.moments)))
        words = sum(len(segment.get("words", [])) for segment in self.transcript.get("segments", []))
        self._log(f"{len(self.moments)} momentos · idioma {self.transcript.get('language')} · {words} palabras")
        self.moment_hint.setText(
            f"{len(self.moments)} momentos listos · {words} palabras transcritas"
            if self.moments else "No se encontraron momentos claros; prueba otra agresividad."
        )
        if self.moments:
            self._select_moment(0)
        self._refresh_pill()

    def _export(self):
        if not self.source or not self.moments:
            QMessageBox.information(self, "clipsitord", "Analiza primero para encontrar momentos.")
            return
        if not self._start(ExportWorker(self.source, self.moments, self.st, self.transcript)):
            return
        self.btn_export.setEnabled(False)
        self.worker.done.connect(self._export_done)

    def _export_done(self, payload: dict):
        self.btn_export.setEnabled(True)
        files = payload.get("files", [])
        self._log(f"Exportados {len(files)} clips en {payload.get('out_dir')}")
        self._refresh_clips()
        self._refresh_sessions()
        self._refresh_publish_clips()
        self._refresh_storage()
        self.progress.setValue(0)
        if files:
            self._open_output()

    def _start(self, worker: Worker) -> bool:
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "clipsitord", "Ya hay una tarea en curso.")
            return False
        self.worker = worker
        worker.progress.connect(self._on_progress)
        worker.log.connect(self._log)
        worker.failed.connect(self._on_failed)
        worker.done.connect(lambda _x: self.progress.setValue(0))
        worker.finished.connect(self._refresh_pill)
        worker.start()
        self._refresh_pill()
        return True

    def _on_progress(self, value: int, message: str):
        self.progress.setValue(max(0, min(100, value)))
        self.status_msg.setText(message)
        self.status_msg.setToolTip(message)

    def _on_failed(self, message: str):
        self.btn_analyze.setEnabled(True)
        self.btn_export.setEnabled(True)
        self.progress.setValue(0)
        self._refresh_pill()
        self._log("ERROR: " + message.splitlines()[0])
        QMessageBox.warning(self, "clipsitord", message[:1500])

    def _moment_clicked(self, item: QListWidgetItem):
        moment = item.data(Qt.UserRole)
        if moment:
            self._seek(moment["start"])

    def _select_moment(self, index: int):
        if 0 <= index < self.moment_list.count():
            self.moment_list.setCurrentRow(index)
            item = self.moment_list.item(index)
            moment = item.data(Qt.UserRole)
            if moment:
                self._seek(moment["start"])

    def _seek(self, seconds: float):
        self.timeline.set_position(seconds)
        total = self.info.get("duration", 0)
        self.time_label.setText(f"{fmt_time(seconds)} / {fmt_time(total)}")
        self._preview_at(seconds)

    def _preview_at(self, seconds: float):
        if not self.source:
            return
        try:
            self.preview.set_frame(media.frame_jpeg(self.source, seconds, 720))
        except Exception:
            pass

    def _play_source(self):
        if self.source:
            self._open_path(self.source)

    def _current_window(self) -> tuple[float, float] | None:
        item = self.moment_list.currentItem()
        if item:
            moment = item.data(Qt.UserRole)
            return float(moment["start"]), min(8.0, float(moment["duration"]))
        if self.info:
            return 0.0, min(8.0, float(self.info.get("duration") or 8.0))
        return None

    def _preview_real(self):
        if not self.source:
            QMessageBox.information(self, "clipsitord", "Carga primero un vídeo.")
            return
        window = self._current_window()
        if not window:
            return
        if self.preview_worker and self.preview_worker.isRunning():
            return
        start, duration = window
        words = []
        for segment in self.transcript.get("segments", []):
            words.extend(segment.get("words", []))
        out = Path(self.st.output_dir) / "_preview.mp4"
        worker = PreviewWorker(self.source, start, duration, str(out), self.st, words)
        self.preview_worker = worker
        worker.progress.connect(self._on_progress)
        worker.log.connect(self._log)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._refresh_pill)
        worker.done.connect(lambda p: (self.progress.setValue(0), self._open_path(str(p))))
        worker.start()
        self._refresh_pill()
        self._log(f"Renderizando vista previa ({duration:.0f} s)…")

    def _play_clip(self):
        if not self.source:
            return
        self._preview_real()

    # ============================================================ publicar
    def _copy_meta(self):
        from PySide6.QtWidgets import QApplication

        text = f"{self.ed_title.text().strip()}\n\n{self.ed_desc.toPlainText().strip()}".strip()
        QApplication.clipboard().setText(text)
        self._log("Título y descripción copiados al portapapeles")

    def _generate_ideas(self):
        title = self.ed_title.text().strip() or "este corte"
        ideas = [
            f"{title} 😳",
            f"No te pierdas esto: {title}",
            f"El momento que todos comentan · {title}",
        ]
        text = "\n".join(ideas)
        self.ed_desc.setPlainText(f"{text}\n\n#shorts #clips #viral #directo")
        self._log("Ideas de título y hashtags generadas")

    def _publish(self, target: str):
        path = self.cb_clips.currentData()
        if not path or not Path(path).exists():
            QMessageBox.information(self, "clipsitord", "Exporta primero algún clip.")
            return
        title = self.ed_title.text().strip() or Path(path).stem
        description = self.ed_desc.toPlainText().strip()
        if target == "youtube" and not (
            self.st.yt_client_id and self.st.yt_client_secret and self.st.yt_refresh_token
        ):
            QMessageBox.information(
                self, "clipsitord",
                "Faltan las credenciales de YouTube (client_id, client_secret y refresh_token).")
            return
        if target == "tiktok" and not self.st.tiktok_access_token:
            QMessageBox.information(
                self, "clipsitord", "Falta el access_token de TikTok.")
            return
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "clipsitord", "Ya hay una tarea en curso.")
            return
        for btn in self._publish_buttons:
            btn.setEnabled(False)
        if not self._start(PublishWorker(path, target, title, self.st, description)):
            self._enable_publish()
            return
        self.worker.done.connect(self._publish_done)
        self.worker.failed.connect(lambda _m: self._enable_publish())
        self._log(f"Publicando en {target}: {Path(path).name}")

    def _enable_publish(self):
        for btn in self._publish_buttons:
            btn.setEnabled(True)

    def _publish_done(self, payload: dict):
        self._enable_publish()
        self.progress.setValue(0)
        target = payload.get("target", "")
        ident = payload.get("id", "")
        if target == "youtube":
            self.yt_status.setText(f"Subido: youtu.be/{ident}" if ident else "Subida terminada")
            self._log(f"YouTube OK: https://youtu.be/{ident}" if ident else "YouTube: subida terminada")
        else:
            self.tt_status.setText(f"Enviado · publish_id {ident[:16]}" if ident else "Enviado")
            self._log(f"TikTok OK: {ident}")
        self._refresh_pill()

    # ============================================================ favoritos
    def _cleanup_orphans(self):
        try:
            stale = sessions.cleanup_orphans()
        except Exception as exc:  # noqa: BLE001
            self._log(f"No se pudieron cerrar grabadores antiguos: {exc}")
            return
        if stale:
            self._log(f"Cerrados {len(stale)} grabador(es) de la sesión anterior")

    def _load_favorites(self):
        self.favorites = sessions.load_favorites()
        self._refresh_favorites()

    def _refresh_favorites(self):
        for layout in self.fav_boxes:
            while layout.count():
                item = layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
        self.fav_rows = []
        if not self.favorites:
            for layout in self.fav_boxes:
                hint = QLabel("Añade tu primer canal.")
                hint.setObjectName("Hint")
                layout.addWidget(hint)
            return
        for fav in self.favorites:
            for layout in self.fav_boxes:
                row = FavRow(fav)
                row.toggled.connect(self._toggle_fav)
                row.removed.connect(self._remove_fav)
                row.activated.connect(lambda _u: self._go(4))
                row.set_live(self.live_state.get(fav["url"], False))
                self.fav_rows.append(row)
                layout.addWidget(row)

    def _add_favorite(self):
        url = self.ed_channel.text().strip()
        if not sessions.is_url(url):
            QMessageBox.information(self, "clipsitord", "Pega un enlace válido del canal.")
            return
        if any(f["url"].strip().lower() == url.lower() for f in self.favorites):
            self._log("Ese canal ya está en la lista")
            return
        self.favorites.append({"url": url, "name": sessions.channel_name(url), "auto": True})
        sessions.save_favorites(self.favorites)
        self.ed_channel.clear()
        self._refresh_favorites()
        self._log(f"Canal añadido: {sessions.channel_name(url)}")

    def _remove_fav(self, url: str):
        self.favorites = [f for f in self.favorites if f["url"] != url]
        sessions.save_favorites(self.favorites)
        self._refresh_favorites()
        self._log(f"Canal quitado: {url}")

    def _toggle_fav(self, url: str, value: bool):
        for fav in self.favorites:
            if fav["url"] == url:
                fav["auto"] = bool(value)
        sessions.save_favorites(self.favorites)
        for row in self.fav_rows:
            if row.url == url and row.check.isChecked() != bool(value):
                row.check.blockSignals(True)
                row.check.setChecked(bool(value))
                row.check.blockSignals(False)

    def _toggle_watch(self):
        if self.session_worker and self.session_worker.isRunning():
            self.session_status.setText("Deteniendo vigilancia y cerrando grabaciones…")
            self.btn_watch.setEnabled(False)
            self.session_worker.cancel()
            if not self.session_worker.wait(20000):
                self._log("La vigilancia sigue cerrando en segundo plano")
            else:
                self.session_worker = None
            self.btn_watch.setEnabled(True)
            self.btn_watch.setText("Vigilar canales")
            self.session_status.setText("Sin vigilancia activa")
            self._log("Vigilancia detenida")
            self._refresh_pill()
            return

        active = [f for f in self.favorites if f.get("auto", True)]
        if not active:
            QMessageBox.information(self, "clipsitord", "Añade al menos un canal.")
            return

        worker = SessionWorker(self.favorites, self.st)
        worker.event.connect(self._session_event)
        worker.log.connect(self._log)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._refresh_pill)
        self.session_worker = worker
        self.btn_watch.setText("Detener vigilancia")
        self._log(f"Vigilando {len(active)} canal(es) cada {self.st.watch_interval} s")
        worker.start()
        self._refresh_pill()

    def _session_event(self, kind: str, data):
        if kind == "status":
            self.session_status.setText(str(data))
        elif kind == "log":
            self._log(str(data))
        elif kind == "started":
            self.recordings[data["url"]] = {
                "name": data.get("name", ""), "url": data["url"],
                "path": data.get("path", ""), "elapsed": 0.0, "size_mb": 0.0,
            }
            self.live_state[data["url"]] = True
            self._refresh_rec_box()
            self._refresh_favorites()
            self._log(f"Grabando {data.get('name')}: {Path(data.get('path', '')).name}")
        elif kind == "progress":
            self.recordings[data["url"]] = data
            self._refresh_rec_box()
            self.session_status.setText(
                f"{data['name']}: {fmt_time(data.get('elapsed', 0))} · "
                f"{float(data.get('size_mb', 0)):.1f} MB"
            )
        elif kind == "finished":
            self.recordings.pop(data["url"], None)
            self.live_state[data["url"]] = False
            self._refresh_rec_box()
            self._refresh_favorites()
            self._refresh_recent_recordings()
            self._log(f"Directo cerrado: {Path(data.get('path', '')).name}")
            if self.st.auto_clip:
                self._auto_clip(data["path"], data.get("name", ""))
        self._refresh_pill()

    def _auto_clip(self, path: str, label: str):
        if not path or not Path(path).exists():
            self._log("La grabación ya no existe")
            return
        worker = AutoClipWorker(path, self.st, label)
        worker.progress.connect(self._on_progress)
        worker.log.connect(self._log)
        worker.done.connect(self._auto_clip_done)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._refresh_pill)
        self.auto_workers = [w for w in self.auto_workers if w.isRunning()] + [worker]
        worker.start()
        self._refresh_pill()

    def _auto_clip_done(self, payload: dict):
        files = payload.get("files", [])
        folder = payload.get("out_dir", "")
        self._log(f"Auto-corte listo: {len(files)} clips en {folder}")
        self.session_status.setText(f"Auto-corte: {len(files)} clips generados")
        self._refresh_clips()
        self._refresh_sessions()
        self._refresh_publish_clips()
        self._refresh_recent_recordings()

    def _cut_now(self):
        if not self.recordings:
            QMessageBox.information(
                self, "clipsitord",
                "No hay ningún directo grabándose. Inicia la vigilancia o espera a que "
                "un canal esté en directo.")
            return
        data = next(iter(self.recordings.values()))
        self._log(f"Cortando lo grabado hasta ahora de {data.get('name', '')}…")
        self._auto_clip(data.get("path", ""), data.get("name", ""))

    def _open_recordings(self):
        folder = sessions._record_dir(self.st)
        folder.mkdir(parents=True, exist_ok=True)
        self._open_path(str(folder))

    # ============================================================ sistema
    def _pick_logo(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Elegir logo", str(Path.home()), "Imagen (*.png *.webp *.jpg *.jpeg)")
        if path:
            self.btn_logo.setText(Path(path).name)
            self._set("brand_logo", path)

    def _clear_logo(self):
        self.btn_logo.setText("Elegir logo…")
        self._set("brand_logo", "")

    def _pick_output(self):
        path = QFileDialog.getExistingDirectory(self, "Carpeta de salida", self.st.output_dir)
        if path:
            self._set("output_dir", path)
            Path(self.st.output_dir).mkdir(parents=True, exist_ok=True)
            self._refresh_storage()
            self._refresh_clips()
            self._refresh_sessions()
            self._refresh_publish_clips()
            self._log(f"Carpeta de salida: {path}")

    def _open_output(self):
        Path(self.st.output_dir).mkdir(parents=True, exist_ok=True)
        self._open_path(self.st.output_dir)

    def _open_path(self, path: str):
        target = Path(path)
        if not target.exists():
            self._log(f"No existe: {path}")
            return
        try:
            os.startfile(str(target))  # noqa: S606
        except Exception as exc:  # noqa: BLE001
            self._log(f"No se pudo abrir: {exc}")

    def _reveal_file(self, path: str):
        target = Path(path)
        if not target.exists():
            return
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", str(target)])
            else:
                os.startfile(str(target.parent))  # noqa: S606
        except Exception:
            self._open_path(str(target.parent))

    def closeEvent(self, event):
        running = [
            worker
            for worker in [self.worker, self.session_worker, self.preview_worker, *self.auto_workers]
            if worker is not None and worker.isRunning()
        ]
        if running:
            for worker in running:
                worker.cancel()
            if not all(worker.wait(1200) for worker in running):
                if not self._closing:
                    self._closing = True
                    self._log("Cerrando: esperando a que terminen las tareas en curso…")
                event.ignore()
                QTimer.singleShot(400, self.close)
                return
        self._flush_settings()
        if self.log_dialog is not None:
            self.log_dialog.close()
        super().closeEvent(event)
