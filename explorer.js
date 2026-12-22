(function (global) {
  var Utils = global.DataDictUtils;
  var escapeHtml = Utils.escapeHtml;
  var highlightText = Utils.highlightText;
  var buildLayerColorMap = Utils.buildLayerColorMap;
  var layerBadgeStyle = Utils.layerBadgeStyle;

  var COL_PAGE_SIZE = 200;
  var TABLE_PAGE_SIZE = 100;
  var lastSig = "";
  var displayLimit = TABLE_PAGE_SIZE;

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
      if (f.addedIn && c.added_in !== f.addedIn) return false;
      if (!q) return true;
      var hay = (c.schema + " " + c.table + " " + c.columns + " " + c.column_comment + " " + c.data_type + " " + c.source + " " + c.logic_desc).toLowerCase();
      return hay.indexOf(q) !== -1;
    });

    var tableIds = new Set(filteredCols.map(function (c) { return c.table_id; }));
    var filteredTables = state.data.tables.filter(function (t) { return tableIds.has(t.id); });

    var statusEl = document.getElementById("explorer-status");
    statusEl.textContent = "匹配 " + filteredTables.length + " 张表 · " + filteredCols.length + " 个字段";
    var hasFilter = Boolean(f.layer || f.schema || f.type || f.source || f.addedIn);
    document.getElementById("btn-clear-filters").classList.toggle("hidden", !hasFilter);

    var container = document.getElementById("explorer-content");
    if (!filteredCols.length) {
      container.innerHTML = '<div class="kpi-card">未找到匹配的库表或字段，请调整关键词或筛选条件。</div>';
      return;
    }

    var hasSource = state.data.stats.has_source !== false;
    var hasLogic = state.data.stats.has_logic !== false;
    var hasVersion = Boolean(state.data.version);
    var layerColorMap = buildLayerColorMap(state.data.layers);
    var pageSize = state.explorerMode === "tables" ? TABLE_PAGE_SIZE : COL_PAGE_SIZE;
    var sig = [
      state.data.filename || "",
      state.data.version || "",
      state.explorerMode,
      q,
      f.layer || "",
      f.schema || "",
      f.type || "",
      f.source || "",
      f.addedIn || ""
    ].join("\0");
    if (sig !== lastSig) {
      lastSig = sig;
      displayLimit = pageSize;
    }

    var totalItems = state.explorerMode === "tables" ? filteredTables.length : filteredCols.length;
    var shownTables = state.explorerMode === "tables" ? filteredTables.slice(0, displayLimit) : filteredTables;
    var shownCols = state.explorerMode === "tables" ? filteredCols : filteredCols.slice(0, displayLimit);
    var moreBar = "";
    if (totalItems > displayLimit) {
      var remain = totalItems - displayLimit;
      var unit = state.explorerMode === "tables" ? "张表" : "个字段";
      moreBar =
        '<div class="load-more-bar">' +
          '<span style="font-size:12px;color:var(--muted)">已显示 ' + displayLimit + ' / ' + totalItems + ' ' + unit + '</span>' +
          '<button type="button" id="btn-explorer-more" class="action-btn ghost">加载更多 (' + Math.min(pageSize, remain) + ')</button>' +
          '<button type="button" id="btn-explorer-all" class="action-btn ghost">显示全部</button>' +
        '</div>';
    }

    if (state.explorerMode === "tables") {
      var colsByTable = {};
      filteredCols.forEach(function (c) {
        (colsByTable[c.table_id] = colsByTable[c.table_id] || []).push(c.columns);
      });
      container.innerHTML = '<div class="cards-grid">' + shownTables.map(function (t) {
        var preview = (colsByTable[t.id] || []).slice(0, 8).join(", ");
        var verBadges = "";
        if (t.added_in) {
          if (t.is_new_in_version) {
            verBadges = '<div class="card-ver-row"><span class="badge badge-new">NEW · ' + escapeHtml(t.added_in) + '</span></div>';
          } else {
            verBadges =
              '<div class="card-ver-row">' +
                '<span class="badge badge-ver">首见 ' + escapeHtml(t.added_in) + '</span>' +
                (t.new_columns_in_version > 0 ? ('<span class="badge badge-mod">+' + t.new_columns_in_version + ' 字段</span>') : '') +
              '</div>';
          }
        }
        return (
          '<article class="table-card" data-table-id="' + escapeHtml(t.id) + '">' +
            '<div class="card-head">' +
              '<div><div class="card-schema">' + highlightText(t.schema, state.query) + '</div>' +
              '<div class="card-title">' + highlightText(t.table, state.query) + '</div></div>' +
              '<span class="badge" style="' + layerBadgeStyle(t.layer, layerColorMap) + '">' + escapeHtml(t.layer) + '</span>' +
            '</div>' +
            verBadges +
            '<div class="card-cols-preview mono">' + highlightText(preview, state.query) + '</div>' +
            '<div class="card-meta">' +
              '<span>' + t.column_count + ' 字段 · 注释率 ' + t.comment_coverage + '%</span>' +
              '<button class="mini-link" data-focus-id="' + escapeHtml(t.id) + '">3D 定位</button>' +
            '</div>' +
          "</article>"
        );
      }).join("") + "</div>" + moreBar;
    } else {
      container.innerHTML =
        '<div class="table-wrap"><table class="data-table"><thead><tr>' +
        "<th>Schema</th><th>Table</th><th>Column</th><th>数据类型</th><th>字段注释</th>" +
        (hasVersion ? "<th>新增版本</th>" : "") +
        (hasSource ? "<th>来源</th>" : "") +
        (hasLogic ? "<th>加工逻辑</th>" : "") +
        "</tr></thead><tbody>" +
        shownCols.map(function (c) {
          var verCell = hasVersion
            ? ('<td><span class="badge ' + (c.is_new_in_version ? 'badge-new' : 'badge-ver') + '">' + escapeHtml(c.added_in || "—") + '</span></td>')
            : "";
          return (
            '<tr data-table-id="' + escapeHtml(c.table_id) + '" style="cursor:pointer">' +
              '<td class="mono">' + highlightText(c.schema, state.query) + "</td>" +
              '<td class="mono"><strong>' + highlightText(c.table, state.query) + "</strong></td>" +
              '<td class="mono">' + highlightText(c.columns, state.query) + "</td>" +
              '<td><span class="badge">' + highlightText(c.data_type, state.query) + "</span></td>" +
              "<td>" + (c.column_comment ? highlightText(c.column_comment, state.query) : '<span style="color:var(--muted)">—</span>') + "</td>" +
              verCell +
              (hasSource ? ('<td class="mono">' + highlightText(c.source, state.query) + "</td>") : "") +
              (hasLogic ? ("<td>" + highlightText(c.logic_desc, state.query) + "</td>") : "") +
            "</tr>"
          );
        }).join("") +
        "</tbody></table></div>" + moreBar;
    }

    var moreBtn = document.getElementById("btn-explorer-more");
    if (moreBtn) {
      moreBtn.addEventListener("click", function () {
        displayLimit += pageSize;
        renderExplorer(state, actions);
      });
    }
    var allBtn = document.getElementById("btn-explorer-all");
    if (allBtn) {
      allBtn.addEventListener("click", function () {
        displayLimit = totalItems;
        renderExplorer(state, actions);
      });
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
    var hasSource = state.data.stats.has_source !== false;
    var hasLogic = state.data.stats.has_logic !== false;
    var hasVersion = Boolean(state.data.version);
    var layerColorMap = buildLayerColorMap(state.data.layers);
    document.getElementById("drawer-title").textContent = table.id;
    document.getElementById("drawer-badges").innerHTML =
      '<span class="badge" style="' + layerBadgeStyle(table.layer, layerColorMap) + '">' + escapeHtml(table.layer) + "</span>" +
      '<span class="badge">' + table.column_count + " 字段</span>" +
      '<span class="badge">注释完整率 ' + table.comment_coverage + "%</span>" +
      (table.added_in ? ('<span class="badge ' + (table.is_new_in_version ? 'badge-new' : 'badge-ver') + '">新增于 ' + escapeHtml(table.added_in) + "</span>") : "") +
      (table.new_columns_in_version > 0 ? ('<span class="badge badge-mod">本版 +' + table.new_columns_in_version + " 列</span>") : "") +
      (hasSource ? ('<span class="badge">来源 ' + escapeHtml(table.primary_source) + "</span>") : "");

    var upstream = state.data.edges
      .filter(function (e) { return (!e.kind || e.kind === "lineage") && e.target === tableId; })
      .map(function (e) { return e.source; });
    var downstream = state.data.edges
      .filter(function (e) { return (!e.kind || e.kind === "lineage") && e.source === tableId; })
      .map(function (e) { return e.target; });
    var keyLinks = state.data.edges
      .filter(function (e) { return e.kind === "key" && (e.source === tableId || e.target === tableId); })
      .map(function (e) {
        return {
          id: e.source === tableId ? e.target : e.source,
          keys: e.keys || []
        };
      });

    var lineageCount = state.data.stats.lineage_edge_count || 0;
    var lineageParts = [];
    if (lineageCount > 0 || upstream.length || downstream.length) {
      lineageParts.push(
        '<div class="lineage-row"><span style="color:var(--muted)">上游依赖:</span>' +
        (upstream.length
          ? upstream.map(function (id) { return '<button class="lineage-chip" data-jump="' + escapeHtml(id) + '">' + escapeHtml(id) + "</button>"; }).join("")
          : '<span style="color:var(--muted)">外部接入源 (' + escapeHtml(table.primary_source) + ")</span>") +
        "</div>"
      );
      lineageParts.push(
        '<div class="lineage-row"><span style="color:var(--muted)">下游产出:</span>' +
        (downstream.length
          ? downstream.map(function (id) { return '<button class="lineage-chip" data-jump="' + escapeHtml(id) + '">' + escapeHtml(id) + "</button>"; }).join("")
          : '<span style="color:var(--muted)">终端应用表</span>') +
        "</div>"
      );
    }
    if (keyLinks.length > 0 || lineageCount === 0) {
      lineageParts.push(
        '<div class="lineage-row"><span style="color:var(--muted)">字段关联:</span>' +
        (keyLinks.length
          ? keyLinks.map(function (item) {
              var keyText = item.keys.length ? (" (" + escapeHtml(item.keys.join(", ")) + ")") : "";
              return '<button class="lineage-chip lineage-chip-key" data-jump="' + escapeHtml(item.id) + '">' + escapeHtml(item.id) + keyText + "</button>";
            }).join("")
          : '<span style="color:var(--muted)">暂无关联表</span>') +
        "</div>"
      );
    }
    var lineageEl = document.getElementById("drawer-lineage");
    lineageEl.innerHTML = lineageParts.join("");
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
        '<table class="data-table"><thead><tr><th>字段</th><th>类型</th><th>注释</th>' +
        (hasVersion ? "<th>新增版本</th>" : "") +
        (hasLogic ? "<th>加工逻辑</th>" : "") +
        "</tr></thead><tbody>" +
        list.map(function (c) {
          var verCell = hasVersion
            ? ('<td><span class="badge ' + (c.is_new_in_version ? 'badge-new' : 'badge-ver') + '">' + escapeHtml(c.added_in || "—") + '</span></td>')
            : "";
          return (
            "<tr><td class='mono'><strong>" + highlightText(c.columns, filterInput.value) + "</strong></td>" +
            "<td class='mono'>" + escapeHtml(c.data_type) + "</td>" +
            "<td>" + (c.column_comment ? highlightText(c.column_comment, filterInput.value) : '<span style="color:var(--muted)">缺失</span>') + "</td>" +
            verCell +
            (hasLogic ? ("<td>" + highlightText(c.logic_desc, filterInput.value) + "</td>") : "") +
            "</tr>"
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
