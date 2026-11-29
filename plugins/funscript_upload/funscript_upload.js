/**
 * Funscript Upload — UI plugin
 *
 * Injects an "Upload funscripts" button into the scene detail toolbar.
 * When clicked:
 *   1. Opens a file picker for one or more .funscript files.
 *   2. Asks the plugin (mode "list") which axis each filename targets
 *      (`<name>.roll.funscript` -> roll, no suffix -> main) and which of
 *      those files already exist next to the video.
 *   3. Shows the plan; existing files are only replaced when their
 *      "Replace" box is ticked.
 *   4. Sends the chosen files in one runPluginOperation call (mode
 *      "upload") and shows a toast with the result.
 *
 * Requires: CommunityScriptsUILibrary (provides csLib.PathElementListener).
 */
(function () {
  "use strict";

  const PLUGIN_ID = "funscript_upload";
  const BUTTON_ID = "funscript-upload-btn";
  const MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024; // 20 MB client-side guard

  // FA 6 solid "file-arrow-up" icon — inline SVG so no external font dependency.
  // viewBox 0 0 384 512, path from Font Awesome Free 6.7.2 (CC BY 4.0).
  const ICON_SVG =
    '<svg aria-hidden="true" focusable="false" data-prefix="fas" ' +
    'data-icon="file-arrow-up" class="svg-inline--fa fa-file-arrow-up" ' +
    'role="img" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 384 512">' +
    '<path fill="currentColor" d="M64 0C28.7 0 0 28.7 0 64L0 448c0 35.3 28.7 64 ' +
    "64 64l256 0c35.3 0 64-28.7 64-64l0-288-128 0c-17.7 0-32-14.3-32-32L224 0 " +
    "64 0zM256 0l0 128 128 0L256 0zM216 408c0 13.3-10.7 24-24 24s-24-10.7-24-24" +
    "l0-102.1-31 31c-9.4 9.4-24.6 9.4-33.9 0s-9.4-24.6 0-33.9l72-72c9.4-9.4 " +
    "24.6-9.4 33.9 0l72 72c9.4 9.4 9.4 24.6 0 33.9s-24.6 9.4-33.9 0l-31-31L216 " +
    '408z"/></svg>';

  // -------------------------------------------------------------------------
  // GraphQL helpers
  //
  // csLib.callGQL drops the GraphQL "errors" array, and the plugin reports
  // failures (EXISTS, invalid funscript) as errors, so this file posts to
  // /graphql itself.
  // -------------------------------------------------------------------------

  function graphqlUrl() {
    const base = document.querySelector("base");
    const href = (base && base.getAttribute("href")) || "/";
    return href.replace(/\/?$/, "/") + "graphql";
  }

  async function gql(query, variables) {
    const res = await fetch(graphqlUrl(), {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ query, variables: variables || {} }),
    });
    let body;
    try {
      body = await res.json();
    } catch (e) {
      throw new Error(`HTTP ${res.status} from Stash`);
    }
    if (body.errors && body.errors.length) {
      throw new Error(body.errors.map((e) => e.message).join("; "));
    }
    return body.data;
  }

  // Runs the plugin synchronously and returns its "output" value.
  async function runPluginOperation(args) {
    const data = await gql(
      `mutation RunPluginOperation($plugin_id: ID!, $args: Map) {
          runPluginOperation(plugin_id: $plugin_id, args: $args)
        }`,
      { plugin_id: PLUGIN_ID, args }
    );
    return data && data.runPluginOperation;
  }

  function listScripts(sceneId, names) {
    return runPluginOperation({
      mode: "list",
      scene_id: String(sceneId),
      names: names || [],
    });
  }

  function axisLabel(entry) {
    return entry.suffix ? `${entry.suffix} (${entry.axis})` : "main (stroke)";
  }

  // -------------------------------------------------------------------------
  // Toast / status display
  // -------------------------------------------------------------------------

  function showToast(message, type) {
    // type: "success" | "error" | "info"
    const toast = document.createElement("div");
    toast.style.cssText = [
      "position:fixed",
      "bottom:24px",
      "right:24px",
      "z-index:9999",
      "padding:12px 18px",
      "border-radius:6px",
      "font-size:14px",
      "color:#fff",
      "max-width:400px",
      "word-break:break-word",
      "box-shadow:0 4px 12px rgba(0,0,0,0.4)",
      type === "error"
        ? "background:#c0392b"
        : type === "success"
        ? "background:#27ae60"
        : "background:#2980b9",
    ].join(";");
    toast.textContent = message;
    document.body.appendChild(toast);
    setTimeout(() => {
      toast.style.transition = "opacity 0.4s";
      toast.style.opacity = "0";
      setTimeout(() => toast.remove(), 450);
    }, 4000);
  }

  // -------------------------------------------------------------------------
  // Upload plan dialog
  //
  // One row per selected file: the detected axis, the file it will be
  // written to, and a "Replace" checkbox when that file already exists
  // (unchecked by default; unchecked rows are skipped). Also lists the
  // scripts the scene already has.
  //
  // Resolves to the plan rows to upload (each with .overwrite), or null if
  // the user cancelled.
  // -------------------------------------------------------------------------

  function el(tag, css, text) {
    const node = document.createElement(tag);
    if (css) node.style.cssText = css;
    if (text != null) node.textContent = text;
    return node;
  }

  function confirmPlan(listing) {
    return new Promise((resolve) => {
      const overlay = el(
        "div",
        "position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,0.6);" +
          "display:flex;align-items:center;justify-content:center"
      );
      const box = el(
        "div",
        "background:#2c2f33;color:#fff;padding:24px 28px;border-radius:8px;" +
          "max-width:640px;width:92%;font-size:14px;line-height:1.5;" +
          "max-height:85vh;overflow:auto"
      );
      box.appendChild(el("h5", "margin:0 0 12px", "Upload funscripts"));

      const existing = listing.existing || [];
      box.appendChild(
        el(
          "p",
          "margin:0 0 12px;color:#bbb",
          existing.length
            ? "This scene has: " +
                existing.map((e) => `${axisLabel(e)} — ${e.name}`).join(", ")
            : "This scene has no scripts yet."
        )
      );

      const plan = listing.plan || [];
      const byAxis = {};
      plan.forEach((p) => (byAxis[p.axis] = (byAxis[p.axis] || 0) + 1));
      const duplicate = plan.some((p) => byAxis[p.axis] > 1);

      const table = el("table", "width:100%;border-collapse:collapse;margin-bottom:16px");
      const head = el("tr");
      ["File", "Axis", "Writes", ""].forEach((h) =>
        head.appendChild(el("th", "text-align:left;padding:4px 6px;border-bottom:1px solid #555", h))
      );
      table.appendChild(head);

      const checks = [];
      plan.forEach((p) => {
        const row = el("tr");
        const cell = (text, css) =>
          row.appendChild(el("td", "padding:4px 6px;word-break:break-all;" + (css || ""), text));
        cell(p.name);
        cell(axisLabel(p), byAxis[p.axis] > 1 ? "color:#e74c3c" : "");
        cell(p.target_name);
        const last = el("td", "padding:4px 6px;white-space:nowrap");
        if (p.exists) {
          const label = el("label", "margin:0;cursor:pointer;color:#f0ad4e");
          const cb = el("input", "margin-right:4px");
          cb.type = "checkbox";
          label.appendChild(cb);
          label.appendChild(document.createTextNode("Replace"));
          last.appendChild(label);
          checks.push({ p, cb });
        } else {
          last.textContent = "new";
          checks.push({ p, cb: null });
        }
        row.appendChild(last);
        table.appendChild(row);
      });
      box.appendChild(table);

      if (duplicate) {
        box.appendChild(
          el(
            "p",
            "color:#e74c3c;margin:0 0 12px",
            "Two files map to the same axis. Select one file per axis."
          )
        );
      }

      const btnRow = el("div", "display:flex;gap:10px;justify-content:flex-end");
      const cancelBtn = el("button", "", "Cancel");
      cancelBtn.className = "btn btn-secondary";
      cancelBtn.onclick = () => {
        overlay.remove();
        resolve(null);
      };
      const okBtn = el("button", "", "Upload");
      okBtn.className = "btn btn-primary";
      const chosen = () => checks.filter((c) => !c.cb || c.cb.checked);
      const refresh = () => {
        const n = chosen().length;
        okBtn.disabled = duplicate || n === 0;
        okBtn.textContent = n === plan.length ? "Upload" : `Upload ${n} of ${plan.length}`;
      };
      checks.forEach((c) => c.cb && c.cb.addEventListener("change", refresh));
      okBtn.onclick = () => {
        overlay.remove();
        resolve(chosen().map((c) => ({ ...c.p, overwrite: !!c.cb })));
      };
      refresh();
      btnRow.appendChild(cancelBtn);
      btnRow.appendChild(okBtn);
      box.appendChild(btnRow);
      overlay.appendChild(box);
      document.body.appendChild(overlay);
    });
  }

  // -------------------------------------------------------------------------
  // Read file as base64
  // -------------------------------------------------------------------------

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        // result is "data:...;base64,<b64>" — strip the prefix.
        const b64 = reader.result.split(",")[1];
        resolve(b64);
      };
      reader.onerror = () => reject(new Error("FileReader error"));
      reader.readAsDataURL(file);
    });
  }

  // -------------------------------------------------------------------------
  // Main upload flow
  // -------------------------------------------------------------------------

  async function handleFilesSelected(fileList, sceneId) {
    const files = Array.from(fileList || []);
    if (!files.length) return;

    const notScripts = files.filter((f) => !f.name.toLowerCase().endsWith(".funscript"));
    if (notScripts.length) {
      showToast("Not a .funscript file: " + notScripts.map((f) => f.name).join(", "), "error");
      return;
    }
    const tooBig = files.filter((f) => f.size > MAX_FILE_SIZE_BYTES);
    if (tooBig.length) {
      showToast(
        "Too large (maximum is 20 MB per file): " +
          tooBig.map((f) => `${f.name} (${(f.size / 1024 / 1024).toFixed(1)} MB)`).join(", "),
        "error"
      );
      return;
    }

    let listing;
    try {
      listing = await listScripts(
        sceneId,
        files.map((f) => f.name)
      );
    } catch (e) {
      showToast("Could not read the scene's scripts: " + e.message, "error");
      return;
    }
    if (!listing || !listing.plan) {
      showToast("Funscript Upload plugin returned no plan.", "error");
      return;
    }

    const chosen = await confirmPlan(listing);
    if (!chosen || !chosen.length) return;

    const byName = new Map(files.map((f) => [f.name, f]));
    let payload;
    try {
      payload = await Promise.all(
        chosen.map(async (p) => ({
          name: p.name,
          payload_b64: await readFileAsBase64(byName.get(p.name)),
          overwrite: p.overwrite,
        }))
      );
    } catch (e) {
      showToast("Failed to read file: " + e.message, "error");
      return;
    }

    showToast(
      chosen.length === 1 ? "Uploading funscript…" : `Uploading ${chosen.length} funscripts…`,
      "info"
    );

    let result;
    try {
      result = await runPluginOperation({
        mode: "upload",
        scene_id: String(sceneId),
        files: payload,
      });
    } catch (e) {
      showToast("Upload failed: " + e.message, "error");
      return;
    }

    const written = (result && result.files) || [];
    const labels = written.map(axisLabel);
    let msg = "Uploaded " + (labels.length ? labels.join(", ") : "nothing") + ".";
    if (result && result.target && !result.scan_job) {
      msg += " Rescan the folder to mark the scene interactive.";
    }
    showToast(msg, "success");
    refreshButtonTitle(sceneId);
  }

  // -------------------------------------------------------------------------
  // Button injection
  // -------------------------------------------------------------------------

  function getSceneIdFromUrl() {
    // URL pattern: /scenes/<id>[/...]
    const match = window.location.pathname.match(/\/scenes\/(\d+)/);
    return match ? match[1] : null;
  }

  function injectButton() {
    // Avoid duplicate injection.
    if (document.getElementById(BUTTON_ID)) return;

    const sceneId = getSceneIdFromUrl();
    if (!sceneId) return;

    // Find the right-hand toolbar group (contains rating, O-counter, etc.)
    const toolbarGroups = document.querySelectorAll(".scene-toolbar-group");
    if (!toolbarGroups.length) return;
    // Append to the last toolbar group, before the operations dropdown.
    const group = toolbarGroups[toolbarGroups.length - 1];

    // Hidden file input.
    const fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.accept = ".funscript";
    fileInput.multiple = true;
    fileInput.style.display = "none";
    fileInput.id = BUTTON_ID + "-input";
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files.length) {
        handleFilesSelected(fileInput.files, sceneId);
      }
      // Reset so the same file can be re-selected.
      fileInput.value = "";
    });
    document.body.appendChild(fileInput);

    // Icon button — matches the "minimal" icon-only style used by
    // OrganizedButton / OCounterButton and other scene toolbar siblings.
    // Uses an inline FA SVG so it blends with Stash's bundled FontAwesome icons.
    const wrapper = document.createElement("span");
    wrapper.id = BUTTON_ID;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "minimal btn btn-secondary";
    btn.title = "Upload funscripts (main and axis files)";
    btn.innerHTML = ICON_SVG;
    btn.addEventListener("click", () => fileInput.click());

    wrapper.appendChild(btn);

    // Insert before the last child of the group (the operations "..." dropdown
    // wrapper), so the button sits alongside the other action icons.
    const lastChild = group.lastElementChild;
    if (lastChild) {
      group.insertBefore(wrapper, lastChild);
    } else {
      group.appendChild(wrapper);
    }
    refreshButtonTitle(sceneId);
  }

  // Shows the scene's existing scripts in the button tooltip.
  async function refreshButtonTitle(sceneId) {
    let listing;
    try {
      listing = await listScripts(sceneId);
    } catch (e) {
      console.warn("[funscript_upload] could not list scripts:", e);
      return;
    }
    const btn = document.querySelector(`#${BUTTON_ID} button`);
    if (!btn || getSceneIdFromUrl() !== String(sceneId)) return;
    const existing = (listing && listing.existing) || [];
    btn.title =
      "Upload funscripts (main and axis files)" +
      (existing.length ? "\nHas: " + existing.map(axisLabel).join(", ") : "\nNo scripts yet");
  }

  // -------------------------------------------------------------------------
  // Registration — fire on every navigation to a scene page
  // -------------------------------------------------------------------------

  csLib.PathElementListener("/scenes/", ".scene-toolbar", injectButton);
})();
