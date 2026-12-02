from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from batch import export_files, find_tiffs
from processing import Correction, Scale


class BatchTests(unittest.TestCase):
    def test_recursive_export_preserves_names_and_handles_review(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "исходные"
            nested = source / "01" / "центр"
            nested.mkdir(parents=True)
            confirmed = nested / "снимок.TIFF"
            review = source / "review.tif"
            corrupt = source / "broken.tif"
            Image.new("L", (1024, 768), 128).save(confirmed)
            Image.new("L", (1024, 768), 128).save(review)
            corrupt.write_bytes(b"broken")
            (source / "ignore.txt").touch()

            files = find_tiffs(source)
            self.assertEqual(set(files), {confirmed, review, corrupt})
            correction = Correction(Scale(Decimal(100), "нм", 300), 691)
            output = root / "готовые"
            results = list(export_files(files, source, output, {confirmed: correction}))
            self.assertEqual(
                {item.source: item.status for item in results},
                {confirmed: "saved", review: "review", corrupt: "error"},
            )
            exported = output / "01" / "центр" / "снимок.jpg"
            with Image.open(exported) as image:
                self.assertEqual(image.size, (1024, 691))
                self.assertEqual(image.info["dpi"], (300, 300))
            self.assertEqual(list(output.rglob("*.jpg")), [exported])
            again, = export_files([confirmed], source, output, {confirmed: correction})
            self.assertEqual(again.status, "skipped")

            blocked_output = root / "занятый путь"
            blocked_output.mkdir()
            existing_file = blocked_output / "01"
            existing_file.write_bytes(b"existing file")
            blocked, = export_files([confirmed], source, blocked_output, {confirmed: correction})
            self.assertEqual(blocked.status, "error")
            self.assertEqual(existing_file.read_bytes(), b"existing file")

    def test_duplicate_stems_do_not_share_output(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sources = [root / "image.tiff", root / "image.tif"]
            results = list(export_files(sources, root, root / "out", {}))
            self.assertEqual([item.status for item in results], ["error", "error"])
            self.assertFalse((root / "out").exists())


if __name__ == "__main__":
    unittest.main()
