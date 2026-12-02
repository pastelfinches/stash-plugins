"""Unit tests for the hook dispatch logic in the VR Preview Flattener.

The hook fires on Scene.Update.Post for every scene mutation in the
library. The cheap-skip cases — scene not VR/AR, scene not found,
preview missing, marker still fresh — must each exit before touching
ffmpeg or any expensive code path. These tests pin that behaviour:

- Unknown trigger type → graceful skip
- hookContext.id missing → non-zero exit
- Scene not found by GraphQL → skip
- Scene without VR/AR tag → skip without ffmpeg
- Scene with VR tag but no preview file on disk → "no_preview" skip
- Scene with fresh marker → "skipped_marker" (no ffmpeg)
- Scene with stale marker → goes into flatten path (mocked)
- Dry run → "would_process"

Tests mock at boundaries: no Stash, no ffmpeg.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import vr_preview_flatten as vpf


def _default_settings() -> dict[str, Any]:
    return {**vpf.DEFAULTS, "autoFlatten": True}


def _stash_with_scene(
    scene: dict[str, Any] | None,
    *,
    generated_path: str = "/generated",
) -> MagicMock:
    """Stub StashInterface that returns the given scene from findScene
    and a configuration with the given generatedPath."""
    stash = MagicMock()
    stash.call_GQL.return_value = {"findScene": scene}
    stash.get_configuration.return_value = {
        "general": {"generatedPath": generated_path}
    }
    return stash


def _run_hook_capturing(
    stash: MagicMock,
    settings: dict[str, Any],
    args: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    """Run run_hook(), capture the JSON it prints, return (payload, exit_code)."""
    captured: list[str] = []

    def fake_print(s: str = "", **_kwargs: Any) -> None:
        captured.append(s)

    exit_code = 0
    with patch("builtins.print", side_effect=fake_print):
        try:
            vpf.run_hook(stash, settings, args)
        except SystemExit as exc:
            exit_code = int(exc.code) if exc.code is not None else 1

    payload: dict[str, Any] = {}
    if captured:
        payload = json.loads(captured[-1])
    return payload, exit_code


def _hook_args(
    *,
    trigger: str = "Scene.Update.Post",
    scene_id: int | str | None = 42,
) -> dict[str, Any]:
    ctx: dict[str, Any] = {"type": trigger, "input": {}, "inputFields": []}
    if scene_id is not None:
        ctx["id"] = scene_id
    return {"mode": "hook", "hookContext": ctx}


# ---------------------------------------------------------------------------
# Trigger / id validation
# ---------------------------------------------------------------------------


class TestHookTriggerValidation:
    def test_unknown_trigger_skips_gracefully(self):
        stash = _stash_with_scene(None)
        args = _hook_args(trigger="Studio.Update.Post")
        payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code == 0
        assert "skipped" in payload.get("output", "")
        # Never even called GraphQL
        stash.call_GQL.assert_not_called()

    def test_disabled_by_default_skips_before_graphql(self):
        stash = _stash_with_scene(None)
        payload, code = _run_hook_capturing(stash, dict(vpf.DEFAULTS), _hook_args())

        assert vpf.DEFAULTS["autoFlatten"] is False
        assert code == 0
        assert payload.get("output") == "skipped: autoFlatten is off"
        stash.call_GQL.assert_not_called()

    def test_missing_scene_id_exits_nonzero(self):
        stash = _stash_with_scene(None)
        args = _hook_args(scene_id=None)
        payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code != 0
        assert payload.get("error")
        stash.call_GQL.assert_not_called()


# ---------------------------------------------------------------------------
# Scene lookup
# ---------------------------------------------------------------------------


class TestSceneLookup:
    def test_scene_not_found_skips(self):
        stash = _stash_with_scene(None)
        args = _hook_args(scene_id=999)
        payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code == 0
        assert "skipped" in payload.get("output", "")


# ---------------------------------------------------------------------------
# Tag-based filtering
# ---------------------------------------------------------------------------


class TestTagFiltering:
    def test_non_vr_scene_skipped_without_ffmpeg(self):
        scene = {
            "id": "1",
            "title": "regular scene",
            "files": [{"path": "/tmp/x.mp4", "duration": 60, "fingerprints": []}],
            "tags": [{"id": "10", "name": "Outdoor"}],
        }
        stash = _stash_with_scene(scene)
        args = _hook_args(scene_id=1)

        with patch.object(vpf, "_ensure_ffmpeg") as ensure_ffmpeg:
            payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code == 0
        assert "not VR/AR" in payload.get("output", "")
        ensure_ffmpeg.assert_not_called()

    def test_vr_tag_proceeds_to_processing(self, tmp_path: Path):
        # Scene tagged VR, no preview file on disk → still proceeds past
        # the VR filter, lands on "no_preview" inside _process_scene.
        scene = {
            "id": "2",
            "title": "vr scene",
            "files": [
                {
                    "path": "/tmp/vr.mp4",
                    "duration": 60,
                    "fingerprints": [{"type": "oshash", "value": "AAA"}],
                }
            ],
            "tags": [{"id": "5", "name": "Virtual Reality"}],
        }
        stash = _stash_with_scene(scene, generated_path=str(tmp_path))
        args = _hook_args(scene_id=2)

        with patch.object(vpf, "_ensure_ffmpeg"):
            payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code == 0
        assert payload.get("output", "").startswith("skipped:")
        assert "no_preview" in payload.get("output", "")

    def test_blank_ar_tag_setting_does_not_match(self):
        # If the user clears augmentedRealityTag, an AR-only scene must not
        # be processed (the bulk task documents this behaviour).
        scene = {
            "id": "3",
            "title": "ar only scene",
            "files": [{"path": "/tmp/ar.mp4", "duration": 60, "fingerprints": []}],
            "tags": [{"id": "11", "name": "Augmented Reality"}],
        }
        settings = {**_default_settings(), "augmentedRealityTag": ""}
        stash = _stash_with_scene(scene)
        args = _hook_args(scene_id=3)

        payload, code = _run_hook_capturing(stash, settings, args)
        assert code == 0
        assert "not VR/AR" in payload.get("output", "")


# ---------------------------------------------------------------------------
# Marker behaviour: fresh marker = skip, stale marker = re-flatten
# ---------------------------------------------------------------------------


class TestMarkerBehaviourInHook:
    def _scene_with_preview(self, hash_: str = "HASH123") -> dict[str, Any]:
        return {
            "id": "100",
            "title": "vr w/ preview",
            "files": [
                {
                    "path": "/tmp/vr.mp4",
                    "duration": 60,
                    "fingerprints": [{"type": "oshash", "value": hash_}],
                }
            ],
            "tags": [{"id": "5", "name": "Virtual Reality"}],
        }

    def test_fresh_marker_skips_without_running_ffmpeg(self, tmp_path: Path):
        # Set up a generated/screenshots layout with a preview + fresh marker.
        screenshots = tmp_path / "screenshots"
        screenshots.mkdir()
        mp4 = screenshots / "HASH123.mp4"
        mp4.write_bytes(b"x")
        (screenshots / "HASH123.webp").write_bytes(b"y")
        vpf.write_marker(mp4)  # marker mtime >= preview mtime

        scene = self._scene_with_preview()
        stash = _stash_with_scene(scene, generated_path=str(tmp_path))
        args = _hook_args(scene_id=100)

        with (
            patch.object(vpf, "_ensure_ffmpeg"),
            patch.object(vpf, "flatten_from_source") as flatten,
        ):
            payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code == 0
        assert "skipped_marker" in payload.get("output", "")
        flatten.assert_not_called()

    def test_stale_marker_triggers_flatten(self, tmp_path: Path):
        import os

        screenshots = tmp_path / "screenshots"
        screenshots.mkdir()
        mp4 = screenshots / "HASH123.mp4"
        mp4.write_bytes(b"x")
        (screenshots / "HASH123.webp").write_bytes(b"y")
        vpf.write_marker(mp4)

        # Bump preview mtime past marker → marker is stale.
        marker = mp4.parent / f"{mp4.name}{vpf.MARKER_SUFFIX}"
        future = marker.stat().st_mtime + 5
        os.utime(mp4, (future, future))

        scene = self._scene_with_preview()
        stash = _stash_with_scene(scene, generated_path=str(tmp_path))
        args = _hook_args(scene_id=100)

        with (
            patch.object(vpf, "_ensure_ffmpeg"),
            patch.object(
                vpf, "flatten_from_source", return_value=(True, "", True)
            ) as flatten,
        ):
            payload, code = _run_hook_capturing(stash, _default_settings(), args)

        assert code == 0
        assert "flattened" in payload.get("output", "")
        flatten.assert_called_once()


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------


class TestHookDryRun:
    def test_dry_run_reports_would_flatten_without_running_ffmpeg(
        self, tmp_path: Path
    ):
        screenshots = tmp_path / "screenshots"
        screenshots.mkdir()
        mp4 = screenshots / "HASH_X.mp4"
        mp4.write_bytes(b"x")

        scene = {
            "id": "200",
            "title": "dry run scene",
            "files": [
                {
                    "path": "/tmp/vr.mp4",
                    "duration": 60,
                    "fingerprints": [{"type": "oshash", "value": "HASH_X"}],
                }
            ],
            "tags": [{"id": "5", "name": "Virtual Reality"}],
        }
        stash = _stash_with_scene(scene, generated_path=str(tmp_path))
        settings = {**_default_settings(), "dryRun": True}
        args = _hook_args(scene_id=200)

        with (
            patch.object(vpf, "_ensure_ffmpeg") as ensure_ffmpeg,
            patch.object(vpf, "flatten_from_source") as flatten,
        ):
            payload, code = _run_hook_capturing(stash, settings, args)

        assert code == 0
        assert "would flatten" in payload.get("output", "").lower()
        ensure_ffmpeg.assert_not_called()
        flatten.assert_not_called()
