# Strokedeck Link

Drives strokedeck through deck-relay from the Stash scene player. It replaces Stash's interactive (Handy) client wherever the relay is routed on the Stash origin, and does nothing anywhere else.

Requires Stash v0.29.0 or later (`PluginApi.utils.InteractiveUtils`). UI only: no Python, no `ui.csp` entry. The relay is same-origin at `/deckrelay/`.

## How it works

- At load the plugin imports `/deckrelay/v1/client.js`. If the import fails or takes over 4 s, the plugin stays inert and Stash keeps its own client, or the client another plugin installed. Off the LAN the relay has no route, so the import fails there.
- It assigns `interactiveClientProvider` synchronously, because Stash calls the provider once when the app mounts, right after plugin scripts run. The returned client forwards every call to the fallback client until the import settles. After a successful import, Stash's calls (`connect`, `configure`, `sync`, `uploadScript`, `play`, `pause`, `ensurePlaying`, `setLooping`) go to the relay client.
- Motion follows the videojs player (`InteractiveUtils.getPlayer()`), not Stash's `play`/`pause` calls. The relay module sends `state` on `playing`, `pause`, `seeking`, `seeked`, `ratechange`, `waiting`, and `stalled`, and every 1 s while playing.
- Every 500 ms the plugin checks the current player and the scene ID in the URL. It opens one relay session per player and sends `load {scene}` on every scene open, including scenes Stash does not mark interactive (they can still have axis files). Leaving the scene page closes the session, and the relay releases the deck.
- Stash's funscript offset (**Settings > Interface > Funscript offset**) goes to the relay as `offset_ms`. A change reaches the relay on the next `configure`.
- A status badge sits in the top-left corner of the player:

  | Badge | Meaning |
  |---|---|
  | Relay: connecting | No WebSocket to the relay yet |
  | Deck offline | The relay cannot reach the deck |
  | Deck: external motion off | The deck answers 423: external motion is switched off on the panel |
  | Deck: no script | The scene has no funscript or axis files |
  | Deck: ready L0 (play to drive) | Script loaded; this tab does not own the deck yet |
  | Deck: driving L0 R1 | This tab owns the deck; lists the loaded axes |
  | Deck: in use (stash-ui) | Another session took the deck. Pause and play to take it back. |

  The green "driving" badge fades with the player controls during playback. The other states stay visible.

## Handy key

You don't need to set a Handy key. Stash gates `connect`, `sync`, and `uploadScript` on the client's own `handyKey` property, not on the setting, and the relay client always reports a non-empty key. In relay mode **Settings > Interface** shows "Handy Connection Status: Ready" and "Server Offset: 1ms" whatever key is set. The 1 ms offset is a placeholder Stash needs before it connects. If you later use the stock Handy client from the same browser off the LAN, Stash resyncs that offset within an hour.

A real Handy key in the setting stays unused in relay mode and works as before off the LAN.

## StashInteractiveTools

You don't need to disable StashInteractiveTools. Tested with v1.2.0-alpha.15 enabled, with its haptic interface on:

- StashInteractiveTools also assigns `interactiveClientProvider`. Strokedeck Link keeps its own provider in the slot and uses the other plugin's provider as its fallback, so load order doesn't matter. Off the LAN, StashInteractiveTools works as if Strokedeck Link were not installed.
- In relay mode, StashInteractiveTools' direct Handy cloud calls (stroke-range `getSlideSettings` and `setSlideSettings` through `interactive._handy`) go to an inert stub. No request reaches handyfeeling.com while the deck drives.
- An alternate or modified script chosen in StashInteractiveTools reaches `uploadScript` as a `blob:` URL. Strokedeck Link sends that script to the relay inline as the stroke axis (L0) for the current scene, so axis files are not loaded for it. The default script loads by scene ID, with axis files.

## After an update

Reload plugins in Stash, then hard-refresh every open Stash tab. A tab keeps the client it resolved at load.

## Debugging

The browser console logs lines prefixed `[strokedeck_link]`. `window.strokedeckLink.mode` is `pending`, `relay`, or `stock`. `window.strokedeckLink.status()` returns the last relay status (connection, deck, owner, loaded axes). The relay's own view is at `/deckrelay/v1/status`.
