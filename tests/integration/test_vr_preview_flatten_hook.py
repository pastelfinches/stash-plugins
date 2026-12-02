"""Integration test for the Scene.Update.Post hook in vr_preview_flatten.

Runs the real hook inside the Stash sandbox container. The seeded sample
video is not SBS VR, which does not matter: the filter crops whatever it is
given. What is checked is the hook's gating and its marker handling:

1. autoFlatten off (default): tagging a scene "Virtual Reality" writes no marker.
2. autoFlatten on: the hook flattens the preview and writes `<preview>.vr_flat_v2`.
3. Stale marker: a preview newer than its marker gets re-flattened.

The tests are order-dependent and share one module-scoped scene.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

import pytest

PLUGIN_ID = "vr_preview_flatten"
VR_TAG = "Virtual Reality"
MARKER_SUFFIX = ".vr_flat_v2"
ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "plugins" / PLUGIN_ID
POLL_TIMEOUT = 90.0


def _logs(sandbox) -> str:
    return f"sandbox logs:\n{sandbox.logs(tail=300)}"


def _configure(client, settings: dict) -> None:
    # configurePlugin replaces the whole plugin config, so always send all keys.
    client.gql(
        "mutation C($id: ID!, $input: Map!) { configurePlugin(plugin_id: $id, input: $input) }",
        {"id": PLUGIN_ID, "input": settings},
    )


def _set_tags(client, scene_id: str, tag_ids: list[str]) -> None:
    client.gql(
        "mutation U($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }",
        {"input": {"id": scene_id, "tag_ids": tag_ids}},
    )


def _wait_for_queue_idle(client, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        queue = client.gql("query { jobQueue { id status } }").get("jobQueue") or []
        if not any(j["status"] in {"READY", "RUNNING", "STOPPING"} for j in queue):
            return
        time.sleep(0.5)
    raise TimeoutError("job queue did not drain")


def _marker_mtime(sandbox, marker: str) -> float | None:
    res = sandbox.exec("stat", "-c", "%Y", marker, check=False)
    if res.returncode != 0:
        return None
    return float(res.stdout.strip())


def _wait_for_marker(sandbox, marker: str, newer_than: float | None = None) -> float:
    deadline = time.monotonic() + POLL_TIMEOUT
    while time.monotonic() < deadline:
        mtime = _marker_mtime(sandbox, marker)
        if mtime is not None and (newer_than is None or mtime > newer_than):
            return mtime
        time.sleep(1.0)
    pytest.fail(f"marker {marker} not (re)written within {POLL_TIMEOUT}s\n{_logs(sandbox)}")


@pytest.fixture(scope="module")
def plugin_installed(sandbox, client):
    """Install the plugin with its hook, plus stashapp-tools, and an ffmpeg check."""
    if sandbox.exec("which", "ffmpeg", check=False).returncode != 0:
        pytest.skip("sandbox image has no ffmpeg on PATH")
    with tempfile.TemporaryDirectory() as tmp:
        plugin_host = Path(tmp) / PLUGIN_ID
        shutil.copytree(PLUGIN_DIR, plugin_host)
        sandbox.exec("mkdir", "-p", "/root/.stash/plugins")
        sandbox.copy_into(plugin_host, f"/root/.stash/plugins/{PLUGIN_ID}")
    sandbox.exec(
        "python3", "-m", "pip", "install", "--quiet", "--break-system-packages",
        "stashapp-tools",
    )  # fmt: skip
    client.reload_plugins()
    return True


@pytest.fixture(scope="module")
def vr_tag_id(client) -> str:
    found = client.gql(
        "query F($f: TagFilterType) { findTags(tag_filter: $f) { tags { id name } } }",
        {"f": {"name": {"value": VR_TAG, "modifier": "EQUALS"}}},
    )["findTags"]["tags"]
    if found:
        return found[0]["id"]
    return client.gql(
        "mutation T($input: TagCreateInput!) { tagCreate(input: $input) { id } }",
        {"input": {"name": VR_TAG}},
    )["tagCreate"]["id"]


@pytest.fixture(scope="module")
def preview_path(client, sandbox, seeded_scene, plugin_installed) -> str:
    """Generate a preview for the seeded scene and return its path in the container."""
    scene_id = seeded_scene["id"]
    # A fresh sandbox has no generated/tmp dir, and Stash's generator needs it.
    sandbox.exec("mkdir", "-p", "/root/.stash/generated/tmp", "/root/.stash/generated/screenshots")
    _set_tags(client, scene_id, [])
    _configure(client, {"autoFlatten": False})
    job = client.gql(
        "mutation G($input: GenerateMetadataInput!) { metadataGenerate(input: $input) }",
        {
            "input": {
                "sceneIDs": [scene_id],
                "previews": True,
                "overwrite": True,
                "previewOptions": {
                    "previewSegments": 1,
                    "previewSegmentDuration": 0.5,
                    "previewExcludeStart": "0",
                    "previewExcludeEnd": "0",
                },
            }
        },
    )["metadataGenerate"]
    client.wait_for_job(job, timeout=120)
    res = sandbox.exec("find", "/root/.stash/generated/screenshots", "-name", "*.mp4", check=False)
    previews = [p for p in res.stdout.split() if p]
    if not previews:
        pytest.fail(f"Stash generated no preview mp4\n{_logs(sandbox)}")
    assert len(previews) == 1, f"expected one preview, found {previews}"
    return previews[0]


def test_hook_off_by_default_writes_no_marker(
    client, sandbox, seeded_scene, vr_tag_id, preview_path
):
    marker = preview_path + MARKER_SUFFIX
    sandbox.exec("rm", "-f", marker)
    _configure(client, {"autoFlatten": False})

    _set_tags(client, seeded_scene["id"], [vr_tag_id])
    _wait_for_queue_idle(client)
    time.sleep(3.0)  # let any late hook subprocess finish

    assert _marker_mtime(sandbox, marker) is None, (
        f"marker written with autoFlatten off\n{_logs(sandbox)}"
    )


def test_hook_on_writes_marker(client, sandbox, seeded_scene, vr_tag_id, preview_path):
    marker = preview_path + MARKER_SUFFIX
    sandbox.exec("rm", "-f", marker)
    _configure(client, {"autoFlatten": True})

    # Drop and re-add the tag so the update is a real change.
    _set_tags(client, seeded_scene["id"], [])
    _wait_for_queue_idle(client)
    sandbox.exec("rm", "-f", marker)
    _set_tags(client, seeded_scene["id"], [vr_tag_id])

    _wait_for_marker(sandbox, marker)
    assert sandbox.exec("test", "-s", preview_path, check=False).returncode == 0, (
        "preview is empty after flatten"
    )


def test_stale_marker_is_reflattened(client, sandbox, seeded_scene, vr_tag_id, preview_path):
    marker = preview_path + MARKER_SUFFIX
    _configure(client, {"autoFlatten": True})
    _set_tags(client, seeded_scene["id"], [vr_tag_id])
    _wait_for_queue_idle(client)
    old = _wait_for_marker(sandbox, marker)

    # Make the marker old and the preview newer than marker + 2s slack.
    sandbox.exec("touch", "-d", f"@{int(old) - 600}", marker)
    sandbox.exec("touch", preview_path)
    stale = _marker_mtime(sandbox, marker)
    assert stale is not None
    _set_tags(client, seeded_scene["id"], [])
    _wait_for_queue_idle(client)
    _set_tags(client, seeded_scene["id"], [vr_tag_id])

    _wait_for_marker(sandbox, marker, newer_than=stale)


def test_cleanup(client, seeded_scene):
    _set_tags(client, seeded_scene["id"], [])
    _configure(client, {"autoFlatten": False})
