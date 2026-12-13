"""Short-lived image links for MCP clients that serialize native images as text."""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import re
import time
from pathlib import Path
from urllib.parse import parse_qs

from PIL import Image as PILImage
from starlette.responses import FileResponse, JSONResponse

import runtime
from artifact_tools import image_content, register_file, resolve_artifact
from state_store import ToolFailure


def _signature(artifact_id: str, expires: int, token: str) -> str:
    message = f"agentbox-image-v1:{artifact_id}:{expires}".encode("ascii")
    return hmac.new(token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def publish_image(data: bytes, *, task_id: str = "", source_id: str = "", expires_in: int = 1800) -> dict:
    if not 60 <= expires_in <= 3600:
        raise ToolFailure("invalid_link_expiry", "Ссылка может действовать от 60 до 3600 секунд")
    with PILImage.open(io.BytesIO(data)) as image:
        if image.format not in ("PNG", "JPEG") or image.width * image.height > 4096 ** 2:
            raise ToolFailure("invalid_link_image", "Для ссылки требуется PNG/JPEG до 4096×4096")
        width, height = image.size
        suffix = ".jpg" if image.format == "JPEG" else ".png"
    # Stable per rendition/source/task, so repeated views do not fill the gallery.
    artifact_id = hashlib.sha256(data + f"\0{source_id}\0{task_id}".encode()).hexdigest()[:32]
    path = runtime.artifact_directory() / (artifact_id + suffix)
    if not path.is_file():
        path.write_bytes(data)
    record = register_file(path, "image_delivery", task_id,
                           {"width": width, "height": height, "source_artifact_id": source_id}, artifact_id)
    expires = int(time.time()) + expires_in
    base = runtime.public_url.rstrip("/") or f"http://127.0.0.1:{runtime.config().port}"
    signature = _signature(artifact_id, expires, runtime.config().bearer_token)
    return {"artifact_id": artifact_id, "source_artifact_id": source_id,
            "image_url": f"{base}/media/{artifact_id}?expires={expires}&signature={signature}",
            "expires_at": expires, "mime_type": record["mime_type"], "width": width, "height": height,
            "publicly_reachable": bool(runtime.public_url),
            "note": "Временная ссылка на изображение. Откройте её средствами клиента; доступность зрения модели требует проверки."}


def get_artifact_link(artifact_id: str, max_size: int = 1600, crop: str = "", expires_in: int = 1800) -> dict:
    """Get a temporary image URL without base64, optionally resized/cropped.
    Only registered raster artifacts are allowed. The link grants access to this image
    for up to one hour, without exposing the server's bearer token. A public tunnel is
    required for a cloud client; viewing a URL does not prove model vision support."""
    record, path = resolve_artifact(artifact_id)
    if not record["mime_type"].startswith("image/") or path.suffix.lower() == ".svg":
        raise ToolFailure("not_raster_image", "Ссылки доступны для растровых изображений")
    image = image_content(path, max_size, crop)[-1].to_image_content()
    return publish_image(base64.b64decode(image.data), task_id=record["task_id"],
                         source_id=artifact_id, expires_in=expires_in)


def media_response(scope: dict, token: str):
    """Serve only a signed, registered PNG/JPEG rendition; never an arbitrary path."""
    headers = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
               "X-Content-Type-Options": "nosniff"}
    if scope.get("method") not in ("GET", "HEAD"):
        return JSONResponse({"error": "Method not allowed"}, status_code=405,
                            headers=headers | {"Allow": "GET, HEAD"})
    artifact_id = scope.get("path", "").removeprefix("/media/")
    try:
        query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
        if not re.fullmatch(r"[a-f0-9]{32}", artifact_id) or set(query) != {"expires", "signature"}:
            raise ValueError()
        if any(len(value) != 1 for value in query.values()):
            raise ValueError()
        expires = int(query["expires"][0])
        signature = query["signature"][0]
        if not hmac.compare_digest(signature, _signature(artifact_id, expires, token)):
            raise ValueError()
    except (ValueError, UnicodeError):
        return JSONResponse({"error": "Invalid image link"}, status_code=403, headers=headers)
    if expires <= time.time() or expires > time.time() + 3600:
        return JSONResponse({"error": "Image link expired"}, status_code=410, headers=headers)
    try:
        record, path = resolve_artifact(artifact_id)
        if record["purpose"] != "image_delivery" or record["mime_type"] not in ("image/png", "image/jpeg"):
            raise ToolFailure("invalid_media", "Недопустимый тип артефакта")
        return FileResponse(path, media_type=record["mime_type"], headers=headers)
    except ToolFailure:
        return JSONResponse({"error": "Image unavailable"}, status_code=404, headers=headers)


ALL_MEDIA_TOOLS = [get_artifact_link]
