(function (global) {
  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function highlightText(text, query) {
    var safe = escapeHtml(text);
    if (!query) return safe;
    var escaped = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return safe.replace(new RegExp("(" + escaped + ")", "gi"), "<mark>$1</mark>");
  }

  function renderSelectOptions(selectEl, label, values, currentVal) {
    var html = '<option value="">全部' + label + "</option>";
    values.forEach(function (v) {
      var sel = v === currentVal ? " selected" : "";
      html += '<option value="' + escapeHtml(v) + '"' + sel + ">" + escapeHtml(v) + "</option>";
    });
    selectEl.innerHTML = html;
  }

  function renderExplorer(state, actions) {
    var q = state.query.trim().toLowerCase();
    var f = state.filters;
    var filteredCols = state.data.columns.filter(function (c) {
      if (f.layer && c.layer !== f.layer) return false;
      if (f.schema && c.schema !== f.schema) return false;
      if (f.type && c.data_type !== f.type) return false;
      if (f.source && c.source !== f.source) return false;
      if (!q) return true;
      var hay = (c.schema + " " + c.table + " " + c.columns + " " + c.column_comment + " " + c.data_type + " " + c.source + " " + c.logic_desc).toLowerCase();
      return hay.indexOf(q) !== -1;
    });

    var tableIds = new Set(filteredCols.map(function (c) { return c.table_id; }));
    var filteredTables = state.data.tables.filter(function (t) { return tableIds.has(t.id); });

    var statusEl = document.getElementById("explorer-status");
    statusEl.textContent = "匹配 " + filteredTables.length + " 张表 · " + filteredCols.length + " 个字段";
    var hasFilter = Boolean(f.layer || f.schema || f.type || f.source);
    document.getElementById("btn-clear-filters").classList.toggle("hidden", !hasFilter);

    var container = document.getElementById("explorer-content");
    if (!filteredCols.length) {
      container.innerHTML = '<div class="kpi-card">未找到匹配的库表或字段，请调整关键词或筛选条件。</div>';
      return;
    }

    if (state.explorerMode === "tables") {
      var colsByTable = {};
      filteredCols.forEach(function (c) {
        (colsByTable[c.table_id] = colsByTable[c.table_id] || []).push(c.columns);
      });
      container.innerHTML = '<div class="cards-grid">' + filteredTables.map(function (t) {
        var preview = (colsByTable[t.id] || []).slice(0, 8).join(", ");
        return (
          '<article class="table-card" data-table-id="' + escapeHtml(t.id) + '">' +
            '<div class="card-head">' +
              '<div><div class="card-schema">' + highlightText(t.schema, state.query) + '</div>' +
              '<div class="card-title">' + highlightText(t.table, state.query) + '</div></div>' +
              '<span class="badge badge-layer-' + escapeHtml(t.layer) + '">' + escapeHtml(t.layer) + '</span>' +
            '</div>' +
            '<div class="card-cols-preview mono">' + highlightText(preview, state.query) + '</div>' +
            '<div class="card-meta">' +
              '<span>' + t.column_count + ' 字段 · 注释率 ' + t.comment_coverage + '%</span>' +
              '<button class="mini-link" data-focus-id="' + escapeHtml(t.id) + '">3D 定位</button>' +
            '</div>' +
          "</article>"
        );
      }).join("") + "</div>";
    } else {
      container.innerHTML =
        '<div class="table-wrap"><table class="data-table"><thead><tr>' +
        "<th>Schema</th><th>Table</th><th>Column</th><th>数据类型</th><th>字段注释</th><th>来源</th><th>加工逻辑</th>" +
        "</tr></thead><tbody>" +
        filteredCols.map(function (c) {
          return (
            '<tr data-table-id="' + escapeHtml(c.table_id) + '" style="cursor:pointer">' +
              '<td class="mono">' + highlightText(c.schema, state.query) + "</td>" +
              '<td class="mono"><strong>' + highlightText(c.table, state.query) + "</strong></td>" +
              '<td class="mono">' + highlightText(c.columns, state.query) + "</td>" +
              '<td><span class="badge">' + highlightText(c.data_type, state.query) + "</span></td>" +
              "<td>" + (c.column_comment ? highlightText(c.column_comment, state.query) : '<span style="color:var(--muted)">—</span>') + "</td>" +
              '<td class="mono">' + highlightText(c.source, state.query) + "</td>" +
              "<td>" + highlightText(c.logic_desc, state.query) + "</td>" +
            "</tr>"
          );
        }).join("") +
        "</tbody></table></div>";
    }

    container.querySelectorAll("[data-focus-id]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        actions.focus3D(btn.getAttribute("data-focus-id"));
      });
    });
    container.querySelectorAll("[data-table-id]").forEach(function (el) {
      el.addEventListener("click", function () {
        actions.openDrawer(el.getAttribute("data-table-id"));
      });
    });
  }

  function renderDrawer(tableId, state, actions) {
    var table = state.data.tables.find(function (t) { return t.id === tableId; });
    if (!table) return;
    document.getElementById("drawer-title").textContent = table.id;
    document.getElementById("drawer-badges").innerHTML =
      '<span class="badge badge-layer-' + escapeHtml(table.layer) + '">' + escapeHtml(table.layer) + "</span>" +
      '<span class="badge">' + table.column_count + " 字段</span>" +
      '<span class="badge">注释完整率 ' + table.comment_coverage + "%</span>" +
      '<span class="badge">来源 ' + escapeHtml(table.primary_source) + "</span>";

    var upstream = state.data.edges.filter(function (e) { return e.target === tableId; }).map(function (e) { return e.source; });
    var downstream = state.data.edges.filter(function (e) { return e.source === tableId; }).map(function (e) { return e.target; });
    var lineageHtml =
      '<div class="lineage-row"><span style="color:var(--muted)">上游依赖:</span>' +
      (upstream.length ? upstream.map(function (id) { return '<button class="lineage-chip" data-jump="' + escapeHtml(id) + '">' + escapeHtml(id) + "</button>"; }).join("") : '<span style="color:var(--muted)">外部接入源 (' + escapeHtml(table.primary_source) + ")</span>") +
      '</div><div class="lineage-row"><span style="color:var(--muted)">下游产出:</span>' +
      (downstream.length ? downstream.map(function (id) { return '<button class="lineage-chip" data-jump="' + escapeHtml(id) + '">' + escapeHtml(id) + "</button>"; }).join("") : '<span style="color:var(--muted)">终端应用表</span>') +
      "</div>";
    var lineageEl = document.getElementById("drawer-lineage");
    lineageEl.innerHTML = lineageHtml;
    lineageEl.querySelectorAll("[data-jump]").forEach(function (chip) {
      chip.addEventListener("click", function () { actions.openDrawer(chip.getAttribute("data-jump")); });
    });

    var cols = state.data.columns.filter(function (c) { return c.table_id === tableId; });
    var filterInput = document.getElementById("drawer-col-filter");
    function paintCols() {
      var k = filterInput.value.trim().toLowerCase();
      var list = !k ? cols : cols.filter(function (c) {
        return (c.columns + " " + c.column_comment + " " + c.data_type + " " + c.logic_desc).toLowerCase().indexOf(k) !== -1;
      });
      document.getElementById("drawer-columns").innerHTML =
        '<table class="data-table"><thead><tr><th>字段</th><th>类型</th><th>注释</th><th>加工逻辑</th></tr></thead><tbody>' +
        list.map(function (c) {
          return (
            "<tr><td class='mono'><strong>" + highlightText(c.columns, filterInput.value) + "</strong></td>" +
            "<td class='mono'>" + escapeHtml(c.data_type) + "</td>" +
            "<td>" + (c.column_comment ? highlightText(c.column_comment, filterInput.value) : '<span style="color:var(--muted)">缺失</span>') + "</td>" +
            "<td>" + highlightText(c.logic_desc, filterInput.value) + "</td></tr>"
          );
        }).join("") +
        "</tbody></table>";
    }
    filterInput.value = "";
    filterInput.oninput = paintCols;
    paintCols();

    document.getElementById("btn-focus-3d").onclick = function () { actions.focus3D(tableId); };
    document.getElementById("drawer-backdrop").classList.remove("hidden");
    document.getElementById("table-drawer").classList.add("open");
  }

  global.ExplorerUI = {
    renderSelectOptions: renderSelectOptions,
    renderExplorer: renderExplorer,
    renderDrawer: renderDrawer
  };
})(window);
