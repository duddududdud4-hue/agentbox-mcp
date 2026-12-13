"""
Image viewing tools for AgentBox: let the agent actually SEE images stored on disk
(renders, concept art, QA sheets, screenshots) instead of receiving them as text.
"""

import io
import os
from typing import Any, List, Optional, Union

from mcp.server.fastmcp import Image

import tools

_IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tga", ".tif", ".tiff", ".gif"}


def _load_rgb(path: str):
    from PIL import Image as PILImage
    im = PILImage.open(path)
    im.load()
    src = (im.width, im.height, im.mode)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = PILImage.new("RGBA", im.size, (128, 128, 128, 255))
        bg.alpha_composite(im)
        im = bg.convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")
    return im, src


def _parse_crop(crop: str, w: int, h: int):
    vals = [float(v) for v in crop.replace(";", ",").split(",") if v.strip()]
    if len(vals) != 4:
        raise ValueError("crop must be 'x0,y0,x1,y1' (pixels or 0..1 fractions)")
    if all(0.0 <= v <= 1.0 for v in vals):
        vals = [vals[0] * w, vals[1] * h, vals[2] * w, vals[3] * h]
    x0, y0, x1, y1 = [int(round(v)) for v in vals]
    x0, x1 = sorted((max(0, min(w, x0)), max(0, min(w, x1))))
    y0, y1 = sorted((max(0, min(h, y0)), max(0, min(h, y1))))
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ValueError("crop box is empty")
    return x0, y0, x1, y1


def _to_jpeg(im, quality: int = 85) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def view_image(path: str, max_size: int = 1400, crop: str = "") -> Union[List[Any], str]:
    """
    Show an image file from disk to the agent as a real image (png/jpg/webp/bmp/tga/tif/gif).
    Use it to visually check renders, concept art, QA sheets and screenshots.

    Args:
        path: Path to the image file.
        max_size: Longest side of the returned image in pixels after downscaling (default 1400, max 2400).
        crop: Optional zoom box "x0,y0,x1,y1" in source pixels, or as 0..1 fractions
              (e.g. "0.5,0,1,0.5" = top-right quarter). Applied before downscaling.
    """
    try:
        target = tools.resolve_path(path)
        if not target.exists():
            return f"Error: File '{path}' does not exist (resolved: {target})."
        im, (w, h, mode) = _load_rgb(str(target))
        info = f"{target.name} | source {w}x{h} {mode} | {tools.format_size(target.stat().st_size)}"
        if crop:
            box = _parse_crop(crop, im.width, im.height)
            im = im.crop(box)
            info += f" | crop {box}"
        max_size = max(64, min(int(max_size), 2400))
        if max(im.size) > max_size:
            from PIL import Image as PILImage
            im.thumbnail((max_size, max_size), PILImage.LANCZOS)
        info += f" | shown {im.width}x{im.height}"
        return [info, Image(data=_to_jpeg(im), format="jpeg")]
    except Exception as e:
        return f"Error viewing image '{path}': {e}"


def view_images(paths: List[str], cell: int = 520, columns: int = 3, labels: bool = True) -> Union[List[Any], str]:
    """
    Show several images from disk at once as one labeled grid (contact sheet).
    Good for comparing variants or reviewing a batch of renders/QA sheets in one look.

    Args:
        paths: List of image file paths (max 24). Directories are expanded to the images inside them.
        cell: Size of each grid cell in pixels (default 520, 160..1200). Images keep aspect ratio.
        columns: Number of columns (default 3).
        labels: Draw the file name under each image (default True).
    """
    try:
        from PIL import Image as PILImage, ImageDraw, ImageFont
        files: List[str] = []
        for p in paths:
            t = tools.resolve_path(p)
            if t.is_dir():
                files += sorted(str(f) for f in t.iterdir() if f.suffix.lower() in _IMG_EXT)
            else:
                files.append(str(t))
        files = files[:24]
        if not files:
            return "Error: no images to show."
        cell = max(160, min(int(cell), 1200))
        columns = max(1, min(int(columns), len(files)))
        rows = (len(files) + columns - 1) // columns
        lab_h = 22 if labels else 0
        sheet = PILImage.new("RGB", (columns * cell, rows * (cell + lab_h)), (255, 255, 255))
        draw = ImageDraw.Draw(sheet)
        try:
            font = ImageFont.truetype("arial.ttf", 15)
        except Exception:
            font = ImageFont.load_default()
        notes = []
        for i, f in enumerate(files):
            r, c = divmod(i, columns)
            x0, y0 = c * cell, r * (cell + lab_h)
            name = os.path.basename(f)
            try:
                im, (w, h, _) = _load_rgb(f)
                im.thumbnail((cell - 6, cell - 6), PILImage.LANCZOS)
                sheet.paste(im, (x0 + (cell - im.width) // 2, y0 + (cell - im.height) // 2))
                notes.append(f"{i + 1}. {name} ({w}x{h})")
            except Exception as e:
                draw.text((x0 + 8, y0 + cell // 2), f"cannot open: {e}"[:60], fill=(200, 0, 0), font=font)
                notes.append(f"{i + 1}. {name} (ERROR {e})")
            if labels:
                draw.text((x0 + 6, y0 + cell + 2), f"{i + 1}. {name}"[:70], fill=(0, 0, 0), font=font)
            draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell + lab_h - 1], outline=(210, 210, 210))
        if max(sheet.size) > 2400:
            sheet.thumbnail((2400, 2400), PILImage.LANCZOS)
        return ["\n".join(notes), Image(data=_to_jpeg(sheet, 82), format="jpeg")]
    except Exception as e:
        return f"Error building image grid: {e}"


ALL_IMAGE_TOOLS = [view_image, view_images]
