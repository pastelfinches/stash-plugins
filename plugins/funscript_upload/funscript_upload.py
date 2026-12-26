"""Funscript Upload — Stash plugin task.

Receives one or more base64-encoded funscripts from the Stash UI, validates
them, writes each one atomically next to the scene video, and triggers a
metadata scan when the main script changed so Stash detects the interactive
file and flips the scene to interactive=true.

Multi-axis scripts
------------------
Stash tracks one funscript per scene (``<stem>.funscript``). Players such as
MultiFunPlayer and deck-relay find the other axes as siblings named
``<stem>.<suffix>.funscript``. The uploaded filename's last dot-segment
before ``.funscript`` selects the axis from ``AXES`` (for example
``whatever.roll.funscript`` -> roll). A filename without a known suffix is
the main (stroke) script.

Security model
--------------
- The destination filename is derived from the scene's video basename (via
  GraphQL) plus a suffix taken from the fixed ``AXES`` table. The uploaded
  filename only selects a table entry; none of its text reaches the path.
- A path-traversal check confirms every computed destination sits inside
  the same directory as the video file.
- Overwrite is only allowed per file when the UI passes overwrite=true for
  that file (set after the user has confirmed it in the upload dialog).
- Each file is written to a `.tmp` sibling first, then atomically renamed
  via os.replace(), so a partial upload cannot corrupt an existing script.
  All files are validated before the first one is written.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any, NoReturn

# ---------------------------------------------------------------------------
# Fatal error helper — dual-protocol (JSON stdout + stderr)
# ---------------------------------------------------------------------------


def _emit_fatal(message: str) -> NoReturn:
    sys.stderr.write(f"\x01e\x02{message}\n")
    sys.stderr.flush()
    with contextlib.suppress(Exception):
        print(json.dumps({"output": None, "error": message}), flush=True)
    sys.exit(1)


# ---------------------------------------------------------------------------
# Dependency bootstrap
# ---------------------------------------------------------------------------


def _pip_install(python_cmd: str, packages: list[str]) -> None:
    import subprocess

    try:
        subprocess.check_call(
            [python_cmd, "-m", "pip", "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        subprocess.check_call(
            [python_cmd, "-m", "ensurepip", "--default-pip"],
            stdout=subprocess.DEVNULL,
        )
    subprocess.check_call(
        [
            python_cmd,
            "-m",
            "pip",
            "install",
            "--quiet",
            "--disable-pip-version-check",
            "--break-system-packages",
            *packages,
        ]
    )


def _deps_already_importable() -> bool:
    try:
        import stashapi  # noqa: F401

        return True
    except ImportError:
        return False


def _ensure_deps() -> None:
    if _deps_already_importable():
        return
    try:
        from PythonDepManager import ensure_import  # type: ignore
    except ImportError:
        ensure_import = None
    if ensure_import is not None:
        try:
            ensure_import("stashapi:stashapp-tools")
            if _deps_already_importable():
                return
        except Exception:  # noqa: BLE001
            pass
    _pip_install(sys.executable, ["stashapp-tools"])


try:
    _ensure_deps()
except Exception as e:  # noqa: BLE001
    _emit_fatal(f"Failed to install dependencies: {e}")

try:
    import stashapi.log as log
    from stashapi.stashapp import StashInterface
except ImportError as e:
    _emit_fatal(
        f"Missing dependency: {e.name}. Install the PythonDepManager plugin "
        "from the stashapp/CommunityScripts source, or `pip install -r "
        "requirements.txt` in the plugin directory."
    )


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PLUGIN_ID = "funscript_upload"
DEFAULT_MAX_SIZE_MB = 20
MAX_SIZE_FLOOR_MB = 1
MAX_SIZE_CEIL_MB = 500


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def load_settings(stash: StashInterface) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "maxSizeMb": DEFAULT_MAX_SIZE_MB,
        "generateAfterUpload": False,
    }
    try:
        config = stash.get_configuration()
    except Exception as e:  # noqa: BLE001
        log.warning(f"Could not load configuration: {e}. Using defaults.")
        return defaults
    plugins = (config or {}).get("plugins") or {}
    user = plugins.get(PLUGIN_ID) or {}
    merged = {**defaults, **user}
    try:
        mb = int(merged.get("maxSizeMb") or 0)
    except (TypeError, ValueError):
        mb = 0
    if mb < MAX_SIZE_FLOOR_MB or mb > MAX_SIZE_CEIL_MB:
        mb = DEFAULT_MAX_SIZE_MB
    merged["maxSizeMb"] = mb
    merged["generateAfterUpload"] = bool(merged.get("generateAfterUpload", False))
    return merged


# ---------------------------------------------------------------------------
# GraphQL helpers
# ---------------------------------------------------------------------------

_FIND_SCENE_QUERY = """
query FindScene($id: ID!) {
  findScene(id: $id) {
    id
    interactive
    files {
      path
      basename
      parent_folder {
        path
      }
    }
  }
}
"""

_METADATA_SCAN_MUTATION = """
mutation MetadataScan($input: ScanMetadataInput!) {
  metadataScan(input: $input)
}
"""

_METADATA_GENERATE_MUTATION = """
mutation MetadataGenerate($input: GenerateMetadataInput!) {
  metadataGenerate(input: $input)
}
"""


def find_scene(stash: StashInterface, scene_id: str) -> dict[str, Any] | None:
    data = stash.call_GQL(_FIND_SCENE_QUERY, {"id": scene_id})
    return (data or {}).get("findScene")


def trigger_scan(stash: StashInterface, directory: str) -> str | None:
    """Trigger a metadata scan of *directory* and return the job ID."""
    try:
        data = stash.call_GQL(
            _METADATA_SCAN_MUTATION,
            {"input": {"paths": [directory]}},
        )
        job_id = (data or {}).get("metadataScan")
        return str(job_id) if job_id is not None else None
    except Exception as e:  # noqa: BLE001
        log.warning(f"Failed to trigger metadata scan: {e}")
        return None


def trigger_generate(stash: StashInterface, scene_id: str) -> str | None:
    """Trigger heatmap-only generation for *scene_id* and return the job ID.

    Sets only ``interactiveHeatmapsSpeeds: true``; all other generation
    options (covers, sprites, previews, phashes, transcodes, etc.) are
    explicitly set to false so nothing extra is regenerated.
    """
    input_vars: dict[str, Any] = {
        "sceneIDs": [scene_id],
        "covers": False,
        "sprites": False,
        "previews": False,
        "imagePreviews": False,
        "markers": False,
        "markerImagePreviews": False,
        "markerScreenshots": False,
        "transcodes": False,
        "forceTranscodes": False,
        "phashes": False,
        "interactiveHeatmapsSpeeds": True,
        "imagePhashes": False,
        "imageThumbnails": False,
        "clipPreviews": False,
    }
    try:
        data = stash.call_GQL(
            _METADATA_GENERATE_MUTATION,
            {"input": input_vars},
        )
        job_id = (data or {}).get("metadataGenerate")
        return str(job_id) if job_id is not None else None
    except Exception as e:  # noqa: BLE001
        log.warning(f"Failed to trigger heatmap generation for scene {scene_id}: {e}")
        return None


# ---------------------------------------------------------------------------
# Funscript validation
# ---------------------------------------------------------------------------

# Maximum bytes we will accept before even attempting to parse.
# This is checked AFTER base64-decode, on the raw bytes.


def validate_funscript(payload: bytes, max_bytes: int) -> tuple[bool, str]:
    """Validate that *payload* looks like a well-formed funscript.

    Returns (ok, reason).  reason is non-empty only when ok is False.
    """
    if len(payload) > max_bytes:
        mb = len(payload) / (1024 * 1024)
        cap = max_bytes / (1024 * 1024)
        return False, f"funscript too large ({mb:.1f} MB > {cap:.0f} MB cap)"

    try:
        doc = json.loads(payload)
    except json.JSONDecodeError as e:
        return False, f"not valid JSON: {e}"

    if not isinstance(doc, dict):
        return False, "funscript must be a JSON object at the top level"

    actions = doc.get("actions")
    if actions is None:
        return False, "funscript is missing the 'actions' field"
    if not isinstance(actions, list):
        return False, "'actions' must be a JSON array"
    if len(actions) == 0:
        return False, "'actions' array is empty — not a valid funscript"

    # Spot-check: first entry should have 'at' (milliseconds) and 'pos' (0-100).
    first = actions[0]
    if not isinstance(first, dict):
        return False, "'actions' entries must be JSON objects"
    if "at" not in first or "pos" not in first:
        return False, "first action entry is missing 'at' or 'pos' key"

    return True, ""


# ---------------------------------------------------------------------------
# Path derivation + traversal check
# ---------------------------------------------------------------------------


def derive_target_path(scene: dict[str, Any]) -> tuple[Path | None, str]:
    """Compute the destination .funscript path from the scene's primary file.

    Returns (path, error_reason).  path is None on error.
    """
    files: list[dict[str, Any]] = scene.get("files") or []
    if not files:
        return None, "scene has no associated files"

    primary = files[0]
    video_path_str: str = primary.get("path") or ""
    if not video_path_str:
        return None, "scene primary file has no path"

    video_path = Path(video_path_str)
    # Derive target: same directory, same stem, .funscript extension.
    target = video_path.with_suffix(".funscript")

    # Traversal guard: target must be in the same directory as the video.
    # This is inherently satisfied because we use video_path.with_suffix(),
    # but we verify explicitly in case the video path itself is malformed.
    if target.parent != video_path.parent:
        return None, (
            f"computed target path {target} escapes the video directory "
            f"{video_path.parent} — refusing to write"
        )

    return target, ""


# ---------------------------------------------------------------------------
# Axis suffixes (MultiFunPlayer naming, see docs/STASH_INTEGRATION.md)
# ---------------------------------------------------------------------------

# (axis id, suffix written to disk, every suffix recognised for the axis).
# The stroke axis is the main script: it is written without a suffix.
AXES: tuple[tuple[str, str | None, tuple[str, ...]], ...] = (
    ("L0", None, ("stroke", "l0", "up")),
    ("L1", "surge", ("surge", "l1", "forward")),
    ("L2", "sway", ("sway", "l2", "left")),
    ("R0", "twist", ("twist", "r0", "yaw")),
    ("R1", "roll", ("roll", "r1")),
    ("R2", "pitch", ("pitch", "r2")),
    ("V0", "vib", ("vib", "v0")),
    ("A0", "valve", ("valve", "a0")),
    ("A1", "suck", ("suck", "a1")),
    ("A2", "lube", ("lube", "a2")),
)
MAIN_AXIS = "L0"
_AXIS_BY_SUFFIX: dict[str, str] = {
    alias: axis for axis, _canon, aliases in AXES for alias in aliases
}
_CANONICAL_SUFFIX: dict[str, str | None] = {axis: canon for axis, canon, _ in AXES}
_FUNSCRIPT_EXT = ".funscript"
# Stash's default video extensions.
_VIDEO_EXTS = frozenset(
    ".m4v .mp4 .mov .wmv .avi .mpg .mpeg .rmvb .rm .flv .asf .mkv .webm .f4v".split()
)


def axis_for_suffix(suffix: str) -> str | None:
    """Return the axis id for *suffix* (case-insensitive), or None if unknown."""
    return _AXIS_BY_SUFFIX.get(suffix.lower())


def parse_upload_name(filename: str, video_stem: str = "") -> str:
    """Return the axis id the uploaded *filename* targets.

    Only the basename counts. The last dot-segment before ``.funscript`` is
    looked up in ``AXES``; anything unknown (or no segment at all) is the
    main stroke script. A file named exactly like the video is the main
    script, also when the video's own name ends in a suffix (``Turn.left``).
    """
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(_FUNSCRIPT_EXT):
        base = base[: -len(_FUNSCRIPT_EXT)]
    if video_stem and base.lower() == video_stem.lower():
        return MAIN_AXIS
    if "." not in base:
        return MAIN_AXIS
    return axis_for_suffix(base.rsplit(".", 1)[1]) or MAIN_AXIS


def axis_target_path(main_target: Path, axis: str) -> Path:
    """Return the canonical path for *axis* given the main script path."""
    suffix = _CANONICAL_SUFFIX[axis]
    if suffix is None:
        return main_target
    return main_target.parent / f"{main_target.stem}.{suffix}{_FUNSCRIPT_EXT}"


def _other_video_stems(main_target: Path) -> set[str]:
    """Stems of the other videos in the directory of *main_target*.

    ``Turn.left.funscript`` is the main script of ``Turn.left.mp4`` if that
    video exists, and not the sway script of ``Turn.mp4``.
    """
    try:
        entries = list(main_target.parent.iterdir())
    except OSError:
        return set()
    stems = {e.stem for e in entries if e.suffix.lower() in _VIDEO_EXTS}
    return stems - {main_target.stem}


def list_siblings(main_target: Path) -> dict[str, Path]:
    """Map axis id -> existing script path for the scene of *main_target*.

    Looks at ``<stem>.funscript`` and ``<stem>.<suffix>.funscript`` in the
    video directory. The stem match is exact; the suffix match ignores case.
    When several files name the same axis, the canonical name wins, then
    the alphabetically first. Main scripts of other videos are left out.
    """
    found: dict[str, Path] = {}
    if main_target.is_file():
        found[MAIN_AXIS] = main_target
    prefix = main_target.stem + "."
    others = _other_video_stems(main_target)
    try:
        entries = sorted(main_target.parent.iterdir())
    except OSError:
        return found
    for entry in entries:
        name = entry.name
        if not name.startswith(prefix) or not name.lower().endswith(_FUNSCRIPT_EXT):
            continue
        middle = name[len(prefix) : -len(_FUNSCRIPT_EXT)]
        if not middle or "." in middle or not entry.is_file():
            continue
        axis = axis_for_suffix(middle)
        if axis is None or axis == MAIN_AXIS:
            # A ".stroke.funscript" sibling is not what Stash reads; the
            # main script is always <stem>.funscript.
            continue
        if entry.stem in others:
            continue
        if axis not in found or entry == axis_target_path(main_target, axis):
            found[axis] = entry
    return found


def plan_target(main_target: Path, axis: str, siblings: dict[str, Path]) -> Path:
    """Return where an upload for *axis* goes.

    An existing sibling for the axis is replaced in place (so ``.R1`` stays
    ``.R1`` and no second roll file appears); otherwise the canonical name
    is used. If that name belongs to another video, the axis's next
    recognised suffix is used instead.
    """
    if axis == MAIN_AXIS:
        return main_target
    if axis in siblings:
        return siblings[axis]
    canonical = axis_target_path(main_target, axis)
    others = _other_video_stems(main_target)
    aliases = next(a for ax, _canon, a in AXES if ax == axis)
    names = [canonical.name]
    names += [f"{main_target.stem}.{alias}{_FUNSCRIPT_EXT}" for alias in aliases]
    for name in names:
        target = main_target.parent / name
        if target.stem not in others:
            return target
    raise UploadError(f"every file name for axis {axis} belongs to another video")


# ---------------------------------------------------------------------------
# Atomic file write
# ---------------------------------------------------------------------------


def atomic_write(target: Path, data: bytes) -> None:
    """Write *data* to *target* atomically via a temp sibling + rename."""
    tmp = target.with_suffix(".funscript.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(Exception):
            tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Upload task
# ---------------------------------------------------------------------------


class UploadError(Exception):
    """A user-facing upload failure; *code* lets the UI tell cases apart."""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


def _coerce_bool(raw: Any) -> bool:
    # Stash's Map scalar may serialise booleans as JSON booleans *or* as the
    # string "true"/"false" depending on version.  Coerce defensively so that
    # the string "false" is not misread as True.
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in {"false", "0", "no", "", "none"}


def _fail(err: str, code: str | None = None) -> NoReturn:
    log.error(err)
    out: dict[str, Any] = {"output": None, "error": err}
    if code:
        out["code"] = code
    print(json.dumps(out))
    sys.exit(1)


def _upload_entries(args: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise the request into a list of {name, payload_b64, overwrite}.

    New callers send ``files``: a list of maps.  The original single-file
    form (``payload_b64`` + ``overwrite``) is still accepted and treated as
    the main script.
    """
    files = args.get("files")
    if files is None:
        payload_b64 = str(args.get("payload_b64") or "").strip()
        if not payload_b64:
            raise UploadError("payload_b64 is required")
        return [
            {
                "name": str(args.get("filename") or "upload.funscript"),
                "payload_b64": payload_b64,
                "overwrite": _coerce_bool(args.get("overwrite", False)),
            }
        ]
    if not isinstance(files, list) or not files:
        raise UploadError("files must be a non-empty list")
    entries: list[dict[str, Any]] = []
    for idx, f in enumerate(files):
        if not isinstance(f, dict):
            raise UploadError(f"files[{idx}] must be a map")
        name = str(f.get("name") or "").strip()
        if not name:
            raise UploadError(f"files[{idx}]: name is required")
        payload_b64 = str(f.get("payload_b64") or "").strip()
        if not payload_b64:
            raise UploadError(f"{name}: payload_b64 is required")
        entries.append(
            {
                "name": name,
                "payload_b64": payload_b64,
                "overwrite": _coerce_bool(f.get("overwrite", False)),
            }
        )
    return entries


def _resolve_main_target(stash: StashInterface, scene_id: str) -> tuple[dict[str, Any], Path]:
    scene = find_scene(stash, scene_id)
    if scene is None:
        raise UploadError(f"scene {scene_id} not found")
    target, path_err = derive_target_path(scene)
    if target is None:
        raise UploadError(path_err)
    return scene, target


def run_upload(
    stash: StashInterface,
    args: dict[str, Any],
    settings: dict[str, Any],
) -> None:
    """Execute the upload task.

    Expected args keys
    ------------------
    scene_id : str  — Stash scene ID
    files    : list — maps of {name, payload_b64, overwrite}; ``name`` is the
                      uploaded filename and selects the axis (see ``AXES``)

    Legacy single-file form: ``payload_b64`` + ``overwrite`` instead of
    ``files``; it always targets the main script.

    The metadata scan (and the optional heatmap generate, controlled by the
    plugin setting ``generateAfterUpload``) only runs when the main script
    was written. Stash does not read axis files.
    """
    scene_id: str = str(args.get("scene_id") or "").strip()
    if not scene_id:
        _fail("scene_id is required")
    try:
        result = _do_upload(stash, scene_id, args, settings)
    except UploadError as e:
        _fail(str(e), e.code)
    log.info(f"Scene {scene_id}: upload complete — {result}")
    print(json.dumps({"output": result}))


def _do_upload(
    stash: StashInterface,
    scene_id: str,
    args: dict[str, Any],
    settings: dict[str, Any],
) -> dict[str, Any]:
    entries = _upload_entries(args)
    legacy = args.get("files") is None
    max_bytes = settings["maxSizeMb"] * 1024 * 1024
    generate_after: bool = bool(settings.get("generateAfterUpload", False))

    # 1. Decode and validate every file before touching the disk.
    for entry in entries:
        name = entry["name"]
        try:
            entry["payload"] = base64.b64decode(entry["payload_b64"], validate=False)
        except Exception as e:
            raise UploadError(f"{name}: could not base64-decode payload: {e}") from e
        ok, reason = validate_funscript(entry["payload"], max_bytes)
        if not ok:
            raise UploadError(f"{name}: invalid funscript: {reason}")
    log.progress(0.25)

    # 2. Resolve axes and destinations from the scene's primary file.
    scene, main_target = _resolve_main_target(stash, scene_id)
    already_interactive: bool = bool(scene.get("interactive"))
    seen_axes: dict[str, str] = {}
    for entry in entries:
        name = entry["name"]
        axis = MAIN_AXIS if legacy else parse_upload_name(name, main_target.stem)
        if axis in seen_axes:
            raise UploadError(
                f"{name} and {seen_axes[axis]} both target axis {axis} — upload one of them"
            )
        seen_axes[axis] = name
        entry["axis"] = axis
        log.info(f"Scene {scene_id}: {name} ({len(entry['payload'])} bytes) -> axis {axis}")
    siblings = list_siblings(main_target)
    for entry in entries:
        target = plan_target(main_target, entry["axis"], siblings)
        if target.parent != main_target.parent:
            raise UploadError(
                f"computed target path {target} escapes the video directory "
                f"{main_target.parent} — refusing to write"
            )
        entry["target"] = target
        entry["existed"] = target.exists()
    log.progress(0.4)

    # 3. Refuse the whole batch if any file would replace one unconfirmed.
    blocked = [e for e in entries if e["existed"] and not e["overwrite"]]
    if blocked:
        paths = ", ".join(str(e["target"]) for e in blocked)
        raise UploadError(
            f"a funscript already exists at {paths} — pass overwrite=true to replace it",
            code="EXISTS",
        )

    # 4. Atomic writes.
    written: list[dict[str, Any]] = []
    for entry in entries:
        target = entry["target"]
        try:
            atomic_write(target, entry["payload"])
        except Exception as e:
            done = ", ".join(w["target"] for w in written) or "none"
            raise UploadError(
                f"failed to write funscript to {target}: {e} (already written: {done})"
            ) from e
        log.info(f"Scene {scene_id}: wrote {entry['axis']} script to {target}")
        written.append(
            {
                "name": entry["name"],
                "axis": entry["axis"],
                "suffix": _CANONICAL_SUFFIX[entry["axis"]],
                "target": str(target),
                "overwritten": entry["existed"],
            }
        )
    log.progress(0.7)

    main_entry = next((w for w in written if w["axis"] == MAIN_AXIS), None)

    # 5. Rescan only when the main script changed; axis files are invisible
    #    to Stash.
    job_id: str | None = None
    generate_job_id: str | None = None
    if main_entry is not None:
        directory = str(main_target.parent)
        job_id = trigger_scan(stash, directory)
        if job_id:
            log.info(f"Scene {scene_id}: metadata scan triggered (job {job_id}) on {directory}")
        else:
            log.warning(
                f"Scene {scene_id}: could not trigger metadata scan — "
                "rescan the directory manually to enable interactive mode"
            )
        log.progress(0.85)

        if generate_after:
            generate_job_id = trigger_generate(stash, scene_id)
            if generate_job_id:
                log.info(f"Scene {scene_id}: heatmap generation triggered (job {generate_job_id})")
            else:
                log.warning(
                    f"Scene {scene_id}: could not trigger heatmap generation — "
                    "run Generate from Settings → Tasks to generate the heatmap manually"
                )
    else:
        log.info(f"Scene {scene_id}: main script unchanged — no rescan needed")

    log.progress(1.0)
    return {
        "scene_id": scene_id,
        "files": written,
        "target": main_entry["target"] if main_entry else None,
        "was_interactive": already_interactive,
        "overwritten": bool(main_entry and main_entry["overwritten"]),
        "scan_job": job_id,
        "generate_job": generate_job_id,
    }


# ---------------------------------------------------------------------------
# List task
# ---------------------------------------------------------------------------


def run_list(stash: StashInterface, args: dict[str, Any]) -> None:
    """Report the scene's existing scripts and, optionally, an upload plan.

    Expected args keys
    ------------------
    scene_id : str        — Stash scene ID
    names    : list[str]  — optional uploaded filenames to plan targets for

    Output: ``{"scene_id", "main", "existing": [{axis, suffix, name, path,
    size}], "plan": [{name, axis, suffix, target, exists}]}``.
    """
    scene_id: str = str(args.get("scene_id") or "").strip()
    if not scene_id:
        _fail("scene_id is required")
    try:
        _scene, main_target = _resolve_main_target(stash, scene_id)
    except UploadError as e:
        _fail(str(e), e.code)

    siblings = list_siblings(main_target)
    order = [axis for axis, _c, _a in AXES]
    existing = []
    for axis in sorted(siblings, key=order.index):
        path = siblings[axis]
        try:
            size = path.stat().st_size
        except OSError:
            size = None
        existing.append(
            {
                "axis": axis,
                "suffix": _CANONICAL_SUFFIX[axis],
                "name": path.name,
                "path": str(path),
                "size": size,
            }
        )

    raw_names = args.get("names") or []
    if not isinstance(raw_names, list):
        raw_names = [raw_names]
    plan = []
    for raw in raw_names:
        name = str(raw)
        axis = parse_upload_name(name, main_target.stem)
        try:
            target = plan_target(main_target, axis, siblings)
        except UploadError as e:
            _fail(f"{name}: {e}", e.code)
        plan.append(
            {
                "name": name,
                "axis": axis,
                "suffix": _CANONICAL_SUFFIX[axis],
                "target": str(target),
                "target_name": target.name,
                "exists": target.exists(),
            }
        )

    print(
        json.dumps(
            {
                "output": {
                    "scene_id": scene_id,
                    "main": str(main_target),
                    "existing": existing,
                    "plan": plan,
                }
            }
        )
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    raw = sys.stdin.read()
    if not raw.strip():
        log.error("No input received on stdin.")
        print(json.dumps({"output": None, "error": "no stdin input"}))
        sys.exit(1)

    try:
        plugin_input = json.loads(raw)
    except json.JSONDecodeError as e:
        log.error(f"Invalid JSON on stdin: {e}")
        print(json.dumps({"output": None, "error": "invalid json on stdin"}))
        sys.exit(1)

    conn = plugin_input.get("server_connection") or {}
    args = plugin_input.get("args") or {}
    mode = args.get("mode", "upload")

    stash = StashInterface(conn)
    settings = load_settings(stash)

    runners = {
        "upload": lambda: run_upload(stash, args, settings),
        "list": lambda: run_list(stash, args),
    }
    runner = runners.get(mode)
    if runner is not None:
        try:
            runner()
        except SystemExit:
            raise
        except Exception as e:
            log.error(f"{mode} task failed: {e}")
            print(json.dumps({"output": None, "error": str(e)}))
            sys.exit(1)
    else:
        log.error(f"Unknown mode: {mode}")
        print(json.dumps({"output": None, "error": f"unknown mode: {mode}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
