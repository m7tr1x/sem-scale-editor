"""Окно SEM Scale Editor."""

from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys

from PIL import Image
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGraphicsScene, QGraphicsView,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from batch import ExportResult, export_files, find_tiffs
from processing import Correction, ReviewRequired, Scale, load_tiff, prepare_image


STYLE = """
QMainWindow, QWidget#window { background: #eef2f5; color: #182935; }
QFrame#card { background: white; border: 1px solid #d9e2e8; border-radius: 10px; }
QLabel { color: #182935; }
QLabel#title { font-size: 25px; font-weight: 700; }
QLabel#section { font-size: 14px; font-weight: 650; }
QLabel#muted { color: #526776; }
QLabel#notice { color: #81501c; }
QPushButton { background: white; color: #203441; border: 1px solid #c9d5dd;
              border-radius: 6px; min-height: 30px; padding: 2px 11px; }
QPushButton:hover { background: #f0f7f6; border-color: #669590; }
QPushButton:focus { border-color: #23736a; }
QPushButton#primary { background: #1b6d63; color: white; border-color: #1b6d63; }
QPushButton#primary:hover { background: #16594f; }
QPushButton:disabled, QPushButton#primary:disabled {
    background: #edf1f3; color: #657681; border-color: #dbe3e8; }
QTreeWidget, QPlainTextEdit, QLineEdit, QSpinBox, QComboBox {
    background: white; color: #182935; border: 1px solid #d9e2e8; border-radius: 5px; }
QTreeWidget { alternate-background-color: #f4f7f9; }
QTreeWidget::item { min-height: 26px; padding: 0 4px; }
QTreeWidget::item:selected { background: #d5ebe8; color: #163e3a; }
QHeaderView::section { background: #eef3f6; color: #405564; border: 0; padding: 5px; }
QLineEdit, QSpinBox, QComboBox { min-height: 30px; padding-left: 7px; }
QProgressBar { background: #eaf0f3; border: 0; border-radius: 4px; max-height: 7px; }
QProgressBar::chunk { background: #258578; border-radius: 4px; }
QGraphicsView { background: #17222e; border: 0; border-radius: 5px; }
QSplitter::handle { background: transparent; }
QStatusBar { color: #405564; }
"""


def label(text="", style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    return widget


def card():
    widget = QFrame()
    widget.setObjectName("card")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(14, 12, 14, 12)
    return widget, layout


class Preview(QGraphicsView):
    point_picked = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(QColor("#17222e"))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setMinimumSize(160, 210)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.auto_fit = True
        self.picking = False

    def show_image(self, image, canvas_height=None):
        self.scene().clear()
        if image is None:
            self.setSceneRect(0, 0, 0, 0)
            return
        pixels = image.convert("RGB").tobytes()
        preview = QImage(pixels, image.width, image.height, image.width * 3, QImage.Format.Format_RGB888)
        self.scene().addPixmap(QPixmap.fromImage(preview))
        self.setSceneRect(0, 0, image.width, canvas_height or image.height)
        self.fit()

    def fit(self):
        self.auto_fit = True
        if not self.sceneRect().isEmpty():
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit:
            self.fit()

    def wheelEvent(self, event):
        if self.sceneRect().isEmpty() or not event.angleDelta().y():
            return
        current = self.transform().m11()
        factor = 1.25 if event.angleDelta().y() > 0 else 0.8
        if 0.1 <= current * factor <= 8:
            self.auto_fit = False
            self.scale(factor, factor)
        event.accept()

    def set_picking(self, enabled):
        self.picking = enabled
        mode = QGraphicsView.DragMode.NoDrag if enabled else QGraphicsView.DragMode.ScrollHandDrag
        self.setDragMode(mode)
        if enabled:
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.viewport().unsetCursor()

    def focus_on_original_ruler(self):
        self.auto_fit = False
        self.resetTransform()
        self.centerOn(191, self.sceneRect().height())

    def mousePressEvent(self, event):
        if self.picking and event.button() == Qt.MouseButton.LeftButton:
            point = self.mapToScene(event.position().toPoint())
            if self.sceneRect().contains(point):
                self.point_picked.emit(int(point.x()), int(point.y()))
            event.accept()
            return
        super().mousePressEvent(event)


class ExportThread(QThread):
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(self, files, source_root, destination, corrections, parent):
        super().__init__(parent)
        self.files = files
        self.source_root = source_root
        self.destination = destination
        self.corrections = corrections

    def run(self):
        try:
            for result in export_files(self.files, self.source_root, self.destination, self.corrections):
                self.result_ready.emit(result)
        except Exception as error:
            self.failed.emit(str(error))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SEM Scale Editor")
        self.resize(1240, 790)
        self.setMinimumSize(920, 640)

        self.source_root = None
        self.destination = None
        self.current = None
        self.image = None
        self.report = None
        self.ready = False
        self.worker = None
        self.pick = None
        self.first_x = None
        self.items = {}
        self.corrections = {}
        self.totals = Counter()
        self.folder_mode = False

        content = QWidget()
        content.setObjectName("window")
        self.setCentralWidget(content)
        root = QVBoxLayout(content)
        root.setContentsMargins(20, 14, 20, 10)
        root.setSpacing(12)
        toolbar = QHBoxLayout()
        toolbar.addWidget(label("SEM Scale Editor", "title"))
        toolbar.addStretch()
        self.open_file_button = QPushButton("Открыть TIFF")
        self.open_file_button.clicked.connect(self.open_file)
        self.open_folder_button = QPushButton("Открыть папку")
        self.open_folder_button.clicked.connect(self.open_folder)
        self.destination_button = QPushButton("Папка сохранения")
        self.destination_button.clicked.connect(self.choose_destination)
        for button in (self.open_file_button, self.open_folder_button, self.destination_button):
            toolbar.addWidget(button)
        root.addLayout(toolbar)

        split = QSplitter()
        split.setChildrenCollapsible(False)
        root.addWidget(split, 1)
        sidebar, sidebar_layout = card()
        self.files_heading = label("Снимки", "section")
        sidebar_layout.addWidget(self.files_heading)
        self.files = QTreeWidget()
        self.files.setHeaderLabels(["Файл", "Статус"])
        self.files.setRootIsDecorated(False)
        self.files.setAlternatingRowColors(True)
        self.files.setMinimumWidth(242)
        self.files.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.files.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.files.currentItemChanged.connect(self.select_file)
        sidebar_layout.addWidget(self.files, 1)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        sidebar_layout.addWidget(self.progress)
        self.summary = label("Выберите TIFF или папку", "muted")
        self.summary.setWordWrap(True)
        sidebar_layout.addWidget(self.summary)
        sidebar_layout.addSpacing(5)
        sidebar_layout.addWidget(label("Журнал", "section"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Здесь появятся ошибки и пропуски.")
        self.log.setMaximumHeight(125)
        sidebar_layout.addWidget(self.log)
        split.addWidget(sidebar)

        workspace, work_layout = card()
        self.work_layout = work_layout
        self.file_heading = label("Предпросмотр", "section")
        self.file_heading.setWordWrap(True)
        work_layout.addWidget(self.file_heading)
        self.destination_label = label("Папка сохранения не выбрана", "muted")
        self.destination_label.setWordWrap(True)
        work_layout.addWidget(self.destination_label)

        views = QHBoxLayout()
        self.before = Preview()
        self.after = Preview()
        self.before.point_picked.connect(self.on_point_picked)
        for title, preview in (("До", self.before), ("После", self.after)):
            pane = QWidget()
            column = QVBoxLayout(pane)
            column.setContentsMargins(0, 0, 0, 0)
            header = QHBoxLayout()
            header.addWidget(label(title, "section"))
            header.addStretch()
            fit = QPushButton("Вписать")
            fit.clicked.connect(preview.fit)
            header.addWidget(fit)
            column.addLayout(header)
            column.addWidget(preview, 1)
            views.addWidget(pane, 1)
            if preview is self.after:
                self.after_pane = pane
        work_layout.addLayout(views, 1)

        self.measurements = label("Исходная и новая линейки появятся после открытия TIFF.", "muted")
        self.measurements.setWordWrap(True)
        self.notice = label("", "notice")
        self.notice.setWordWrap(True)
        self.notice.hide()
        work_layout.addWidget(self.measurements)
        work_layout.addWidget(self.notice)

        self.manual_panel = self.build_manual_panel()
        work_layout.addWidget(self.manual_panel)
        self.manual_panel.hide()
        actions = QHBoxLayout()
        self.manual_button = QPushButton("Ручная коррекция")
        self.manual_button.clicked.connect(self.toggle_manual)
        self.save_button = QPushButton("Сохранить снимок")
        self.save_button.clicked.connect(lambda: self.start_export(False))
        self.batch_button = QPushButton("Обработать папку")
        self.batch_button.setObjectName("primary")
        self.batch_button.clicked.connect(lambda: self.start_export(True))
        actions.addWidget(self.manual_button)
        actions.addStretch()
        actions.addWidget(self.save_button)
        actions.addWidget(self.batch_button)
        work_layout.addLayout(actions)

        split.addWidget(workspace)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([310, 880])
        self.statusBar().showMessage("Колесо мыши изменяет масштаб предпросмотра.")
        self.update_buttons()

    def build_manual_panel(self):
        panel = QWidget()
        fields = QHBoxLayout(panel)
        fields.setContentsMargins(0, 0, 0, 3)
        self.value_field = QLineEdit()
        self.value_field.setMaxLength(18)
        self.value_field.setPlaceholderText("Например, 100")
        self.unit_field = QComboBox()
        self.unit_field.addItems(["нм", "мкм", "мм"])
        self.pixels_field = QSpinBox()
        self.pixels_field.setSpecialValueText("—")
        self.crop_field = QSpinBox()
        self.crop_field.setSpecialValueText("—")
        self.crop_field.setToolTip("Число строк, оставляемых сверху.")
        for title, field in (
            ("Значение", self.value_field), ("Единица", self.unit_field),
            ("Длина, px", self.pixels_field), ("Обрезка, px", self.crop_field),
        ):
            column = QVBoxLayout()
            heading = label(title, "muted")
            heading.setBuddy(field)
            column.addWidget(heading)
            column.addWidget(field)
            fields.addLayout(column, 1)
        picks = QVBoxLayout()
        points = QPushButton("Два штриха")
        points.setToolTip("Указать центры крайних штрихов на исходнике.")
        points.clicked.connect(lambda: self.start_picking("length"))
        crop = QPushButton("Линия обрезки")
        crop.setToolTip("Указать первую строку, которая будет удалена.")
        crop.clicked.connect(lambda: self.start_picking("crop"))
        picks.addWidget(points)
        picks.addWidget(crop)
        fields.addLayout(picks)
        confirm = QVBoxLayout()
        apply = QPushButton("Применить")
        apply.clicked.connect(self.apply_correction)
        reset = QPushButton("Вернуть авто")
        reset.clicked.connect(self.reset_correction)
        confirm.addWidget(apply)
        confirm.addWidget(reset)
        fields.addLayout(confirm)
        return panel

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть TIFF", str(self.source_root or ""),
            "TIFF (*.tif *.tiff *.TIF *.TIFF);;Все файлы (*)",
        )
        if path:
            file = Path(path)
            self.set_files([file], file.parent, False)

    def open_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Открыть папку", str(self.source_root or ""))
        if path:
            folder = Path(path)
            try:
                files = find_tiffs(folder)
            except OSError as error:
                QMessageBox.warning(self, "Не удалось открыть папку", str(error))
                return
            if files:
                self.set_files(files, folder, True)
            else:
                QMessageBox.information(self, "Снимки не найдены", "В папке и подпапках нет файлов TIFF.")

    def set_files(self, files, source_root, folder_mode):
        self.cancel_pick()
        self.source_root = source_root
        self.folder_mode = folder_mode
        self.corrections.clear()
        self.files.blockSignals(True)
        self.files.clear()
        self.items.clear()
        for path in files:
            name = str(path.relative_to(source_root))
            item = QTreeWidgetItem([name, "В очереди"])
            item.setToolTip(0, str(path))
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            self.items[path] = item
            self.files.addTopLevelItem(item)
        self.files.blockSignals(False)
        self.files_heading.setText(f"Снимки  ·  {len(files)}")
        self.progress.setRange(0, len(files))
        self.progress.setValue(0)
        self.summary.setText("Выберите папку сохранения." if self.destination is None else "Готово к проверке.")
        self.log.clear()
        self.files.setCurrentItem(self.files.topLevelItem(0))

    def choose_destination(self):
        path = QFileDialog.getExistingDirectory(
            self, "Папка сохранения", str(self.destination or self.source_root or ""),
        )
        if path:
            self.set_destination(Path(path))

    def set_destination(self, path):
        if self.destination != path:
            self.destination = path
            self.destination_label.setText(f"Сохранение: {path}")
            for item in self.items.values():
                item.setText(1, "В очереди")
            self.progress.setValue(0)
            self.summary.setText("Папка сохранения выбрана.")
            self.refresh_preview()

    def select_file(self, item, previous=None):
        if item is None:
            return
        self.cancel_pick()
        self.current = item.data(0, Qt.ItemDataRole.UserRole)
        self.file_heading.setText(item.text(0))
        self.image = self.report = None
        try:
            self.image, self.report = load_tiff(self.current)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            self.before.show_image(None)
            self.after.show_image(None)
            self.ready = False
            self.measurements.clear()
            self.show_notice(str(error))
            item.setText(1, "Ошибка")
            self.log.appendPlainText(f"{item.text(0)} — {error}")
            self.manual_panel.hide()
            self.update_buttons()
            return
        self.before.show_image(self.image)
        self.fill_fields()
        self.refresh_preview()

    def refresh_preview(self):
        if self.report is None:
            self.update_buttons()
            return
        correction = self.corrections.get(self.current)
        original = correction.scale if correction else self.report.original_scale
        if original is not None:
            description = f"Исходная: {original.label} · {original.pixels} px"
        elif self.report.label is not None:
            value, unit = self.report.label
            description = f"Подпись: {value} {unit} · длина требует проверки"
        else:
            length = self.report.bar_pixels
            description = f"Измеренная длина: {length} px" if length else "Исходная линейка требует проверки"
        try:
            output, scale = prepare_image(self.image, self.report, correction)
        except (ValueError, OSError) as error:
            self.after.show_image(None)
            self.ready = False
            self.show_notice(str(error))
            status = "Проверить" if isinstance(error, ReviewRequired) else "Ошибка"
            self.items[self.current].setText(1, status)
        else:
            if correction:
                source = "ручная коррекция"
            elif self.report.metadata_nm_per_px is not None:
                size = format(self.report.metadata_nm_per_px, "f").replace(".", ",")
                source = f"ZEISS · {size} нм/px"
            else:
                source = "подпись и штрихи"
            description += f"     Новая: {scale.label} · {scale.pixels} px     {output.width} × {output.height}"
            description += f"\nКалибровка: {source}"
            self.after.show_image(output, self.image.height)
            self.ready = True
            self.show_notice("")
            item = self.items[self.current]
            if item.text(1) not in ("Сохранён", "Уже есть"):
                item.setText(1, "Готов")
        self.measurements.setText(description)
        self.update_buttons()

    def show_notice(self, message):
        self.notice.setText(message)
        self.notice.setVisible(bool(message))

    def toggle_manual(self):
        self.cancel_pick()
        self.manual_panel.setVisible(self.manual_panel.isHidden())

    def fill_fields(self):
        correction = self.corrections.get(self.current)
        label_parts = self.report.label
        pixels = self.report.bar_pixels
        crop_y = self.report.crop_y
        if correction:
            label_parts = (format(correction.scale.value, "f"), correction.scale.unit)
            pixels = correction.scale.pixels
            crop_y = correction.crop_y
        value, unit = label_parts or ("", "мкм")
        self.value_field.setText(str(value).replace(".", ","))
        self.unit_field.setCurrentText(unit)
        self.pixels_field.setRange(0, self.image.width)
        self.pixels_field.setValue(pixels or 0)
        self.crop_field.setRange(0, self.image.height)
        self.crop_field.setValue(crop_y or 0)

    def start_picking(self, mode):
        self.pick = mode
        self.first_x = None
        self.after_pane.hide()
        self.work_layout.activate()
        self.before.focus_on_original_ruler()
        self.before.set_picking(True)
        instruction = "Укажите левый штрих." if mode == "length" else "Укажите первую удаляемую строку."
        self.statusBar().showMessage(instruction)

    def on_point_picked(self, x, y):
        if self.pick == "length" and self.first_x is None:
            self.first_x = x
            self.statusBar().showMessage("Укажите правый штрих.")
            return
        if self.pick == "length":
            self.pixels_field.setValue(abs(x - self.first_x))
        elif self.pick == "crop":
            self.crop_field.setValue(y)
        self.cancel_pick()
        self.statusBar().showMessage("Проверьте поля и нажмите «Применить».")

    def cancel_pick(self):
        if self.pick is not None:
            self.statusBar().clearMessage()
            self.after_pane.show()
            self.before.fit()
        self.pick = self.first_x = None
        self.before.set_picking(False)

    def apply_correction(self):
        self.cancel_pick()
        try:
            text = self.value_field.text().strip().replace(",", ".")
            if not text or any(letter not in "0123456789." for letter in text):
                raise InvalidOperation
            scale = Scale(Decimal(text), self.unit_field.currentText(), self.pixels_field.value())
            correction = Correction(scale, self.crop_field.value())
            prepare_image(self.image, self.report, correction)
        except InvalidOperation:
            self.show_notice("Введите число в поле «Значение».")
            return
        except (ValueError, OSError) as error:
            self.show_notice(str(error))
            return
        self.corrections[self.current] = correction
        self.items[self.current].setText(1, "Готов")
        self.before.fit()
        self.refresh_preview()

    def reset_correction(self):
        self.cancel_pick()
        self.corrections.pop(self.current, None)
        self.items[self.current].setText(1, "В очереди")
        self.fill_fields()
        self.before.fit()
        self.refresh_preview()

    def start_export(self, batch):
        if self.worker is not None or self.destination is None:
            return
        files = list(self.items) if batch else [self.current]
        self.cancel_pick()
        self.totals.clear()
        self.progress.setRange(0, len(files))
        self.progress.setValue(0)
        self.summary.setText(f"Обработано 0 из {len(files)}")
        self.worker = ExportThread(
            files, self.source_root, self.destination, dict(self.corrections), self,
        )
        self.worker.result_ready.connect(self.show_result)
        self.worker.failed.connect(self.show_export_error)
        self.worker.finished.connect(self.finish_export)
        self.update_buttons()
        self.worker.start()

    def show_result(self, result: ExportResult):
        statuses = {"saved": "Сохранён", "review": "Проверить", "skipped": "Уже есть", "error": "Ошибка"}
        item = self.items[result.source]
        item.setText(1, statuses[result.status])
        self.totals[result.status] += 1
        self.progress.setValue(sum(self.totals.values()))
        self.summary.setText(f"Обработано {self.progress.value()} из {self.progress.maximum()}")
        if result.message:
            self.log.appendPlainText(f"{item.text(0)} — {result.message}")

    def show_export_error(self, message):
        self.totals["error"] += 1
        self.log.appendPlainText(message)

    def finish_export(self):
        self.summary.setText(
            f"Сохранено: {self.totals['saved']} · Проверить: {self.totals['review']}\n"
            f"Пропущено: {self.totals['skipped']} · Ошибки: {self.totals['error']}"
        )
        self.worker.deleteLater()
        self.worker = None
        self.update_buttons()

    def update_buttons(self):
        idle = self.worker is None
        for widget in (self.open_file_button, self.open_folder_button, self.destination_button, self.files):
            widget.setEnabled(idle)
        self.manual_button.setEnabled(idle and self.report is not None)
        self.manual_panel.setEnabled(idle and self.report is not None)
        can_save = idle and self.destination is not None
        self.save_button.setEnabled(can_save and self.ready)
        self.batch_button.setEnabled(can_save and self.folder_mode and bool(self.items))

    def closeEvent(self, event):
        if self.worker is not None:
            self.statusBar().showMessage("Дождитесь окончания сохранения.")
            event.ignore()
        else:
            super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
