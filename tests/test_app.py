import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
from PySide6.QtCore import QEventLoop, QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import MainWindow, STYLE


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def test_manual_pixel_selection_and_export(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "снимок.tif"
            Image.new("L", (1024, 768), 185).save(source)
            window = MainWindow()
            self.addCleanup(window.close)
            window.resize(920, 640)
            window.show()
            window.set_files([source], root, False)
            window.set_destination(root / "результат")
            self.assertFalse(window.save_button.isEnabled())
            window.manual_button.click()

            def pick(x, y):
                point = window.before.mapFromScene(QPointF(x, y))
                self.assertTrue(window.before.viewport().rect().contains(point))
                QTest.mouseClick(window.before.viewport(), Qt.MouseButton.LeftButton, pos=point)

            window.start_picking("length")
            pick(23, 736)
            pick(363, 736)
            self.assertEqual(window.pixels_field.value(), 340)
            window.start_picking("crop")
            pick(140, 691)
            self.assertEqual(window.crop_field.value(), 691)

            window.value_field.setText("100")
            window.apply_correction()
            self.assertTrue(window.save_button.isEnabled())
            window.save_button.click()

            loop = QEventLoop()
            worker = window.worker
            worker.finished.connect(loop.quit)
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            timeout.start(10000)
            loop.exec()
            timeout.stop()
            if window.worker is not None:
                worker.wait()
                self.app.processEvents()
                self.fail("Экспорт не завершился за 10 секунд.")

            jpeg_path = root / "результат" / "снимок.jpg"
            self.assertEqual(window.totals["saved"], 1)
            with Image.open(jpeg_path) as jpeg:
                self.assertEqual(jpeg.size, (1024, 691))
                self.assertEqual(jpeg.info["dpi"], (300, 300))


if __name__ == "__main__":
    unittest.main()
