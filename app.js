(function () {
  var state = {
    data: null,
    view: "3d",
    query: "",
    explorerMode: "tables",
    filters: { layer: "", schema: "", type: "", source: "" },
    drawerTableId: null
  };

  var LAYER_LEGEND = [
    { name: "ODS 贴源层", color: "var(--ods)" },
    { name: "DIM 维度层", color: "var(--dim)" },
    { name: "DWD 明细层", color: "var(--dwd)" },
    { name: "DWS 汇总层", color: "var(--dws)" },
    { name: "ADS 应用层", color: "var(--ads)" }
  ];

  var scene = new HiveScene3D(
    document.getElementById("atlas-canvas"),
    document.getElementById("canvas-tooltip"),
    function (tableId) { openDrawer(tableId); }
  );

  function switchView(viewName) {
    state.view = viewName;
    document.querySelectorAll(".tab-btn").forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-view") === viewName);
    });
    document.querySelectorAll(".view-panel").forEach(function (p) {
      p.classList.toggle("active", p.id === "view-" + viewName);
    });
    if (viewName === "3d") scene._resize();
  }

  function openDrawer(tableId) {
    state.drawerTableId = tableId;
    ExplorerUI.renderDrawer(tableId, state, actions);
  }

  function closeDrawer() {
    state.drawerTableId = null;
    document.getElementById("table-drawer").classList.remove("open");
    document.getElementById("drawer-backdrop").classList.add("hidden");
  }

  var actions = {
    openDrawer: openDrawer,
    focus3D: function (tableId) {
      closeDrawer();
      switchView("3d");
      scene.focusTable(tableId);
      document.getElementById("btn-rotate").classList.remove("active");
    }
  };

  function updateSearch() {
    var q = state.query.trim().toLowerCase();
    var clearBtn = document.getElementById("search-clear");
    var countEl = document.getElementById("search-count");
    clearBtn.classList.toggle("hidden", !q);
    if (!q || !state.data) {
      countEl.classList.add("hidden");
      scene.setSearchMatches(null);
    } else {
      var matched = new Set();
      state.data.columns.forEach(function (c) {
        var hay = (c.schema + " " + c.table + " " + c.columns + " " + c.column_comment + " " + c.data_type + " " + c.source + " " + c.logic_desc).toLowerCase();
        if (hay.indexOf(q) !== -1) matched.add(c.table_id);
      });
      scene.setSearchMatches(matched);
      countEl.textContent = matched.size + " 表";
      countEl.classList.remove("hidden");
    }
    if (state.data) ExplorerUI.renderExplorer(state, actions);
  }

  function hydrate(data) {
    state.data = data;
    document.getElementById("dataset-badge").textContent = data.filename + " · " + data.stats.table_count + " 表 / " + data.stats.column_count + " 字段";
    document.getElementById("atlas-summary").innerHTML =
      '<span class="stat-pill">表<b>' + data.stats.table_count + "</b></span>" +
      '<span class="stat-pill">字段<b>' + data.stats.column_count + "</b></span>" +
      '<span class="stat-pill">血缘<b>' + data.stats.edge_count + "</b></span>" +
      '<span class="stat-pill">注释率<b>' + data.stats.comment_coverage + "%</b></span>";

    document.getElementById("atlas-legend").innerHTML = LAYER_LEGEND.map(function (l) {
      return '<span class="legend-item"><i class="legend-dot" style="background:' + l.color + '"></i>' + l.name + "</span>";
    }).join("");

    var uniq = function (fn) {
      return Array.from(new Set(data.columns.map(fn).filter(Boolean))).sort();
    };
    ExplorerUI.renderSelectOptions(document.getElementById("filter-layer"), "分层", ["ODS", "DIM", "DWD", "DWS", "ADS", "OTHER"], state.filters.layer);
    ExplorerUI.renderSelectOptions(document.getElementById("filter-schema"), "Schema", uniq(function (c) { return c.schema; }), state.filters.schema);
    ExplorerUI.renderSelectOptions(document.getElementById("filter-type"), "数据类型", uniq(function (c) { return c.data_type; }), state.filters.type);
    ExplorerUI.renderSelectOptions(document.getElementById("filter-source"), "数据源", uniq(function (c) { return c.source; }), state.filters.source);

    scene.setData(data.tables, data.edges);
    updateSearch();
    AnalyticsUI.renderAnalytics(data, function (key, val) {
      state.filters = { layer: "", schema: "", type: "", source: "" };
      state.filters[key] = val;
      document.getElementById("filter-" + key).value = val;
      ExplorerUI.renderExplorer(state, actions);
      switchView("explorer");
    });
  }

  document.querySelectorAll(".tab-btn").forEach(function (btn) {
    btn.addEventListener("click", function () { switchView(btn.getAttribute("data-view")); });
  });
  document.querySelectorAll("#layout-switcher .seg-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll("#layout-switcher .seg-btn").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
      scene.setLayout(btn.getAttribute("data-layout"));
    });
  });
  document.querySelectorAll("#explorer-mode .seg-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll("#explorer-mode .seg-btn").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
      state.explorerMode = btn.getAttribute("data-mode");
      ExplorerUI.renderExplorer(state, actions);
    });
  });

  ["layer", "schema", "type", "source"].forEach(function (key) {
    document.getElementById("filter-" + key).addEventListener("change", function (e) {
      state.filters[key] = e.target.value;
      ExplorerUI.renderExplorer(state, actions);
    });
  });
  document.getElementById("btn-clear-filters").addEventListener("click", function () {
    state.filters = { layer: "", schema: "", type: "", source: "" };
    ["layer", "schema", "type", "source"].forEach(function (k) { document.getElementById("filter-" + k).value = ""; });
    ExplorerUI.renderExplorer(state, actions);
  });

  var searchInput = document.getElementById("global-search");
  searchInput.addEventListener("input", function (e) { state.query = e.target.value; updateSearch(); });
  document.getElementById("search-clear").addEventListener("click", function () {
    searchInput.value = ""; state.query = ""; updateSearch();
  });

  document.getElementById("btn-rotate").addEventListener("click", function (e) {
    scene.autoRotate = !scene.autoRotate;
    e.target.classList.toggle("active", scene.autoRotate);
  });
  document.getElementById("btn-particles").addEventListener("click", function (e) {
    scene.showParticles = !scene.showParticles;
    e.target.classList.toggle("active", scene.showParticles);
  });
  document.getElementById("btn-cam-reset").addEventListener("click", function () { scene.resetCamera(); });
  document.getElementById("btn-theme").addEventListener("click", function () {
    var next = document.documentElement.getAttribute("data-theme") === "light" ? "" : "light";
    if (next) document.documentElement.setAttribute("data-theme", next);
    else document.documentElement.removeAttribute("data-theme");
  });

  document.getElementById("csv-upload").addEventListener("change", function (e) {
    var file = e.target.files[0];
    if (!file) return;
    fetch("/api/upload", { method: "POST", headers: { "X-Filename": encodeURIComponent(file.name) }, body: file })
      .then(function (r) { return r.json(); })
      .then(function (res) { if (res.error) alert(res.error); else hydrate(res); });
    e.target.value = "";
  });
  document.getElementById("btn-reset").addEventListener("click", function () {
    fetch("/api/reset", { method: "POST" }).then(function (r) { return r.json(); }).then(hydrate);
  });
  document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
  window.addEventListener("keydown", function (e) {
    if (e.key === "/" && document.activeElement !== searchInput) { e.preventDefault(); searchInput.focus(); }
    if (e.key === "Escape") closeDrawer();
  });

  fetch("/api/meta").then(function (r) { return r.json(); }).then(hydrate);
})();
