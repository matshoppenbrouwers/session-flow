(function () {
  "use strict";

  // Every value from the records is rendered as text. Links come only from the hrefs the
  // generator built from fixed file names, and are checked again before use.
  var SVG = "http://www.w3.org/2000/svg";
  var data = JSON.parse(document.getElementById("board-data").textContent);
  var items = data.items;
  var stateRank = {};
  data.states.forEach(function (name, index) { stateRank[name] = index; });
  var priorityRank = {};
  data.priorities.forEach(function (name, index) { priorityRank[name] = index; });
  var bySeq = {};
  items.forEach(function (item) { bySeq[item.seq] = item; });

  var LABELS = {
    captured: "Captured", accepted: "Accepted", active: "Active", blocked: "Blocked",
    done: "Done", deferred: "Deferred", cancelled: "Cancelled"
  };
  var OPEN = ["captured", "accepted", "active", "blocked"];
  var VIEWS = [
    { id: "all", label: "All items", test: function () { return true; } },
    { id: "open", label: "Open", test: function (item) { return OPEN.indexOf(item.lifecycle) >= 0; } },
    { id: "claimed", label: "Claimed", test: isClaimed },
    { id: "parked", label: "Parked", test: function (item) { return item.lifecycle === "deferred"; } },
    { id: "done", label: "Done", test: function (item) { return item.lifecycle === "done" || item.lifecycle === "cancelled"; } }
  ];
  var SORTS = [
    { id: "order", label: "Sequence order" },
    { id: "state", label: "State" },
    { id: "priority", label: "Priority" },
    { id: "kind", label: "Kind" },
    { id: "changed", label: "Last change" }
  ];
  var DEFAULTS = { layout: "board", view: "all", q: "", state: "", priority: "", kind: "", origin: "", sort: "order", dir: "", item: "", theme: "", live: "" };
  var ui = readHash();
  var opener = null;
  var detailOpen = false;

  // ---- small DOM helpers -------------------------------------------------

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function add(parent) {
    for (var i = 1; i < arguments.length; i++) {
      var child = arguments[i];
      if (child === null || child === undefined || child === false) { continue; }
      parent.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return parent;
  }

  function clear(node) {
    while (node.firstChild) { node.removeChild(node.firstChild); }
    return node;
  }

  function button(className, text, onClick) {
    var node = el("button", className, text);
    node.type = "button";
    if (onClick) { node.addEventListener("click", onClick); }
    return node;
  }

  function safeHref(href) {
    if (typeof href !== "string") { return null; }
    if (/^[A-Za-z0-9._~\/%-]+$/.test(href) && href.indexOf("//") !== 0) { return href; }
    if (/^file:\/\/\/[A-Za-z0-9._~\/%:-]*$/.test(href)) { return href; }
    return null;
  }

  function chip(text, tone) {
    return el("span", "chip" + (tone ? " " + tone : ""), text);
  }

  function stateIcon(lifecycle) {
    var svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", "0 0 14 14");
    svg.setAttribute("class", "state-icon " + lifecycle);
    svg.setAttribute("aria-hidden", "true");
    function shape(name, attributes) {
      var node = document.createElementNS(SVG, name);
      Object.keys(attributes).forEach(function (key) { node.setAttribute(key, attributes[key]); });
      svg.appendChild(node);
    }
    var ring = { cx: "7", cy: "7", r: "5.5", fill: "none", stroke: "currentColor", "stroke-width": "1.5" };
    if (lifecycle === "captured") {
      ring["stroke-dasharray"] = "2 1.6";
      shape("circle", ring);
    } else if (lifecycle === "accepted") {
      shape("circle", ring);
    } else if (lifecycle === "active") {
      shape("circle", ring);
      shape("path", { d: "M7 3.5 A3.5 3.5 0 0 1 7 10.5 Z", fill: "currentColor" });
    } else if (lifecycle === "blocked") {
      shape("circle", { cx: "7", cy: "7", r: "6", fill: "currentColor" });
      shape("rect", { x: "3.5", y: "6.1", width: "7", height: "1.8", rx: "0.6", fill: "var(--surface)" });
    } else if (lifecycle === "done") {
      shape("circle", { cx: "7", cy: "7", r: "6", fill: "currentColor" });
      shape("path", { d: "M4.3 7.2 L6.2 9 L9.8 5.2", fill: "none", stroke: "var(--surface)", "stroke-width": "1.6", "stroke-linecap": "round", "stroke-linejoin": "round" });
    } else if (lifecycle === "deferred") {
      shape("circle", ring);
      shape("rect", { x: "5", y: "4.6", width: "1.4", height: "4.8", fill: "currentColor" });
      shape("rect", { x: "7.6", y: "4.6", width: "1.4", height: "4.8", fill: "currentColor" });
    } else {
      shape("circle", ring);
      shape("path", { d: "M5 5 L9 9 M9 5 L5 9", stroke: "currentColor", "stroke-width": "1.5", "stroke-linecap": "round" });
    }
    return svg;
  }

  function stateLabel(lifecycle) {
    var wrap = el("span", "state");
    add(wrap, stateIcon(lifecycle), el("span", "state-text " + lifecycle, LABELS[lifecycle] || lifecycle));
    return wrap;
  }

  function initials(actor) {
    var name = String(actor).replace(/^[a-z]+:/i, "");
    var parts = name.split(/[^A-Za-z0-9]+/).filter(Boolean);
    var letters = parts.length > 1 ? parts[0][0] + parts[1][0] : name.slice(0, 2);
    return letters.toUpperCase() || "?";
  }

  function avatar(actor) {
    var hash = 0;
    for (var i = 0; i < actor.length; i++) { hash = (hash * 31 + actor.charCodeAt(i)) % 6; }
    var node = el("span", "avatar h" + hash, initials(actor));
    node.setAttribute("title", "Claimed by " + actor);
    node.setAttribute("aria-label", "Claimed by " + actor);
    return node;
  }

  // ---- derived values -----------------------------------------------------

  function claimActors(item) {
    var actors = [];
    if (item.claim && item.claim.actor) { actors.push(item.claim.actor); }
    item.tasks.forEach(function (task) {
      if (task.claim && task.claim.actor && actors.indexOf(task.claim.actor) < 0) { actors.push(task.claim.actor); }
    });
    return actors;
  }

  function isClaimed(item) { return claimActors(item).length > 0; }

  function evidenceChip(item) {
    var summary = item.evidence_summary;
    if (summary.current_fail) { return chip("Evidence fails", "bad"); }
    if (summary.current_pass) { return chip("Evidence passes", "ok"); }
    if (summary.stale) { return chip("Evidence stale", "warn"); }
    return null;
  }

  function haystack(item) {
    var parts = [item.seq, item.title, item.scope, item.body, item.lifecycle, item.priority, item.kind, item.origin]
      .concat(item.annotations, item.notes, claimActors(item));
    item.tasks.forEach(function (task) { parts.push(task.name, task.title); });
    return parts.filter(function (part) { return typeof part === "string"; }).join("\n").toLowerCase();
  }
  items.forEach(function (item) { item._search = haystack(item); });

  function viewById(id) {
    for (var i = 0; i < VIEWS.length; i++) { if (VIEWS[i].id === id) { return VIEWS[i]; } }
    return VIEWS[0];
  }

  function filtered() {
    var view = viewById(ui.view);
    var words = ui.q.toLowerCase().split(/\s+/).filter(Boolean);
    return items.filter(function (item) {
      if (!view.test(item)) { return false; }
      if (ui.state && item.lifecycle !== ui.state) { return false; }
      if (ui.priority && item.priority !== ui.priority) { return false; }
      if (ui.kind && item.kind !== ui.kind) { return false; }
      if (ui.origin && item.origin !== ui.origin) { return false; }
      return words.every(function (word) { return item._search.indexOf(word) >= 0; });
    });
  }

  function compareBy(sort) {
    function rank(table, key) { return key in table ? table[key] : 99; }
    var byOrder = function (a, b) { return a.order - b.order || (a.seq < b.seq ? -1 : a.seq > b.seq ? 1 : 0); };
    if (sort === "state") { return function (a, b) { return rank(stateRank, a.lifecycle) - rank(stateRank, b.lifecycle) || byOrder(a, b); }; }
    if (sort === "priority") { return function (a, b) { return rank(priorityRank, a.priority) - rank(priorityRank, b.priority) || byOrder(a, b); }; }
    if (sort === "kind") { return function (a, b) { return (a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0) || byOrder(a, b); }; }
    if (sort === "changed") {
      return function (a, b) {
        if (a.last_change === b.last_change) { return byOrder(a, b); }
        if (!a.last_change) { return 1; }
        if (!b.last_change) { return -1; }
        return a.last_change < b.last_change ? 1 : -1;
      };
    }
    return byOrder;
  }

  function sorted(list) {
    var result = list.slice().sort(compareBy(ui.sort));
    return ui.dir === "desc" ? result.reverse() : result;
  }

  // ---- URL hash state -----------------------------------------------------

  function readHash() {
    var state = {};
    Object.keys(DEFAULTS).forEach(function (key) { state[key] = DEFAULTS[key]; });
    var params = new URLSearchParams(location.hash.replace(/^#/, ""));
    Object.keys(DEFAULTS).forEach(function (key) {
      var value = params.get(key);
      if (value !== null) { state[key] = value; }
    });
    if (state.layout !== "list") { state.layout = "board"; }
    return state;
  }

  function writeHash() {
    var params = new URLSearchParams();
    Object.keys(DEFAULTS).forEach(function (key) {
      if (ui[key] !== DEFAULTS[key]) { params.set(key, ui[key]); }
    });
    var hash = params.toString();
    history.replaceState(null, "", hash ? "#" + hash : location.pathname + location.search);
  }

  function update(changes) {
    Object.keys(changes).forEach(function (key) { ui[key] = changes[key]; });
    writeHash();
    render();
  }

  // ---- chrome: sidebar, top bar, filters ----------------------------------

  function renderSidebar() {
    document.getElementById("project").textContent = data.project;
    var nav = clear(document.getElementById("views"));
    VIEWS.forEach(function (view) {
      var link = button("view-link", null, function () { update({ view: view.id }); });
      add(link, el("span", null, view.label), el("span", "count", items.filter(view.test).length));
      link.setAttribute("aria-current", String(ui.view === view.id));
      nav.appendChild(link);
    });
    var legend = clear(document.getElementById("legend"));
    data.states.forEach(function (name) {
      var count = items.filter(function (item) { return item.lifecycle === name; }).length;
      var row = el("li");
      add(row, stateLabel(name), el("span", "count", count));
      legend.appendChild(row);
    });
  }

  function select(label, key, options) {
    var wrap = el("label", "filter");
    var control = el("select");
    options.forEach(function (option) {
      var node = el("option", null, option[1]);
      node.value = option[0];
      control.appendChild(node);
    });
    control.value = ui[key];
    control.addEventListener("change", function () {
      var change = {};
      change[key] = control.value;
      update(change);
    });
    add(wrap, label, control);
    return wrap;
  }

  function renderFilters(count) {
    var bar = clear(document.getElementById("filters"));
    var any = [["", "Any"]];
    add(bar,
      select("State", "state", any.concat(data.states.map(function (name) { return [name, LABELS[name] || name]; }))),
      select("Priority", "priority", any.concat(data.priorities.map(function (name) { return [name, name]; }))),
      select("Kind", "kind", any.concat([["tasks", "Has tasks"], ["compact", "Compact"]])),
      select("Origin", "origin", any.concat([["requested", "Requested"], ["auto", "Auto"]])),
      select("Sort", "sort", SORTS.map(function (sort) { return [sort.id, sort.label]; })));
    var active = ui.q || ui.state || ui.priority || ui.kind || ui.origin || ui.view !== "all";
    if (active) {
      bar.appendChild(button("clear", "Clear filters", function () {
        document.getElementById("search").value = "";
        update({ q: "", state: "", priority: "", kind: "", origin: "", view: "all" });
      }));
    }
    add(bar, el("span", "summary", count + " of " + items.length + " items"));
  }

  function renderTopbar() {
    document.getElementById("layout-board").setAttribute("aria-pressed", String(ui.layout === "board"));
    document.getElementById("layout-list").setAttribute("aria-pressed", String(ui.layout === "list"));
    var live = document.getElementById("live");
    live.setAttribute("aria-pressed", String(ui.live === "1"));
    document.getElementById("theme").textContent = currentTheme() === "dark" ? "Light" : "Dark";
  }

  function currentTheme() {
    if (ui.theme === "dark" || ui.theme === "light") { return ui.theme; }
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function applyTheme() {
    document.documentElement.setAttribute("data-theme", currentTheme());
  }

  // ---- board and list ----------------------------------------------------

  function card(item, columnStates) {
    var node = button("card", null, function () { openDetail(item.seq, node); });
    node.setAttribute("data-seq", item.seq);
    node.setAttribute("aria-current", String(ui.item === item.seq));
    var top = el("div", "card-top");
    add(top, el("span", "seq", item.seq), chip(item.priority, "priority " + item.priority.toLowerCase()));
    var actors = claimActors(item);
    if (actors.length) { top.appendChild(avatar(actors[0])); }
    var meta = el("div", "card-meta");
    if (columnStates[0] !== item.lifecycle) { meta.appendChild(chip(LABELS[item.lifecycle] || item.lifecycle, item.lifecycle === "blocked" ? "bad" : "")); }
    if (item.task_counts.total) {
      var progress = el("span", "progress");
      var bar = el("span", "bar");
      var fill = el("span");
      bar.appendChild(fill);
      fill.style.width = Math.round(100 * item.task_counts.done / item.task_counts.total) + "%";
      add(progress, bar, item.task_counts.done + "/" + item.task_counts.total);
      progress.setAttribute("title", item.task_counts.done + " of " + item.task_counts.total + " tasks done");
      meta.appendChild(progress);
    }
    add(meta,
      evidenceChip(item),
      item.acceptance.stale ? chip("Scope changed", "warn") : null,
      item.needs_breakdown ? chip("Needs breakdown") : null,
      item.origin === "auto" ? chip("auto", "accent") : null,
      item.delivery && item.delivery.delivered_at ? chip("Delivered", "ok") : null);
    add(node, top, el("div", "card-title", item.title || "(untitled)"));
    if (meta.firstChild) { node.appendChild(meta); }
    return node;
  }

  function cardList(list, states) {
    var wrap = el("div", "cards");
    if (!list.length) { wrap.appendChild(el("div", "empty", "No items")); }
    list.forEach(function (item) { wrap.appendChild(card(item, states)); });
    return wrap;
  }

  function renderBoard(list) {
    var root = el("div");
    var board = el("div", "board");
    data.columns.forEach(function (column) {
      var members = list.filter(function (item) { return column.states.indexOf(item.lifecycle) >= 0; });
      var section = el("section", "column");
      section.setAttribute("aria-label", column.label);
      var head = el("div", "column-head");
      add(head, stateIcon(column.states[0]), el("span", null, column.label), el("span", "count", members.length));
      add(section, head, cardList(members, column.states));
      board.appendChild(section);
    });
    root.appendChild(board);
    var parked = list.filter(function (item) { return data.parked.states.indexOf(item.lifecycle) >= 0; });
    var section = el("section", "parked");
    section.setAttribute("aria-label", data.parked.label);
    var head = el("div", "parked-head");
    var title = el("h2");
    add(title, stateIcon("deferred"), data.parked.label + " · " + parked.length);
    add(head, title, el("p", null, data.parked.note));
    add(section, head, cardList(parked, data.parked.states));
    root.appendChild(section);
    return root;
  }

  var COLUMNS = [
    { id: "order", label: "ID" },
    { id: null, label: "Title" },
    { id: "state", label: "State" },
    { id: "priority", label: "Priority" },
    { id: "kind", label: "Kind", optional: true },
    { id: null, label: "Tasks" },
    { id: null, label: "Claim" },
    { id: null, label: "Evidence", optional: true },
    { id: "changed", label: "Last change", optional: true }
  ];

  function renderList(list) {
    if (!list.length) { return el("div", "empty", "No items match these filters."); }
    var table = el("table", "list");
    var head = el("thead");
    var headRow = el("tr");
    COLUMNS.forEach(function (column) {
      var th = el("th", column.optional ? "optional" : null);
      th.setAttribute("scope", "col");
      if (column.id) {
        if (ui.sort === column.id) { th.setAttribute("aria-sort", ui.dir === "desc" ? "descending" : "ascending"); }
        th.appendChild(button(null, column.label, function () {
          update({ sort: column.id, dir: ui.sort === column.id && ui.dir !== "desc" ? "desc" : "" });
        }));
      } else {
        th.textContent = column.label;
        th.classList.add("plain");
      }
      headRow.appendChild(th);
    });
    head.appendChild(headRow);
    var body = el("tbody");
    list.forEach(function (item) {
      var row = el("tr");
      row.setAttribute("aria-current", String(ui.item === item.seq));
      var open = button("row-title", item.title || "(untitled)", function (event) {
        event.stopPropagation();
        openDetail(item.seq, open);
      });
      row.addEventListener("click", function () { openDetail(item.seq, open); });
      var actors = claimActors(item);
      var claimCell = el("td", "nowrap");
      if (actors.length) { add(claimCell, avatar(actors[0]), " ", el("span", "muted", actors[0])); } else { claimCell.appendChild(el("span", "muted", "—")); }
      var evidenceCell = el("td", "optional");
      add(evidenceCell, evidenceChip(item) || el("span", "muted", "—"));
      add(row,
        add(el("td", "nowrap"), el("span", "seq", item.seq)),
        add(el("td", "title"), open, item.origin === "auto" ? " " : null, item.origin === "auto" ? chip("auto", "accent") : null),
        add(el("td", "nowrap"), stateLabel(item.lifecycle)),
        add(el("td"), chip(item.priority, "priority " + item.priority.toLowerCase())),
        el("td", "muted optional", item.kind === "tasks" ? "Tasks" : "Compact"),
        el("td", "nowrap muted", item.task_counts.total ? item.task_counts.done + "/" + item.task_counts.total : "—"),
        claimCell,
        evidenceCell,
        el("td", "nowrap muted mono optional", item.last_change || "—"));
      body.appendChild(row);
    });
    add(table, head, body);
    return table;
  }

  // ---- detail ------------------------------------------------------------

  function section(title) {
    var wrap = el("section");
    wrap.appendChild(el("h3", null, title));
    return wrap;
  }

  function keyValues(pairs) {
    var list = el("dl", "kv");
    pairs.forEach(function (pair) {
      if (pair[1] === null || pair[1] === undefined || pair[1] === "") { return; }
      add(list, el("dt", null, pair[0]), add(el("dd"), typeof pair[1] === "object" && pair[1].nodeType ? pair[1] : String(pair[1])));
    });
    return list;
  }

  function pathList(paths) {
    var list = el("ul", "paths");
    paths.forEach(function (path) { list.appendChild(el("li", null, path)); });
    return list;
  }

  function genericValue(value) {
    return typeof value === "string" ? value : JSON.stringify(value);
  }

  function copyText(text, control) {
    function done() {
      control.textContent = "Copied";
      control.classList.add("copied");
      setTimeout(function () { control.textContent = "Copy"; control.classList.remove("copied"); }, 1400);
    }
    function fallback() {
      var area = el("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.className = "visually-hidden";
      document.body.appendChild(area);
      area.select();
      try { document.execCommand("copy"); } catch (error) { /* the command stays visible to copy by hand */ }
      document.body.removeChild(area);
      done();
    }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else {
      fallback();
    }
  }

  function commandRow(label, text) {
    var row = el("div", "command");
    row.setAttribute("data-command", text);
    var copy = button("copy", "Copy", function () { copyText(text, copy); });
    copy.setAttribute("aria-label", "Copy " + text);
    add(row, el("span", "label", label), el("code", null, text), copy);
    return row;
  }

  function claimBlock(claim) {
    return keyValues([
      ["Actor", claim.actor],
      ["Claimed at", claim.claimed_at],
      ["Coordinator", claim.coordinator],
      ["Host", claim.host],
      ["Paths", claim.allowed_paths.length ? pathList(claim.allowed_paths) : null]
    ]);
  }

  function resultBlock(result) {
    return keyValues([["Outcome", result.outcome], ["Summary", result.summary], ["Recorded at", result.recorded_at]]);
  }

  function evidenceTable(entries) {
    var table = el("table", "evidence");
    var head = el("tr");
    ["Criteria", "Result", "Against current scope", "Recorded"].forEach(function (name) { head.appendChild(el("th", null, name)); });
    table.appendChild(add(el("thead"), head));
    var body = el("tbody");
    entries.forEach(function (entry) {
      var tone = entry.result === "pass" ? "ok" : entry.result === "fail" ? "bad" : "warn";
      var recorded = el("td", "muted");
      add(recorded, entry.recorded_at || "—", entry.actor ? " · " + entry.actor : null);
      add(body, add(el("tr"),
        el("td", null, entry.criteria || "—"),
        add(el("td"), chip(entry.result || "unknown", tone)),
        add(el("td"), entry.applies ? chip("Current", "ok") : chip("Stale", "warn")),
        recorded));
    });
    table.appendChild(body);
    return table;
  }

  function dependencyLayers(tasks) {
    var byName = {};
    tasks.forEach(function (task) { byName[task.name] = task; });
    var depth = {};
    function measure(task, trail) {
      if (task.name in depth) { return depth[task.name]; }
      if (trail.indexOf(task.name) >= 0) { return 0; }
      var deepest = -1;
      task.depends_on.forEach(function (name) {
        if (byName[name]) { deepest = Math.max(deepest, measure(byName[name], trail.concat([task.name]))); }
      });
      depth[task.name] = deepest + 1;
      return depth[task.name];
    }
    var layers = [];
    tasks.forEach(function (task) {
      var level = measure(task, []);
      (layers[level] = layers[level] || []).push(task);
    });
    return layers.filter(Boolean);
  }

  function lifecycleOf(name) {
    var parts = name.split("/");
    var item = bySeq[parts[0]];
    if (!item) { return null; }
    if (parts.length === 1) { return item.lifecycle; }
    for (var i = 0; i < item.tasks.length; i++) { if (item.tasks[i].name === name) { return item.tasks[i].lifecycle; } }
    return null;
  }

  function dependencyChips(names) {
    var wrap = el("span", "facts");
    names.forEach(function (name) {
      var lifecycle = lifecycleOf(name);
      var node = chip((lifecycle === "done" ? "\u2713 " : "") + "needs " + name, lifecycle === "done" ? "ok" : lifecycle ? "" : "bad");
      node.setAttribute("title", name + ": " + (lifecycle || "no such record"));
      wrap.appendChild(node);
    });
    return wrap;
  }

  function taskBlock(task) {
    var node = el("div", "task");
    node.setAttribute("data-task", task.name);
    var head = el("div", "task-head");
    add(head, stateIcon(task.lifecycle), el("span", "task-name", task.name), el("span", "task-title", task.title || ""));
    var meta = el("div", "task-meta");
    add(meta, chip(LABELS[task.lifecycle] || task.lifecycle, task.lifecycle === "blocked" ? "bad" : ""));
    if (task.ready) { meta.appendChild(chip("Ready to dispatch", "accent")); }
    if (task.acceptance.stale) { meta.appendChild(chip("Scope changed", "warn")); }
    if (task.depends_on.length) { meta.appendChild(dependencyChips(task.depends_on)); }
    if (task.claim && task.claim.actor) { add(meta, avatar(task.claim.actor), el("span", "muted", task.claim.actor + (task.claim.claimed_at ? " · " + task.claim.claimed_at : ""))); }
    if (task.result && task.result.outcome) { meta.appendChild(chip("Result: " + task.result.outcome, task.result.outcome === "passed" ? "ok" : task.result.outcome === "failed" ? "bad" : "warn")); }
    var passing = task.evidence.filter(function (entry) { return entry.applies && entry.result === "pass"; }).length;
    if (task.evidence.length) { meta.appendChild(chip(passing + "/" + task.evidence.length + " evidence current", passing ? "ok" : "warn")); }
    add(node, head, meta);
    if (task.allowed_paths.length) { node.appendChild(pathList(task.allowed_paths)); }
    if (task.result && task.result.summary) { node.appendChild(el("p", "muted", task.result.summary)); }
    if (task.assignment) {
      node.appendChild(keyValues(Object.keys(task.assignment).sort().map(function (key) { return [key, genericValue(task.assignment[key])]; })));
    }
    var link = safeHref(task.links.record);
    if (link) {
      var anchor = el("a", null, "tasks/" + task.task + ".md");
      anchor.setAttribute("href", link);
      node.appendChild(add(el("div", "links"), anchor));
    }
    return node;
  }

  function linkRow(item) {
    var row = el("div", "links");
    [["intent.md", item.links.intent], ["spec.md", item.links.spec], ["plan.md", item.links.plan], ["Sequence", data.sequence_href]].forEach(function (pair) {
      var target = safeHref(pair[1]);
      if (target) {
        var anchor = el("a", null, pair[0]);
        anchor.setAttribute("href", target);
        row.appendChild(anchor);
      } else {
        var missing = el("span", "missing", pair[0]);
        missing.setAttribute("title", "No " + pair[0] + " for this item");
        row.appendChild(missing);
      }
    });
    return row;
  }

  function acceptanceText(acceptance) {
    if (acceptance.applies) { return chip("Accepted scope applies", "ok"); }
    if (acceptance.stale) { return chip("Scope changed after acceptance", "warn"); }
    return chip("Not accepted");
  }

  function renderDetail() {
    var pane = document.getElementById("detail");
    var item = bySeq[ui.item];
    document.querySelector(".app").classList.toggle("with-detail", Boolean(item));
    if (!item) {
      pane.hidden = true;
      detailOpen = false;
      return;
    }
    clear(pane);
    pane.hidden = false;
    var head = el("div", "detail-head");
    var closeButton = button("close", "\u00d7", closeDetail);
    closeButton.setAttribute("aria-label", "Close details");
    var copyId = button("copy", "Copy ID", function () { copyText(item.seq, copyId); });
    add(head, stateIcon(item.lifecycle), el("span", "seq", item.seq), el("span", "spacer"), copyId, closeButton);
    var body = el("div", "detail-body");
    var title = el("h2", null, item.title || "(untitled)");
    title.id = "detail-title";
    var facts = el("div", "facts");
    add(facts,
      add(chip(""), stateLabel(item.lifecycle)),
      chip(item.priority, "priority " + item.priority.toLowerCase()),
      chip(item.origin === "auto" ? "Auto capture" : "Requested", item.origin === "auto" ? "accent" : ""),
      chip(item.kind === "tasks" ? item.task_counts.done + "/" + item.task_counts.total + " tasks done" : "Compact record"),
      item.revision !== null ? chip("Revision " + item.revision) : null,
      item.last_change ? chip("Changed " + item.last_change) : null,
      acceptanceText(item.acceptance),
      item.needs_breakdown ? chip("Needs breakdown") : null);
    add(body, title, facts);

    var next = section("Next step");
    if (item.commands.length) {
      var commands = el("div", "commands");
      item.commands.forEach(function (entry) { commands.appendChild(commandRow(entry.label, entry.command)); });
      next.appendChild(commands);
    } else {
      next.appendChild(el("p", "muted", item.lifecycle === "deferred" ? "Parked. Move it back to captured or accepted to resume it." : "Nothing to run for a closed item."));
    }
    body.appendChild(next);

    add(body, add(section("Files"), linkRow(item)));
    add(body, add(section("Scope"), el("pre", "prose", item.scope || "")));
    if (item.body) {
      var more = el("details");
      more.open = item.kind === "compact";
      add(more, el("summary", null, "Intent"), el("pre", "prose", item.body));
      body.appendChild(more);
    }
    var acceptance = section("Acceptance");
    add(acceptance, keyValues([
      ["Status", acceptanceText(item.acceptance)],
      ["Accepted by", item.acceptance.actor],
      ["Accepted at", item.acceptance.accepted_at],
      ["Current fingerprint", item.acceptance.fingerprint]
    ]));
    body.appendChild(acceptance);

    if (item.claim) { add(body, add(section("Claim"), claimBlock(item.claim))); }
    if (item.result) { add(body, add(section("Result"), resultBlock(item.result))); }
    if (item.depends_on.length || item.allowed_paths.length) {
      add(body, add(section("Scope of work"), keyValues([
        ["Depends on", item.depends_on.length ? dependencyChips(item.depends_on) : null],
        ["Allowed paths", item.allowed_paths.length ? pathList(item.allowed_paths) : null]
      ])));
    }
    if (item.tasks.length) {
      var tasks = section("Tasks");
      var layers = el("div", "layers");
      dependencyLayers(item.tasks).forEach(function (layer, index) {
        var group = el("div");
        add(group, el("div", "layer-label", index === 0 ? "No prerequisites inside this item" : "After step " + index));
        layer.forEach(function (task) { group.appendChild(taskBlock(task)); });
        layers.appendChild(group);
      });
      add(body, add(tasks, layers));
    }
    var evidence = section("Evidence");
    if (item.evidence.length) { evidence.appendChild(evidenceTable(item.evidence)); } else { evidence.appendChild(el("p", "muted", "No evidence recorded on the item.")); }
    body.appendChild(evidence);
    if (item.delivery) {
      add(body, add(section("Delivery"), keyValues([
        ["Required", item.delivery.required ? "yes" : "no"],
        ["Target", item.delivery.target],
        ["Repository", item.delivery.repository],
        ["Receipt", item.delivery.delivered_at ? "delivered " + item.delivery.delivered_at : "none recorded"]
      ])));
    }
    if (item.assignment) {
      add(body, add(section("Assignment"), keyValues(Object.keys(item.assignment).sort().map(function (key) { return [key, genericValue(item.assignment[key])]; }))));
    }
    if (item.annotations.length || item.notes.length) {
      var notes = section("Notes");
      item.annotations.concat(item.notes).forEach(function (note) { notes.appendChild(el("p", "mono muted", note)); });
      body.appendChild(notes);
    }
    add(pane, head, body);
    if (!detailOpen) {
      detailOpen = true;
      closeButton.focus();
    }
  }

  function openDetail(seq, from) {
    opener = from || document.activeElement;
    detailOpen = false;
    update({ item: seq });
  }

  function closeDetail() {
    var returnTo = opener;
    update({ item: "" });
    detailOpen = false;
    var seq = returnTo && returnTo.getAttribute ? returnTo.getAttribute("data-seq") : null;
    var again = seq ? document.querySelector('.card[data-seq="' + CSS.escape(seq) + '"]') : null;
    (again || document.getElementById("content")).focus();
  }

  // ---- render --------------------------------------------------------------

  function render() {
    applyTheme();
    var list = sorted(filtered());
    renderSidebar();
    renderTopbar();
    renderFilters(list.length);
    var content = clear(document.getElementById("content"));
    content.appendChild(ui.layout === "list" ? renderList(list) : renderBoard(list));
    renderDetail();
  }

  var search = document.getElementById("search");
  search.value = ui.q;
  search.addEventListener("input", function () { update({ q: search.value }); });
  document.getElementById("layout-board").addEventListener("click", function () { update({ layout: "board" }); });
  document.getElementById("layout-list").addEventListener("click", function () { update({ layout: "list" }); });
  document.getElementById("theme").addEventListener("click", function () { update({ theme: currentTheme() === "dark" ? "light" : "dark" }); });
  document.getElementById("live").addEventListener("click", function () {
    update({ live: ui.live === "1" ? "" : "1" });
    scheduleReload();
  });
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () { if (!ui.theme) { render(); } });
  }

  document.addEventListener("keydown", function (event) {
    var typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement && document.activeElement.tagName);
    if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !event.altKey) {
      event.preventDefault();
      search.focus();
      search.select();
    } else if (event.key === "Escape") {
      if (document.activeElement === search && search.value) {
        search.value = "";
        update({ q: "" });
      } else if (document.activeElement === search) {
        search.blur();
      } else if (ui.item) {
        closeDetail();
      }
    }
  });

  var reloadTimer = null;
  function scheduleReload() {
    if (reloadTimer) { clearTimeout(reloadTimer); reloadTimer = null; }
    if (ui.live === "1") { reloadTimer = setTimeout(function () { location.reload(); }, 5000); }
  }

  window.addEventListener("hashchange", function () {
    ui = readHash();
    search.value = ui.q;
    detailOpen = false;
    render();
    scheduleReload();
  });

  render();
  scheduleReload();
}());
