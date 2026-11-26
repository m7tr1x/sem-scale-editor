"""Распознавание, проверка и отрисовка масштабной линейки SEM."""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from functools import cache
from hashlib import sha256
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont, ImageOps


MAX_BAR_PIXELS = 150
JPEG_DPI = (300, 300)
NM_PER_UNIT = {"нм": 1, "мкм": 1000, "мм": 1_000_000}
METADATA_UNITS = {
    "nm": "нм", "µm": "мкм", "μm": "мкм", "um": "мкм", "mm": "мм",
    "нм": "нм", "мкм": "мкм", "мм": "мм",
}
NICE_NUMBERS = tuple(map(Decimal, ("1", "2", "2.5", "4", "5")))
ZEISS_TAG = 34118
TIFF_SUFFIXES = {".tif", ".tiff"}

# Отпечатки чёрно-белых масок подписей ZEISS без фона снимка.
LABELS = {
    "3445e40f664d57d09ef8919e7c582659e71db4561036e71ab96caa52080aa6cc": (1, "мкм"),
    "49262ecbaf674cebc2671e4ac2a81eb27ac713f4215d8b55afacd3daf26013a8": (10, "мкм"),
    "b14074ae9234d6081e54e8ee0a2e8d9131cd7f6123ec86815e404a6ecea966f3": (100, "мкм"),
    "46c955e5d1dfc82ff9a2e7f1af2b1cdbe9a33c40b0747d82dc06047886b48c83": (1, "мм"),
}
BINARY = [0] * 128 + [255] * 128
DARK_RUN = re.compile(rb"\x00{12,}")
METADATA_LENGTH = re.compile(r"(\d+(?:[.,]\d+)?)\s*([A-Za-zµμА-Яа-я]+)")


@dataclass(frozen=True)
class Scale:
    value: Decimal
    unit: str
    pixels: int

    def __post_init__(self):
        if not self.value.is_finite() or self.value <= 0:
            raise ValueError("Введите положительное значение масштаба.")
        if self.unit not in NM_PER_UNIT or self.pixels <= 0:
            raise ValueError("Проверьте единицу измерения и длину линейки.")

    @property
    def nanometers(self) -> Decimal:
        return self.value * NM_PER_UNIT[self.unit]

    @property
    def label(self) -> str:
        return f"{self.value.normalize():f}".replace(".", ",") + f" {self.unit}"


@dataclass(frozen=True)
class Analysis:
    crop_y: int | None
    bar_pixels: int | None
    label: tuple[int, str] | None
    metadata_nm_per_px: Decimal | None
    issues: tuple[str, ...]

    @property
    def original_scale(self) -> Scale | None:
        if self.label is None or self.bar_pixels is None:
            return None
        value, unit = self.label
        return Scale(Decimal(value), unit, self.bar_pixels)


def load_tiff(path: Path) -> tuple[Image.Image, Analysis]:
    with Image.open(path) as source:
        if source.format != "TIFF" or source.n_frames != 1:
            raise ValueError("Поддерживаются только однокадровые TIFF.")
        if source.mode not in {"L", "P", "RGB"} or any(
            bits != 8 for bits in source.tag_v2.get(258, (8,))
        ):
            raise ValueError("Для экспорта поддерживаются только 8-битные TIFF.")
        metadata = source.tag_v2.get(ZEISS_TAG)
        if source.mode == "P":
            colors = source.getpalette()
            grayscale = all(
                red == green == blue
                for red, green, blue in zip(colors[::3], colors[1::3], colors[2::3])
            )
            image = source.convert("L" if grayscale else "RGB")
        else:
            image = source.copy()
    return image, analyze(image, metadata)


def read_pixel_size(metadata: str | bytes | None, width: int) -> Decimal | None:
    if metadata is None:
        return None
    if isinstance(metadata, bytes):
        metadata = metadata.decode("latin-1")
    if not isinstance(metadata, str):
        raise ValueError("Не удалось прочитать метаданные ZEISS.")
    fields = {}
    relevant = {"AP_IMAGE_PIXEL_SIZE", "AP_PIXEL_SIZE", "AP_WIDTH", "DP_PIXEL_SIZE"}
    lines = metadata.splitlines()
    for index, line in enumerate(lines):
        key = line.strip()
        if key not in relevant:
            continue
        text = lines[index + 1] if index + 1 < len(lines) else ""
        name, separator, value = text.partition("=")
        if not separator or not name.strip() or key in fields:
            raise ValueError("Некорректные поля калибровки ZEISS.")
        fields[key] = value.strip()

    if "DP_PIXEL_SIZE" in fields and fields["DP_PIXEL_SIZE"].lower() != "calibrated":
        raise ValueError("В TIFF размер пикселя отмечен как некалиброванный.")

    sizes = []
    for key in ("AP_IMAGE_PIXEL_SIZE", "AP_PIXEL_SIZE", "AP_WIDTH"):
        if key not in fields:
            continue
        match = METADATA_LENGTH.fullmatch(fields[key])
        if match is None or match[2] not in METADATA_UNITS:
            raise ValueError("Не удалось прочитать единицу калибровки ZEISS.")
        size = Decimal(match[1].replace(",", ".")) * NM_PER_UNIT[METADATA_UNITS[match[2]]]
        if size <= 0:
            raise ValueError("Размер пикселя или ширина поля в TIFF должны быть положительными.")
        sizes.append(size / width if key == "AP_WIDTH" else size)
    if not sizes:
        return None
    if any(abs(size - sizes[0]) > sizes[0] / 1000 for size in sizes[1:]):
        raise ValueError("Поля калибровки ZEISS расходятся между собой.")
    return sizes[0]


def find_crop(image: Image.Image) -> int | None:
    width, height = image.size
    if width < 400 or height < 200:
        return None

    first = max(1, height - 100)
    rows = image.crop((3, first, width - 2, height)).tobytes()
    row_width = width - 5
    dark, white = set(), set()
    for offset in range(0, len(rows), row_width):
        row = rows[offset:offset + row_width]
        y = first + offset // row_width
        if row.count(0) * 100 >= 99 * row_width:
            dark.add(y)
        if row.count(255) * 100 >= 99 * row_width:
            white.add(y)

    bottom = [y for y in dark if y >= height - 4 and y - 1 in white]
    if len(bottom) != 1:
        return None
    boundaries = [
        y for y in dark
        if 65 <= bottom[0] - y <= 90 and y + 1 in white and y - 1 not in dark
    ]
    return boundaries[0] if len(boundaries) == 1 else None


def find_bar_pixels(band: Image.Image) -> int | None:
    region = band.crop((8, 29, min(382, band.width - 2), 64)).point(BINARY)
    width = region.width
    bitmap = region.tobytes()
    spans = Counter(
        match.span()
        for offset in range(0, len(bitmap), width)
        for match in DARK_RUN.finditer(bitmap[offset:offset + width])
    )
    bars = [(left, right) for (left, right), count in spans.items() if count >= 2]
    if len(bars) != 1:
        return None
    left, right = bars[0]
    column_mask = bytes(bitmap[x::width].count(0) >= 14 for x in range(width))
    ticks = list(re.finditer(rb"\x01+", column_mask))
    if len(ticks) != 2 or ticks[0].start() != left or ticks[1].end() != right:
        return None

    # Расстояние между центрами штрихов не зависит от их толщины.
    centers = [(tick.start() + tick.end() - 1) / 2 for tick in ticks]
    length = centers[1] - centers[0]
    return int(length) if length.is_integer() else None


def find_label(band: Image.Image) -> tuple[int, str] | None:
    mask = ImageOps.invert(band.crop((8, 4, 120, 30)).point(BINARY))
    bounds = mask.getbbox()
    if bounds is None:
        return None
    mask = mask.crop(bounds)
    size = f"{mask.width}x{mask.height}:".encode()
    return LABELS.get(sha256(size + mask.tobytes()).hexdigest())


def analyze(image: Image.Image, metadata: str | bytes | None) -> Analysis:
    issues = []
    pixel_size = None
    try:
        pixel_size = read_pixel_size(metadata, image.width)
    except ValueError as error:
        issues.append(str(error))

    gray = image.convert("L")
    crop_y = find_crop(gray)
    if crop_y is None:
        issues.append("Не удалось подтвердить границу технической полосы.")
        return Analysis(None, None, None, pixel_size, tuple(issues))

    band = gray.crop((0, crop_y, gray.width, gray.height))
    pixels = find_bar_pixels(band)
    label = find_label(band)
    if pixels is None:
        issues.append("Не удалось измерить исходную линейку.")
    if label is None:
        issues.append("Подпись исходной линейки не распознана.")
    if pixels is not None and label is not None and pixel_size is not None:
        value, unit = label
        expected_pixels = Decimal(value * NM_PER_UNIT[unit]) / pixel_size
        if abs(pixels - expected_pixels) > max(Decimal(1), expected_pixels / 1000):
            issues.append("Калибровка TIFF расходится с подписью и длиной линейки.")
    return Analysis(crop_y, pixels, label, pixel_size, tuple(issues))


def calculate_scale(original: Scale, pixel_size_nm: Decimal | None = None) -> Scale:
    if original.pixels <= MAX_BAR_PIXELS:
        return original

    # Числитель и знаменатель сохраняют точную границу для пропорций вроде 100/300.
    numerator = pixel_size_nm if pixel_size_nm is not None else original.nanometers
    denominator = 1 if pixel_size_nm is not None else original.pixels
    limit_nm = numerator * MAX_BAR_PIXELS / denominator
    decade = Decimal(1).scaleb(limit_nm.adjusted())
    value_nm = max(number * decade for number in NICE_NUMBERS if number * decade <= limit_nm)
    exact_pixels = value_nm * denominator / numerator
    pixels = int(exact_pixels.to_integral_value(rounding=ROUND_HALF_UP))

    unit = original.unit
    if not Decimal("0.1") <= value_nm / NM_PER_UNIT[unit] < 1000:
        unit = next((unit for unit in ("мм", "мкм") if value_nm >= NM_PER_UNIT[unit]), "нм")
    return Scale(value_nm / NM_PER_UNIT[unit], unit, pixels)


@cache
def export_font() -> ImageFont.FreeTypeFont:
    for name in ("Arial.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size=22)
        except OSError:
            continue
    raise ValueError("Для подписи линейки нужен системный шрифт Arial или DejaVu Sans.")


def render(image: Image.Image, crop_y: int, scale: Scale) -> Image.Image:
    if not 0 < crop_y <= image.height:
        raise ValueError("Граница обрезки должна находиться в пределах кадра.")
    if scale.pixels > MAX_BAR_PIXELS:
        raise ValueError("Длина новой линейки превышает 150 пикселей.")

    result = image.crop((0, 0, image.width, crop_y))
    draw = ImageDraw.Draw(result)
    font = export_font()
    text = scale.label
    text_left, text_top, text_right, text_bottom = draw.textbbox((0, 0), text, font=font)
    text_width = text_right - text_left
    text_height = text_bottom - text_top
    padding = 12
    gap = 8
    margin = 12
    line_height = 4
    box_width = max(text_width, scale.pixels) + 2 * padding
    box_height = text_height + gap + line_height + 2 * padding
    x = result.width - margin - box_width
    y = result.height - margin - box_height
    if x < 0 or y < 0:
        raise ValueError("В полезной области недостаточно места для линейки.")

    center_x = x + box_width // 2
    draw.rectangle((x, y, x + box_width - 1, y + box_height - 1), fill="white")
    draw.text(
        (center_x - text_width // 2 - text_left, y + padding - text_top),
        text, fill="black", font=font,
    )
    line_x = center_x - scale.pixels // 2
    line_y = y + padding + text_height + gap
    draw.rectangle(
        (line_x, line_y, line_x + scale.pixels - 1, line_y + line_height - 1), fill="black",
    )
    return result


def save_jpeg(image: Image.Image, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    file = destination.open("xb")
    try:
        with file:
            image.save(file, format="JPEG", quality=100, dpi=JPEG_DPI, subsampling=0)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


class ReviewRequired(ValueError):
    pass


@dataclass(frozen=True)
class Correction:
    scale: Scale
    crop_y: int


def prepare_image(
    image: Image.Image, report: Analysis, correction: Correction | None = None,
) -> tuple[Image.Image, Scale]:
    if correction is not None:
        scale = calculate_scale(correction.scale)
        return render(image, correction.crop_y, scale), scale
    original = report.original_scale
    if report.issues or original is None or report.crop_y is None:
        raise ReviewRequired(" ".join(report.issues) or "Проверьте масштаб и границу обрезки.")
    scale = calculate_scale(original, report.metadata_nm_per_px)
    return render(image, report.crop_y, scale), scale
