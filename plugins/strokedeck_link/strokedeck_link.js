/**
 * Strokedeck Link — UI plugin
 *
 * Replaces Stash's interactive (Handy) client with deck-relay, which drives
 * strokedeck. The relay serves its browser module at
 * /deckrelay/v1/client.js on the Stash origin. When that import fails (no
 * relay route, for example off the LAN), the plugin does nothing and Stash
 * keeps its own client, or the one another plugin installed.
 *
 * Stash resolves interactiveClientProvider once, when InteractiveProvider
 * mounts, and that happens right after every plugin script has run its top
 * level. The import is async, so the provider is assigned synchronously and
 * returns a Proxy over the fallback client. The Proxy forwards everything to
 * the fallback until the import settles, then routes the IInteractiveClient
 * methods to the relay client if the import succeeded.
 *
 * Motion is driven from the videojs player, not from Stash's play/pause
 * calls: Stash sends no seek or rate events. A 500 ms poll follows the
 * current player and the scene ID in the URL, attaches the relay module to
 * the player, and sends load {scene} on every scene open.
 */
(function () {
  "use strict";

  const PLUGIN_ID = "strokedeck_link";
  const RELAY_MODULE = "/deckrelay/v1/client.js";
  const IMPORT_TIMEOUT_MS = 4000;
  const POLL_MS = 500;

  const api = window.PluginApi;
  const IU = api && api.utils && api.utils.InteractiveUtils;
  if (!IU) {
    console.warn(`[${PLUGIN_ID}] PluginApi.utils.InteractiveUtils missing (needs Stash v0.29.0 or later)`);
    return;
  }

  const log = (...a) => console.info(`[${PLUGIN_ID}]`, ...a);

  // ---- relay module probe ------------------------------------------------

  let mode = "pending"; // "pending" | "relay" | "stock"
  const relayModule = Promise.race([
    import(RELAY_MODULE).then(
      (m) => (m && typeof m.attach === "function" ? m : null),
      () => null,
    ),
    new Promise((resolve) => setTimeout(() => resolve(null), IMPORT_TIMEOUT_MS)),
  ]).then((m) => {
    mode = m ? "relay" : "stock";
    log(m ? `relay module ${m.VERSION || "?"} loaded; deck-relay drives interactive` : "no relay; leaving the stock interactive client in place");
    if (m) startSessions(m);
    return m;
  });

  // ---- shared state ------------------------------------------------------

  let offsetMs = 0; // Stash funscript offset (Settings > Interface)
  let session = null; // { player, scene, link, inline }
  let lastStatus = null;

  function sceneFromLocation() {
    const m = window.location.pathname.match(/\/scenes\/(\d+)/);
    return m ? m[1] : null;
  }

  // ---- relay sessions, one per videojs player ----------------------------

  function startSessions(relay) {
    injectStyle();
    setInterval(() => follow(relay), POLL_MS);
    follow(relay);
  }

  function livePlayer() {
    const p = IU.getPlayer && IU.getPlayer();
    if (!p || (typeof p.isDisposed === "function" && p.isDisposed())) return null;
    return p;
  }

  function follow(relay) {
    const player = livePlayer();
    const scene = sceneFromLocation();

    if (session && (session.player !== player || !scene)) {
      log("player gone; closing relay session");
      session.link.detach();
      removeBadge(session.player);
      session = null;
      lastStatus = null;
    }
    if (!player || !scene) return;

    if (!session) {
      log(`attaching to player, scene ${scene}, offset ${offsetMs} ms`);
      session = { player, scene, offset: offsetMs, inline: false, link: null };
      session.link = relay.attach(player, {
        client: "stash-ui",
        scene,
        offsetMs,
        onStatus: (st) => {
          lastStatus = st;
          renderBadge(player, st);
        },
      });
      renderBadge(player, session.link.status());
      return;
    }

    if (session.scene !== scene) {
      log(`scene ${session.scene} -> ${scene}`);
      session.scene = scene;
      session.inline = false;
      session.link.load({ scene });
    }
    if (session.offset !== offsetMs) {
      session.offset = offsetMs;
      session.link.setOffset(offsetMs);
    }
  }

  // An alternate or modified script chosen in another plugin (for example
  // StashInteractiveTools) reaches uploadScript as a blob: URL that only this
  // tab can read. Send its content inline for the current scene.
  async function loadInline(url) {
    if (!session || !url || !url.startsWith("blob:")) return;
    try {
      const res = await fetch(url);
      const fs = await res.json();
      if (!fs || !Array.isArray(fs.actions)) return;
      const scene = sceneFromLocation();
      if (!session || session.scene !== scene) return;
      log(`inline script for scene ${scene}: ${fs.actions.length} actions`);
      session.inline = true;
      session.link.load({ script: { axes: { L0: fs } } });
    } catch (e) {
      console.warn(`[${PLUGIN_ID}] could not read ${url}`, e);
    }
  }

  // ---- IInteractiveClient for relay mode ---------------------------------

  // Stash calls connect, sync and uploadScript only when the client's own
  // handyKey is non-empty, and runs initialise() only when that key changes
  // across a configure() call. The key changes on every configure until
  // connect() succeeds, then stays put. sync() must return a truthy offset,
  // because Stash connects only once config.serverOffset is set.
  class RelayClient {
    constructor() {
      this._seq = 0;
      this._key = "strokedeck-link-0";
      this._up = false;
      this._playing = false;
      this._looping = false;
    }
    get handyKey() {
      return this._key;
    }
    set handyKey(_v) {}
    get connected() {
      return this._up;
    }
    get playing() {
      return this._playing;
    }
    async configure(config) {
      if (config) {
        // Stash passes the funscript offset as `offset`; the interface
        // declares `scriptOffset`. Accept both.
        const o = config.offset !== undefined ? config.offset : config.scriptOffset;
        if (typeof o === "number" && Number.isFinite(o)) offsetMs = o;
      }
      if (!this._up) this._key = `strokedeck-link-${++this._seq}`;
    }
    async connect() {
      this._up = true;
      this._key = "strokedeck-link";
    }
    async sync() {
      return 1;
    }
    async uploadScript(funscriptPath) {
      // Scene scripts load by scene ID from the player poll, which also covers
      // scenes Stash does not mark interactive. Only a blob: URL needs action.
      await loadInline(funscriptPath);
    }
    async play() {
      this._playing = true;
    }
    async ensurePlaying() {
      this._playing = true;
    }
    async pause() {
      this._playing = false;
    }
    async setLooping(looping) {
      this._looping = !!looping;
    }
  }

  // ---- provider ----------------------------------------------------------

  const METHODS = new Set(["connect", "uploadScript", "sync", "configure", "play", "pause", "ensurePlaying", "setLooping"]);
  const PROPS = new Set(["handyKey", "connected", "playing"]);

  // StashInteractiveTools reads `interactive._handy` (the stock client's
  // thehandy instance) and calls the Handy cloud with it directly, for
  // example getSlideSettings/setSlideSettings once Stash reports the client
  // initialised. In relay mode the Handy belongs to the deck, so hand out an
  // inert stand-in: every method resolves without a request.
  const inertHandy = new Proxy(
    { connectionKey: "", estimatedServerTimeOffset: 0 },
    {
      get(target, prop) {
        if (prop in target || typeof prop === "symbol") return target[prop];
        if (prop === "then") return undefined;
        if (prop === "getSlideSettings") return async () => ({ min: 0, max: 1 });
        return async () => undefined;
      },
    },
  );

  function makeClient(opts, other) {
    const cfg = opts && opts.stashConfig && opts.stashConfig.interface;
    if (cfg && typeof cfg.funscriptOffset === "number") offsetMs = cfg.funscriptOffset;

    let fallback;
    try {
      fallback = (other || opts.defaultClientProvider)(opts);
    } catch (e) {
      console.warn(`[${PLUGIN_ID}] fallback provider failed; using Stash's default`, e);
      fallback = opts.defaultClientProvider(opts);
    }
    const relay = new RelayClient();

    return new Proxy(fallback, {
      get(target, prop) {
        if (METHODS.has(prop)) {
          if (mode === "relay") return relay[prop].bind(relay);
          if (mode === "stock") return Reflect.get(target, prop, target).bind(target);
          return async (...args) => {
            await relayModule;
            const t = mode === "relay" ? relay : target;
            return t[prop](...args);
          };
        }
        if (PROPS.has(prop) && mode === "relay") return relay[prop];
        if (prop === "_handy" && mode === "relay") return inertHandy;
        const v = Reflect.get(target, prop, target);
        return typeof v === "function" ? v.bind(target) : v;
      },
      set(target, prop, value) {
        if (PROPS.has(prop) && mode === "relay") return true;
        return Reflect.set(target, prop, value, target);
      },
    });
  }

  // Another plugin may assign interactiveClientProvider before or after this
  // one (StashInteractiveTools does, unconditionally). Keep ours in the slot
  // and use theirs as the fallback client, so load order does not matter.
  let other = IU.interactiveClientProvider;
  const ours = (opts) => makeClient(opts, other);
  try {
    Object.defineProperty(IU, "interactiveClientProvider", {
      configurable: true,
      enumerable: true,
      get: () => ours,
      set: (p) => {
        if (p !== ours) other = p;
      },
    });
  } catch (e) {
    IU.interactiveClientProvider = ours;
  }

  // ---- status badge ------------------------------------------------------

  function injectStyle() {
    if (document.getElementById(`${PLUGIN_ID}-style`)) return;
    const s = document.createElement("style");
    s.id = `${PLUGIN_ID}-style`;
    s.textContent = `
.sdl-badge {
  position: absolute; top: 8px; left: 8px; z-index: 3;
  padding: 2px 8px; border-radius: 10px;
  font: 600 11px/16px system-ui, sans-serif; color: #fff;
  background: rgba(20, 20, 20, 0.75); pointer-events: none;
  transition: opacity 0.3s;
}
.sdl-badge::before {
  content: ""; display: inline-block; width: 7px; height: 7px;
  border-radius: 50%; margin-right: 6px; vertical-align: 0;
  background: var(--sdl-dot, #888);
}
.sdl-badge[data-s="drive"] { --sdl-dot: #3ec46d; }
.sdl-badge[data-s="idle"] { --sdl-dot: #4aa3ff; }
.sdl-badge[data-s="warn"] { --sdl-dot: #f0b429; }
.sdl-badge[data-s="off"] { --sdl-dot: #888; }
.vjs-user-inactive.vjs-playing .sdl-badge[data-s="drive"] { opacity: 0; }
`;
    document.head.appendChild(s);
  }

  function badgeText(st) {
    if (!st.connected) return ["off", "Relay: connecting"];
    if (!st.deck.online) return ["off", "Deck offline"];
    if (!st.deck.accepting) return ["warn", "Deck: external motion off"];
    if (st.loaded && st.loaded.error) return ["warn", `Deck: ${st.loaded.error}`];
    if (st.loaded && st.loaded.axes.length === 0) return ["idle", "Deck: no script"];
    if (!st.loaded) return ["idle", "Deck: loading"];
    const axes = st.loaded.axes.join(" ");
    if (st.owner) return ["drive", `Deck: driving ${axes}`];
    if (st.by) return ["idle", `Deck: in use (${st.by})`];
    return ["idle", `Deck: ready ${axes} (play to drive)`];
  }

  function renderBadge(player, st) {
    const root = player.el && player.el();
    if (!root) return;
    let b = root.querySelector(".sdl-badge");
    if (!b) {
      b = document.createElement("div");
      b.className = "sdl-badge";
      root.appendChild(b);
    }
    const [s, text] = badgeText(st);
    b.dataset.s = s;
    b.textContent = text;
  }

  function removeBadge(player) {
    const root = player && player.el && player.el();
    const b = root && root.querySelector(".sdl-badge");
    if (b) b.remove();
  }

  // Debug handle: window.strokedeckLink.mode, .status()
  window.strokedeckLink = {
    get mode() {
      return mode;
    },
    status: () => lastStatus,
    scene: () => session && session.scene,
    loadInline, // test hook: the uploadScript path for blob: URLs
  };
})();
