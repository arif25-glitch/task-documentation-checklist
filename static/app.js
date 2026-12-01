const POLL_MS = 2000;
const STATUS_LABEL = { pass: "Passed", fail: "Failed", pending: "Pending" };

let lists = [];
let activeId = null;
let version = null;
let pendingSync = false;
let lightboxAtt = null;
let kanban = { available: false, cards: [] };
let viewOnly = false;
let shareInfo = { active: false };
let archiveItems = [];
let archiveQuery = "";
let filter = { section: "all", status: "all" };
let collapsed = new Set();
let viewFor = undefined;

const $ = (sel, root = document) => root.querySelector(sel);

async function api(path, opts = {}) {
  const method = (opts.method || "GET").toUpperCase();
  if (viewOnly && method !== "GET") throw new Error("Read-only view");
  const res = await fetch(path, opts);
  const isJson = (res.headers.get("content-type") || "").includes("json");
  const data = isJson ? await res.json() : null;
  if (!res.ok) throw new Error((data && data.error) || res.statusText);
  return data;
}

const activeList = () => lists.find((l) => l.id === activeId) || null;

function isEditing() {
  const el = document.activeElement;
  if (!el) return false;
  return (
    el.tagName === "INPUT" ||
    el.tagName === "TEXTAREA" ||
    el.tagName === "SELECT" ||
    el.isContentEditable === true
  );
}

function flash(message) {
  const el = $("#progress");
  el.textContent = message;
  el.style.color = "var(--bad)";
  setTimeout(renderProgress, 3500);
}

/* ---------------- state ---------------- */

async function load() {
  const state = await api("/api/state");
  version = state.version;
  lists = state.lists;
  if (!lists.some((l) => l.id === activeId)) {
    activeId = lists.length ? lists[0].id : null;
  }
  render();
  loadKanban();
}

async function loadKanban() {
  try {
    kanban = await api("/api/kanban");
  } catch (err) {
    kanban = { available: false, cards: [] };
  }
  if (activeList() && activeList().items.some((i) => i.kanban_task_id)) renderItems();
  if (!$("#kanban").hidden) renderKanbanList();
}

function render() {
  if (viewFor !== activeId) {
    loadViewState(activeId);
    viewFor = activeId;
  }
  renderTabs();
  renderProgress();
  renderFilters();
  renderItems();
  renderFoot();
  renderAddTargets();
}

/* ---------------- tabs ---------------- */

function renderTabs() {
  const nav = $("#tabs");
  nav.textContent = "";
  for (const list of lists) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tab";
    btn.textContent = list.name;
    btn.title = "Double-click to rename";
    btn.setAttribute("aria-current", String(list.id === activeId));
    btn.addEventListener("click", () => {
      if (activeId === list.id) return;
      activeId = list.id;
      render();
    });
    btn.addEventListener("dblclick", () => startRename(btn, list));
    nav.append(btn);
  }
}

function startRename(btn, list) {
  const input = document.createElement("input");
  input.className = "tab-input";
  input.value = list.name;
  input.maxLength = 60;
  input.setAttribute("aria-label", "List name");
  btn.replaceWith(input);
  input.focus();
  input.select();

  let settled = false;
  const finish = async (save) => {
    if (settled) return;
    settled = true;
    const name = input.value.trim();
    if (save && name && name !== list.name) {
      try {
        await api(`/api/lists/${list.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
      } catch (err) {
        flash(err.message);
      }
    }
    await load();
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
}

/* ---------------- progress ---------------- */

function countStatus(items) {
  return {
    total: items.length,
    passed: items.filter((i) => i.status === "pass").length,
    failed: items.filter((i) => i.status === "fail").length,
  };
}

function renderProgress() {
  const el = $("#progress");
  el.style.color = "";
  const list = activeList();
  const pdf = $("#download-pdf");
  pdf.hidden = !list;
  if (list) pdf.href = `/api/lists/${list.id}/pdf`;
  if (!list) {
    el.textContent = "No list";
    return;
  }
  const { total, passed, failed } = countStatus(list.items);
  if (!total) {
    el.textContent = "No items yet";
    return;
  }
  el.innerHTML = "";
  const b = document.createElement("b");
  b.textContent = `${passed}/${total}`;
  el.append(b, ` passed`);
  if (failed) {
    const f = document.createElement("span");
    f.className = "failed";
    f.textContent = ` · ${failed} failed`;
    el.append(f);
  }
  const left = total - passed - failed;
  if (left) el.append(` · ${left} left`);
  if (filterActive()) {
    el.append(` · showing ${list.items.filter(matchesFilter).length}`);
  }
}

function renderFoot() {
  const list = activeList();
  const del = $("#delete-list");
  del.hidden = !list;
  del.textContent = list ? `Delete "${list.name}"` : "Delete list";
  const passed = list ? list.items.filter((i) => i.status === "pass").length : 0;
  const arch = $("#archive-passed");
  arch.hidden = passed === 0 || viewOnly;
  arch.textContent = "Archive passed";
  arch.title = passed ? `Move ${passed} passed item${passed === 1 ? "" : "s"} to the archive` : "";
  const archived = lists.reduce((n, l) => n + (l.archived || 0), 0);
  const badge = $("#archive-count");
  badge.hidden = archived === 0;
  badge.textContent = archived;
  $("#share-btn").hidden = viewOnly;
  $("#new-section").hidden = !list;
  $("#from-kanban").hidden = !list;
}

/* ---------------- view state: filter + collapse ---------------- */

const filterKey = (listId) => `checklist-filter:${listId}`;
const collapseKey = (listId) => `checklist-collapsed:${listId}`;

function loadViewState(listId) {
  filter = { section: "all", status: "all" };
  collapsed = new Set();
  if (listId == null) return;
  try {
    const saved = JSON.parse(localStorage.getItem(filterKey(listId)) || "null");
    if (saved && typeof saved === "object") {
      filter = {
        section: saved.section == null ? "all" : String(saved.section),
        status: saved.status == null ? "all" : String(saved.status),
      };
    }
    const shut = JSON.parse(localStorage.getItem(collapseKey(listId)) || "[]");
    if (Array.isArray(shut)) collapsed = new Set(shut.map(String));
  } catch (err) {
    filter = { section: "all", status: "all" };
    collapsed = new Set();
  }
}

function saveFilter() {
  if (activeId == null) return;
  localStorage.setItem(filterKey(activeId), JSON.stringify(filter));
}

function filterActive() {
  return filter.section !== "all" || filter.status !== "all";
}

function listSections(list) {
  return (list && list.sections) || [];
}

function topSections(list) {
  return listSections(list).filter((s) => !s.parent_id);
}

function childrenOf(list, id) {
  return listSections(list).filter((s) => s.parent_id === id);
}

function sectionPath(list, id) {
  const all = listSections(list);
  const s = all.find((x) => x.id === id);
  if (!s) return "";
  const parent = s.parent_id ? all.find((x) => x.id === s.parent_id) : null;
  return parent ? `${parent.name} / ${s.name}` : s.name;
}

function matchesFilter(item) {
  if (filter.status !== "all" && item.status !== filter.status) return false;
  if (filter.section === "all") return true;
  const list = activeList();
  const all = listSections(list);
  const known = new Set(all.map((s) => s.id));
  if (filter.section === "loose") return !known.has(item.section_id);
  const target = all.find((s) => String(s.id) === filter.section);
  if (!target) return true;
  if (item.section_id === target.id) return true;
  if (target.parent_id) return false;
  // a top-level section filter also covers its sub-sections
  return all.some((s) => s.parent_id === target.id && s.id === item.section_id);
}

function toggleCollapse(key) {
  if (collapsed.has(key)) collapsed.delete(key);
  else collapsed.add(key);
  if (activeId != null) {
    localStorage.setItem(collapseKey(activeId), JSON.stringify([...collapsed]));
  }
  renderItems();
}

function chip(label, on, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "chip" + (on ? " on" : "");
  btn.textContent = label;
  btn.setAttribute("aria-pressed", String(on));
  btn.addEventListener("click", onClick);
  return btn;
}

function renderFilters() {
  const box = $("#filters");
  const list = activeList();
  box.textContent = "";
  if (!list || !list.items.length) {
    box.hidden = true;
    return;
  }
  const sections = list.sections || [];
  const knownIds = new Set(sections.map((s) => s.id));
  const hasLoose = list.items.some((i) => !knownIds.has(i.section_id));

  const setSection = (value) => {
    filter.section = value;
    saveFilter();
    renderProgress();
    renderFilters();
    renderItems();
  };
  const setStatus = (value) => {
    filter.status = value;
    saveFilter();
    renderProgress();
    renderFilters();
    renderItems();
  };

  if (sections.length) {
    const row = document.createElement("div");
    row.className = "filter-row";

    const label = document.createElement("label");
    label.className = "filter-label";
    label.htmlFor = "section-filter";
    label.textContent = "Section";

    const sel = document.createElement("select");
    sel.id = "section-filter";
    sel.className = "filter-select";
    const option = (value, text) => {
      const o = document.createElement("option");
      o.value = value;
      o.textContent = text;
      return o;
    };
    sel.append(option("all", "All sections"));
    for (const top of topSections(list)) {
      sel.append(option(String(top.id), top.name));
      for (const kid of childrenOf(list, top.id)) {
        sel.append(option(String(kid.id), `\u21b3 ${kid.name}`));
      }
    }
    if (hasLoose) sel.append(option("loose", "Unsectioned"));

    sel.value = filter.section;
    if (sel.value !== filter.section) {
      filter.section = "all";
      saveFilter();
      sel.value = "all";
    }
    sel.addEventListener("change", () => setSection(sel.value));
    row.append(label, sel);
    box.append(row);
  }

  const row = document.createElement("div");
  row.className = "filter-row";
  const label = document.createElement("span");
  label.className = "filter-label";
  label.textContent = "Status";
  row.append(label);
  for (const [value, text] of [
    ["all", "All"],
    ["pending", "Left"],
    ["pass", "Passed"],
    ["fail", "Failed"],
  ]) {
    row.append(chip(text, filter.status === value, () => setStatus(value)));
  }
  box.append(row);
  box.hidden = false;
}

/* ---------------- kanban link ---------------- */

function kanbanBadge(taskId) {
  const card = (kanban.cards || []).find((c) => c.id === taskId);
  const status = card ? card.status : "unknown";
  const el = document.createElement("span");
  el.className = `kb-badge kb-${status}`;
  el.textContent = `kanban ${taskId.replace(/^t_/, "")} · ${status}`;
  el.title = card ? card.title : "Card is not on the open board";
  return el;
}

function renderKanbanList() {
  const ul = $("#kb-list");
  const empty = $("#kb-empty");
  const q = $("#kb-search").value.trim().toLowerCase();
  const list = activeList();
  const linked = new Set(
    (list ? list.items : []).map((i) => i.kanban_task_id).filter(Boolean)
  );
  ul.textContent = "";
  const cards = (kanban.cards || []).filter(
    (c) => !q || c.title.toLowerCase().includes(q) || c.id.includes(q)
  );
  empty.hidden = cards.length > 0;
  empty.textContent = kanban.available ? "No open cards." : "Kanban board not reachable.";
  for (const card of cards) {
    const li = document.createElement("li");
    li.className = "kb-row";
    const title = document.createElement("span");
    title.className = "kb-title";
    title.textContent = card.title;
    const meta = document.createElement("span");
    meta.className = "kb-meta";
    meta.textContent = `${card.status} · p${card.priority}`;
    li.append(title, meta);
    if (linked.has(card.id)) {
      li.classList.add("is-linked");
      const tag = document.createElement("span");
      tag.className = "kb-tag";
      tag.textContent = "linked";
      li.append(tag);
    } else {
      const add = document.createElement("button");
      add.type = "button";
      add.className = "act addin";
      add.textContent = "+";
      add.title = "Add to this checklist";
      add.setAttribute("aria-label", `Add ${card.title} to this checklist`);
      add.addEventListener("click", () => linkCard(card));
      li.append(add);
    }
    ul.append(li);
  }
}

async function linkCard(card) {
  const list = activeList();
  if (!list) return;
  try {
    await api("/api/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ list_id: list.id, text: card.title, kanban_task_id: card.id }),
    });
  } catch (err) {
    flash(err.message);
  }
  await load();
}

function openKanban() {
  const box = $("#kanban");
  box.hidden = false;
  $("#kb-search").value = "";
  renderKanbanList();
  $("#kb-search").focus();
  loadKanban();
}

function closeKanban() {
  $("#kanban").hidden = true;
}

/* ---------------- sections ---------------- */

function sectionHeader(cfg) {
  const { id, name, level, key, items, visible, isCollapsed } = cfg;
  const isLoose = level === "loose";
  const isSub = level === "sub";

  const head = document.createElement("div");
  head.className =
    "section-head" +
    (isSub ? " sub" : "") +
    (isLoose ? " loose" : "") +
    (isCollapsed ? " collapsed" : "");

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "section-toggle";
  toggle.setAttribute("aria-expanded", String(!isCollapsed));
  toggle.setAttribute("aria-label", `${isCollapsed ? "Expand" : "Collapse"} ${name}`);
  toggle.title = isCollapsed ? "Expand" : "Collapse";
  toggle.innerHTML =
    '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" ' +
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M6 9l6 6 6-6"/></svg>';
  toggle.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleCollapse(key);
  });
  head.append(toggle);

  head.addEventListener("click", (e) => {
    if (e.target.closest("button, input")) return;
    toggleCollapse(key);
  });

  const nameEl = document.createElement("span");
  nameEl.className = "section-name";
  nameEl.textContent = name;
  if (!isLoose) {
    nameEl.title = "Double-click to rename";
    nameEl.addEventListener("dblclick", () => startSectionRename(nameEl, { id, name }));
  }
  head.append(nameEl);

  const stats = countStatus(items || []);
  const count = document.createElement("span");
  count.className = "section-count";
  if (filterActive()) {
    count.textContent = `${(visible || []).length} shown`;
  } else if (stats.total) {
    count.textContent = `${stats.passed}/${stats.total} passed`;
    if (stats.failed) {
      const bad = document.createElement("span");
      bad.className = "fail-count";
      bad.textContent = `${stats.failed} failed`;
      count.append(" ", bad);
    }
  } else {
    count.textContent = "empty";
  }
  head.append(count);

  if (!isLoose) {
    const acts = document.createElement("span");
    acts.className = "section-acts";

    const add = document.createElement("button");
    add.type = "button";
    add.className = "act addin";
    add.textContent = "+";
    add.title = "Add an item here";
    add.setAttribute("aria-label", `Add an item to ${name}`);
    add.addEventListener("click", () => focusAddFor(id));

    const kill = document.createElement("button");
    kill.type = "button";
    kill.className = "act del";
    kill.innerHTML =
      '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
      'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M4 7h16M9.5 7V5h5v2M6.5 7l1 13h9l1-13M10.5 11v6M13.5 11v6"/></svg>';
    kill.title = isSub
      ? "Delete sub-section (items stay in the section)"
      : "Delete section (items stay in the list)";
    kill.setAttribute("aria-label", `Delete ${name}`);
    kill.addEventListener("click", () => deleteSection({ id, name, items: items || [] }));

    acts.append(add, kill);
    head.append(acts);
  }

  return head;
}

function startSectionRename(nameEl, group) {
  const input = document.createElement("input");
  input.className = "tab-input section-input";
  input.value = group.name;
  input.maxLength = 60;
  input.setAttribute("aria-label", "Section name");
  nameEl.replaceWith(input);
  input.focus();
  input.select();

  let settled = false;
  const finish = async (save) => {
    if (settled) return;
    settled = true;
    const name = input.value.trim();
    if (save && name && name !== group.name) {
      try {
        await api(`/api/sections/${group.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
      } catch (err) {
        flash(err.message);
      }
    }
    await load();
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
}

async function newSection() {
  const list = activeList();
  if (!list) return;
  const name = prompt("Section name (e.g. Informasi Rekening)");
  if (!name || !name.trim()) return;
  await createSection(list.id, name.trim(), null);
}

async function newSubSection(parentId) {
  const list = activeList();
  if (!list) return;
  const parent = listSections(list).find((s) => s.id === parentId);
  const name = prompt(`Sub-section of "${parent ? parent.name : "section"}"`);
  if (!name || !name.trim()) return;
  await createSection(list.id, name.trim(), parentId);
}

async function createSection(listId, name, parentId) {
  try {
    await api(`/api/lists/${listId}/sections`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(parentId == null ? { name } : { name, parent_id: parentId }),
    });
  } catch (err) {
    flash(err.message);
  }
  await load();
}

async function deleteSection(group) {
  const count = (group.items || []).length;
  const warning = count
    ? `Delete "${group.name}"? Its ${count} item${count === 1 ? "" : "s"} stay in the list, unsectioned.`
    : `Delete "${group.name}"?`;
  if (!confirm(warning)) return;
  try {
    await api(`/api/sections/${group.id}`, { method: "DELETE" });
  } catch (err) {
    flash(err.message);
  }
  await load();
}

function renderAddTargets() {
  const list = activeList();
  const select = $("#new-section-select");
  const hint = $("#add-in");
  const sections = listSections(list);
  if (!sections.length) {
    select.hidden = true;
    select.textContent = "";
    if (hint) hint.hidden = true;
    return;
  }
  const current = select.value;
  select.textContent = "";
  const option = (value, text) => {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = text;
    return o;
  };
  select.append(option("", "No section"));
  for (const top of topSections(list)) {
    const kids = childrenOf(list, top.id);
    if (!kids.length) {
      select.append(option(String(top.id), top.name));
      continue;
    }
    const grp = document.createElement("optgroup");
    grp.label = top.name;
    grp.append(option(String(top.id), `${top.name} (all)`));
    for (const kid of kids) grp.append(option(String(kid.id), kid.name));
    select.append(grp);
  }
  select.value = current;
  if (select.value !== current) select.value = "";
  select.hidden = false;
  if (hint) hint.hidden = false;
}

function focusAddFor(sectionId) {
  const select = $("#new-section-select");
  if (select) select.value = sectionId == null ? "" : String(sectionId);
  const input = $("#new-item");
  input.focus();
  input.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

/* ---------------- items ---------------- */

function renderItems() {
  const ul = $("#items");
  const box = $("#sections");
  ul.textContent = "";
  box.textContent = "";
  const list = activeList();
  const empty = $("#empty");

  if (!list) {
    empty.hidden = false;
    empty.textContent = "Create a list to start.";
    return;
  }
  const sections = listSections(list);
  if (!list.items.length && !sections.length) {
    empty.hidden = false;
    empty.textContent = "Nothing here yet.";
    return;
  }
  empty.hidden = true;

  const bySection = new Map();
  for (const s of sections) bySection.set(s.id, []);
  const loose = [];
  for (const item of list.items) {
    if (item.section_id && bySection.has(item.section_id)) bySection.get(item.section_id).push(item);
    else loose.push(item);
  }

  const active = filterActive();

  if (!sections.length) {
    const shown = list.items.filter(matchesFilter);
    for (const item of shown) ul.append(itemNode(item));
    if (!shown.length && active) {
      empty.hidden = false;
      empty.textContent = "No items match this filter.";
    }
    return;
  }

  const target =
    filter.section === "all" || filter.section === "loose"
      ? null
      : sections.find((s) => String(s.id) === filter.section);

  let shownTotal = 0;

  for (const top of topSections(list)) {
    const kids = childrenOf(list, top.id);
    const ownItems = bySection.get(top.id) || [];
    const combined = ownItems.concat(...kids.map((k) => bySection.get(k.id) || []));

    let keepTop = true;
    let kidList = kids;
    if (target) {
      if (target.id === top.id) {
        kidList = kids;
      } else if (target.parent_id === top.id) {
        keepTop = false;
        kidList = kids.filter((k) => k.id === target.id);
      } else {
        continue;
      }
    }

    const visibleOwn = keepTop ? ownItems.filter(matchesFilter) : [];
    const visibleKids = [];
    for (const kid of kidList) {
      const items = (bySection.get(kid.id) || []).filter(matchesFilter);
      if (active && !items.length && !keepTop) continue;
      visibleKids.push({ kid, items });
    }
    const visibleAll = visibleOwn.concat(...visibleKids.map((v) => v.items));
    shownTotal += visibleAll.length;
    if (active && !visibleAll.length) continue;

    const key = String(top.id);
    const isCollapsed = collapsed.has(key);
    box.append(
      sectionHeader({
        id: top.id,
        name: top.name,
        level: "top",
        key,
        items: combined,
        visible: visibleAll,
        isCollapsed,
      })
    );

    const body = document.createElement("div");
    body.className = "section-body";
    body.hidden = isCollapsed;

    if (visibleOwn.length) {
      const ownUl = document.createElement("ul");
      ownUl.className = "items";
      for (const item of visibleOwn) ownUl.append(itemNode(item));
      body.append(ownUl);
    } else if (!kids.length && !active) {
      const note = document.createElement("p");
      note.className = "section-empty";
      note.textContent = "No items yet — use + to add one here.";
      body.append(note);
    }

    const addSub = document.createElement("button");
    addSub.type = "button";
    addSub.className = "sub-add";
    addSub.textContent = "+ New sub-section";
    addSub.title = `Add a sub-section to ${top.name}`;
    addSub.addEventListener("click", () => newSubSection(top.id));
    body.append(addSub);

    for (const { kid, items } of visibleKids) {
      const sub = document.createElement("div");
      sub.className = "subsection";
      const subKey = "sub:" + kid.id;
      const subCollapsed = collapsed.has(subKey);
      sub.append(
        sectionHeader({
          id: kid.id,
          name: kid.name,
          level: "sub",
          key: subKey,
          items: bySection.get(kid.id) || [],
          visible: items,
          isCollapsed: subCollapsed,
        })
      );
      const subUl = document.createElement("ul");
      subUl.className = "items";
      subUl.hidden = subCollapsed;
      for (const item of items) subUl.append(itemNode(item));
      if (!items.length) {
        const li = document.createElement("li");
        li.className = "section-empty";
        li.textContent = "No items yet.";
        subUl.append(li);
      }
      sub.append(subUl);
      body.append(sub);
    }

    box.append(body);
  }

  if (loose.length && (filter.section === "all" || filter.section === "loose")) {
    const visibleLoose = loose.filter(matchesFilter);
    shownTotal += visibleLoose.length;
    if (!active || visibleLoose.length) {
      const isCollapsed = collapsed.has("loose");
      box.append(
        sectionHeader({
          id: null,
          name: "Unsectioned",
          level: "loose",
          key: "loose",
          items: loose,
          visible: visibleLoose,
          isCollapsed,
        })
      );
      const sub = document.createElement("ul");
      sub.className = "items section-items";
      sub.hidden = isCollapsed;
      for (const item of visibleLoose) sub.append(itemNode(item));
      box.append(sub);
    }
  }

  if (!shownTotal && active) {
    empty.hidden = false;
    empty.textContent = "No items match this filter.";
  }
}

function verdictButton(kind, glyph, label, on) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `verdict ${kind}` + (on ? " on" : "");
  btn.textContent = glyph;
  btn.title = `${label} (click again to clear)`;
  btn.setAttribute("aria-label", label);
  btn.setAttribute("aria-pressed", String(on));
  return btn;
}

function itemNode(item) {
  const li = document.createElement("li");
  li.className =
    "item" +
    (item.status === "pass" ? " is-pass" : item.status === "fail" ? " is-fail" : "");

  const row = document.createElement("div");
  row.className = "row";

  const verdicts = document.createElement("div");
  verdicts.className = "verdicts";
  const pass = verdictButton("pass", "✓", "Pass", item.status === "pass");
  const fail = verdictButton("fail", "✗", "Fail", item.status === "fail");
  pass.addEventListener("click", () => setStatus(item, "pass"));
  fail.addEventListener("click", () => setStatus(item, "fail"));
  verdicts.append(pass, fail);

  const body = document.createElement("div");
  body.className = "body";
  const text = document.createElement("p");
  text.className = "text";
  text.textContent = item.text;
  text.title = "Double-click to edit";
  text.addEventListener("dblclick", () => startEdit(text, item));
  body.append(text);
  if (item.kanban_task_id) body.append(kanbanBadge(item.kanban_task_id));

  if (item.attachments.length) {
    const thumbs = document.createElement("div");
    thumbs.className = "thumbs";
    for (const att of item.attachments) thumbs.append(thumbNode(att));
    body.append(thumbs);
  }

  const acts = document.createElement("div");
  acts.className = "acts";

  const attach = document.createElement("button");
  attach.type = "button";
  attach.className = "act attach";
  attach.innerHTML =
    '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" ' +
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.5"/>' +
    '<path d="M4.5 18.5 10 13l3.5 3.5L16 14l3.5 3.5"/></svg>';
  attach.title = "Attach evidence (or drop an image on this row)";
  attach.setAttribute("aria-label", "Attach evidence");
  attach.addEventListener("click", () => pickFiles(item));

  const kill = document.createElement("button");
  kill.type = "button";
  kill.className = "act del";
  kill.innerHTML =
    '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M4 7h16M9.5 7V5h5v2M6.5 7l1 13h9l1-13M10.5 11v6M13.5 11v6"/></svg>';
  kill.title = "Delete item";
  kill.setAttribute("aria-label", "Delete item");
  kill.addEventListener("click", () => deleteItem(item));

  acts.append(attach, kill);

  const pill = document.createElement("span");
  pill.className =
    "status-pill" +
    (item.status === "pass" ? " pass" : item.status === "fail" ? " fail" : "");
  pill.textContent =
    item.status === "pass" ? "Passed" : item.status === "fail" ? "Failed" : "Pending";
  row.append(verdicts, body, pill, acts);
  li.append(row);

  li.addEventListener("dragover", (e) => {
    if (!e.dataTransfer) return;
    if (![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault();
    li.classList.add("dragover");
  });
  li.addEventListener("dragleave", () => li.classList.remove("dragover"));
  li.addEventListener("drop", (e) => {
    if (!e.dataTransfer) return;
    e.preventDefault();
    li.classList.remove("dragover");
    uploadFiles(item, e.dataTransfer.files);
  });

  return li;
}

function thumbNode(att) {
  const box = document.createElement("div");
  box.className = "thumb" + (att.source === "agent" ? " agent" : "");
  box.title = att.name;

  const img = document.createElement("img");
  img.src = att.url;
  img.alt = att.name;
  img.loading = "lazy";
  img.addEventListener("click", () => openLightbox(att));
  box.append(img);

  if (att.source === "agent") {
    const who = document.createElement("span");
    who.className = "who";
    who.textContent = "agent";
    box.append(who);
  }

  const kill = document.createElement("button");
  kill.type = "button";
  kill.className = "kill";
  kill.textContent = "×";
  kill.title = "Remove image";
  kill.setAttribute("aria-label", "Remove image");
  kill.addEventListener("click", async (e) => {
    e.stopPropagation();
    await removeAttachment(att);
  });
  box.append(kill);

  return box;
}

async function setStatus(item, status) {
  const next = item.status === status ? "pending" : status;
  item.status = next;
  render();
  try {
    await api(`/api/items/${item.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: next }),
    });
  } catch (err) {
    flash(err.message);
  }
  await load();
}

function startEdit(textEl, item) {
  const input = document.createElement("input");
  input.className = "text-edit";
  input.value = item.text;
  input.maxLength = 300;
  input.setAttribute("aria-label", "Item text");
  textEl.replaceWith(input);
  input.focus();
  input.select();

  let settled = false;
  const finish = async (save) => {
    if (settled) return;
    settled = true;
    const value = input.value.trim();
    if (save && value && value !== item.text) {
      try {
        await api(`/api/items/${item.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: value }),
        });
      } catch (err) {
        flash(err.message);
      }
    }
    await load();
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
}

async function deleteItem(item) {
  try {
    await api(`/api/items/${item.id}`, { method: "DELETE" });
  } catch (err) {
    flash(err.message);
  }
  await load();
}

/* ---------------- evidence ---------------- */

function pickFiles(item) {
  const picker = document.createElement("input");
  picker.type = "file";
  picker.accept = "image/*";
  picker.multiple = true;
  picker.addEventListener("change", () => uploadFiles(item, picker.files));
  picker.click();
}

async function uploadFiles(item, fileList) {
  const files = [...(fileList || [])].filter((f) => f.type.startsWith("image/"));
  if (!files.length) return;
  for (const file of files) {
    try {
      await fetch(`/api/items/${item.id}/attachments`, {
        method: "POST",
        headers: {
          "Content-Type": file.type,
          "X-Filename": encodeURIComponent(file.name || "image.png"),
          "X-Source": "ui",
        },
        body: file,
      }).then(async (res) => {
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          throw new Error(data.error || `upload failed (${res.status})`);
        }
      });
    } catch (err) {
      flash(err.message);
    }
  }
  await load();
}

async function removeAttachment(att) {
  try {
    await api(`/api/attachments/${att.id}`, { method: "DELETE" });
  } catch (err) {
    flash(err.message);
  }
  if (lightboxAtt && lightboxAtt.id === att.id) closeLightbox();
  await load();
}

function openLightbox(att) {
  lightboxAtt = att;
  $("#lb-img").src = att.url;
  $("#lb-img").alt = att.name;
  $("#lb-name").textContent = `${att.name} · ${Math.round(att.size / 1024)} KB`;
  $("#lightbox").hidden = false;
}

function closeLightbox() {
  lightboxAtt = null;
  $("#lightbox").hidden = true;
  $("#lb-img").removeAttribute("src");
}

/* ---------------- actions ---------------- */

async function addItem(e) {
  e.preventDefault();
  const input = $("#new-item");
  const text = input.value.trim();
  const list = activeList();
  if (!text || !list) return;
  const select = $("#new-section-select");
  const sectionId = select && !select.hidden && select.value ? Number(select.value) : null;
  input.value = "";
  $("#add-form .primary").disabled = true;
  try {
    await api("/api/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ list_id: list.id, text, section_id: sectionId }),
    });
  } catch (err) {
    flash(err.message);
    input.value = text;
  }
  await load();
}

async function newList() {
  const name = prompt("List name");
  if (!name || !name.trim()) return;
  try {
    const res = await api("/api/lists", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() }),
    });
    activeId = res.id;
  } catch (err) {
    flash(err.message);
  }
  await load();
}

async function deleteList() {
  const list = activeList();
  if (!list) return;
  const count = list.items.length;
  const warning = count
    ? `Delete "${list.name}" and its ${count} item${count === 1 ? "" : "s"}?`
    : `Delete "${list.name}"?`;
  if (!confirm(warning)) return;
  try {
    await api(`/api/lists/${list.id}`, { method: "DELETE" });
  } catch (err) {
    flash(err.message);
  }
  activeId = null;
  await load();
}

async function archivePassed() {
  const list = activeList();
  if (!list) return;
  const count = list.items.filter((i) => i.status === "pass").length;
  if (!count) return;
  if (!confirm(`Move ${count} passed item${count === 1 ? "" : "s"} to the archive?\n\nNothing is deleted; you can restore them from the Archive.`)) return;
  try {
    const res = await api(`/api/lists/${list.id}/archive`, { method: "POST" });
    flash(`Archived ${res.archived} item${res.archived === 1 ? "" : "s"}`);
  } catch (err) {
    flash(err.message);
  }
  await load();
}


/* ---------------- archive ---------------- */

function archiveMeta(it) {
  const when = (it.archived_at || "").slice(0, 16).replace("T", " ");
  return [it.list_name, it.section_name || "No section", when, it.files ? `${it.files} file${it.files === 1 ? "" : "s"}` : null]
    .filter(Boolean)
    .join(" · ");
}

function archiveNode(it) {
  const li = document.createElement("li");
  li.className = "archive-item";

  const main = document.createElement("div");
  main.className = "archive-main";
  const text = document.createElement("p");
  text.className = "text";
  text.textContent = it.text;
  const meta = document.createElement("p");
  meta.className = "archive-meta";
  meta.textContent = archiveMeta(it);
  main.append(text, meta);

  const acts = document.createElement("div");
  acts.className = "acts";
  const back = document.createElement("button");
  back.type = "button";
  back.className = "act";
  back.textContent = "↩";
  back.title = "Restore";
  back.addEventListener("click", () => restoreArchived([it.id]));
  const kill = document.createElement("button");
  kill.type = "button";
  kill.className = "act del";
  kill.textContent = "×";
  kill.title = "Delete forever";
  kill.addEventListener("click", () => deleteArchived(it));
  acts.append(back, kill);

  li.append(main);
  if (!viewOnly) li.append(acts);
  return li;
}

function renderArchive() {
  const ul = $("#ar-list");
  ul.innerHTML = "";
  for (const it of archiveItems) ul.append(archiveNode(it));
  $("#ar-empty").hidden = archiveItems.length > 0;
  $("#ar-empty").textContent = archiveQuery ? "Nothing matches that search." : "Nothing archived yet.";
  $("#ar-count").textContent = archiveItems.length
    ? `${archiveItems.length} item${archiveItems.length === 1 ? "" : "s"}`
    : "";
  const all = $("#ar-restore-all");
  all.hidden = viewOnly || archiveItems.length === 0;
  all.textContent = `Restore all ${archiveItems.length}`;
}

async function loadArchive() {
  const qs = archiveQuery ? `?q=${encodeURIComponent(archiveQuery)}` : "";
  const res = await api(`/api/archive${qs}`);
  archiveItems = res.items;
  renderArchive();
}

async function openArchive() {
  $("#archive").hidden = false;
  $("#ar-search").focus();
  try {
    await loadArchive();
  } catch (err) {
    flash(err.message);
  }
}

function closeArchive() {
  $("#archive").hidden = true;
  $("#ar-search").value = "";
  archiveQuery = "";
}

async function restoreArchived(ids) {
  if (!ids.length) return;
  try {
    await api("/api/archive/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    await loadArchive();
    await load();
  } catch (err) {
    flash(err.message);
  }
}

async function deleteArchived(it) {
  if (!confirm(`Delete "${it.text}" forever? This cannot be undone.`)) return;
  try {
    await api(`/api/items/${it.id}`, { method: "DELETE" });
    await loadArchive();
    await load();
  } catch (err) {
    flash(err.message);
  }
}

/* ---------------- public link ---------------- */

function paintShare() {
  const field = $("#sh-url");
  const state = $("#sh-state");
  const scopeNote = $("#sh-scope");
  const current = activeList();
  const live = !!(shareInfo.active && shareInfo.url);
  const sameList = live && current && shareInfo.list_id === current.id;

  field.textContent = live ? shareInfo.url : "No link yet";
  if (scopeNote) {
    scopeNote.textContent = current
      ? `This link shows only \u201c${current.name}\u201d \u2014 not your other lists.`
      : "";
  }

  if (sameList) {
    const since = shareInfo.started_at ? shareInfo.started_at.replace("T", " ") : "";
    state.textContent = since ? `Live since ${since}. Read-only.` : "Live. Read-only.";
  } else if (live) {
    state.textContent = `A link is live for \u201c${
      shareInfo.list_name || "another list"
    }\u201d. Switch it to this list, or stop sharing.`;
  } else {
    state.textContent = "No public link is active.";
  }

  const start = $("#sh-start");
  start.hidden = !!sameList;
  start.textContent = live ? "Switch to this list" : "Create link";
  $("#sh-stop").hidden = !live;
  $("#sh-copy").disabled = !live;
}

async function refreshShare() {
  try {
    shareInfo = await api("/api/share");
  } catch (err) {
    shareInfo = { active: false };
  }
  paintShare();
}

async function startShare() {
  const btn = $("#sh-start");
  btn.disabled = true;
  btn.textContent = "Creating…";
  try {
    const current = activeList();
    shareInfo = await api("/api/share", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ list_id: current ? current.id : null }),
    });
  } catch (err) {
    flash(err.message);
  }
  btn.disabled = false;
  btn.textContent = "Create link";
  paintShare();
}

async function stopShare() {
  if (!confirm("Stop sharing? The public link stops working immediately.")) return;
  try {
    shareInfo = await api("/api/share", { method: "DELETE" });
  } catch (err) {
    flash(err.message);
  }
  paintShare();
}

async function copyShare() {
  const value = $("#sh-url").textContent;
  if (!value) return;
  try {
    await navigator.clipboard.writeText(value);
    flash("Link copied");
  } catch (err) {
    const tmp = document.createElement("textarea");
    tmp.value = value;
    document.body.append(tmp);
    tmp.select();
    document.execCommand("copy");
    tmp.remove();
    flash("Link copied");
  }
}

async function openShare() {
  $("#share").hidden = false;
  paintShare();
  await refreshShare();
}

function closeShare() {
  $("#share").hidden = true;
}

/* ---------------- session (view-only when public) ---------------- */

async function initSession() {
  try {
    const s = await api("/api/session");
    viewOnly = !!s.view_only;
    shareInfo = s.share || { active: false };
    if (viewOnly) document.documentElement.dataset.view = "read";
  } catch (err) {
    /* offline: keep editing UI, writes will fail loudly */
  }
}

/* ---------------- theme ---------------- */

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("checklist-theme-2", theme);
}

/* ---------------- live sync ---------------- */

async function poll() {
  if (document.hidden) return;
  try {
    const res = await api("/api/version");
    if (res.version === version) return;
    if (isEditing()) {
      pendingSync = true;
      return;
    }
    await load();
  } catch (err) {
    /* tunnel hiccup: next tick retries */
  }
}

/* ---------------- boot ---------------- */

function boot() {
  applyTheme(localStorage.getItem("checklist-theme-2") || "light");

  $("#theme").addEventListener("click", () => {
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  });

  $("#add-form").addEventListener("submit", addItem);
  const input = $("#new-item");
  input.addEventListener("input", () => {
    $("#add-form .primary").disabled = !input.value.trim();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") input.blur();
  });

  $("#new-list").addEventListener("click", newList);
  $("#new-section").addEventListener("click", newSection);
  $("#from-kanban").addEventListener("click", openKanban);
  $("#kb-close").addEventListener("click", closeKanban);
  $("#kb-search").addEventListener("input", renderKanbanList);
  $("#kanban").addEventListener("click", (e) => {
    if (e.target.id === "kanban") closeKanban();
  });
  $("#delete-list").addEventListener("click", deleteList);
  $("#archive-passed").addEventListener("click", archivePassed);
  $("#share-btn").addEventListener("click", openShare);
  $("#archive-open").addEventListener("click", openArchive);
  $("#ar-close").addEventListener("click", closeArchive);
  $("#ar-restore-all").addEventListener("click", () => restoreArchived(archiveItems.map((i) => i.id)));
  $("#ar-search").addEventListener("input", (e) => {
    archiveQuery = e.target.value.trim();
    clearTimeout(renderArchive.timer);
    renderArchive.timer = setTimeout(() => loadArchive().catch((err) => flash(err.message)), 220);
  });
  $("#archive").addEventListener("click", (e) => {
    if (e.target.id === "archive") closeArchive();
  });
  $("#sh-close").addEventListener("click", closeShare);
  $("#sh-start").addEventListener("click", startShare);
  $("#sh-stop").addEventListener("click", stopShare);
  $("#sh-copy").addEventListener("click", copyShare);
  $("#share").addEventListener("click", (e) => {
    if (e.target.id === "share") closeShare();
  });

  $("#lb-close").addEventListener("click", closeLightbox);
  $("#lightbox").addEventListener("click", (e) => {
    if (e.target.id === "lightbox") closeLightbox();
  });
  $("#lb-del").addEventListener("click", () => {
    if (lightboxAtt) removeAttachment(lightboxAtt);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("#kanban").hidden) closeKanban();
    if (e.key === "Escape" && !$("#archive").hidden) closeArchive();
    if (e.key === "Escape" && !$("#share").hidden) closeShare();
    if (e.key === "Escape" && lightboxAtt) closeLightbox();
    if (e.key === "/" && !isEditing()) {
      e.preventDefault();
      input.focus();
    }
  });

  document.addEventListener("focusout", () => {
    setTimeout(() => {
      if (pendingSync && !isEditing()) {
        pendingSync = false;
        load();
      }
    }, 120);
  });

  initSession()
    .then(() => load())
    .catch((err) => flash(err.message));
  setInterval(poll, POLL_MS);
}

boot();
