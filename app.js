(function () {
  var Utils = window.DataDictUtils;
  var escapeHtml = Utils.escapeHtml;
  var fetchJson = Utils.fetchJson;

  var FILTER_EL_IDS = {
    layer: "filter-layer",
    schema: "filter-schema",
    type: "filter-type",
    source: "filter-source",
    addedIn: "filter-added-in"
  };

  var state = {
    data: null,
    view: "3d",
    query: "",
    edgeMode: "all",
    highlightVersion: "",
    explorerMode: "tables",
    filters: { layer: "", schema: "", type: "", source: "", addedIn: "" },
    drawerTableId: null
  };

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
    scene.setActive(viewName === "3d");
  }

  function openDrawer(tableId) {
    state.drawerTableId = tableId;
    document.getElementById("table-drawer").setAttribute("aria-hidden", "false");
    ExplorerUI.renderDrawer(tableId, state, actions);
  }

  function closeDrawer() {
    state.drawerTableId = null;
    var drawer = document.getElementById("table-drawer");
    drawer.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
    document.getElementById("drawer-backdrop").classList.add("hidden");
  }

  function selectVersion(ver, onDone) {
    fetchJson("/api/versions/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: ver === "__sample__" ? null : ver })
    }).then(function (res) {
      if (!res.ok) {
        alert(res.error);
      } else {
        closeDrawer();
        hydrate(res.data);
        if (typeof onDone === "function") onDone();
      }
    });
  }

  function deleteVersion(ver) {
    fetchJson("/api/versions/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: ver })
    }).then(function (res) {
      if (!res.ok) {
        alert(res.error);
      } else {
        closeDrawer();
        hydrate(res.data);
      }
    });
  }

  var actions = {
    openDrawer: openDrawer,
    focus3D: function (tableId) {
      closeDrawer();
      switchView("3d");
      scene.focusTable(tableId);
      document.getElementById("btn-rotate").classList.remove("active");
    },
    selectVersion: function (ver) { selectVersion(ver); },
    deleteVersion: deleteVersion,
    highlightVersionIn3D: function (ver) {
      var apply = function () {
        state.highlightVersion = ver || "";
        var sel = document.getElementById("hud-version-highlight");
        if (sel) sel.value = state.highlightVersion;
        scene.setHighlightVersion(state.highlightVersion);
        switchView("3d");
      };
      if (state.data && state.data.version !== ver) {
        selectVersion(ver, apply);
      } else {
        apply();
      }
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
    var s = data.stats;
    var hasSource = s.has_source !== false;
    var lineageCnt = s.lineage_edge_count || 0;
    var keyCnt = s.key_edge_count || 0;
    state.edgeMode = s.default_edge_mode || "all";

    var versions = data.versions || [];
    var addedInVersions = s.added_in_versions || [];
    var verSuffix = data.version ? (" · " + data.version) : "";
    document.getElementById("dataset-badge").textContent = data.filename + verSuffix + " · " + s.table_count + " 表 / " + s.column_count + " 字段";

    var verSelect = document.getElementById("version-switcher");
    if (versions.length > 0) {
      var verOpts = versions.slice().reverse().map(function (v) {
        var sel = v.id === data.version ? " selected" : "";
        return '<option value="' + escapeHtml(v.id) + '"' + sel + ">" + escapeHtml(v.label) + " (" + v.table_count + " 表)</option>";
      }).join("");
      verOpts += '<option value="__sample__"' + (!data.version ? " selected" : "") + ">内置示例 (sample_data.csv)</option>";
      verSelect.innerHTML = verOpts;
      verSelect.classList.remove("hidden");
    } else {
      verSelect.classList.add("hidden");
    }

    var summaryParts = [
      '<span class="stat-pill">表<b>' + s.table_count + "</b></span>",
      '<span class="stat-pill">字段<b>' + s.column_count + "</b></span>"
    ];
    if (lineageCnt > 0) summaryParts.push('<span class="stat-pill">血缘<b>' + lineageCnt + "</b></span>");
    if (keyCnt > 0 || lineageCnt === 0) summaryParts.push('<span class="stat-pill">关联<b>' + keyCnt + "</b></span>");
    if (s.new_table_count > 0 || s.new_column_count > 0) {
      summaryParts.push('<span class="stat-pill">本版新增<b>+' + s.new_table_count + " 表 / +" + s.new_column_count + " 列</b></span>");
    }
    summaryParts.push('<span class="stat-pill">注释率<b>' + s.comment_coverage + "%</b></span>");
    document.getElementById("atlas-summary").innerHTML = summaryParts.join("");

    document.getElementById("atlas-legend").innerHTML = (data.layers || []).map(function (l) {
      return '<span class="legend-item"><i class="legend-dot" style="background:' + escapeHtml(l.color) + '"></i>' + escapeHtml(l.label) + "</span>";
    }).join("");

    var uniq = function (fn) {
      return Array.from(new Set(data.columns.map(fn).filter(Boolean))).sort();
    };
    var layerIds = (data.layers || []).map(function (l) { return l.id; });
    var schemas = uniq(function (c) { return c.schema; });
    var types = uniq(function (c) { return c.data_type; });
    var sources = uniq(function (c) { return c.source; });

    if (state.filters.layer && layerIds.indexOf(state.filters.layer) === -1) state.filters.layer = "";
    if (state.filters.schema && schemas.indexOf(state.filters.schema) === -1) state.filters.schema = "";
    if (state.filters.type && types.indexOf(state.filters.type) === -1) state.filters.type = "";
    if (!hasSource || (state.filters.source && sources.indexOf(state.filters.source) === -1)) state.filters.source = "";
    if (state.filters.addedIn && addedInVersions.indexOf(state.filters.addedIn) === -1) state.filters.addedIn = "";
    if (state.highlightVersion && addedInVersions.indexOf(state.highlightVersion) === -1) state.highlightVersion = "";

    ExplorerUI.renderSelectOptions(document.getElementById("filter-layer"), "分层", layerIds, state.filters.layer);
    ExplorerUI.renderSelectOptions(document.getElementById("filter-schema"), "Schema", schemas, state.filters.schema);
    ExplorerUI.renderSelectOptions(document.getElementById("filter-type"), "数据类型", types, state.filters.type);
    var sourceSelect = document.getElementById("filter-source");
    ExplorerUI.renderSelectOptions(sourceSelect, "数据源", sources, state.filters.source);
    sourceSelect.classList.toggle("hidden", !hasSource);
    var addedInSelect = document.getElementById("filter-added-in");
    ExplorerUI.renderSelectOptions(addedInSelect, "新增版本", addedInVersions, state.filters.addedIn);
    addedInSelect.classList.toggle("hidden", addedInVersions.length === 0);

    var hudVerSel = document.getElementById("hud-version-highlight");
    if (addedInVersions.length > 0) {
      hudVerSel.innerHTML =
        '<option value="">高亮新增版本: 关</option>' +
        addedInVersions.slice().reverse().map(function (v) {
          return '<option value="' + escapeHtml(v) + '"' + (v === state.highlightVersion ? " selected" : "") + ">高亮 " + escapeHtml(v) + " 新增</option>";
        }).join("");
      hudVerSel.classList.remove("hidden");
    } else {
      hudVerSel.classList.add("hidden");
    }

    var thirdBtn = document.getElementById("layout-third-btn");
    if (hasSource) {
      thirdBtn.setAttribute("data-layout", "source");
      thirdBtn.textContent = "按数据源分组";
      if (scene.layout === "prefix") {
        scene.layout = "source";
      }
    } else {
      thirdBtn.setAttribute("data-layout", "prefix");
      thirdBtn.textContent = "按表前缀分组";
      if (scene.layout === "source") {
        scene.layout = "layer";
        document.querySelectorAll("#layout-switcher .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b.getAttribute("data-layout") === "layer");
        });
      }
    }

    var edgeSwitcher = document.getElementById("edge-mode-switcher");
    var bothEdgeTypes = lineageCnt > 0 && keyCnt > 0;
    edgeSwitcher.classList.toggle("hidden", !bothEdgeTypes);
    edgeSwitcher.querySelectorAll("[data-edge-mode]").forEach(function (btn) {
      var mode = btn.getAttribute("data-edge-mode");
      var show = (mode === "lineage" && lineageCnt > 0) || (mode === "key" && keyCnt > 0) || (mode === "all" && bothEdgeTypes);
      btn.classList.toggle("hidden", !show);
      btn.classList.toggle("active", mode === state.edgeMode);
    });

    scene.setData(data.tables, data.edges, data.layers, data.stats);
    scene.setHighlightVersion(state.highlightVersion);
    updateSearch();
    AnalyticsUI.renderAnalytics(data, function (key, val, mode) {
      state.filters = { layer: "", schema: "", type: "", source: "", addedIn: "" };
      state.filters[key] = val;
      if (mode === "tables" || mode === "columns") {
        state.explorerMode = mode;
        document.querySelectorAll("#explorer-mode .seg-btn").forEach(function (b) {
          b.classList.toggle("active", b.getAttribute("data-mode") === mode);
        });
      }
      Object.keys(FILTER_EL_IDS).forEach(function (k) {
        var el = document.getElementById(FILTER_EL_IDS[k]);
        if (el) el.value = k === key ? val : "";
      });
      ExplorerUI.renderExplorer(state, actions);
      switchView("explorer");
    });
    if (window.LabelStatsUI) LabelStatsUI.render(state, actions);
    if (window.VersionsUI) VersionsUI.renderVersions(state, actions);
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
  document.querySelectorAll("#edge-mode-switcher [data-edge-mode]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var mode = btn.getAttribute("data-edge-mode");
      state.edgeMode = mode;
      document.querySelectorAll("#edge-mode-switcher [data-edge-mode]").forEach(function (b) {
        b.classList.toggle("active", b.getAttribute("data-edge-mode") === mode);
      });
      scene.setEdgeMode(mode);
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

  Object.keys(FILTER_EL_IDS).forEach(function (key) {
    document.getElementById(FILTER_EL_IDS[key]).addEventListener("change", function (e) {
      state.filters[key] = e.target.value;
      ExplorerUI.renderExplorer(state, actions);
    });
  });
  document.getElementById("btn-clear-filters").addEventListener("click", function () {
    state.filters = { layer: "", schema: "", type: "", source: "", addedIn: "" };
    Object.keys(FILTER_EL_IDS).forEach(function (k) { document.getElementById(FILTER_EL_IDS[k]).value = ""; });
    ExplorerUI.renderExplorer(state, actions);
  });
  document.getElementById("version-switcher").addEventListener("change", function (e) {
    selectVersion(e.target.value);
  });
  document.getElementById("hud-version-highlight").addEventListener("change", function (e) {
    state.highlightVersion = e.target.value;
    scene.setHighlightVersion(state.highlightVersion);
  });

  var searchInput = document.getElementById("global-search");
  var debouncedSearch = Utils.debounce(updateSearch, 150);
  searchInput.addEventListener("input", function (e) { state.query = e.target.value; debouncedSearch(); });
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
    fetchJson("/api/upload", { method: "POST", headers: { "X-Filename": encodeURIComponent(file.name) }, body: file })
      .then(function (res) { if (!res.ok) alert(res.error); else hydrate(res.data); });
    e.target.value = "";
  });
  document.getElementById("btn-reset").addEventListener("click", function () {
    fetchJson("/api/reset", { method: "POST" })
      .then(function (res) { if (!res.ok) alert(res.error); else hydrate(res.data); });
  });
  document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);
  window.addEventListener("keydown", function (e) {
    var active = document.activeElement;
    var tag = active && active.tagName ? active.tagName.toUpperCase() : "";
    var isEditing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (active && active.isContentEditable);
    if (e.key === "/" && !isEditing) { e.preventDefault(); searchInput.focus(); }
    if (e.key === "Escape") {
      if (window.AtlasSyncUI && AtlasSyncUI.isOpen()) AtlasSyncUI.close();
      else closeDrawer();
    }
  });

  Promise.all([
    fetchJson("/api/meta"),
    fetchJson("/api/filter-rules")
  ]).then(function (results) {
    var rulesRes = results[1];
    if (window.LabelStatsUI) {
      LabelStatsUI.setRulesPayload(rulesRes.ok ? rulesRes.data : { active_rule_id: null, rules: [] });
    }
    var metaRes = results[0];
    if (!metaRes.ok) {
      alert("加载数据字典失败：" + metaRes.error);
      return;
    }
    hydrate(metaRes.data);
  });

  if (window.AtlasSyncUI) {
    AtlasSyncUI.init({
      onSynced: function () {
        fetchJson("/api/meta").then(function (res) {
          if (res.ok) {
            closeDrawer();
            hydrate(res.data);
          }
        });
      }
    });
  }
})();
