"""Пакетный экспорт TIFF в JPEG."""

from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PIL import Image

from processing import Correction, ReviewRequired, TIFF_SUFFIXES, load_tiff, prepare_image, save_jpeg


@dataclass(frozen=True)
class ExportResult:
    source: Path
    status: Literal["saved", "review", "skipped", "error"]
    message: str = ""


def find_tiffs(folder: Path) -> list[Path]:
    return sorted(
        path for path in folder.rglob("*")
        if path.suffix.lower() in TIFF_SUFFIXES and path.is_file() and not path.is_symlink()
    )


def export_files(
    sources: list[Path],
    source_root: Path,
    destination_root: Path,
    corrections: Mapping[Path, Correction],
) -> Iterator[ExportResult]:
    paths = [source.relative_to(source_root).with_suffix(".jpg") for source in sources]
    counts = Counter(path.as_posix().casefold() for path in paths)
    destination_root = destination_root.resolve()
    for source, relative in zip(sources, paths):
        if counts[relative.as_posix().casefold()] > 1:
            yield ExportResult(source, "error", f"Из нескольких TIFF получился бы один и тот же JPEG ({relative}).")
            continue

        destination = destination_root / relative
        try:
            if not destination.resolve().is_relative_to(destination_root):
                raise ValueError("Путь сохранения ведёт за пределы выбранной папки.")
            image, report = load_tiff(source)
            output, _ = prepare_image(image, report, corrections.get(source))
            save_jpeg(output, destination)
        except FileExistsError:
            if destination.is_file():
                yield ExportResult(source, "skipped", f"JPEG {relative} уже есть.")
            else:
                yield ExportResult(source, "error", f"Не удалось сохранить {relative}. Путь занят.")
        except ReviewRequired as error:
            yield ExportResult(source, "review", str(error))
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            yield ExportResult(source, "error", str(error))
        else:
            yield ExportResult(source, "saved")
