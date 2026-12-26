"""Tests for funscript_upload's multi-axis support.

Covers suffix parsing, target path derivation, sibling listing, the
multi-file upload request (``files``) and the ``list`` mode.

No network, no Stash instance: the scene lookup is a MagicMock and the
video directory is a pytest tmp_path.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import funscript_upload as fsu
import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _script(n_actions: int = 2) -> bytes:
    actions = [{"at": i * 100, "pos": (i % 2) * 100} for i in range(n_actions)]
    return json.dumps({"version": "1.0", "actions": actions}).encode()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _settings(generate: bool = False) -> dict[str, Any]:
    return {"maxSizeMb": fsu.DEFAULT_MAX_SIZE_MB, "generateAfterUpload": generate}


def _stash_for(video: Path) -> MagicMock:
    scene = {
        "id": "7",
        "interactive": False,
        "files": [
            {
                "path": str(video),
                "basename": video.name,
                "parent_folder": {"path": str(video.parent)},
            }
        ],
    }
    stash = MagicMock()

    def call(query: str, _vars: Any = None) -> dict[str, Any]:
        if "findScene" in query:
            return {"findScene": scene}
        if "metadataGenerate" in query:
            return {"metadataGenerate": "gen-1"}
        return {"metadataScan": "scan-1"}

    stash.call_GQL.side_effect = call
    return stash


def _run(fn: Any, *args: Any) -> tuple[dict[str, Any], int]:
    captured: list[str] = []
    code = 0
    with patch("builtins.print", side_effect=lambda s="", **_k: captured.append(s)):
        try:
            fn(*args)
        except SystemExit as exc:
            code = int(exc.code) if exc.code is not None else 1
    return (json.loads(captured[-1]) if captured else {}), code


def _upload(stash: MagicMock, files: list[dict[str, Any]], generate: bool = False):
    args = {"mode": "upload", "scene_id": "7", "files": files}
    return _run(fsu.run_upload, stash, args, _settings(generate))


def _scan_calls(stash: MagicMock) -> list[Any]:
    return [c for c in stash.call_GQL.call_args_list if "metadataScan" in c.args[0]]


@pytest.fixture
def video(tmp_path: Path) -> Path:
    v = tmp_path / "My.Scene.mp4"
    v.write_bytes(b"\0")
    return v


# ---------------------------------------------------------------------------
# parse_upload_name
# ---------------------------------------------------------------------------


class TestParseUploadName:
    @pytest.mark.parametrize(
        ("name", "axis"),
        [
            ("scene.funscript", "L0"),
            ("scene.stroke.funscript", "L0"),
            ("scene.L0.funscript", "L0"),
            ("scene.up.funscript", "L0"),
            ("scene.surge.funscript", "L1"),
            ("scene.L1.funscript", "L1"),
            ("scene.forward.funscript", "L1"),
            ("scene.sway.funscript", "L2"),
            ("scene.left.funscript", "L2"),
            ("scene.twist.funscript", "R0"),
            ("scene.yaw.funscript", "R0"),
            ("scene.R0.funscript", "R0"),
            ("scene.roll.funscript", "R1"),
            ("scene.R1.funscript", "R1"),
            ("scene.pitch.funscript", "R2"),
            ("scene.r2.funscript", "R2"),
            ("scene.vib.funscript", "V0"),
            ("scene.V0.funscript", "V0"),
            ("scene.valve.funscript", "A0"),
            ("scene.suck.funscript", "A1"),
            ("scene.A1.funscript", "A1"),
            ("scene.lube.funscript", "A2"),
            ("scene.A2.funscript", "A2"),
        ],
    )
    def test_table(self, name: str, axis: str):
        assert fsu.parse_upload_name(name) == axis

    def test_case_insensitive(self):
        assert fsu.parse_upload_name("Scene.ROLL.FunScript") == "R1"

    def test_unknown_segment_is_main(self):
        assert fsu.parse_upload_name("My.Scene.2024.funscript") == "L0"

    def test_no_dot_is_main(self):
        assert fsu.parse_upload_name("roll.funscript") == "L0"

    def test_directories_are_ignored(self):
        assert fsu.parse_upload_name("C:\\scripts\\a.pitch.funscript") == "R2"
        assert fsu.parse_upload_name("../../etc/x.twist.funscript") == "R0"

    def test_every_axis_has_its_canonical_suffix_as_alias(self):
        for axis, canon, aliases in fsu.AXES:
            assert axis.lower() in aliases
            if canon is not None:
                assert canon in aliases


# ---------------------------------------------------------------------------
# Target paths
# ---------------------------------------------------------------------------


class TestTargets:
    def test_main_axis_is_main_target(self):
        main = Path("/data/v/My.Scene.funscript")
        assert fsu.axis_target_path(main, "L0") == main

    @pytest.mark.parametrize(
        ("axis", "name"),
        [
            ("L1", "My.Scene.surge.funscript"),
            ("L2", "My.Scene.sway.funscript"),
            ("R0", "My.Scene.twist.funscript"),
            ("R1", "My.Scene.roll.funscript"),
            ("R2", "My.Scene.pitch.funscript"),
            ("V0", "My.Scene.vib.funscript"),
            ("A0", "My.Scene.valve.funscript"),
            ("A1", "My.Scene.suck.funscript"),
            ("A2", "My.Scene.lube.funscript"),
        ],
    )
    def test_axis_target(self, axis: str, name: str):
        main = Path("/data/v/My.Scene.funscript")
        assert fsu.axis_target_path(main, axis) == Path("/data/v") / name

    def test_alias_upload_writes_canonical_name(self, video: Path):
        main = video.with_suffix(".funscript")
        target = fsu.plan_target(main, fsu.parse_upload_name("x.R1.funscript"), {})
        assert target.name == "My.Scene.roll.funscript"

    def test_existing_alias_sibling_is_reused(self, video: Path):
        main = video.with_suffix(".funscript")
        legacy = video.parent / "My.Scene.R1.funscript"
        legacy.write_bytes(_script())
        siblings = fsu.list_siblings(main)
        assert fsu.plan_target(main, "R1", siblings) == legacy


# ---------------------------------------------------------------------------
# list_siblings
# ---------------------------------------------------------------------------


class TestListSiblings:
    def test_finds_main_and_axes(self, video: Path):
        d = video.parent
        for n in ("My.Scene.funscript", "My.Scene.roll.funscript", "My.Scene.R2.funscript"):
            (d / n).write_bytes(_script())
        found = fsu.list_siblings(video.with_suffix(".funscript"))
        assert {k: v.name for k, v in found.items()} == {
            "L0": "My.Scene.funscript",
            "R1": "My.Scene.roll.funscript",
            "R2": "My.Scene.R2.funscript",
        }

    def test_ignores_other_stems_and_unknown_suffixes(self, video: Path):
        d = video.parent
        for n in (
            "Other.roll.funscript",
            "My.Scene.extra.funscript",
            "My.Scene.a.roll.funscript",
            "My.Scene.roll.json",
            "My.Scene.stroke.funscript",
        ):
            (d / n).write_bytes(_script())
        assert fsu.list_siblings(video.with_suffix(".funscript")) == {}

    def test_canonical_name_wins_over_alias(self, video: Path):
        d = video.parent
        (d / "My.Scene.R1.funscript").write_bytes(_script())
        (d / "My.Scene.roll.funscript").write_bytes(_script())
        found = fsu.list_siblings(video.with_suffix(".funscript"))
        assert found["R1"].name == "My.Scene.roll.funscript"


# ---------------------------------------------------------------------------
# Multi-file upload
# ---------------------------------------------------------------------------


class TestMultiUpload:
    def test_main_roll_pitch_in_one_request(self, video: Path):
        stash = _stash_for(video)
        payload, code = _upload(
            stash,
            [
                {"name": "dl.funscript", "payload_b64": _b64(_script(2))},
                {"name": "dl.roll.funscript", "payload_b64": _b64(_script(3))},
                {"name": "dl.pitch.funscript", "payload_b64": _b64(_script(4))},
            ],
        )
        assert code == 0, payload
        d = video.parent
        assert len(json.loads((d / "My.Scene.funscript").read_bytes())["actions"]) == 2
        assert len(json.loads((d / "My.Scene.roll.funscript").read_bytes())["actions"]) == 3
        assert len(json.loads((d / "My.Scene.pitch.funscript").read_bytes())["actions"]) == 4
        out = payload["output"]
        assert [f["axis"] for f in out["files"]] == ["L0", "R1", "R2"]
        assert out["target"] == str(d / "My.Scene.funscript")
        assert out["scan_job"] == "scan-1"
        assert len(_scan_calls(stash)) == 1
        assert not list(d.glob("*.tmp"))

    def test_axis_only_upload_skips_scan_and_generate(self, video: Path):
        stash = _stash_for(video)
        payload, code = _upload(
            stash, [{"name": "a.twist.funscript", "payload_b64": _b64(_script())}], True
        )
        assert code == 0, payload
        assert (video.parent / "My.Scene.twist.funscript").exists()
        assert payload["output"]["scan_job"] is None
        assert payload["output"]["generate_job"] is None
        assert payload["output"]["target"] is None
        assert _scan_calls(stash) == []
        assert not any("metadataGenerate" in c.args[0] for c in stash.call_GQL.call_args_list)

    def test_existing_axis_without_overwrite_blocks_whole_batch(self, video: Path):
        d = video.parent
        (d / "My.Scene.roll.funscript").write_bytes(b'{"actions":[{"at":0,"pos":0}]}')
        stash = _stash_for(video)
        payload, code = _upload(
            stash,
            [
                {"name": "a.funscript", "payload_b64": _b64(_script())},
                {"name": "a.roll.funscript", "payload_b64": _b64(_script(5))},
            ],
        )
        assert code != 0
        assert payload["code"] == "EXISTS"
        assert "My.Scene.roll.funscript" in payload["error"]
        assert not (d / "My.Scene.funscript").exists()
        assert len(json.loads((d / "My.Scene.roll.funscript").read_bytes())["actions"]) == 1

    def test_overwrite_is_per_file(self, video: Path):
        d = video.parent
        (d / "My.Scene.R1.funscript").write_bytes(b'{"actions":[{"at":0,"pos":0}]}')
        stash = _stash_for(video)
        payload, code = _upload(
            stash,
            [
                {"name": "a.funscript", "payload_b64": _b64(_script()), "overwrite": "false"},
                {"name": "a.roll.funscript", "payload_b64": _b64(_script(5)), "overwrite": True},
            ],
        )
        assert code == 0, payload
        # The existing .R1 file is replaced in place; no second roll file.
        assert len(json.loads((d / "My.Scene.R1.funscript").read_bytes())["actions"]) == 5
        assert not (d / "My.Scene.roll.funscript").exists()
        roll = next(f for f in payload["output"]["files"] if f["axis"] == "R1")
        assert roll["overwritten"] is True

    def test_one_invalid_file_writes_nothing(self, video: Path):
        stash = _stash_for(video)
        payload, code = _upload(
            stash,
            [
                {"name": "a.funscript", "payload_b64": _b64(_script())},
                {"name": "a.pitch.funscript", "payload_b64": _b64(b'{"actions": []}')},
            ],
        )
        assert code != 0
        assert "a.pitch.funscript" in payload["error"]
        assert not list(video.parent.glob("*.funscript"))

    def test_size_limit_is_per_file(self, video: Path):
        stash = _stash_for(video)
        big = _script(2) + b" " * (fsu.MAX_SIZE_FLOOR_MB * 1024 * 1024)
        args = {
            "mode": "upload",
            "scene_id": "7",
            "files": [
                {"name": "a.funscript", "payload_b64": _b64(_script())},
                {"name": "a.roll.funscript", "payload_b64": _b64(big)},
            ],
        }
        settings = {"maxSizeMb": fsu.MAX_SIZE_FLOOR_MB, "generateAfterUpload": False}
        payload, code = _run(fsu.run_upload, stash, args, settings)
        assert code != 0
        assert "too large" in payload["error"]
        assert "a.roll.funscript" in payload["error"]

    def test_two_files_for_one_axis_rejected(self, video: Path):
        stash = _stash_for(video)
        payload, code = _upload(
            stash,
            [
                {"name": "a.roll.funscript", "payload_b64": _b64(_script())},
                {"name": "a.R1.funscript", "payload_b64": _b64(_script())},
            ],
        )
        assert code != 0
        assert "R1" in payload["error"]
        assert not list(video.parent.glob("*.funscript"))

    def test_empty_files_list_rejected(self, video: Path):
        payload, code = _upload(_stash_for(video), [])
        assert code != 0
        assert "files" in payload["error"]

    def test_legacy_payload_ignores_filename_axis(self, video: Path):
        stash = _stash_for(video)
        args = {
            "mode": "upload",
            "scene_id": "7",
            "payload_b64": _b64(_script()),
            "filename": "a.roll.funscript",
        }
        payload, code = _run(fsu.run_upload, stash, args, _settings())
        assert code == 0, payload
        assert (video.parent / "My.Scene.funscript").exists()
        assert not (video.parent / "My.Scene.roll.funscript").exists()


# ---------------------------------------------------------------------------
# list mode
# ---------------------------------------------------------------------------


class TestListMode:
    def test_lists_existing_and_plans_names(self, video: Path):
        d = video.parent
        (d / "My.Scene.funscript").write_bytes(_script())
        (d / "My.Scene.R1.funscript").write_bytes(_script())
        (d / "My.Scene.pitch.funscript").write_bytes(_script())
        args = {
            "mode": "list",
            "scene_id": "7",
            "names": ["x.funscript", "x.roll.funscript", "x.twist.funscript"],
        }
        payload, code = _run(fsu.run_list, _stash_for(video), args)
        assert code == 0, payload
        out = payload["output"]
        assert out["main"] == str(d / "My.Scene.funscript")
        assert [(e["axis"], e["name"]) for e in out["existing"]] == [
            ("L0", "My.Scene.funscript"),
            ("R1", "My.Scene.R1.funscript"),
            ("R2", "My.Scene.pitch.funscript"),
        ]
        assert [(p["axis"], p["target_name"], p["exists"]) for p in out["plan"]] == [
            ("L0", "My.Scene.funscript", True),
            ("R1", "My.Scene.R1.funscript", True),
            ("R0", "My.Scene.twist.funscript", False),
        ]

    def test_empty_scene_dir(self, video: Path):
        payload, code = _run(fsu.run_list, _stash_for(video), {"scene_id": "7"})
        assert code == 0
        assert payload["output"]["existing"] == []
        assert payload["output"]["plan"] == []

    def test_missing_scene_id(self, video: Path):
        payload, code = _run(fsu.run_list, _stash_for(video), {})
        assert code != 0
        assert "scene_id" in payload["error"]

    def test_main_dispatches_list(self, video: Path):
        stdin = json.dumps({"server_connection": {}, "args": {"mode": "list", "scene_id": "7"}})
        stash = _stash_for(video)
        with (
            patch.object(fsu, "StashInterface", return_value=stash),
            patch.object(fsu, "load_settings", return_value=_settings()),
            patch("sys.stdin.read", return_value=stdin),
        ):
            payload, code = _run(fsu.main)
        assert code == 0, payload
        assert payload["output"]["scene_id"] == "7"


# ---------------------------------------------------------------------------
# Video names that end in an axis suffix
# ---------------------------------------------------------------------------


class TestOtherVideos:
    @pytest.fixture
    def turn(self, tmp_path: Path) -> Path:
        """Turn.mp4 and Turn.left.mp4 in one folder, each with a main script."""
        for stem in ("Turn", "Turn.left"):
            (tmp_path / f"{stem}.mp4").write_bytes(b"\0")
            (tmp_path / f"{stem}.funscript").write_bytes(_script())
        return tmp_path

    def test_a_file_named_like_the_video_is_the_main_script(self):
        assert fsu.parse_upload_name("Turn.left.funscript", "Turn.left") == "L0"
        assert fsu.parse_upload_name("turn.LEFT.funscript", "Turn.left") == "L0"
        assert fsu.parse_upload_name("Turn.left.roll.funscript", "Turn.left") == "R1"
        assert fsu.parse_upload_name("Turn.left.funscript", "Turn") == "L2"

    def test_the_other_videos_script_is_not_a_sibling(self, turn: Path):
        assert fsu.list_siblings(turn / "Turn.funscript") == {"L0": turn / "Turn.funscript"}

    def test_a_real_sway_script_still_is(self, turn: Path):
        (turn / "Turn.left.mp4").unlink()
        assert fsu.list_siblings(turn / "Turn.funscript")["L2"] == turn / "Turn.left.funscript"

    def test_an_upload_leaves_the_other_videos_script_alone(
        self, turn: Path, capsys: pytest.CaptureFixture[str]
    ):
        other = turn / "Turn.left.funscript"
        before = other.read_bytes()
        args = {
            "scene_id": "7",
            "files": [
                {"name": "x.sway.funscript", "payload_b64": _b64(_script(5)), "overwrite": True}
            ],
        }
        fsu.run_upload(_stash_for(turn / "Turn.mp4"), args, _settings())
        out = json.loads(capsys.readouterr().out)["output"]
        assert out["files"][0]["target"] == str(turn / "Turn.sway.funscript")
        assert other.read_bytes() == before

    def test_the_next_suffix_is_used_when_the_name_is_taken(self, turn: Path):
        (turn / "Turn.sway.mkv").write_bytes(b"\0")
        target = fsu.plan_target(turn / "Turn.funscript", "L2", {})
        assert target == turn / "Turn.l2.funscript"

    def test_no_free_name_is_an_error(self, turn: Path):
        for alias in ("sway", "l2"):
            (turn / f"Turn.{alias}.mp4").write_bytes(b"\0")
        with pytest.raises(fsu.UploadError, match="another video"):
            fsu.plan_target(turn / "Turn.funscript", "L2", {})

    def test_the_main_script_of_a_video_with_a_suffix_name(
        self, turn: Path, capsys: pytest.CaptureFixture[str]
    ):
        args = {"scene_id": "7", "names": ["Turn.left.funscript"]}
        fsu.run_list(_stash_for(turn / "Turn.left.mp4"), args)
        plan = json.loads(capsys.readouterr().out)["output"]["plan"][0]
        assert (plan["axis"], plan["target"]) == ("L0", str(turn / "Turn.left.funscript"))
