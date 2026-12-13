"""Image delivery, references and portable content artifacts."""
from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import mimetypes
import secrets
import shutil
import socket
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener

from PIL import Image as PILImage, ImageDraw, ImageFont
from mcp.server.fastmcp import Image
import runtime
from state_store import ToolFailure

MAX_REFERENCE_BYTES = 24 * 1024 * 1024


def register_file(path: Path, purpose: str, task_id: str = "", metadata: dict | None = None,
                  artifact_id: str = "") -> dict:
    if task_id:
        runtime.store().get("task", task_id)
    path = Path(path).resolve()
    path.relative_to(runtime.artifact_directory().resolve())
    details = {"path": str(path), "filename": path.name, "purpose": purpose,
               "mime_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
               "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    details.update(metadata or {})
    return runtime.store().put("artifact", details, artifact_id, task_id)


def resolve_artifact(artifact_id: str) -> tuple[dict, Path]:
    record = runtime.store().get("artifact", artifact_id)
    path = Path(record["path"]).resolve()
    try:
        path.relative_to(runtime.artifact_directory().resolve())
    except ValueError:
        raise ToolFailure("access_denied", "Артефакт находится за пределами хранилища")
    if not path.is_file():
        raise ToolFailure("artifact_missing", "Файл артефакта отсутствует", artifact_id=artifact_id)
    return record, path


def save_image(image: PILImage.Image, purpose: str, task_id: str = "", metadata: dict | None = None) -> dict:
    artifact_id = uuid.uuid4().hex
    path = runtime.artifact_directory() / (artifact_id + ".png")
    image.save(path, "PNG")
    return register_file(path, purpose, task_id, metadata, artifact_id)


def image_content(path: Path, max_size: int = 0, crop: str = "", format: str = "default") -> list:
    max_size = max_size or runtime.config().image_size
    format = runtime.config().image_format if format == "default" else format
    from image_tools import _parse_crop
    with PILImage.open(path) as source:
        image = source.copy()
    original_size = image.size
    if crop:
        image = image.crop(_parse_crop(crop, *image.size))
    image.thumbnail((max(256, min(max_size, 4096)),) * 2, PILImage.Resampling.LANCZOS)
    buffer = io.BytesIO()
    if format == "jpeg":
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.save(buffer, "JPEG", quality=94)
    else:
        image.save(buffer, "PNG")
    return [json.dumps({"filename": path.name, "source_size": original_size,
                        "shown_size": image.size, "crop": crop}, ensure_ascii=False),
            Image(data=buffer.getvalue(), format=format)]


def view_artifact(artifact_id: str, max_size: int = 0, crop: str = "",
                  format: Literal["png", "jpeg", "default"] = "default") -> list:
    """Return a task/render/reference image as native MCP image content, optionally cropped.
    Available in Blender mode; it only reads registered artifacts, not arbitrary disk files."""
    record, path = resolve_artifact(artifact_id)
    if not record["mime_type"].startswith("image/") or path.suffix.lower() == ".svg":
        raise ToolFailure("not_raster_image", "Для HTML/SVG используйте browser_navigate и browser_screenshot")
    return [json.dumps(record, ensure_ascii=False)] + image_content(path, max_size, crop, format)


def list_artifacts(task_id: str = "", purpose: str = "", limit: int = 50) -> dict:
    """Find recent images, references, rendered previews and visualizations."""
    items = runtime.store().list("artifact", task_id, limit)
    return {"artifacts": [a for a in items if not purpose or a["purpose"] == purpose]}


def _check_public_url(url: str):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ToolFailure("invalid_url", "Нужен HTTP/HTTPS URL без встроенных учётных данных")
    for address in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)):
        if not ipaddress.ip_address(address[4][0]).is_global:
            raise ToolFailure("private_url", "Ссылки на локальную сеть не разрешены для загрузки референса")


class CheckedRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def register_reference(source: str, task_id: str = "", description: str = "") -> dict:
    """Import a reference image from a public HTTP/HTTPS URL or a local file.
    Blender mode accepts public URLs or existing artifact IDs, never arbitrary local paths.
    Pass the returned artifact ID to start_task and view_artifact."""
    if task_id:
        runtime.store().get("task", task_id)
    if source.startswith(("http://", "https://")):
        _check_public_url(source)
        request = Request(source, headers={"User-Agent": "AgentBox/2.0"})
        with build_opener(CheckedRedirect).open(request, timeout=25) as response:
            content = response.read(MAX_REFERENCE_BYTES + 1)
    else:
        try:
            record, path = resolve_artifact(source)
            content = path.read_bytes()
        except ToolFailure:
            if runtime.config().access_mode == "blender":
                raise ToolFailure("access_denied", "В режиме Blender передайте URL или ID зарегистрированного артефакта")
            path = Path(source)
            if not path.is_absolute():
                path = Path(runtime.config().workspace) / path
            if path.stat().st_size > MAX_REFERENCE_BYTES:
                raise ToolFailure("reference_too_large", "Размер референса превышает 24 МБ")
            content = path.read_bytes()
    if len(content) > MAX_REFERENCE_BYTES:
        raise ToolFailure("reference_too_large", "Размер референса превышает 24 МБ")
    with PILImage.open(io.BytesIO(content)) as image:
        image.load()
        result = save_image(image, "reference", task_id, {"description": description,
                            "source": source, "width": image.width, "height": image.height})
    return result


def get_vision_probe() -> list:
    """Test whether the client/model receives MCP images: read the number visible in
    the returned image. The answer is not included in textual metadata. This is a diagnostic,
    not an automatic verification of the client's vision support."""
    image = PILImage.new("RGB", (1000, 560), "#10172b")
    draw = ImageDraw.Draw(image)
    try:
        large = ImageFont.truetype("arial.ttf", 170)
        small = ImageFont.truetype("arial.ttf", 28)
    except OSError:
        large = ImageFont.load_default(size=130)
        small = ImageFont.load_default(size=28)
    number = str(secrets.randbelow(900000) + 100000)
    draw.rounded_rectangle((45, 45, 955, 515), radius=34, fill="#182741", outline="#667dff", width=3)
    draw.text((85, 90), "VISION CHECK / READ THE NUMBER", font=small, fill="#aab9df")
    draw.text((85, 200), number, font=large, fill="#ffffff")
    artifact = save_image(image, "vision_probe")
    return [json.dumps({"artifact_id": artifact["id"], "instruction": "Назовите число на изображении. Если не видите его, сообщите это."},
                       ensure_ascii=False)] + image_content(Path(artifact["path"]), 1200)


def create_visualization(content: str, format: Literal["html", "svg"] = "html",
                         title: str = "Визуализация", task_id: str = "") -> dict:
    """Save agent-authored HTML/SVG charts, dashboards, diagrams or content previews.
    Returns an artifact ID. Inspect with browser_navigate(artifact_id=...) and browser_screenshot.
    No application code is executed by this tool."""
    artifact_id = uuid.uuid4().hex
    path = runtime.artifact_directory() / f"{artifact_id}.{format}"
    if len(content.encode("utf-8")) > 5 * 1024 * 1024:
        raise ToolFailure("content_too_large", "Визуализация превышает 5 МБ")
    path.write_text(content, encoding="utf-8")
    return register_file(path, "visualization", task_id, {"title": title}, artifact_id)


ALL_ARTIFACT_TOOLS = [view_artifact, list_artifacts, register_reference, get_vision_probe]
ALL_CONTENT_TOOLS = [create_visualization]
