"""Check generated image files before reporting a successful Style Lab result."""

from functools import lru_cache
from pathlib import Path

from PIL import Image

BLACK_OUTPUT_ERROR = "出图服务返回了纯黑图片，已将此项标记为失败。"


@lru_cache(maxsize=512)
def _is_black(path: Path, size: int, modified: int) -> bool:
    # Use RGB rather than the alpha channel. Preserve dark images with any visible color variation.
    with Image.open(path) as image:
        return image.convert("RGB").getbbox() is None


def is_black_output(path: Path) -> bool:
    try:
        stat = path.stat()
        return _is_black(path, stat.st_size, stat.st_mtime_ns)
    except (OSError, ValueError):
        return False


def flag_black_results(items: list[dict]) -> bool:
    """Recognize black images in successful runs written before output validation existed."""
    changed = False
    for item in items:
        path = item.get("image_path")
        if (
            item.get("status") == "succeeded"
            and not item.get("output_checked")
            and path
            and is_black_output(Path(path))
        ):
            item.update(status="failed", error=BLACK_OUTPUT_ERROR, error_code="black_output")
            changed = True
    return changed
