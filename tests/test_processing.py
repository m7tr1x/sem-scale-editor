from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageChops, ImageDraw

from processing import (
    Scale, analyze, calculate_scale, export_font, find_bar_pixels, find_crop, load_tiff,
    read_pixel_size, render, save_jpeg,
)


def sample_image():
    image = Image.new("L", (1024, 768), 128)
    draw = ImageDraw.Draw(image)
    draw.rectangle((2, 691, 1022, 766), outline=0, fill=255)
    draw.rectangle((22, 735, 364, 737), fill=0)
    for x in (22, 362):
        draw.rectangle((x, 722, x + 2, 750), fill=0)
    return image


class ProcessingTests(unittest.TestCase):
    def test_example_ratio(self):
        scale = calculate_scale(Scale(Decimal(100), "мкм", 300))
        self.assertEqual(scale, Scale(Decimal(50), "мкм", 150))

    def test_short_scales_with_all_units(self):
        for unit in ("нм", "мкм", "мм"):
            for pixels in (68, 150):
                with self.subTest(unit=unit, pixels=pixels):
                    original = Scale(Decimal("1.2"), unit, pixels)
                    self.assertEqual(calculate_scale(original, Decimal("0.01")), original)

    def test_unit_changes_for_submicrometer_scale(self):
        scale = calculate_scale(Scale(Decimal(1), "мкм", 4000))
        self.assertEqual(scale, Scale(Decimal(25), "нм", 100))

    def test_matching_zeiss_fields_and_decimal_comma(self):
        metadata = (
            "AP_IMAGE_PIXEL_SIZE\r\nImage Pixel Size = 1,5 µm\r\n"
            "AP_PIXEL_SIZE\r\nPixel Size = 1500 nm\r\n"
            "AP_WIDTH\r\nWidth = 1.536 mm\r\n"
        )
        self.assertEqual(read_pixel_size(metadata, 1024), Decimal(1500))

    def test_invalid_or_conflicting_zeiss_fields(self):
        for metadata in (
            "AP_IMAGE_PIXEL_SIZE\nImage Pixel Size = 400 pA",
            "AP_IMAGE_PIXEL_SIZE\nImage Pixel Size = 0 nm",
            "AP_IMAGE_PIXEL_SIZE\nImage Pixel Size = 3 nm\nAP_WIDTH\nWidth = 2 mm",
            "DP_PIXEL_SIZE\nPix Size state = uncalibrated",
            "AP_PIXEL_SIZE\nPixel Size = 3 nm\nAP_PIXEL_SIZE\nPixel Size = 3 nm",
        ):
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                read_pixel_size(metadata, 1024)

    def test_extracts_crop_and_bar_without_guessing_the_label(self):
        image = sample_image()
        self.assertEqual(find_crop(image), 691)
        self.assertEqual(find_bar_pixels(image.crop((0, 691, 1024, 768))), 340)
        report = analyze(image, None)
        self.assertIsNone(report.original_scale)
        self.assertTrue(report.issues)

    def test_crop_requires_an_unambiguous_border(self):
        image = sample_image()
        draw = ImageDraw.Draw(image)
        draw.line((2, 697, 1022, 697), fill=0)
        self.assertIsNone(find_crop(image))
        self.assertIsNone(find_crop(Image.new("L", (1024, 768), 185)))

    def test_rejects_ruler_without_both_ticks(self):
        image = sample_image()
        ImageDraw.Draw(image).rectangle((362, 722, 364, 750), fill=255)
        self.assertIsNone(find_bar_pixels(image.crop((0, 691, 1024, 768))))

    def test_render_and_export(self):
        source = sample_image()
        scale = Scale(Decimal(50), "мкм", 150)
        result = render(source, 691, scale)
        self.assertEqual(result.size, (1024, 691))
        left, top, right, bottom = ImageChops.difference(
            source.crop((0, 0, 1024, 691)), result,
        ).getbbox()
        self.assertEqual((right, bottom), (1012, 679))
        self.assertGreater(left, 800)
        self.assertGreater(top, 600)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "подпапка" / "снимок.jpg"
            save_jpeg(result, path)
            self.assert_jpeg(path, left, right, 150)
            existing = path.read_bytes()
            with self.assertRaises(FileExistsError):
                save_jpeg(source, path)
            self.assertEqual(path.read_bytes(), existing)

    def test_export_font_supports_cyrillic(self):
        font = export_font()
        missing_glyph = bytes(font.getmask("\uffff"))
        for letter in "нмк":
            self.assertNotEqual(bytes(font.getmask(letter)), missing_glyph)

    def test_render_rejects_line_over_limit(self):
        with self.assertRaises(ValueError):
            render(sample_image(), 691, Scale(Decimal(1), "мм", 151))

    def assert_jpeg(self, path, left, right, pixels):
        with Image.open(path) as jpeg:
            self.assertEqual(jpeg.format, "JPEG")
            self.assertEqual(jpeg.info["dpi"], (300, 300))
            self.assertEqual(jpeg.size, (1024, 691))
            self.assertTrue(all(value == 1 for value in jpeg.quantization[0]))
            row = jpeg.convert("L").crop((left, 665, right, 666)).tobytes()
            self.assertEqual(row.count(0), pixels)
            self.assertIn(bytes(pixels), row)


BROWN = Path(__file__).resolve().parents[1] / "BROWN"

# Значения сверены с исходными подписями и расстояниями между штрихами.
EXPECTED = {Decimal(pixel_size): values for pixel_size, values in {
    "11.77": (1, "мкм", 85, 1, 85),
    "29.41": (10, "мкм", 340, 4, 136),
    "117.7": (10, "мкм", 85, 10, 85),
    "294.1": (100, "мкм", 340, 40, 136),
    "1471": (100, "мкм", 68, 100, 68),
    "4085": (1, "мм", 245, "0.5", 122),
    "4744": (1, "мм", 211, "0.5", 105),
    "4986": (1, "мм", 201, "0.5", 100),
    "5253": (1, "мм", 190, "0.5", 95),
    "5447": (1, "мм", 184, "0.5", 92),
}.items()}


@unittest.skipUnless(BROWN.is_dir(), "Локальная папка BROWN отсутствует.")
class BrownTests(unittest.TestCase):
    def test_each_real_tiff_and_exported_jpeg(self):
        paths = sorted(BROWN.rglob("*.tif"))
        self.assertEqual(len(paths), 127)
        counts = Counter()
        with TemporaryDirectory() as folder:
            for path in paths:
                with self.subTest(file=path.relative_to(BROWN)):
                    original_hash = sha256(path.read_bytes()).digest()
                    image, report = load_tiff(path)
                    self.assertEqual(image.size, (1024, 768))
                    self.assertEqual(report.issues, ())
                    self.assertEqual(report.crop_y, 691)
                    value, unit, old_px, new_value, new_px = EXPECTED[report.metadata_nm_per_px]
                    self.assertEqual(report.original_scale, Scale(Decimal(value), unit, old_px))
                    scale = calculate_scale(report.original_scale, report.metadata_nm_per_px)
                    self.assertEqual(scale, Scale(Decimal(new_value), unit, new_px))
                    if old_px > 150:
                        self.assertLessEqual(
                            abs(scale.nanometers / report.metadata_nm_per_px - scale.pixels),
                            Decimal("0.5"),
                        )
                    counts["short" if old_px <= 150 else "long"] += 1
                    rendered = render(image, report.crop_y, scale)
                    bounds = ImageChops.difference(
                        image.crop((0, 0, 1024, 691)), rendered,
                    ).getbbox()
                    self.assertEqual(bounds[2:], (1012, 679))
                    self.assertGreater(bounds[0], 800)
                    self.assertGreater(bounds[1], 600)
                    destination = Path(folder) / path.relative_to(BROWN).with_suffix(".jpg")
                    save_jpeg(rendered, destination)
                    ProcessingTests.assert_jpeg(self, destination, bounds[0], bounds[2], new_px)
                    self.assertEqual(sha256(path.read_bytes()).digest(), original_hash)
            self.assertEqual(len(list(Path(folder).rglob("*.jpg"))), 127)
        self.assertEqual(counts, {"short": 57, "long": 70})

    def test_visual_fallback_and_conflicting_metadata(self):
        path = BROWN / "10" / "x1k_center.tif"
        image, original = load_tiff(path)
        without_metadata = analyze(image, None)
        self.assertEqual(without_metadata.issues, ())
        self.assertIsNone(without_metadata.metadata_nm_per_px)
        self.assertEqual(without_metadata.original_scale, original.original_scale)
        conflict = analyze(image, "AP_PIXEL_SIZE\nPixel Size = 29.41 nm")
        self.assertTrue(conflict.issues)


if __name__ == "__main__":
    unittest.main()
