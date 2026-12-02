"""Integration test for the Scene.Update.Post hook in webp_to_jpeg.

Companion to `test_via_runPluginTask`, which installs the plugin with its
hooks stripped to test the on-demand convert task. This module installs the
plugin with hooks intact and checks that setting a WEBP cover makes the hook
convert it to JPEG.

`docker cp` onto an existing directory nests the source inside it, so the
fixture deletes any earlier install of the plugin first. Otherwise the
hook-stripped manifest from the convert-task module would stay loaded. On
teardown the plugin is removed so its hook does not fire in later modules.
"""

from __future__ import annotations

import io
import tempfile
import time
from pathlib import Path

import pytest
from PIL import Image

PLUGIN_ID = "webp_to_jpeg"
ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugins" / PLUGIN_ID
PLUGINS_PATH = "/root/.stash/plugins"
JPEG_MAGIC = b"\xff\xd8\xff"


@pytest.fixture(scope="module")
def plugin_with_hooks(sandbox, client):
    """Install PythonDepManager and the plugin with its hooks."""
    with tempfile.TemporaryDirectory() as tmp:
        pdm_host = Path(tmp) / "PythonDepManager"
        sandbox.download_pythondepmanager(pdm_host)
        sandbox.exec(
            "rm", "-rf",
            f"{PLUGINS_PATH}/PythonDepManager",
            f"{PLUGINS_PATH}/{PLUGIN_ID}",
        )
        sandbox.exec("mkdir", "-p", PLUGINS_PATH)
        sandbox.copy_into(pdm_host, f"{PLUGINS_PATH}/PythonDepManager")
        sandbox.copy_into(PLUGIN_DIR, f"{PLUGINS_PATH}/{PLUGIN_ID}")
    client.reload_plugins()

    yield

    sandbox.exec("rm", "-rf", f"{PLUGINS_PATH}/{PLUGIN_ID}", check=False)
    client.reload_plugins()


def _make_webp(color=(40, 200, 80), size=(128, 128)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=90)
    return buf.getvalue()


@pytest.mark.usefixtures("plugin_with_hooks")
def test_scene_update_hook_converts_webp(client, sandbox, seeded_scene):
    scene_id = seeded_scene["id"]
    client.set_cover_raw(scene_id, "image/webp", _make_webp())

    # The hook runs as a job after Scene.Update.Post, so poll for the result.
    deadline = time.monotonic() + 30.0
    cover = b""
    while time.monotonic() < deadline:
        cover = client.fetch_cover(scene_id)
        if cover[:3] == JPEG_MAGIC:
            return
        time.sleep(0.5)

    pytest.fail(
        f"hook did not convert cover within 30s; magic={cover[:16].hex()}\n"
        f"sandbox logs:\n{sandbox.logs(tail=300)}"
    )
