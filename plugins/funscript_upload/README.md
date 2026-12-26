# Funscript Upload

Adds an **Upload funscripts** icon button to the scene detail page in the Stash UI.

Pick one or more `.funscript` files from your device. The plugin writes each one next to the video under the video's basename, with an axis suffix for multi-axis scripts (`.roll`, `.pitch`, `.twist`, and so on). When the main script changes, it triggers a metadata scan so Stash marks the scene **interactive**, and it can also start heatmap generation.

No more manually copying files via SMB or filebrowser.

## Requirements

- **CommunityScriptsUILibrary** — provides the `csLib` JavaScript helper used by the button. Install it from the Stash community source before installing this plugin.
- **Python 3.7+** in the Stash container (standard in all official Stash images).
- `stashapi` Python package — installed automatically via PythonDepManager (if installed) or via `pip` on first run.

## Installation

1. In Stash, go to **Settings → Plugins → Available Plugins → Add Source**.
2. Add:

   ```
   Name: pastelfinches
   Source URL: https://pastelfinches.github.io/stash-plugins/main/index.yml
   Local path: pastelfinches
   ```

3. Install **CommunityScriptsUILibrary** from the community source (if not already installed).
4. Install **Funscript Upload** from the pastelfinches source.
5. Reload plugins when prompted.

## Usage

1. Open a scene's detail page (`/scenes/<id>`). The button tooltip lists the scripts the scene already has.
2. Click the **file-arrow-up icon** in the scene toolbar, next to the operations menu.
3. Select one or more `.funscript` files, for example `Scene.funscript`, `Scene.roll.funscript`, and `Scene.pitch.funscript`.
4. A dialog lists each file with its detected axis and the file it will write. It also lists the scripts already next to the video.
   - A file that would replace an existing script has a **Replace** box, unchecked by default. Files left unchecked are skipped.
   - If two selected files map to the same axis, upload is disabled until you pick one.
5. Click **Upload**. A toast reports which axes were written.

The plugin validates every selected file before it writes any of them. Each file is limited to 20 MB (configurable).

## How files are named

The destination name comes from the **scene video's basename**. The uploaded filename only selects the axis: its last dot-segment before `.funscript` is matched, ignoring case, against this table (MultiFunPlayer's naming). Anything else, including no segment, is the main script.

| Axis | Recognized suffixes | Written as |
|---|---|---|
| L0 stroke (main) | none, `stroke`, `L0`, `up` | `<video stem>.funscript` |
| L1 surge | `surge`, `L1`, `forward` | `<video stem>.surge.funscript` |
| L2 sway | `sway`, `L2`, `left` | `<video stem>.sway.funscript` |
| R0 twist | `twist`, `R0`, `yaw` | `<video stem>.twist.funscript` |
| R1 roll | `roll`, `R1` | `<video stem>.roll.funscript` |
| R2 pitch | `pitch`, `R2` | `<video stem>.pitch.funscript` |
| V0 vibrate | `vib`, `V0` | `<video stem>.vib.funscript` |
| A0 valve | `valve`, `A0` | `<video stem>.valve.funscript` |
| A1 suction | `suck`, `A1` | `<video stem>.suck.funscript` |
| A2 lube | `lube`, `A2` | `<video stem>.lube.funscript` |

For a video at `/data/MyScene.mp4`, uploading `download.roll.funscript` writes `/data/MyScene.roll.funscript`. If the scene already has a file for that axis under another recognized suffix (such as `MyScene.R1.funscript`), the upload replaces that file in place instead of adding a second roll script.

Some video names end in one of these suffixes. For `Turn.left.mp4`, a file named `Turn.left.funscript` is the main script. If `Turn.mp4` is in the same folder, the plugin doesn't treat that file as its sway script. When the usual name for an axis belongs to another video, the plugin writes the next recognized suffix, such as `Turn.l2.funscript`.

Stash reads only the main script. Uploading axis files alone writes them without a rescan or heatmap generation.

## Generate heatmap after upload

The **Generate heatmap after upload** plugin setting controls whether `metadataGenerate` runs for the scene after the main script is written. The call sets only `interactiveHeatmapsSpeeds: true`, so covers, sprites, previews, phashes, and transcodes are not regenerated. If the generate call fails (for example, Stash is busy), the upload still succeeds and a warning is logged; run Generate from Settings → Tasks.

## Plugin modes

The UI calls the plugin through `runPluginOperation`, which returns the plugin's output and errors directly. The **Upload Funscript** task still accepts the original single-file arguments.

| `mode` | Arguments | Result |
|---|---|---|
| `list` | `scene_id`, optional `names` (uploaded filenames) | `existing`: scripts next to the video, per axis. `plan`: axis, target, and whether it exists for each name. |
| `upload` | `scene_id`, `files`: list of `{name, payload_b64, overwrite}` | Per-file `axis`, `target`, and `overwritten`, plus `scan_job` and `generate_job`. Fails with code `EXISTS` if a target exists and its `overwrite` is false. |
| `upload` (legacy) | `scene_id`, `payload_b64`, `overwrite` | Writes the main script only. |

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| Max upload size in MB | NUMBER | 20 | Maximum decoded funscript size in megabytes. Raise if you have very large funscripts. |

## Security

- The destination path comes from the **scene's video path** (from GraphQL) and a suffix from the fixed axis table. No text from the upload filename reaches the path, so the filename cannot cause path traversal.
- Each file is written atomically (temp file + rename), so a failed upload cannot corrupt an existing script.
- An existing script is replaced only when you tick its **Replace** box.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Button does not appear | CommunityScriptsUILibrary not installed | Install it from the community source and reload plugins |
| "scene has no associated files" error | Scene is not backed by a file (streaming-only?) | Scan the library so the file is registered |
| Scene does not flip to interactive after upload | Scan did not complete or Stash version too old | Trigger a manual rescan from Settings → Tasks |
| "Could not read the scene's scripts" | Stash older than v0.25 (no `runPluginOperation`) | Update Stash |
| An axis file was uploaded as the main script | Its suffix is not in the axis table | Rename it with a recognized suffix, such as `.roll.funscript` |
| "invalid funscript" error | File is not a valid funscript JSON | Check the file; it must have an `actions` array with `at`/`pos` entries |
| Heatmap not generated after upload | Generate call failed (Stash busy) | Run Generate from Settings → Tasks manually |
