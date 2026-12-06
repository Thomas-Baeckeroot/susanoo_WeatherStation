// Home page (index.html.py), written into the page after its content. The visitor's choices (order of the blocks
// and of the tiles in each block, hidden tiles, folded blocks) are kept in this browser only (localStorage) and
// applied as CSS rules by window.susanooHome (BOOT_SCRIPT of index.html.py, run before the first paint).
// Thumbnails: after the pictures, in one request (thumbnails.json) for the tiles shown, more when a block is
// opened; one graph.svg each if the web root has no thumbnails.json yet.
(function () {
    "use strict";
    const TEXTS = {
        customise: "Personnaliser",
        done: "Terminé",
        reset: "Réinitialiser",
        hint: "Déplacez les groupes et les capteurs, masquez ceux qui ne vous intéressent pas ; un clic sur le nom " +
            "d'un groupe le replie. Ces choix restent dans ce navigateur.",
        up: "Monter le groupe",
        down: "Descendre le groupe",
        before: "Déplacer avant",
        after: "Déplacer après",
        hide: "Masquer",
        show: "Afficher",
        refreshing: "Rafraîchissement…",
    };
    const home = window.susanooHome;
    if (!home) {
        return;
    }
    const root = document.documentElement;
    const blocksElement = document.getElementById("blocks");
    const editBar = document.getElementById("edit-bar");
    const customise = document.getElementById("customise");
    let prefs = home.load();

    function save() {
        try {
            localStorage.setItem(home.KEY, JSON.stringify(prefs));
        } catch (error) {
            // Storage refused (private browsing, quota): the choices only last until the page is left
        }
        home.style.textContent = home.css(prefs);
    }

    const blocks = () => Array.from(blocksElement.children).filter((element) => element.classList.contains("block"));
    const tiles = (parent) => Array.from((parent || document).querySelectorAll(".tile"));

    // Elements in the order they are shown: CSS order (the saved choices), then the page's
    function shown(elements) {
        return elements
            .map((element, index) => ({element, index, order: parseInt(getComputedStyle(element).order, 10) || 0}))
            .sort((a, b) => a.order - b.order || a.index - b.index)
            .map((item) => item.element);
    }

    function isFolded(block) {
        const folded = prefs.folded || {};
        const key = block.dataset.block;
        return Object.prototype.hasOwnProperty.call(folded, key) ? Boolean(folded[key]) : block.dataset.folded === "1";
    }

    function isHidden(tile) {
        return (prefs.hidden || []).indexOf(tile.dataset.sensor) >= 0;
    }

    function syncBlock(block) {
        const folded = isFolded(block);
        block.classList.toggle("collapsed", folded);
        block.querySelector("h2 .toggle").setAttribute("aria-expanded", String(!folded));
    }

    function syncTile(tile) {
        const hidden = isHidden(tile);
        tile.classList.toggle("hidden", hidden);
        const button = tile.querySelector('[data-action="tile-hide"]');
        if (button) {
            button.textContent = hidden ? "+" : "✕";
            button.title = hidden ? TEXTS.show : TEXTS.hide;
            button.setAttribute("aria-label", button.title);
        }
    }

    // ---- Thumbnails ----

    const mode = document.body.dataset.thumbnails;
    const end = document.body.dataset.end;
    const requested = new Set();
    let started = false;

    function loadThumbnails() {
        if (!started) {
            return;
        }
        // Tiles shown (offsetParent: not hidden, block not folded) still without their thumbnail
        const wanted = tiles().filter((tile) => tile.querySelector(".spark") && tile.offsetParent !== null &&
            !requested.has(tile.dataset.sensor));
        if (!wanted.length) {
            return;
        }
        const names = wanted.map((tile) => tile.dataset.sensor);
        names.forEach((name) => requested.add(name));
        if (mode !== "json") {
            wanted.forEach(svgThumbnail);
            return;
        }
        const width = Math.round(wanted[0].querySelector(".spark").clientWidth) || 100;
        fetch("thumbnails.json?sensors=" + encodeURIComponent(names.join(",")) + "&end=" + end + "&width=" + width +
            "&height=40")
            .then((response) => response.json())
            .then((data) => {
                wanted.forEach((tile) => {
                    const svg = (data.svg || {})[tile.dataset.sensor];
                    if (svg) {
                        tile.querySelector(".spark").innerHTML = svg;
                    } else {
                        // Left out (a name it refuses, too many sensors, a query cut): its own graph.svg instead
                        svgThumbnail(tile);
                    }
                });
            })
            .catch(() => wanted.forEach(svgThumbnail));
    }

    function svgThumbnail(tile) {
        const image = document.createElement("img");
        image.alt = "";
        image.src = "graph.svg?sensor=" + encodeURIComponent(tile.dataset.sensor) + "&maxepoch=" + end + "&width=100";
        tile.querySelector(".spark").appendChild(image);
    }

    function startThumbnails() {
        if (!started) {
            started = true;
            loadThumbnails();
        }
    }

    // The pictures first: the thumbnails would take the browser's connections (and the server's CPU) before them
    const photos = Array.from(document.querySelectorAll(".photo img"));
    let pending = photos.filter((image) => !image.complete).length;
    photos.forEach((image) => {
        if (image.complete) {
            image.classList.remove("loading");
            return;
        }
        const done = () => {
            image.classList.remove("loading");
            if (--pending <= 0) {
                startThumbnails();
            }
        };
        image.addEventListener("load", done);
        image.addEventListener("error", done);
    });
    if (pending === 0) {
        startThumbnails();
    }
    setTimeout(startThumbnails, 5000);

    // ---- Folding, customisation ----

    blocks().forEach(syncBlock);
    tiles().forEach(syncTile);

    function move(list, element, delta) {
        const from = list.indexOf(element);
        const to = from + delta;
        if (from < 0 || to < 0 || to >= list.length) {
            return false;
        }
        list.splice(from, 1);
        list.splice(to, 0, element);
        return true;
    }

    function act(action, target) {
        const block = target.closest(".block");
        const tile = target.closest(".tile");
        if (action === "fold") {
            prefs.folded = Object.assign({}, prefs.folded, {[block.dataset.block]: !isFolded(block)});
            save();
            syncBlock(block);
            loadThumbnails();
        } else if (action === "block-up" || action === "block-down") {
            const list = shown(blocks());
            if (move(list, block, action === "block-up" ? -1 : 1)) {
                prefs.blocks = list.map((element) => element.dataset.block);
                save();
                block.scrollIntoView({block: "nearest"});
            }
        } else if (action === "tile-up" || action === "tile-down") {
            const list = shown(tiles(block));
            if (move(list, tile, action === "tile-up" ? -1 : 1)) {
                prefs.tiles = Object.assign({}, prefs.tiles, {[block.dataset.block]: list.map((t) => t.dataset.sensor)});
                save();
            }
        } else if (action === "tile-hide") {
            const hidden = (prefs.hidden || []).filter((name) => name !== tile.dataset.sensor);
            if (!isHidden(tile)) {
                hidden.push(tile.dataset.sensor);
            }
            prefs.hidden = hidden;
            save();
            syncTile(tile);
        }
    }

    function button(text, title, action) {
        const element = document.createElement("button");
        element.type = "button";
        element.textContent = text;
        element.title = title;
        element.setAttribute("aria-label", title);
        element.dataset.action = action;
        return element;
    }

    function toolbox(tag, buttons) {
        const element = document.createElement(tag);
        element.className = "tools";
        buttons.forEach((item) => element.appendChild(item));
        return element;
    }

    function buildTools() {
        const hint = document.createElement("span");
        hint.textContent = TEXTS.hint;
        editBar.append(hint, button(TEXTS.reset, TEXTS.reset, "reset"), button(TEXTS.done, TEXTS.done, "done"));
        blocks().forEach((block) => block.querySelector("h2").appendChild(toolbox("span", [
            button("▲", TEXTS.up, "block-up"), button("▼", TEXTS.down, "block-down")])));
        tiles().forEach((tile) => {
            tile.appendChild(toolbox("div", [button("◀", TEXTS.before, "tile-up"),
                button("▶", TEXTS.after, "tile-down"), button("✕", TEXTS.hide, "tile-hide")]));
            syncTile(tile);
        });
    }

    function setEditing(editing) {
        if (editing && !editBar.childElementCount) {
            buildTools();
        }
        root.classList.toggle("editing", editing);
        customise.textContent = editing ? TEXTS.done : TEXTS.customise;
        loadThumbnails();  // tiles shown again, or hidden ones shown while editing
    }

    blocksElement.addEventListener("click", (event) => {
        const target = event.target.closest("button");
        if (target && target.classList.contains("toggle")) {
            act("fold", target);
        } else if (target && target.dataset.action) {
            act(target.dataset.action, target);
        }
    });
    editBar.addEventListener("click", (event) => {
        const target = event.target.closest("button");
        if (target && target.dataset.action === "reset") {
            prefs = {};
            save();
            blocks().forEach(syncBlock);
            tiles().forEach(syncTile);
            loadThumbnails();
        } else if (target && target.dataset.action === "done") {
            setEditing(false);
        }
    });
    customise.hidden = false;
    customise.addEventListener("click", () => setEditing(!root.classList.contains("editing")));

    // ---- Refresh: visibly acknowledged while the new page is generated ----

    const refresh = document.getElementById("refresh");
    const refreshLabel = refresh.textContent;
    function refreshed() {
        refresh.classList.remove("busy");
        refresh.textContent = refreshLabel;
    }
    refresh.addEventListener("click", (event) => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return;  // opened in another tab or window: this page stays as it is
        }
        setTimeout(() => {
            refresh.classList.add("busy");
            refresh.textContent = TEXTS.refreshing;
        }, 0);
        setTimeout(refreshed, 30000);  // navigation stopped (Esc) or failed: usable again
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) {  // back to this page from the browser's cache
            refreshed();
        }
    });
})();
