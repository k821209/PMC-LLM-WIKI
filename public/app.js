"use strict";

// ── xterm.js ──────────────────────────────────────────────────────────────────
const term = new Terminal({
  theme: { background: "#1a1a1a", foreground: "#e0e0e0", cursor: "#4a9eff",
           selectionBackground: "rgba(74,158,255,.3)" },
  fontFamily: "'Cascadia Code','Fira Code','Consolas',monospace",
  fontSize: 14, lineHeight: 1.2, cursorBlink: true, scrollback: 5000,
});
const fitAddon = new FitAddon.FitAddon();
term.loadAddon(fitAddon);
term.open(document.getElementById("terminal-container"));
fitAddon.fit();

// ── Terminal WebSocket ────────────────────────────────────────────────────────
let termWs = null;
const termBadge = document.getElementById("terminal-status");

function connectTerminal() {
  termWs = new WebSocket(`ws://${location.host}/ws/terminal`);
  termWs.binaryType = "arraybuffer";
  termWs.onopen = () => {
    termBadge.className = "term-badge connected";
    termWs.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
  };
  termWs.onmessage = (e) => term.write(
    e.data instanceof ArrayBuffer ? new Uint8Array(e.data) : e.data
  );
  termWs.onclose = () => {
    termBadge.className = "term-badge disconnected";
    term.write("\r\n\x1b[33m[disconnected — reconnecting…]\x1b[0m\r\n");
    setTimeout(connectTerminal, 3000);
  };
  termWs.onerror = () => termWs.close();
}
term.onData((d) => {
  if (termWs?.readyState === WebSocket.OPEN)
    termWs.send(JSON.stringify({ type: "input", data: d }));
});
new ResizeObserver(() => {
  fitAddon.fit();
  if (termWs?.readyState === WebSocket.OPEN)
    termWs.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
}).observe(document.getElementById("terminal-container"));
connectTerminal();

// ── Render WebSocket ──────────────────────────────────────────────────────────
const statusEl = document.getElementById("status");

function connectRender() {
  const ws = new WebSocket(`ws://${location.host}/ws/render`);
  ws.onopen = () => { statusEl.textContent = "connected"; };
  ws.onmessage = (e) => dispatch(JSON.parse(e.data));
  ws.onclose = () => { statusEl.textContent = "disconnected"; setTimeout(connectRender, 3000); };
}
connectRender();

// ── Tab switching ─────────────────────────────────────────────────────────────
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-content").forEach((c) => c.classList.toggle("active", c.id === `tab-${name}`));
}

// ── Dispatch ──────────────────────────────────────────────────────────────────
function dispatch({ type, data }) {
  switch (type) {
    case "render_wiki_page":
      // MCP push: update selection state before rendering
      _selectedType = data.page_type;
      _selectedId   = data.entity_id;
      if (data.page_type === "paper") _activePaper = data.entity_id;
      renderWikiPage(data);
      switchTab("viewer");
      break;
    case "render_entity_link":        appendLinkToCurrentPage(data);  break;
    case "render_entity_links_panel": renderLinksPanel(data);         switchTab("graph"); break;
    case "render_contradiction":      appendContradiction(data);      switchTab("lint"); break;
    case "render_contradictions_panel": renderContradictionsPanel(data); switchTab("lint"); break;
    case "render_search_results":     renderSearchResults(data);      switchTab("viewer"); break;
    case "render_knowledge_log":      renderKnowledgeLog(data);       switchTab("log"); break;
    case "clear_panel":               clearPanel();                   break;
    case "history_update":            renderHistory(data);            break;
  }
}

// ── History sidebar state ─────────────────────────────────────────────────────
let _selectedType  = null;   // page type currently shown in viewer
let _selectedId    = null;   // entity id currently shown in viewer
let _activePaper   = null;   // paper expanded in sidebar
let _paperChildren = {};     // { paperId: [{page_type, entity_id, title}] }
let _lastHistory   = [];

async function loadHistory() {
  try {
    const data = await fetch("/api/papers").then((r) => r.json());
    renderHistory(data);
  } catch (_) {}
}

function renderHistory(pages) {
  _lastHistory = pages || [];
  const list = document.getElementById("history-list");

  // Papers are the roots; all others (concept/author) are children of a paper
  const papers = _lastHistory.filter((p) => p.page_type === "paper");

  if (!papers.length) {
    list.innerHTML = `<div style="padding:8px 12px;font-size:12px;color:#555">등록된 논문이 없습니다.</div>`;
    return;
  }

  list.innerHTML = papers.map((p) => {
    const pid       = p.entity_id;
    const isActive  = pid === _activePaper;
    const isPaperSel = _selectedType === "paper" && _selectedId === pid;
    const children  = isActive ? (_paperChildren[pid] || []) : [];

    const paperRow = `
      <div class="history-item${isPaperSel ? " selected" : ""}${isActive ? " expanded" : ""}"
           data-type="paper" data-id="${esc(pid)}"
           onclick="loadPage('paper','${esc(pid)}')">
        <span class="expand-arrow">▶</span>
        <span class="entity-badge paper">P</span>
        <span class="h-title">${esc(p.title || pid)}</span>
        <span class="h-ver">v${p.version || 1}</span>
      </div>`;

    const childrenHtml = children.length ? `
      <div class="history-children">
        ${children.map((c) => {
          const isChildSel = _selectedType === c.page_type && _selectedId === c.entity_id;
          return `<div class="history-item child${isChildSel ? " selected" : ""}"
                       data-type="${esc(c.page_type)}" data-id="${esc(c.entity_id)}"
                       onclick="loadPage('${esc(c.page_type)}','${esc(c.entity_id)}')">
            <span class="entity-badge ${esc(c.page_type)}">${c.page_type[0].toUpperCase()}</span>
            <span class="h-title">${esc(c.title || c.entity_id)}</span>
          </div>`;
        }).join("")}
      </div>` : "";

    return paperRow + childrenHtml;
  }).join("");
}

async function loadPage(pageType, entityId) {
  // Update selection state first
  _selectedType = pageType;
  _selectedId   = entityId;
  if (pageType === "paper") _activePaper = entityId;
  // If clicking a child, keep _activePaper so tree stays open

  updateBreadcrumb();
  renderHistory(_lastHistory);  // re-render with new selection — no DOM flicker

  try {
    const data = await fetch(`/api/page?type=${encodeURIComponent(pageType)}&id=${encodeURIComponent(entityId)}`)
      .then((r) => r.json());
    if (data && data.entity_id) {
      renderWikiPage(data);
      switchTab("viewer");
    }
  } catch (e) {
    console.error("loadPage failed:", e);
  }
}

function updateBreadcrumb() {
  const bc     = document.getElementById("sidebar-breadcrumb");
  const bcPaper = document.getElementById("bc-paper");
  const bcChild = document.getElementById("bc-child");

  if (!_activePaper || _selectedType === "paper") {
    bc.classList.add("hidden");
    return;
  }

  // Find paper title
  const paperPage = _lastHistory.find((p) => p.page_type === "paper" && p.entity_id === _activePaper);
  const paperLabel = paperPage ? (paperPage.title || _activePaper) : _activePaper;

  // Find child title from children cache
  const children = _paperChildren[_activePaper] || [];
  const childPage = children.find((c) => c.page_type === _selectedType && c.entity_id === _selectedId);
  const childLabel = childPage ? (childPage.title || _selectedId) : _selectedId;

  bcPaper.textContent = paperLabel.length > 18 ? paperLabel.slice(0, 16) + "…" : paperLabel;
  bcPaper.onclick = () => loadPage("paper", _activePaper);
  bcChild.textContent = childLabel;
  bc.classList.remove("hidden");
}

// ── Wiki Page renderer ────────────────────────────────────────────────────────
const renderContent = document.getElementById("render-content");

function clearPanel() {
  renderContent.innerHTML = "";
  document.getElementById("graph-content").innerHTML = '<div class="empty-state">Cross-reference 정보가 없습니다.</div>';
}

function renderWikiPage(d) {
  const { page_type, entity_id, title, meta = {}, content = "", version = 1, links = [] } = d;
  renderContent.innerHTML = "";

  // Partition links
  const authors  = links.filter((l) => l.link_type === "authored_by" && l.from_id === entity_id);
  const concepts = links.filter((l) => l.to_type === "concept" && l.from_id === entity_id);
  const papers   = links.filter((l) => l.to_type === "paper"   && l.from_id === entity_id);
  const inbound  = links.filter((l) => l.to_id === entity_id && l.link_type !== "authored_by");
  const otherOut = links.filter((l) =>
    l.from_id === entity_id &&
    l.link_type !== "authored_by" &&
    l.to_type !== "concept" &&
    l.to_type !== "paper"
  );

  // Update children cache for the active paper
  if (page_type === "paper") {
    _paperChildren[entity_id] = [
      ...authors.map((l) => ({ page_type: "author",  entity_id: l.to_id, title: l.to_id })),
      ...concepts.map((l) => ({ page_type: "concept", entity_id: l.to_id, title: l.to_id })),
    ];
    // Refresh sidebar tree to show newly known children
    renderHistory(_lastHistory);
  }

  const metaAuthors = Array.isArray(meta.authors) ? meta.authors.join(", ") : (meta.authors || "");

  const page = document.createElement("div");
  page.className = "wiki-page";
  page.innerHTML = `
    <div class="wiki-header">
      <div class="wiki-type-row">
        <span class="wiki-type-label ${esc(page_type)}">${esc(page_type)}</span>
        <span class="wiki-version">v${version} · <span style="user-select:all">${esc(entity_id)}</span></span>
      </div>
      <div class="wiki-title">${esc(title)}</div>
      ${metaAuthors || meta.journal ? `<div class="wiki-meta">
        ${metaAuthors ? `<span>${esc(metaAuthors)}</span><br>` : ""}
        ${meta.journal ? `<span>${esc(meta.journal)}</span>` : ""}
        ${meta.year ? ` · ${esc(meta.year)}` : ""}
      </div>` : ""}
      ${meta.doi ? `<div class="wiki-doi">DOI: ${esc(meta.doi)}</div>` : ""}
    </div>

    ${authors.length ? `
    <div class="related-section">
      <div class="related-title"><span class="related-icon author">A</span>Authors</div>
      <div class="related-cards" id="rc-authors">
        ${authors.map((l) => relatedCard("author", l.to_id, l.to_id, null, l.context)).join("")}
      </div>
    </div>` : ""}

    ${concepts.length ? `
    <div class="related-section">
      <div class="related-title"><span class="related-icon concept">C</span>Concepts</div>
      <div class="related-cards" id="rc-concepts">
        ${concepts.map((l) => relatedCard("concept", l.to_id, l.to_id, l.link_type, l.context)).join("")}
      </div>
    </div>` : ""}

    ${papers.length ? `
    <div class="related-section">
      <div class="related-title"><span class="related-icon paper">P</span>Related Papers</div>
      <div class="related-cards" id="rc-papers">
        ${papers.map((l) => relatedCard("paper", l.to_id, l.to_id, l.link_type, l.context)).join("")}
      </div>
    </div>` : ""}

    <div class="wiki-content">${renderMarkdown(content)}</div>

    ${inbound.length ? `
    <div class="related-section">
      <div class="related-title">← Cited by</div>
      <div class="related-cards">
        ${inbound.map((l) => relatedCard(l.from_type, l.from_id, l.from_id, l.link_type, l.context)).join("")}
      </div>
    </div>` : ""}

    ${otherOut.length ? `
    <div class="related-section">
      <div class="related-title">→ Other links</div>
      <div class="link-chips">
        ${otherOut.map((l) => `<span class="link-chip" data-link="${esc(l.link_type)}"
          onclick="loadPage('${esc(l.to_type)}','${esc(l.to_id)}')"
          title="${esc(l.context || "")}">
          <span class="ltype">${esc(l.link_type)}</span> ${esc(l.to_id)}
        </span>`).join("")}
      </div>
    </div>` : ""}`;

  renderContent.appendChild(page);
  renderLinksPanel({ entity_type: page_type, entity_id, links });
}

function relatedCard(type, id, label, badge, context) {
  return `<div class="related-card" onclick="loadPage('${esc(type)}','${esc(id)}')">
    <div class="related-card-top">
      <span class="entity-badge ${esc(type)}">${type[0].toUpperCase()}</span>
      <span class="related-card-id">${esc(label)}</span>
      ${badge ? `<span class="related-badge" data-link="${esc(badge)}">${esc(badge)}</span>` : ""}
    </div>
    ${context ? `<div class="related-card-ctx">${esc(context)}</div>` : ""}
  </div>`;
}

function appendLinkToCurrentPage(link) {
  const container = document.getElementById("link-chips-container");
  if (!container) return;
  const chip = document.createElement("span");
  chip.className = "link-chip";
  chip.dataset.link = link.link_type;
  const target = link.to_id || link.from_id;
  const targetType = link.to_type || link.from_type;
  chip.innerHTML = `<span class="ltype">${esc(link.link_type)}</span> ${esc(target)}`;
  chip.onclick = () => loadPage(targetType, target);
  chip.title = link.context || "";
  container.appendChild(chip);
}

// ── Markdown renderer (minimal) ───────────────────────────────────────────────
function renderMarkdown(md) {
  if (!md) return "";
  let html = esc(md)
    .replace(/^## (.+)$/gm, '<h2>$1</h2>')
    .replace(/^### (.+)$/gm, '<h3>$1</h3>')
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\[\[([^\]]+)\]\]/g, (_m, name) => {
      const slug = name.toLowerCase().replace(/\s+/g, "-");
      return `<span class="wiki-link" onclick="loadPage('concept','${slug}')">${name}</span>`;
    })
    .replace(/^- (.+)$/gm, '<li>$1</li>')
    .replace(/(<li>.*<\/li>\n?)+/g, (m) => `<ul>${m}</ul>`)
    .replace(/\n\n/g, '</p><p>')
    .replace(/^(?!<[h|u|o|l])(.+)$/gm, '$1');
  return `<p>${html}</p>`;
}

// ── Links panel (graph tab) ───────────────────────────────────────────────────
function renderLinksPanel({ entity_type, entity_id, links }) {
  const el = document.getElementById("graph-content");
  if (!links || !links.length) {
    el.innerHTML = `<div class="empty-state">${esc(entity_id)}의 Cross-reference가 없습니다.</div>`;
    return;
  }
  el.innerHTML = `
    <div style="margin-bottom:10px;font-size:12px;color:var(--text-dim)">
      <strong style="color:var(--text)">${esc(entity_id)}</strong> — ${links.length}개 링크
    </div>
    <table class="links-table">
      <thead><tr><th>방향</th><th>연결 유형</th><th>대상</th><th>Context</th></tr></thead>
      <tbody>
        ${links.map((l) => {
          const isFrom = l.from_id === entity_id;
          const dir = isFrom ? "→" : "←";
          const target = isFrom ? `${l.to_type}/${l.to_id}` : `${l.from_type}/${l.from_id}`;
          return `<tr onclick="loadPage('${esc(isFrom ? l.to_type : l.from_type)}','${esc(isFrom ? l.to_id : l.from_id)}')"
                      style="cursor:pointer">
            <td style="color:var(--text-dim)">${dir}</td>
            <td><span class="link-chip" data-link="${esc(l.link_type)}" style="cursor:default">${esc(l.link_type)}</span></td>
            <td style="color:var(--accent)">${esc(target)}</td>
            <td style="color:var(--text-dim);font-size:11px">${esc(l.context || "")}</td>
          </tr>`;
        }).join("")}
      </tbody>
    </table>`;
}

// ── Contradiction ─────────────────────────────────────────────────────────────
const lintContent = document.getElementById("lint-content");

function appendContradiction(d) {
  const emptyState = lintContent.querySelector(".empty-state");
  if (emptyState) emptyState.remove();
  const el = document.createElement("div");
  el.className = "contradiction-card";
  el.innerHTML = `
    <div class="contra-topic">⚠ ${esc(d.topic)}</div>
    <div class="contra-papers">${esc(d.paper_a)} ↔ ${esc(d.paper_b)}</div>
    <div class="contra-desc">${esc(d.description)}</div>
    <div class="contra-status">status: open</div>`;
  lintContent.appendChild(el);
}

function renderContradictionsPanel({ items }) {
  lintContent.innerHTML = "";
  if (!items.length) {
    lintContent.innerHTML = '<div class="empty-state">미해결 Contradiction이 없습니다.</div>';
    return;
  }
  items.forEach((c) => {
    const el = document.createElement("div");
    el.className = "contradiction-card";
    el.innerHTML = `
      <div class="contra-topic">⚠ ${esc(c.topic)}</div>
      <div class="contra-papers">${esc(c.paper_a)} ↔ ${esc(c.paper_b)}</div>
      <div class="contra-desc">${esc(c.description)}</div>
      <div class="contra-status">status: ${esc(c.status)} · ID: ${c.id}</div>`;
    lintContent.appendChild(el);
  });
}

// ── Search results ────────────────────────────────────────────────────────────
function renderSearchResults({ query, results }) {
  renderContent.innerHTML = `
    <div style="font-size:13px;margin-bottom:12px;color:var(--text-dim)">
      "<strong style="color:var(--text)">${esc(query)}</strong>" 검색 결과 — ${results.length}건
    </div>
    ${results.map((r) => `
      <div class="search-result" onclick="loadPage('${esc(r.page_type)}','${esc(r.entity_id)}')">
        <div class="sr-title">
          <span class="entity-badge ${esc(r.page_type)}" style="margin-right:6px">${r.page_type[0].toUpperCase()}</span>
          ${esc(r.title || r.entity_id)}
        </div>
        <div class="sr-meta">${esc(r.entity_id)} · v${r.version}</div>
      </div>`).join("")}`;
}

// ── Knowledge log ─────────────────────────────────────────────────────────────
function renderKnowledgeLog({ entries }) {
  const el = document.getElementById("log-content");
  if (!entries.length) {
    el.innerHTML = '<div class="empty-state">Knowledge log가 없습니다.</div>';
    return;
  }
  el.innerHTML = entries.map((e) => `
    <div class="log-entry">
      <span class="log-op ${esc(e.operation)}">${esc(e.operation)}</span>
      <span class="log-entity">${esc(e.entity_id || "")}</span>
      <span class="log-summary">${esc(e.summary || "")}</span>
      <span class="log-time">${fmtTime(e.created_at)}</span>
    </div>`).join("");
}

// ── Divider resize ────────────────────────────────────────────────────────────
const divider   = document.getElementById("divider");
const leftPanel = document.getElementById("left-panel");
let dragging = false;
divider.addEventListener("mousedown", (e) => { dragging = true; e.preventDefault(); });
document.addEventListener("mousemove", (e) => {
  if (!dragging) return;
  const pct = (e.clientX / document.getElementById("main").clientWidth) * 100;
  leftPanel.style.width = Math.max(20, Math.min(80, pct)) + "%";
  fitAddon.fit();
});
document.addEventListener("mouseup", () => { dragging = false; });

// ── Utilities ─────────────────────────────────────────────────────────────────
function esc(s) {
  return String(s ?? "")
    .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}
function fmtTime(dt) {
  if (!dt) return "";
  try { return new Date(dt + "Z").toLocaleString("ko-KR", { month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit" }); }
  catch { return String(dt).slice(0,16); }
}

// ── Init ──────────────────────────────────────────────────────────────────────
loadHistory();
