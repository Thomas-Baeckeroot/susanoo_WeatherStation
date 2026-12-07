// Home page (index.html.py), written into the page after its content. The visitor's choices (order of the blocks
// and of the tiles in each block, hidden tiles, folded blocks) are kept in this browser only (localStorage) and
// applied as CSS rules by window.susanooHome (BOOT_SCRIPT of index.html.py, run before the first paint).
// Thumbnails: after the pictures, in one request (thumbnails.json) for the tiles shown, more when a block is
// opened; one graph.svg each if the web root has no thumbnails.json yet.
// The language chosen by the visitor is kept in a cookie instead: the server writes the pages in it.
(function () {
    "use strict";
    // Texts in the page's language and the languages offered (written into the page by index.html.py, i18n.py)
    const PAGE = window.susanooTexts || {};
    const TEXTS = PAGE.customise;
    const home = window.susanooHome;
    if (!home || !TEXTS) {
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
    // What the visitor may reorder and hide in a block: its tiles, or its photos
    const items = (parent) => Array.from((parent || document).querySelectorAll(".tile, .photo[data-sensor]"));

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

    function watchPhotos() {
        // The pictures first: the thumbnails would take the browser's connections (and the server's CPU) before
        // them. Only those shown on the first screen are waited for: the others (hidden, in a folded group, further
        // down) load when they are shown or scrolled to (loading="lazy")
        let pending = 0;
        document.querySelectorAll(".photo img").forEach((image) => {
            if (image.complete) {
                image.classList.remove("loading");
                return;
            }
            const awaited = image.offsetParent !== null && image.getBoundingClientRect().top < window.innerHeight;
            pending += awaited ? 1 : 0;
            const done = () => {
                image.classList.remove("loading");
                if (awaited && --pending <= 0) {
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
    }

    // ---- Groups of the visitor, tiles and photos moved between groups ----
    // Done here, before the page is shown: BOOT_SCRIPT hides the blocks ("arranging") while there is something to
    // move, for 1 s at most. Each tile or photo remembers its group and place in the page (data-home, data-index):
    // it goes back there when its group is deleted or the choices are reset. "Photos" is a group like the others.

    const blockByKey = (key) => blocks().find((block) => block.dataset.block === key);
    const container = (block) => block && block.querySelector(".tiles, .photos");
    const groupBlocks = () => blocks().filter(container);
    items().forEach((item, index) => {
        item.dataset.home = item.closest(".block").dataset.block;
        item.dataset.index = String(index);
    });

    function place(item, block) {
        // Among the tiles and photos of the block, in the order of the page: the visitor may reorder them after
        const list = container(block);
        const index = Number(item.dataset.index);
        const next = Array.from(list.children).find((other) => other !== item && Number(other.dataset.index) > index);
        list.insertBefore(item, next || null);
    }

    function customGroups() {
        return (prefs.groups || []).filter((group) => group &&
            typeof group.key === "string" && group.key.indexOf("u:") === 0 && typeof group.label === "string");
    }

    function createBlock(group) {
        const block = document.createElement("section");
        block.className = "block custom";
        block.dataset.block = group.key;
        const title = document.createElement("h2");
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "toggle";
        toggle.textContent = group.label;
        const count = document.createElement("span");
        count.className = "count";
        title.append(toggle, count);
        const content = document.createElement("div");
        content.className = "content";
        const list = document.createElement("div");
        list.className = "tiles";
        content.appendChild(list);
        block.append(title, content);
        blocksElement.appendChild(block);
        if (editBar.childElementCount) {
            addBlockTools(block);
        }
        return block;
    }

    function refreshBlocks() {
        // A group without tiles (or photos), or with hidden ones only, is not shown (except while customising); the
        // number of its tiles shown when folded
        blocks().forEach((block) => {
            const all = items(block);
            const visible = all.filter((tile) => !isHidden(tile)).length;
            block.classList.toggle("empty", !all.length);
            block.classList.toggle("all-hidden", all.length > 0 && !visible);
            const count = block.querySelector("h2 .count");
            if (count) {
                count.textContent = String(visible);
            }
        });
    }

    function arrange() {
        customGroups().forEach(createBlock);
        const moved = prefs.moved || {};
        items().forEach((item) => {
            const block = blockByKey(moved[item.dataset.sensor]);
            if (container(block)) {
                place(item, block);
            }
        });
        blocks().forEach(syncBlock);
        items().forEach(syncTile);
        refreshBlocks();
        root.classList.remove("arranging");
    }

    arrange();
    watchPhotos();

    function moveItem(item, key) {
        const block = blockByKey(key);
        if (!container(block) || block === item.closest(".block")) {
            return;
        }
        const name = item.dataset.sensor;
        place(item, block);
        const moved = Object.assign({}, prefs.moved);
        if (key === item.dataset.home) {
            delete moved[name];
        } else {
            moved[name] = key;
        }
        prefs.moved = moved;
        // Out of the order saved for its former group; at the end of the one of its new group, if it has one
        const order = {};
        Object.keys(prefs.tiles || {}).forEach((group) => {
            order[group] = (prefs.tiles[group] || []).filter((sensor) => sensor !== name);
        });
        if (order[key]) {
            order[key].push(name);
        }
        prefs.tiles = order;
        save();
        refreshBlocks();
        loadThumbnails();
    }

    function addGroup(label) {
        label = label.trim().slice(0, 40);
        if (!label) {
            return;
        }
        const key = "u:" + Date.now().toString(36);
        prefs.groups = customGroups().concat([{key, label}]);
        // At the top: the reason to create a group is usually favourites
        prefs.blocks = [key].concat(shown(blocks()).map((block) => block.dataset.block));
        save();
        createBlock({key, label});
        refreshBlocks();
        refreshSelects();
        window.scrollTo({top: 0});
    }

    function renameGroup(block, label) {
        label = label.trim().slice(0, 40);
        if (!label) {
            return;
        }
        prefs.groups = customGroups().map((group) => group.key === block.dataset.block ? {key: group.key, label} : group);
        block.querySelector("h2 .toggle").textContent = label;
        save();
        refreshSelects();
    }

    function removeGroup(block) {
        const key = block.dataset.block;
        items(block).forEach((item) => place(item, blockByKey(item.dataset.home)));
        const moved = Object.assign({}, prefs.moved);
        Object.keys(moved).forEach((name) => {
            if (moved[name] === key) {
                delete moved[name];
            }
        });
        prefs.moved = moved;
        prefs.groups = customGroups().filter((group) => group.key !== key);
        prefs.blocks = (prefs.blocks || []).filter((other) => other !== key);
        ["tiles", "folded"].forEach((name) => {
            if (prefs[name]) {
                prefs[name] = Object.assign({}, prefs[name]);
                delete prefs[name][key];
            }
        });
        block.remove();
        save();
        refreshBlocks();
        refreshSelects();
        loadThumbnails();
    }

    function resetAll() {
        items().forEach((item) => place(item, blockByKey(item.dataset.home)));
        blocks().filter((block) => block.classList.contains("custom")).forEach((block) => block.remove());
        prefs = {};
        save();
        blocks().forEach(syncBlock);
        items().forEach(syncTile);
        refreshBlocks();
        refreshSelects();
        syncPhotoSizes();
        loadThumbnails();
    }

    // ---- Folding, order, hidden tiles ----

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
        const tile = target.closest(".tile, .photo");  // or a photo: reordered and hidden in the same way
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
                refreshSelects();
                block.scrollIntoView({block: "nearest"});
            }
        } else if (action === "block-delete") {
            removeGroup(block);
        } else if (action === "tile-up" || action === "tile-down") {
            const list = shown(items(block));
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
            refreshBlocks();
        }
    }

    // ---- Customisation tools (built at the first use of "Personnaliser") ----

    function button(text, title, action) {
        const element = document.createElement("button");
        element.type = "button";
        element.textContent = text;
        element.title = title;
        element.setAttribute("aria-label", title);
        element.dataset.action = action;
        return element;
    }

    function textInput(className, label, value) {
        const element = document.createElement("input");
        element.type = "text";
        element.maxLength = 40;
        element.className = className;
        element.value = value || "";
        element.setAttribute("aria-label", label);
        return element;
    }

    function toolbox(tag, items) {
        const element = document.createElement(tag);
        element.className = "tools";
        items.forEach((item) => element.appendChild(item));
        return element;
    }

    function addBlockTools(block) {
        const custom = block.classList.contains("custom");
        const items = [];
        if (custom) {
            const name = textInput("group-name", TEXTS.group_name, block.querySelector("h2 .toggle").textContent);
            name.addEventListener("change", () => renameGroup(block, name.value));
            items.push(name);
        }
        items.push(button("▲", TEXTS.up, "block-up"), button("▼", TEXTS.down, "block-down"));
        if (custom) {
            items.push(button("✕", TEXTS.delete_group, "block-delete"));
        }
        if (block.querySelector(".photos")) {
            items.push(sizeSelect("photo-size", TEXTS.photo_size, TEXTS.photo_sizes));
        }
        block.querySelector("h2").appendChild(toolbox("span", items));
        const list = container(block);
        if (list) {
            const hint = document.createElement("p");
            hint.className = "empty-hint";
            hint.textContent = TEXTS.empty_group;
            list.parentNode.insertBefore(hint, list);
        }
    }

    function groupSelect() {
        const select = document.createElement("select");
        select.className = "group-select";
        select.title = TEXTS.group;
        select.setAttribute("aria-label", TEXTS.group);
        return select;
    }

    function addTileTools(tile) {
        tile.appendChild(toolbox("div", [button("◀", TEXTS.before, "tile-up"), button("▶", TEXTS.after, "tile-down"),
            button("✕", TEXTS.hide, "tile-hide"), groupSelect()]));
        syncTile(tile);
    }

    function refreshSelects() {
        // The groups in the order they are shown, as the choices of each tile's menu
        const groups = shown(groupBlocks()).map((block) => [block.dataset.block,
            block.querySelector("h2 .toggle").textContent]);
        items().forEach((item) => {
            const select = item.querySelector(".group-select");
            if (!select) {
                return;
            }
            select.textContent = "";
            groups.forEach(([key, label]) => {
                const option = document.createElement("option");
                option.value = key;
                option.textContent = label;
                select.appendChild(option);
            });
            select.value = item.closest(".block").dataset.block;
        });
    }

    function sizeSelect(className, title, labels) {
        const select = document.createElement("select");
        select.className = className;
        select.title = title;
        select.setAttribute("aria-label", title);
        Object.keys(labels).forEach((key) => {
            const option = document.createElement("option");
            option.value = key;
            option.textContent = labels[key];
            select.appendChild(option);
        });
        return select;
    }

    // The size of all the photos (prefs.photoSize, medium by default), then of each one (prefs.photoSizes)
    function allPhotosSize() {
        return TEXTS.own_sizes[prefs.photoSize] ? prefs.photoSize : "medium";
    }

    function photoSize(photo) {
        const own = (prefs.photoSizes || {})[photo.dataset.sensor];
        return TEXTS.own_sizes[own] ? own : allPhotosSize();
    }

    function syncPhotoSizes() {
        const all = blocksElement.querySelector(".photo-size");
        if (all) {
            all.value = allPhotosSize();
        }
        blocksElement.querySelectorAll(".photo[data-sensor]").forEach((photo) => {
            const own = photo.querySelector(".photo-own-size");
            if (own) {
                own.value = photoSize(photo);
            }
        });
    }

    function buildTools() {
        const hint = document.createElement("span");
        hint.textContent = TEXTS.hint;
        const name = textInput("new-group", TEXTS.new_group);
        name.placeholder = TEXTS.new_group;
        name.addEventListener("keydown", (event) => {
            if (event.key === "Enter") {
                addGroup(name.value);
                name.value = "";
            }
        });
        const create = document.createElement("span");
        create.className = "create";
        create.append(name, button(TEXTS.create, TEXTS.create, "create"));
        editBar.append(hint, create, languageSelect(), button(TEXTS.reset, TEXTS.reset, "reset"),
            button(TEXTS.done, TEXTS.done, "done"));
        blocks().forEach(addBlockTools);
        tiles().forEach(addTileTools);
        blocksElement.querySelectorAll(".photo[data-sensor]").forEach((photo) => {
            photo.appendChild(toolbox("div", [button("◀", TEXTS.before, "tile-up"),
                button("▶", TEXTS.after, "tile-down"), button("✕", TEXTS.hide, "tile-hide"), groupSelect(),
                sizeSelect("photo-own-size", TEXTS.own_size, TEXTS.own_sizes)]));
            syncTile(photo);
        });
        syncPhotoSizes();
        refreshSelects();
    }

    // ---- Language of the pages: the visitor's, kept in a cookie read by the server (i18n.py) ----

    function languageSelect() {
        const select = document.createElement("select");
        select.className = "language";
        select.title = TEXTS.language;
        select.setAttribute("aria-label", TEXTS.language);
        (PAGE.languages || []).forEach((code) => {
            const name = languageName(code);
            select.add(new Option(code === PAGE.site_language ? TEXTS.site_language.replace("{name}", name) : name,
                code));
        });
        select.value = PAGE.language;
        return select;
    }

    // A language named in itself by the browser: "Deutsch", "日本語"... (its code without Intl.DisplayNames)
    function languageName(code) {
        try {
            const name = new Intl.DisplayNames([code], {type: "language"}).of(code);
            return name.charAt(0).toLocaleUpperCase(code) + name.slice(1);
        } catch (error) {
            return code;
        }
    }

    function chooseLanguage(code) {
        // For the pages of this site (the folder of this one); none for the site's language: it may change
        const path = location.pathname.replace(/[^/]*$/, "");
        const value = code === PAGE.site_language ? "; max-age=0" : encodeURIComponent(code) + "; max-age=31536000";
        document.cookie = PAGE.cookie + "=" + value + "; path=" + path + "; SameSite=Lax";
        location.reload();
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
    blocksElement.addEventListener("change", (event) => {
        const select = event.target.closest(".group-select");
        if (select) {
            moveItem(select.closest(".tile, .photo"), select.value);
            refreshSelects();
        } else if (event.target.classList.contains("photo-size")) {
            // All the photos at this size, their own sizes forgotten
            prefs.photoSize = event.target.value;
            if (prefs.photoSize === "medium") {
                delete prefs.photoSize;
            }
            delete prefs.photoSizes;
            save();
            syncPhotoSizes();
        } else if (event.target.classList.contains("photo-own-size")) {
            const name = event.target.closest(".photo").dataset.sensor;
            const sizes = Object.assign({}, prefs.photoSizes);
            if (event.target.value === allPhotosSize()) {
                delete sizes[name];
            } else {
                sizes[name] = event.target.value;
            }
            prefs.photoSizes = sizes;
            save();
        }
    });
    editBar.addEventListener("change", (event) => {
        if (event.target.classList.contains("language")) {
            chooseLanguage(event.target.value);
        }
    });
    editBar.addEventListener("click", (event) => {
        const target = event.target.closest("button");
        const action = target && target.dataset.action;
        if (action === "create") {
            const name = editBar.querySelector(".new-group");
            addGroup(name.value);
            name.value = "";
        } else if (action === "reset") {
            resetAll();
        } else if (action === "done") {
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
