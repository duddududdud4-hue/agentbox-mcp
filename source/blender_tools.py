"""
Blender MCP Tools Module for AgentBox.
Integrates 3D modeling, Python execution, scene inspection, offscreen viewport capture,
multiview 2x2 grid, checkpoint rollbacks, and external asset libraries (PolyHaven, Sketchfab, Hyper3D, Hunyuan3D).
Connects directly to the Blender MCP addon socket server on port 9876.
"""

import base64
import json
import logging
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlparse

from mcp.server.fastmcp import Image

logger = logging.getLogger("mcp_blender")

# Default configuration
DEFAULT_BLENDER_HOST = os.getenv("BLENDER_HOST", "127.0.0.1")
DEFAULT_BLENDER_PORT = int(os.getenv("BLENDER_PORT", "9876"))

TEMP_DIR = tempfile.gettempdir()
CHECKPOINT_DIR = os.path.join(TEMP_DIR, "blender_checkpoints")
TMP_SCREENSHOT_PATH = os.path.join(TEMP_DIR, "public_mcp_viewport.png")
TMP_MULTIVIEW_PATH = os.path.join(TEMP_DIR, "public_mcp_multiview.png")

os.makedirs(CHECKPOINT_DIR, exist_ok=True)


class BlenderConnectionError(Exception):
    """Raised when communication with Blender fails or Blender is closed."""
    pass


class BlenderNotRunningError(BlenderConnectionError):
    """Nothing accepted the connection: the command was never sent to Blender."""
    pass


class BlenderClient:
    """
    Manages TCP socket communication with the Blender MCP addon running inside Blender.
    """

    def __init__(self, host: str = DEFAULT_BLENDER_HOST, port: int = DEFAULT_BLENDER_PORT):
        self.host = host
        self.port = port
        self._lock = threading.Lock()

    def endpoint(self) -> tuple[str, int]:
        """The calling agent's Blender address (agent 1 uses the client defaults)."""
        import runtime
        from agent_profiles import identity
        cfg = runtime.config()
        return (cfg.blender_host, cfg.blender_port) if identity.get() != 'default' else (self.host, self.port)

    def is_connected(self) -> bool:
        """Quickly check if Blender is reachable on the socket port."""
        try:
            with socket.create_connection(self.endpoint(), timeout=1.0):
                return True
        except Exception:
            return False

    def send_command(
        self,
        command_type: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 60.0
    ) -> Dict[str, Any]:
        """
        Send a JSON command to Blender and return parsed result.
        Re-opens a fresh socket per command to ensure clean connection state.
        """
        params = params or {}
        payload = json.dumps({"type": command_type, "params": params}).encode("utf-8")

        import runtime
        with runtime.endpoint_lock():
            sock = None
            host, port = self.endpoint()
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                # A local listener answers at once; a long connect timeout only delays "not running".
                sock.settimeout(min(timeout, 5.0))
                try:
                    sock.connect((host, port))
                except OSError as error:
                    raise BlenderNotRunningError(
                        f"Blender не отвечает на {host}:{port}: он не запущен или сервер аддона Blender MCP выключен. "
                        "Команда не отправлялась. Запустите Blender инструментом launch_blender.") from error
                sock.settimeout(timeout)
                sock.sendall(payload)

                chunks = []
                while True:
                    chunk = sock.recv(8192)
                    if not chunk:
                        if not chunks:
                            raise BlenderConnectionError("Connection closed by Blender before receiving data.")
                        break
                    chunks.append(chunk)
                    try:
                        raw_data = b"".join(chunks)
                        response = json.loads(raw_data.decode("utf-8"))
                        if response.get("status") == "error":
                            raise Exception(response.get("message", "Unknown error from Blender."))
                        return response.get("result", {})
                    except json.JSONDecodeError:
                        continue

                raise BlenderConnectionError("Incomplete JSON response received from Blender.")

            except BlenderConnectionError:
                raise
            except (ConnectionError, socket.timeout) as e:
                raise BlenderConnectionError(
                    f"Blender на {host}:{port} не ответил за {timeout:.0f} с или разорвал связь; "
                    "команда могла выполниться или ещё выполняется."
                ) from e
            except Exception as e:
                raise Exception(f"Blender communication error: {e}") from e
            finally:
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass

    def execute_code(self, code: str, timeout: float = 60.0) -> str:
        """Execute arbitrary Python code inside Blender's main thread."""
        res = self.send_command("execute_code", {"code": code}, timeout=timeout)
        return str(res.get("result", ""))


# Global client instance
_client = BlenderClient()


def _friendly_error(e: Exception) -> str:
    if isinstance(e, BlenderConnectionError):
        return (
            f"[Blender Connection Required]: {e}\n\n"
            "**How to fix:**\n"
            "1. Open Blender.\n"
            "2. Ensure the Blender MCP addon is enabled in Blender (Preferences -> Add-ons).\n"
            "3. Once Blender is open, run this tool again."
        )
    return f"[Blender Error]: {str(e)}"


# =====================================================================
# 1. Core Scene Control Tools
# =====================================================================

def execute_blender_code(code: str) -> str:
    """
    Execute arbitrary Python code inside the Blender 3D engine.
    Provides complete programmatic control: create meshes, adjust materials,
    setup cameras and lighting, run animations, and configure render settings.

    Args:
        code: Python code string to execute within Blender.
    """
    try:
        result = _client.execute_code(code)
        return f"✅ **Code executed successfully:**\n```\n{result}\n```"
    except Exception as e:
        return _friendly_error(e)


def get_scene_info() -> str:
    """
    Get detailed information about the current Blender 3D scene:
    active camera, scene objects, object types, materials, world settings, and render configuration.
    """
    try:
        result = _client.send_command("get_scene_info")
        return f"### Blender Scene Info\n```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```"
    except Exception as e:
        return _friendly_error(e)


def get_object_info(object_name: str) -> str:
    """
    Get detailed properties and metadata for a specific object in the Blender scene.

    Args:
        object_name: Name of the object to inspect (e.g. 'Cube', 'Camera', 'Light').
    """
    try:
        result = _client.send_command("get_object_info", {"name": object_name})
        return f"### Object Info: {object_name}\n```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```"
    except Exception as e:
        return _friendly_error(e)


def focus_object(object_name: str = "", view_angle: str = "current") -> str:
    """
    Frame and focus the 3D viewport camera onto a specific object (or entire scene),
    with an optional perspective angle.

    Args:
        object_name: Name of the target object. If empty, frames all objects in the scene.
        view_angle: Perspective alignment: 'current', 'front', 'top', 'right', or 'iso'.
    """
    try:
        obj_repr = repr(object_name) if object_name else "None"
        py_code = f"""
import bpy

obj_name = {obj_repr}
view_angle = {json.dumps(view_angle)}

area = next((a for a in bpy.context.screen.areas if a.type == 'VIEW_3D'), None)
if not area:
    raise Exception("No 3D Viewport area found in current screen.")
region = next((r for r in area.regions if r.type == 'WINDOW'), None)

if obj_name:
    obj = bpy.data.objects.get(obj_name)
    if not obj:
        raise Exception(f"Object '{{obj_name}}' not found in scene")
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
else:
    bpy.ops.object.select_all(action='SELECT')

with bpy.context.temp_override(area=area, region=region):
    if view_angle == 'front':
        bpy.ops.view3d.view_axis(type='FRONT')
    elif view_angle == 'top':
        bpy.ops.view3d.view_axis(type='TOP')
    elif view_angle == 'right':
        bpy.ops.view3d.view_axis(type='RIGHT')
    elif view_angle == 'iso':
        bpy.ops.view3d.view_axis(type='FRONT')
        bpy.ops.view3d.view_orbit(type='ORBITUP', angle=0.615)
        bpy.ops.view3d.view_orbit(type='ORBITRIGHT', angle=0.785)
    
    if obj_name:
        bpy.ops.view3d.view_selected()
    else:
        bpy.ops.view3d.view_all()
"""
        _client.execute_code(py_code)
        target = f"'{object_name}'" if object_name else "entire scene"
        return f"🎯 Viewport successfully framed on {target} (angle: {view_angle})."
    except Exception as e:
        return _friendly_error(e)


# =====================================================================
# 2. Viewport & Screenshot Capture (Enhanced Offscreen OpenGL)
# =====================================================================

def get_viewport_screenshot(max_size: int = 1200) -> Union[List[Any], str]:
    """
    Capture an offscreen OpenGL screenshot of the current Blender 3D viewport.
    Uses context override to eliminate the black-screen rendering bug.
    Returns the visual image for visual verification of 3D geometry and materials.

    Args:
        max_size: Maximum width or height of the captured screenshot in pixels.
    """
    try:
        tmp_path = TMP_SCREENSHOT_PATH.replace("\\", "/")
        py_code = f"""
import bpy, os
scene = bpy.context.scene
orig_fp = scene.render.filepath
orig_fmt = scene.render.image_settings.file_format
tmp_path = r'{tmp_path}'
scene.render.filepath = tmp_path
scene.render.image_settings.file_format = 'PNG'

area = None
for a in bpy.context.screen.areas:
    if a.type == 'VIEW_3D':
        area = a
        break

if area:
    with bpy.context.temp_override(area=area):
        bpy.ops.render.opengl(write_still=True, view_context=True)
else:
    bpy.ops.render.opengl(write_still=True)

scene.render.filepath = orig_fp
scene.render.image_settings.file_format = orig_fmt

max_size = {max_size}
if os.path.exists(tmp_path):
    img = bpy.data.images.load(tmp_path)
    w, h = img.size
    if max(w, h) > max_size:
        scale = max_size / max(w, h)
        img.scale(int(w * scale), int(h * scale))
        img.save()
    bpy.data.images.remove(img)
"""
        _client.execute_code(py_code)

        if not os.path.exists(TMP_SCREENSHOT_PATH):
            raise Exception("Screenshot file was not created by Blender.")

        with open(TMP_SCREENSHOT_PATH, "rb") as f:
            img_bytes = f.read()

        return [
            "📸 **Blender 3D Viewport Screenshot Captured Successfully**",
            Image(data=img_bytes, format="png")
        ]
    except Exception as e:
        return _friendly_error(e)


def get_multiview_screenshot(max_size: int = 1200) -> Union[List[Any], str]:
    """
    Capture a 2x2 multi-angle contact sheet (Top, Perspective, Front, Right) of the active 3D scene.
    Essential for spatial perception, depth verification, and catching errors from multiple angles at once.

    Args:
        max_size: Maximum width/height of the composite 2x2 image.
    """
    try:
        out_path = TMP_MULTIVIEW_PATH.replace("\\", "/")
        tmp_base = os.path.join(TEMP_DIR, "mv_tmp_").replace("\\", "/")

        py_code = f"""
import bpy, os, numpy as np

area = next(a for a in bpy.context.screen.areas if a.type == 'VIEW_3D')
region = next(r for r in area.regions if r.type == 'WINDOW')
r3d = area.spaces.active.region_3d

orig_persp = r3d.view_perspective
orig_rot = r3d.view_rotation.copy()
orig_dist = r3d.view_distance
orig_loc = r3d.view_location.copy()

orig_fp = bpy.context.scene.render.filepath
orig_fmt = bpy.context.scene.render.image_settings.file_format
orig_x = bpy.context.scene.render.resolution_x
orig_y = bpy.context.scene.render.resolution_y
orig_pct = bpy.context.scene.render.resolution_percentage

sub_w = int({max_size} // 2)
sub_h = int(sub_w * 0.75)
bpy.context.scene.render.resolution_x = sub_w
bpy.context.scene.render.resolution_y = sub_h
bpy.context.scene.render.resolution_percentage = 100
bpy.context.scene.render.image_settings.file_format = 'PNG'

angles = [
    ('top', 'TOP'),
    ('persp', None),
    ('front', 'FRONT'),
    ('right', 'RIGHT')
]

imgs = []
tmp_base = r'{tmp_base}'

with bpy.context.temp_override(area=area, region=region):
    for name, axis in angles:
        if axis:
            bpy.ops.view3d.view_axis(type=axis)
            bpy.ops.view3d.view_all()
        else:
            r3d.view_perspective = 'PERSP'
            r3d.view_rotation = orig_rot
            r3d.view_distance = orig_dist
            r3d.view_location = orig_loc
            if bpy.context.scene.camera:
                bpy.ops.view3d.view_camera()
            else:
                bpy.ops.view3d.view_all()

        p = f'{{tmp_base}}{{name}}.png'
        bpy.context.scene.render.filepath = p
        bpy.ops.render.opengl(write_still=True, view_context=True)
        img = bpy.data.images.load(p)
        w, h = img.size
        pixels = np.array(img.pixels[:], dtype=np.float32).reshape((h, w, 4))
        pixels = np.flipud(pixels)
        imgs.append(pixels)
        bpy.data.images.remove(img)
        if os.path.exists(p):
            os.remove(p)

# Restore original viewport state
r3d.view_perspective = orig_persp
r3d.view_rotation = orig_rot
r3d.view_distance = orig_dist
r3d.view_location = orig_loc
bpy.context.scene.render.filepath = orig_fp
bpy.context.scene.render.image_settings.file_format = orig_fmt
bpy.context.scene.render.resolution_x = orig_x
bpy.context.scene.render.resolution_y = orig_y
bpy.context.scene.render.resolution_percentage = orig_pct

# Compose 2x2 grid (Top-Left: Top, Top-Right: Persp, Bottom-Left: Front, Bottom-Right: Right)
top_row = np.hstack([imgs[0], imgs[1]])
bot_row = np.hstack([imgs[2], imgs[3]])
grid = np.vstack([top_row, bot_row])
grid = np.flipud(grid)

gh, gw, _ = grid.shape
comp_img = bpy.data.images.new('multiview_comp', width=gw, height=gh, alpha=True)
comp_img.pixels.foreach_set(grid.ravel())
out_path = r'{out_path}'
comp_img.filepath_raw = out_path
comp_img.file_format = 'PNG'
comp_img.save()
bpy.data.images.remove(comp_img)
"""
        _client.execute_code(py_code)

        if not os.path.exists(TMP_MULTIVIEW_PATH):
            raise Exception("Multiview composite was not generated by Blender.")

        with open(TMP_MULTIVIEW_PATH, "rb") as f:
            img_bytes = f.read()

        return [
            "🖼️ **Multi-view Contact Sheet (2x2 Grid)**\n"
            "• **Top-Left:** Top View | **Top-Right:** Perspective / Camera\n"
            "• **Bottom-Left:** Front View | **Bottom-Right:** Right View",
            Image(data=img_bytes, format="png")
        ]
    except Exception as e:
        return _friendly_error(e)


# =====================================================================
# 3. Checkpoints & Rollback System (Undo Snapshots)
# =====================================================================

def create_checkpoint(name: str = "checkpoint") -> str:
    """
    Save an undo snapshot of the entire current scene state (.blend file)
    before executing generative code or major modifications.

    Args:
        name: Descriptive identifier for this checkpoint (e.g. 'before_lodge', 'clean_mesh').
    """
    try:
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name) or "checkpoint"
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        filename = f"{safe_name}_{timestamp}.blend"
        full_path = os.path.join(CHECKPOINT_DIR, filename).replace("\\", "/")

        py_code = f"""
import bpy
bpy.ops.wm.save_as_mainfile(filepath=r'{full_path}', copy=True)
"""
        _client.execute_code(py_code)
        return (
            f"[Saved] **Snapshot saved successfully**: `{filename}`\n"
            f"You can restore this state anytime using `restore_checkpoint(name='{name}')`."
        )
    except Exception as e:
        return _friendly_error(e)


def restore_checkpoint(name: str = "") -> str:
    """
    Revert the Blender scene to a previously saved checkpoint, instantly rolling back
    unwanted geometry, errors, or changes.

    Args:
        name: Name of the checkpoint to restore. If empty, restores the most recent checkpoint.
    """
    try:
        files = [f for f in os.listdir(CHECKPOINT_DIR) if f.endswith(".blend")]
        if not files:
            return "[!] No checkpoints found in session storage."

        target_file = None
        if name:
            clean_name = name.lower()
            matching = [f for f in files if clean_name in f.lower()]
            if matching:
                target_file = sorted(matching)[-1]

        if not target_file:
            target_file = sorted(files)[-1]

        full_path = os.path.join(CHECKPOINT_DIR, target_file).replace("\\", "/")
        py_code = f"""
import bpy
bpy.ops.wm.open_mainfile(filepath=r'{full_path}')
"""
        _client.execute_code(py_code)
        return f"[Rollback] **Scene rolled back successfully** to checkpoint `{target_file}`."
    except Exception as e:
        return _friendly_error(e)


def list_checkpoints() -> str:
    """List all currently available rollback checkpoints saved in this Blender session."""
    try:
        if not os.path.exists(CHECKPOINT_DIR):
            return "No checkpoints saved yet."

        files = [f for f in os.listdir(CHECKPOINT_DIR) if f.endswith(".blend")]
        if not files:
            return "No checkpoints saved yet."

        items = []
        for f in sorted(files, reverse=True):
            p = os.path.join(CHECKPOINT_DIR, f)
            size_mb = os.path.getsize(p) / (1024 * 1024)
            mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(p)))
            items.append(f"- **{f}** ({size_mb:.2f} MB, saved: {mtime})")

        return "### [Checkpoints] Saved Blender Snapshots\n" + "\n".join(items)
    except Exception as e:
        return _friendly_error(e)


# =====================================================================
# 4. Status & Diagnostics
# =====================================================================

def get_blender_status() -> str:
    """
    Check connectivity to Blender and test status of all 3D extensions
    (PolyHaven, Sketchfab, Hyper3D Rodin, Hunyuan3D).
    """
    host, port = _client.endpoint()
    if not _client.is_connected():
        return (
            "### Blender Status: Disconnected\n\n"
            f"- **Host:** `{host}:{port}`\n"
            "- **Status:** Socket connection refused (Blender is not running or addon not enabled).\n\n"
            "**To connect:** call `launch_blender` (optionally with blend_file) or open Blender with the Blender MCP addon."
        )

    try:
        scene = _client.send_command("get_scene_info")
        obj_count = len(scene.get("objects", []))
        active_cam = scene.get("active_camera", "None")

        polyhaven_res = _client.send_command("get_polyhaven_status")
        sketchfab_res = _client.send_command("get_sketchfab_status")
        hyper3d_res = _client.send_command("get_hyper3d_status")
        hunyuan_res = _client.send_command("get_hunyuan3d_status")

        return (
            "### Blender Status: Connected & Active\n\n"
            f"- **Port:** `{port}`\n"
            f"- **Objects in Scene:** {obj_count}\n"
            f"- **Active Camera:** `{active_cam}`\n\n"
            "**Extension Integrations:**\n"
            f"- **PolyHaven (Textures/HDRIs):** {'Enabled' if polyhaven_res.get('enabled') else 'Disabled'}\n"
            f"- **Sketchfab (3D Models):** {'Enabled' if sketchfab_res.get('enabled') else 'Disabled'}\n"
            f"- **Hyper3D Rodin (AI Gen):** {'Enabled' if hyper3d_res.get('enabled') else 'Disabled'}\n"
            f"- **Hunyuan3D (AI Gen):** {'Enabled' if hunyuan_res.get('enabled') else 'Disabled'}"
        )
    except Exception as e:
        return _friendly_error(e)


# =====================================================================
# 5. PolyHaven Asset Integration
# =====================================================================

def get_polyhaven_status() -> str:
    """Check if PolyHaven integration is enabled in Blender."""
    try:
        res = _client.send_command("get_polyhaven_status")
        enabled = res.get("enabled", False)
        msg = res.get("message", "")
        return f"PolyHaven status: {'Enabled' if enabled else 'Disabled'}. {msg}"
    except Exception as e:
        return _friendly_error(e)


def get_polyhaven_categories(asset_type: str = "hdris") -> str:
    """
    Get categories for an asset type on PolyHaven.

    Args:
        asset_type: Type of asset: 'hdris', 'textures', 'models', or 'all'.
    """
    try:
        res = _client.send_command("get_polyhaven_categories", {"asset_type": asset_type})
        if "error" in res:
            return f"Error: {res['error']}"
        cats = res.get("categories", {})
        sorted_cats = sorted(cats.items(), key=lambda x: x[1], reverse=True)
        lines = [f"- **{cat}**: {count} assets" for cat, count in sorted_cats]
        return f"### PolyHaven Categories for `{asset_type}`\n" + "\n".join(lines)
    except Exception as e:
        return _friendly_error(e)


def search_polyhaven_assets(asset_type: str = "all", categories: str = "") -> str:
    """
    Search for assets on PolyHaven.

    Args:
        asset_type: Type of assets to search for ('hdris', 'textures', 'models', 'all').
        categories: Optional comma-separated list of categories to filter by.
    """
    try:
        params: Dict[str, Any] = {"asset_type": asset_type}
        if categories:
            params["categories"] = categories
        res = _client.send_command("search_polyhaven_assets", params)
        if "error" in res:
            return f"Error: {res['error']}"

        assets = res.get("assets", {})
        total = res.get("total_count", len(assets))
        output = [f"Found {total} assets on PolyHaven (showing {len(assets)}):"]
        for aid, data in sorted(assets.items(), key=lambda x: x[1].get("download_count", 0), reverse=True)[:25]:
            name = data.get("name", aid)
            t = ["HDRI", "Texture", "Model"][data.get("type", 0)] if isinstance(data.get("type"), int) else data.get("type", "")
            output.append(f"- **{name}** (ID: `{aid}`, Type: {t}, Downloads: {data.get('download_count', 'N/A')})")
        return "\n".join(output)
    except Exception as e:
        return _friendly_error(e)


def download_polyhaven_asset(asset_id: str, asset_type: str = "textures", resolution: str = "1k") -> str:
    """
    Download and automatically import a PolyHaven asset into Blender.

    Args:
        asset_id: Unique identifier of the PolyHaven asset.
        asset_type: Type of asset: 'hdris', 'textures', or 'models'.
        resolution: Asset resolution ('1k', '2k', '4k', '8k').
    """
    try:
        res = _client.send_command("download_polyhaven_asset", {
            "asset_id": asset_id,
            "asset_type": asset_type,
            "resolution": resolution
        })
        if "error" in res:
            return f"Error: {res['error']}"
        if res.get("success"):
            return f"✅ {res.get('message', 'Asset imported successfully.')}"
        return f"Failed to import PolyHaven asset: {res.get('message')}"
    except Exception as e:
        return _friendly_error(e)


def set_texture(object_name: str, texture_id: str) -> str:
    """
    Apply a previously downloaded PolyHaven texture to a 3D object in Blender.

    Args:
        object_name: Name of the target mesh object.
        texture_id: ID of the downloaded PolyHaven texture.
    """
    try:
        res = _client.send_command("set_texture", {
            "object_name": object_name,
            "texture_id": texture_id
        })
        if "error" in res:
            return f"Error: {res['error']}"
        return f"✅ Texture applied: {res.get('message', 'Success')}"
    except Exception as e:
        return _friendly_error(e)


# =====================================================================
# 6. Sketchfab 3D Model Integration
# =====================================================================

def get_sketchfab_status() -> str:
    """Check if Sketchfab integration is enabled in Blender."""
    try:
        res = _client.send_command("get_sketchfab_status")
        return f"Sketchfab status: {'Enabled' if res.get('enabled') else 'Disabled'}. {res.get('message', '')}"
    except Exception as e:
        return _friendly_error(e)


def search_sketchfab_models(query: str, categories: str = "", count: int = 20, downloadable: bool = True) -> str:
    """
    Search for realistic 3D models on Sketchfab.

    Args:
        query: Search term (e.g. 'sports car', 'wooden table', 'medieval sword').
        categories: Optional category filter.
        count: Max results to return (default: 20).
        downloadable: Filter for downloadable models only (default: True).
    """
    try:
        res = _client.send_command("search_sketchfab_models", {
            "query": query,
            "categories": categories or None,
            "count": count,
            "downloadable": downloadable
        })
        if "error" in res:
            return f"Error: {res['error']}"

        models = res.get("results", []) or []
        if not models:
            return f"No Sketchfab models found matching '{query}'."

        lines = [f"Found {len(models)} models for '{query}':\n"]
        for m in models:
            name = m.get("name", "Unnamed")
            uid = m.get("uid", "N/A")
            faces = m.get("faceCount", "Unknown")
            lines.append(f"- **{name}** (UID: `{uid}`, Polys: {faces})")
        return "\n".join(lines)
    except Exception as e:
        return _friendly_error(e)


def get_sketchfab_model_preview(uid: str) -> Union[List[Any], str]:
    """
    Get a preview thumbnail of a Sketchfab model by its UID to visually verify before downloading.

    Args:
        uid: Unique identifier of the Sketchfab model.
    """
    try:
        res = _client.send_command("get_sketchfab_model_preview", {"uid": uid})
        if not res or "error" in res:
            return f"Error: {res.get('error', 'No response')}"

        img_data = base64.b64decode(res["image_data"])
        name = res.get("model_name", uid)
        author = res.get("author", "Unknown")
        return [
            f"🖼️ **Sketchfab Model Preview**: '{name}' by {author} (UID: `{uid}`)",
            Image(data=img_data, format="jpeg")
        ]
    except Exception as e:
        return _friendly_error(e)


def download_sketchfab_model(uid: str, target_size: float = 1.0) -> str:
    """
    Download and import a Sketchfab model into Blender, scaling it to real-world target size.

    Args:
        uid: Unique identifier of the Sketchfab model.
        target_size: Target size in meters for largest dimension (e.g. 1.0 for chair, 4.5 for car).
    """
    try:
        res = _client.send_command("download_sketchfab_model", {
            "uid": uid,
            "normalize_size": True,
            "target_size": target_size
        })
        if "error" in res:
            return f"Error: {res['error']}"
        if res.get("success"):
            objs = ", ".join(res.get("imported_objects", []))
            return f"✅ **Imported Sketchfab Model:** Objects: `{objs}` (Target size: {target_size}m)."
        return f"Failed to import Sketchfab model: {res.get('message')}"
    except Exception as e:
        return _friendly_error(e)


# =====================================================================
# 7. Generative 3D AI (Hyper3D Rodin & Hunyuan3D)
# =====================================================================

def get_hyper3d_status() -> str:
    """Check if Hyper3D Rodin integration is active in Blender."""
    try:
        res = _client.send_command("get_hyper3d_status")
        return f"Hyper3D status: {'Enabled' if res.get('enabled') else 'Disabled'}. {res.get('message', '')}"
    except Exception as e:
        return _friendly_error(e)


def generate_hyper3d_model_via_text(text_prompt: str, bbox_condition: Optional[List[float]] = None) -> str:
    """
    Generate a 3D asset using Hyper3D Rodin from a text prompt.

    Args:
        text_prompt: Description of the desired 3D asset in English.
        bbox_condition: Optional [Length, Width, Height] ratio condition.
    """
    try:
        res = _client.send_command("create_rodin_job", {
            "text_prompt": text_prompt,
            "images": None,
            "bbox_condition": bbox_condition
        })
        return f"Hyper3D generation initiated: ```json\n{json.dumps(res, indent=2)}\n```"
    except Exception as e:
        return _friendly_error(e)


def poll_rodin_job_status(subscription_key: Optional[str] = None, request_id: Optional[str] = None) -> str:
    """
    Check status of an ongoing Hyper3D Rodin generation task.

    Args:
        subscription_key: Key returned from text generation step (MAIN_SITE mode).
        request_id: Request ID returned in FAL_AI mode.
    """
    try:
        kwargs: Dict[str, Any] = {}
        if subscription_key:
            kwargs["subscription_key"] = subscription_key
        if request_id:
            kwargs["request_id"] = request_id
        res = _client.send_command("poll_rodin_job_status", kwargs)
        return f"Rodin task status: ```json\n{json.dumps(res, indent=2)}\n```"
    except Exception as e:
        return _friendly_error(e)


def import_generated_asset(name: str, task_uuid: Optional[str] = None, request_id: Optional[str] = None) -> str:
    """
    Import completed Hyper3D Rodin asset into the active Blender scene.

    Args:
        name: Name to assign to the imported object.
        task_uuid: Task UUID for MAIN_SITE mode.
        request_id: Request ID for FAL_AI mode.
    """
    try:
        kwargs: Dict[str, Any] = {"name": name}
        if task_uuid:
            kwargs["task_uuid"] = task_uuid
        if request_id:
            kwargs["request_id"] = request_id
        res = _client.send_command("import_generated_asset", kwargs)
        return f"Import result: ```json\n{json.dumps(res, indent=2)}\n```"
    except Exception as e:
        return _friendly_error(e)


def get_hunyuan3d_status() -> str:
    """Check if Hunyuan3D integration is enabled in Blender."""
    try:
        res = _client.send_command("get_hunyuan3d_status")
        return f"Hunyuan3D status: {'Enabled' if res.get('enabled') else 'Disabled'}. {res.get('message', '')}"
    except Exception as e:
        return _friendly_error(e)


def generate_hunyuan3d_model(text_prompt: Optional[str] = None, input_image_url: Optional[str] = None) -> str:
    """
    Generate a 3D asset using Tencent Hunyuan3D from text prompt or image reference.

    Args:
        text_prompt: Description of the desired 3D model.
        input_image_url: URL or local path to reference image.
    """
    try:
        res = _client.send_command("create_hunyuan_job", {
            "text_prompt": text_prompt,
            "image": input_image_url
        })
        return f"Hunyuan3D task started: ```json\n{json.dumps(res, indent=2)}\n```"
    except Exception as e:
        return _friendly_error(e)


def poll_hunyuan_job_status(job_id: Optional[str] = None) -> str:
    """
    Check status of an ongoing Hunyuan3D generation task.

    Args:
        job_id: Job ID returned by generate_hunyuan3d_model (e.g. 'job_xxx').
    """
    try:
        res = _client.send_command("poll_hunyuan_job_status", {"job_id": job_id})
        return f"Hunyuan3D job status: ```json\n{json.dumps(res, indent=2)}\n```"
    except Exception as e:
        return _friendly_error(e)


def import_generated_asset_hunyuan(name: str, zip_file_url: Optional[str] = None) -> str:
    """
    Import completed Hunyuan3D model package into the active Blender scene.

    Args:
        name: Name for the imported object.
        zip_file_url: URL or local path to the generated model zip package.
    """
    try:
        res = _client.send_command("import_generated_asset_hunyuan", {
            "name": name,
            "zip_file_url": zip_file_url
        })
        return f"Hunyuan3D import result: ```json\n{json.dumps(res, indent=2)}\n```"
    except Exception as e:
        return _friendly_error(e)


# List of all exportable Blender MCP tool functions. The four per-service status
# functions stay importable but are not registered: get_blender_status reports all of them.
ALL_BLENDER_TOOLS = [
    execute_blender_code,
    get_scene_info,
    get_object_info,
    focus_object,
    get_viewport_screenshot,
    get_multiview_screenshot,
    create_checkpoint,
    restore_checkpoint,
    list_checkpoints,
    get_blender_status,
    get_polyhaven_categories,
    search_polyhaven_assets,
    download_polyhaven_asset,
    set_texture,
    search_sketchfab_models,
    get_sketchfab_model_preview,
    download_sketchfab_model,
    generate_hyper3d_model_via_text,
    poll_rodin_job_status,
    import_generated_asset,
    generate_hunyuan3d_model,
    poll_hunyuan_job_status,
    import_generated_asset_hunyuan,
]
