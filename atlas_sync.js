(function (global) {
  var Utils = global.DataDictUtils;
  var escapeHtml = Utils.escapeHtml;
  var fetchJson = Utils.fetchJson;
  var debounce = Utils.debounce;

  var DEFAULT_CONFIG = {
    atlas_url: "",
    auth_mode: "kerberos",
    databases: [],
    tables: {},
    table_include_patterns: [],
    table_exclude_patterns: [],
    include_lineage: true,
    skip_empty_tables: true,
    max_tables: 500,
    layer_strategy: "auto",
    layer_rules: []
  };

  var state = {
    open: false,
    initialized: false,
    loadingConfig: false,
    config: cloneConfig(DEFAULT_CONFIG),
    detectedUrl: "",
    dependencies: { requests: true, requests_kerberos: true },
    databases: [],
    dbFilter: "",
    activeDb: "",
    tablesByDb: {},
    connLoading: false,
    connMsg: "",
    connIsError: false,
    saveMsg: "",
    saveIsError: false,
    versionLabel: "",
    syncStatus: { state: "idle", phase: "", message: "", current: 0, total: 0, result: null, error: null },
    pollTimer: null,
    wasRunning: false,
    onSynced: null,
    manualDbDraft: "",
    manualTblDraft: "",
    tableSearchDraft: "",
    layerRulesDraft: ""
  };

  function cloneConfig(src) {
    var s = src || {};
    var tblMap = {};
    var rawTbls = s.tables && typeof s.tables === "object" ? s.tables : {};
    Object.keys(rawTbls).forEach(function (db) {
      if (Array.isArray(rawTbls[db]) && rawTbls[db].length > 0) {
        tblMap[db] = rawTbls[db].slice();
      }
    });
    return {
      atlas_url: String(s.atlas_url || ""),
      auth_mode: String(s.auth_mode || "kerberos"),
      databases: Array.isArray(s.databases) ? s.databases.slice() : [],
      tables: tblMap,
      table_include_patterns: Array.isArray(s.table_include_patterns) ? s.table_include_patterns.slice() : [],
      table_exclude_patterns: Array.isArray(s.table_exclude_patterns) ? s.table_exclude_patterns.slice() : [],
      include_lineage: s.include_lineage !== false,
      skip_empty_tables: s.skip_empty_tables !== false,
      max_tables: Number(s.max_tables) > 0 ? Number(s.max_tables) : 500,
      layer_strategy: String(s.layer_strategy || "auto").toLowerCase(),
      layer_rules: Array.isArray(s.layer_rules) ? s.layer_rules.map(function (r) {
        return { pattern: String(r && r.pattern || ""), layer: String(r && r.layer || "") };
      }).filter(function (r) { return r.pattern && r.layer; }) : []
    };
  }

  function formatLayerRulesText(rules) {
    return (rules || []).map(function (r) {
      return r.pattern + " = " + r.layer;
    }).join("\n");
  }

  function parseLayerRulesText(raw) {
    var out = [];
    var seen = {};
    String(raw || "").split(/[\r\n;；]+/).forEach(function (chunk) {
      var line = chunk.trim();
      if (!line) return;
      var m = line.match(/^(.*?)(?:->|=|:)(.*)$/);
      if (!m) return;
      var left = m[1].trim();
      var right = m[2].trim();
      if (!left || !right) return;
      left.split(/[,，]+/).forEach(function (part) {
        var pat = part.trim();
        if (!pat) return;
        var key = pat.toLowerCase() + "\0" + right.toLowerCase();
        if (seen[key]) return;
        seen[key] = true;
        out.push({ pattern: pat, layer: right });
      });
    });
    return out;
  }

  function parsePatternText(raw) {
    var seen = {};
    var out = [];
    String(raw || "").split(/[\r\n,，;；]+/).forEach(function (part) {
      var token = part.trim();
      if (!token) return;
      var key = token.toLowerCase();
      if (seen[key]) return;
      seen[key] = true;
      out.push(token);
    });
    return out;
  }

  function findKeyCI(list, name) {
    var lower = String(name || "").toLowerCase();
    for (var i = 0; i < list.length; i++) {
      if (list[i].toLowerCase() === lower) return list[i];
    }
    return "";
  }

  function findMapKeyCI(obj, name) {
    var lower = String(name || "").toLowerCase();
    var keys = Object.keys(obj || {});
    for (var i = 0; i < keys.length; i++) {
      if (keys[i].toLowerCase() === lower) return keys[i];
    }
    return "";
  }

  function isWholeDbSelected(dbName) {
    return Boolean(findKeyCI(state.config.databases, dbName));
  }

  function getSelectedTablesForDb(dbName) {
    var k = findMapKeyCI(state.config.tables, dbName);
    return k ? state.config.tables[k] : [];
  }

  function isTableSelected(dbName, tblName) {
    return Boolean(findKeyCI(getSelectedTablesForDb(dbName), tblName));
  }

  function toggleWholeDb(dbName, checked) {
    var existingKey = findKeyCI(state.config.databases, dbName);
    if (checked) {
      if (!existingKey) state.config.databases.push(dbName);
    } else if (existingKey) {
      state.config.databases = state.config.databases.filter(function (d) { return d !== existingKey; });
    }
    state.activeDb = dbName;
    var entry = getDbEntry(dbName);
    state.tableSearchDraft = entry.query || "";
    renderModal();
  }

  function toggleTable(dbName, tblName, checked) {
    var mapKey = findMapKeyCI(state.config.tables, dbName) || dbName;
    var list = state.config.tables[mapKey] ? state.config.tables[mapKey].slice() : [];
    var existing = findKeyCI(list, tblName);
    if (checked) {
      if (!existing) list.push(tblName);
      state.config.tables[mapKey] = list;
    } else {
      list = list.filter(function (t) { return t !== existing; });
      if (list.length > 0) state.config.tables[mapKey] = list;
      else delete state.config.tables[mapKey];
    }
    renderModal();
  }

  function clearDbTables(dbName) {
    var mapKey = findMapKeyCI(state.config.tables, dbName);
    if (mapKey) delete state.config.tables[mapKey];
    renderModal();
  }

  function clearAllWhitelist() {
    state.config.databases = [];
    state.config.tables = {};
    renderModal();
  }

  function getEffectiveUrl() {
    return (state.config.atlas_url || state.detectedUrl || "").trim();
  }

  function getWhitelistTotals() {
    var wholeLower = {};
    state.config.databases.forEach(function (d) { wholeLower[d.toLowerCase()] = true; });
    var specificTableCount = 0;
    Object.keys(state.config.tables).forEach(function (db) {
      if (!wholeLower[db.toLowerCase()]) {
        specificTableCount += state.config.tables[db].length;
      }
    });
    return {
      dbCount: state.config.databases.length,
      tableCount: specificTableCount
    };
  }

  function todayDateStr() {
    var now = new Date();
    var y = now.getFullYear();
    var m = String(now.getMonth() + 1).padStart(2, "0");
    var d = String(now.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + d;
  }

  function updateTopbarButton() {
    var btn = document.getElementById("btn-atlas-sync");
    if (!btn) return;
    var st = state.syncStatus || {};
    if (st.state === "running") {
      var pct = st.total > 0 ? Math.min(99, Math.round((st.current * 100) / st.total)) : 0;
      btn.textContent = st.total > 0 ? ("同步中 " + pct + "%") : "同步中...";
      btn.classList.add("is-syncing");
    } else {
      btn.textContent = "Atlas 同步";
      btn.classList.remove("is-syncing");
    }
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function schedulePoll() {
    stopPolling();
    state.pollTimer = setTimeout(pollSyncStatus, 800);
  }

  function handleSyncStatus(nextStatus) {
    var prevState = state.syncStatus ? state.syncStatus.state : "idle";
    var wasRunning = state.wasRunning || prevState === "running";
    state.syncStatus = nextStatus || { state: "idle" };
    var curState = state.syncStatus.state;
    var isRunning = curState === "running";
    state.wasRunning = isRunning;
    updateTopbarButton();
    if (state.open) {
      if (isRunning && prevState === "running" && document.getElementById("atlas-progress-slot")) {
        updateProgressUI();
      } else {
        renderModal();
      }
    }
    if (isRunning) {
      schedulePoll();
    } else {
      stopPolling();
      if (wasRunning && curState === "succeeded" && typeof state.onSynced === "function") {
        state.onSynced(state.syncStatus.result || {});
      }
    }
  }

  function cancelSync() {
    var cancelBtn = document.getElementById("atlas-btn-cancel");
    if (cancelBtn) {
      cancelBtn.disabled = true;
      cancelBtn.textContent = "取消中...";
    }
    fetchJson("/api/atlas/sync/cancel", { method: "POST" }).then(function (res) {
      if (!res.ok) {
        state.saveMsg = res.error;
        state.saveIsError = true;
        renderModal();
        return;
      }
      handleSyncStatus(res.data);
    });
  }

  function updateProgressUI() {
    var slot = document.getElementById("atlas-progress-slot");
    if (slot) {
      slot.innerHTML = renderProgressHtml();
      var cancelBtn = document.getElementById("atlas-btn-cancel");
      if (cancelBtn) cancelBtn.addEventListener("click", cancelSync);
    }
    var isRunning = state.syncStatus && state.syncStatus.state === "running";
    var saveBtn = document.getElementById("atlas-btn-save");
    if (saveBtn) saveBtn.disabled = isRunning;
    var syncBtn = document.getElementById("atlas-btn-sync");
    if (syncBtn) {
      syncBtn.disabled = isRunning;
      syncBtn.textContent = isRunning ? "同步中..." : "保存并立即同步";
    }
  }

  function pollSyncStatus() {
    fetchJson("/api/atlas/sync/status").then(function (res) {
      if (res.ok) {
        handleSyncStatus(res.data);
      } else if (state.wasRunning) {
        schedulePoll();
      }
    });
  }

  function loadConfig(autoConnect) {
    state.loadingConfig = true;
    if (state.open) renderModal();
    return fetchJson("/api/atlas/config").then(function (res) {
      state.loadingConfig = false;
      if (!res.ok) {
        state.connMsg = res.error;
        state.connIsError = true;
        if (state.open) renderModal();
        return;
      }
      var data = res.data || {};
      state.config = cloneConfig(data.config || DEFAULT_CONFIG);
      state.layerRulesDraft = formatLayerRulesText(state.config.layer_rules);
      state.detectedUrl = String(data.detected_url || "");
      state.dependencies = data.dependencies || { requests: true, requests_kerberos: true };
      if (!state.config.atlas_url && state.detectedUrl) {
        state.config.atlas_url = state.detectedUrl;
      }
      state.initialized = true;
      handleSyncStatus(data.sync_status || { state: "idle" });
      if (autoConnect && getEffectiveUrl() && state.databases.length === 0) {
        testAndLoadDatabases();
      } else if (state.open) {
        renderModal();
      }
    });
  }

  function testAndLoadDatabases() {
    var url = getEffectiveUrl();
    if (!url) {
      state.connMsg = "请输入 Apache Atlas 地址（例如 http://atlas-host:31000）";
      state.connIsError = true;
      renderModal();
      return;
    }
    state.connLoading = true;
    state.connMsg = "正在连接 Apache Atlas 并加载 Database 列表...";
    state.connIsError = false;
    renderModal();
    fetchJson("/api/atlas/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ atlas_url: url, auth_mode: state.config.auth_mode || "kerberos" })
    }).then(function (res) {
      state.connLoading = false;
      if (!res.ok) {
        state.connMsg = res.error;
        state.connIsError = true;
        renderModal();
        return;
      }
      var dbs = Array.isArray(res.data.databases) ? res.data.databases : [];
      state.databases = dbs;
      state.connMsg = "已连接（" + (state.config.auth_mode === "kerberos" ? "Kerberos SPNEGO" : "无认证") + "），发现 " + dbs.length + " 个 Database";
      state.connIsError = false;
      if (!state.activeDb && dbs.length > 0) {
        selectActiveDb(dbs[0].name);
      } else {
        renderModal();
      }
    });
  }

  function getDbEntry(dbName) {
    var key = dbName.toLowerCase();
    if (!state.tablesByDb[key]) {
      state.tablesByDb[key] = {
        tables: [],
        offset: 0,
        hasMore: false,
        approx: 0,
        query: "",
        loading: false,
        error: "",
        loaded: false
      };
    }
    return state.tablesByDb[key];
  }

  function loadTablesForDb(dbName, query, append) {
    if (!dbName) return;
    var url = getEffectiveUrl();
    if (!url) {
      var noUrlEntry = getDbEntry(dbName);
      noUrlEntry.error = "请先填写 Atlas URL 并连接";
      noUrlEntry.loading = false;
      renderModal();
      return;
    }
    var entry = getDbEntry(dbName);
    var cleanQ = String(query !== undefined ? query : entry.query || "").trim();
    var offset = append ? entry.offset : 0;
    entry.query = cleanQ;
    entry.loading = true;
    entry.error = "";
    renderModal();

    var params = [
      "db=" + encodeURIComponent(dbName),
      "limit=200",
      "offset=" + offset,
      "atlas_url=" + encodeURIComponent(url),
      "auth_mode=" + encodeURIComponent(state.config.auth_mode || "kerberos")
    ];
    if (cleanQ) params.push("q=" + encodeURIComponent(cleanQ));

    fetchJson("/api/atlas/tables?" + params.join("&")).then(function (res) {
      entry.loading = false;
      if (!res.ok) {
        entry.error = res.error;
        renderModal();
        return;
      }
      var list = Array.isArray(res.data.tables) ? res.data.tables : [];
      if (append) {
        var seen = {};
        entry.tables.forEach(function (t) { seen[t.name.toLowerCase()] = true; });
        list.forEach(function (t) {
          if (!seen[t.name.toLowerCase()]) {
            entry.tables.push(t);
            seen[t.name.toLowerCase()] = true;
          }
        });
      } else {
        entry.tables = list;
      }
      var rawCnt = res.data.raw_count !== undefined ? Number(res.data.raw_count) : list.length;
      entry.offset = offset + (isNaN(rawCnt) ? list.length : rawCnt);
      entry.hasMore = Boolean(res.data.has_more);
      entry.approx = Number(res.data.approximate_count || entry.tables.length);
      entry.loaded = true;
      renderModal();
    });
  }

  function selectActiveDb(dbName) {
    state.activeDb = dbName;
    var entry = getDbEntry(dbName);
    state.tableSearchDraft = entry.query || "";
    if (!entry.loaded && !entry.loading) {
      loadTablesForDb(dbName, entry.query || "", false);
    } else {
      renderModal();
    }
  }

  var debouncedTableSearch = debounce(function (dbName, q) {
    loadTablesForDb(dbName, q, false);
  }, 300);

  function saveConfigOnly() {
    state.config.layer_rules = parseLayerRulesText(state.layerRulesDraft);
    state.saveMsg = "正在保存白名单配置...";
    state.saveIsError = false;
    renderModal();
    fetchJson("/api/atlas/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.config)
    }).then(function (res) {
      if (!res.ok) {
        state.saveMsg = res.error;
        state.saveIsError = true;
      } else {
        state.config = cloneConfig(res.data.config || state.config);
        state.layerRulesDraft = formatLayerRulesText(state.config.layer_rules);
        state.saveMsg = "白名单配置已保存";
        state.saveIsError = false;
      }
      renderModal();
    });
  }

  function saveAndSync() {
    state.config.layer_rules = parseLayerRulesText(state.layerRulesDraft);
    var totals = getWhitelistTotals();
    if (totals.dbCount === 0 && totals.tableCount === 0) {
      state.saveMsg = "请至少选择一个 Database 或 Table 白名单";
      state.saveIsError = true;
      renderModal();
      return;
    }
    if (!getEffectiveUrl()) {
      state.saveMsg = "请先填写 Apache Atlas 地址";
      state.saveIsError = true;
      renderModal();
      return;
    }
    state.saveMsg = "";
    state.saveIsError = false;
    var body = {
      config: state.config,
      save_config: true,
      version: state.versionLabel.trim() || undefined
    };
    fetchJson("/api/atlas/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (res) {
      if (!res.ok) {
        state.saveMsg = res.error;
        state.saveIsError = true;
        renderModal();
        return;
      }
      state.wasRunning = true;
      handleSyncStatus(res.data);
    });
  }

  function getMergedDbNames() {
    var list = [];
    var seen = {};
    function pushDb(name) {
      var clean = String(name || "").trim();
      if (!clean) return;
      var k = clean.toLowerCase();
      if (seen[k]) return;
      seen[k] = true;
      list.push(clean);
    }
    state.databases.forEach(function (d) { pushDb(d.name); });
    state.config.databases.forEach(pushDb);
    Object.keys(state.config.tables).forEach(pushDb);
    list.sort(function (a, b) {
      var al = a.toLowerCase();
      var bl = b.toLowerCase();
      return al < bl ? -1 : (al > bl ? 1 : 0);
    });
    return list;
  }

  function renderChipsHtml() {
    var wholeLower = {};
    var chips = [];
    state.config.databases.forEach(function (db) {
      wholeLower[db.toLowerCase()] = true;
      chips.push(
        '<span class="atlas-chip atlas-chip-db">' +
          '<span>' + escapeHtml(db) + '.*</span>' +
          '<button type="button" data-remove-db="' + escapeHtml(db) + '" title="移除整库白名单">✕</button>' +
        '</span>'
      );
    });
    Object.keys(state.config.tables).forEach(function (db) {
      if (wholeLower[db.toLowerCase()]) return;
      var tbls = state.config.tables[db];
      if (!tbls || tbls.length === 0) return;
      chips.push(
        '<span class="atlas-chip atlas-chip-tbl" data-jump-db="' + escapeHtml(db) + '" title="' + escapeHtml(tbls.join(", ")) + '">' +
          '<span>' + escapeHtml(db) + ' (' + tbls.length + ' 表)</span>' +
          '<button type="button" data-clear-db-tbls="' + escapeHtml(db) + '" title="清空该库指定表">✕</button>' +
        '</span>'
      );
    });
    if (chips.length === 0) {
      return '<span class="atlas-muted-inline">尚未选择任何白名单（可在下方勾选整库或指定表，也支持手动添加）</span>';
    }
    return chips.join("") + '<button type="button" id="atlas-clear-all" class="mini-link mini-link-danger">清空全部</button>';
  }

  function renderProgressHtml() {
    var st = state.syncStatus || {};
    if (!st.state || st.state === "idle") return "";
    var isRunning = st.state === "running";
    var isCancelled = st.state === "cancelled";
    var pct = 0;
    if (isRunning && st.total > 0) {
      pct = Math.min(99, Math.round((st.current * 100) / st.total));
    } else if (st.state === "succeeded") {
      pct = 100;
    }
    var stateClass = isRunning ? "is-running" : (st.state === "succeeded" ? "is-ok" : (isCancelled ? "is-cancelled" : "is-error"));
    var metaParts = [];
    if (st.total > 0 && isRunning) metaParts.push(st.current + " / " + st.total + " (" + pct + "%)");
    if (Number(st.elapsed_sec) > 0) metaParts.push("耗时 " + Number(st.elapsed_sec).toFixed(1) + "s");
    if (isRunning && Number(st.rate) > 0) metaParts.push(Number(st.rate).toFixed(1) + " 项/秒");
    if (Number(st.skipped_lineage_count) > 0 && isRunning) metaParts.push("跳过血缘 " + st.skipped_lineage_count);

    var html = '<div class="atlas-progress ' + stateClass + '">';
    html += '<div class="atlas-progress-head">';
    html += '<span>' + escapeHtml(st.message || (isRunning ? "同步中..." : (st.error || ""))) + '</span>';
    html += '<div class="atlas-progress-right">';
    if (metaParts.length > 0) {
      html += '<span class="mono atlas-progress-meta">' + escapeHtml(metaParts.join(" · ")) + '</span>';
    }
    if (isRunning) {
      html += '<button type="button" id="atlas-btn-cancel" class="mini-link mini-link-danger">取消同步</button>';
    }
    html += '</div>';
    html += '</div>';
    if (isRunning || st.state === "succeeded") {
      html += '<div class="atlas-progress-track"><div class="atlas-progress-fill" style="width:' + pct + '%"></div></div>';
    }
    if (st.state === "succeeded" && st.result) {
      var r = st.result;
      html += '<div class="atlas-result-meta">';
      html += '<span>版本 <b>' + escapeHtml(r.version) + '</b></span>';
      html += '<span>表 <b>' + r.table_count + '</b></span>';
      html += '<span>字段 <b>' + r.column_count + '</b></span>';
      html += '<span>血缘边 <b>' + (r.lineage_edge_count || 0) + '</b></span>';
      if (r.skipped_empty_tables > 0) {
        html += '<span>跳过空表 <b>' + r.skipped_empty_tables + '</b></span>';
      }
      if (r.skipped_lineage_count > 0) {
        html += '<span>跳过血缘 <b>' + r.skipped_lineage_count + '</b></span>';
      }
      if (r.failed_table_count > 0) {
        html += '<span>拉取失败 <b>' + r.failed_table_count + '</b></span>';
      }
      html += '<span>耗时 <b>' + r.duration_sec + 's</b></span>';
      html += '</div>';
      if (Array.isArray(r.warnings) && r.warnings.length > 0) {
        html += '<details class="atlas-warnings"><summary>查看 ' + r.warnings.length + ' 条提醒</summary><ul>' +
          r.warnings.map(function (w) { return '<li>' + escapeHtml(w) + '</li>'; }).join("") +
          '</ul></details>';
      }
    }
    html += '</div>';
    return html;
  }

  function renderModal() {
    var modal = document.getElementById("atlas-modal");
    var backdrop = document.getElementById("atlas-modal-backdrop");
    if (!modal || !backdrop) return;
    if (!state.open) {
      modal.classList.add("hidden");
      backdrop.classList.add("hidden");
      return;
    }
    backdrop.classList.remove("hidden");
    modal.classList.remove("hidden");

    // Preserve focus, cursor, and list scroll positions across rerenders.
    var activeEl = document.activeElement;
    var activeId = activeEl && modal.contains(activeEl) ? activeEl.id : "";
    var selStart = null;
    var selEnd = null;
    if (activeId && typeof activeEl.selectionStart === "number") {
      selStart = activeEl.selectionStart;
      selEnd = activeEl.selectionEnd;
    }
    var prevDbList = document.getElementById("atlas-db-list");
    var prevTblList = document.getElementById("atlas-tbl-list");
    var dbScrollTop = prevDbList ? prevDbList.scrollTop : 0;
    var tblScrollTop = prevTblList ? prevTblList.scrollTop : 0;

    var isRunning = state.syncStatus && state.syncStatus.state === "running";
    var totals = getWhitelistTotals();
    var allDbs = getMergedDbNames();
    var dbFilterLower = state.dbFilter.trim().toLowerCase();
    var filteredDbs = dbFilterLower
      ? allDbs.filter(function (d) { return d.toLowerCase().indexOf(dbFilterLower) !== -1; })
      : allDbs;

    var dbRowsHtml = filteredDbs.length === 0
      ? '<div class="atlas-list-empty">' + (state.connLoading ? "加载中..." : "暂无匹配 Database，可点击上方“连接并加载库”或手动添加") + '</div>'
      : filteredDbs.map(function (db) {
          var wholeChecked = isWholeDbSelected(db);
          var pickedTbls = getSelectedTablesForDb(db);
          var isActive = state.activeDb && state.activeDb.toLowerCase() === db.toLowerCase();
          var badge = wholeChecked
            ? '<span class="badge badge-new">整库</span>'
            : (pickedTbls.length > 0 ? '<span class="badge badge-mod">' + pickedTbls.length + ' 表</span>' : '');
          return (
            '<div class="atlas-row' + (isActive ? ' active' : '') + '">' +
              '<label class="atlas-row-check" title="勾选后同步整个 Database">' +
                '<input type="checkbox" data-whole-db="' + escapeHtml(db) + '"' + (wholeChecked ? " checked" : "") + ' />' +
              '</label>' +
              '<button type="button" class="atlas-row-name mono" data-select-db="' + escapeHtml(db) + '" title="' + escapeHtml(db) + '">' + escapeHtml(db) + '</button>' +
              badge +
              '<button type="button" class="mini-link atlas-row-fetch" data-load-db="' + escapeHtml(db) + '" title="从 Atlas 获取该库的表列表">查表</button>' +
            '</div>'
          );
        }).join("");

    var rightPaneHtml = "";
    if (!state.activeDb) {
      rightPaneHtml = '<div class="atlas-list-empty">请在左侧点击一个 Database 查看并勾选 Table</div>';
    } else {
      var activeWhole = isWholeDbSelected(state.activeDb);
      var entry = getDbEntry(state.activeDb);
      var pickedList = getSelectedTablesForDb(state.activeDb);
      var banner = activeWhole
        ? (
          '<div class="atlas-inline-banner atlas-inline-banner-row">' +
            '<span>当前库已勾选为 <b>整库同步</b>（仍受下方通配符/排除规则约束）。</span>' +
            '<button type="button" id="atlas-switch-to-tables" class="mini-link">切换为按表勾选</button>' +
          '</div>'
        )
        : '';
      var tableItems = [];
      var seenNames = {};
      entry.tables.forEach(function (t) {
        seenNames[t.name.toLowerCase()] = true;
        tableItems.push(t);
      });
      if (!entry.query) {
        pickedList.forEach(function (name) {
          if (!seenNames[name.toLowerCase()]) {
            tableItems.push({ name: name, comment: "已手动加入白名单" });
            seenNames[name.toLowerCase()] = true;
          }
        });
      }

      var tblRowsHtml = "";
      if (entry.loading && tableItems.length === 0) {
        tblRowsHtml = '<div class="atlas-list-empty">正在从 Atlas 加载表列表...</div>';
      } else if (entry.error) {
        tblRowsHtml =
          '<div class="atlas-list-empty is-error">' +
            '<div>' + escapeHtml(entry.error) + '</div>' +
            '<button type="button" id="atlas-btn-fetch-tbls-empty" class="action-btn ghost atlas-empty-cta">重试获取 ' + escapeHtml(state.activeDb) + ' 的表列表</button>' +
          '</div>';
      } else if (!entry.loaded && tableItems.length === 0) {
        tblRowsHtml =
          '<div class="atlas-list-empty">' +
            '<div>尚未加载该库的表列表</div>' +
            '<button type="button" id="atlas-btn-fetch-tbls-empty" class="action-btn atlas-empty-cta">获取 ' + escapeHtml(state.activeDb) + ' 的表列表</button>' +
          '</div>';
      } else if (tableItems.length === 0) {
        tblRowsHtml = '<div class="atlas-list-empty">当前筛选下暂无表</div>';
      } else {
        tblRowsHtml = tableItems.map(function (t) {
          var checked = activeWhole || isTableSelected(state.activeDb, t.name);
          return (
            '<label class="atlas-row' + (activeWhole ? ' is-disabled' : '') + '">' +
              '<input type="checkbox" data-table-name="' + escapeHtml(t.name) + '"' + (checked ? " checked" : "") + (activeWhole ? " disabled" : "") + ' />' +
              '<span class="atlas-row-name mono" title="' + escapeHtml(t.name) + '">' + escapeHtml(t.name) + '</span>' +
              (t.comment ? '<span class="atlas-row-comment" title="' + escapeHtml(t.comment) + '">' + escapeHtml(t.comment) + '</span>' : '') +
            '</label>'
          );
        }).join("");
        if (entry.hasMore) {
          tblRowsHtml += '<div class="atlas-load-more"><button type="button" id="atlas-load-more-tbls" class="action-btn ghost"' + (entry.loading ? " disabled" : "") + '>' +
            (entry.loading ? "加载中..." : "加载更多") + '</button></div>';
        }
      }

      var fetchBtnText = entry.loading ? "加载中..." : (entry.loaded ? "刷新表列表" : "获取表列表");
      rightPaneHtml =
        banner +
        '<div class="atlas-pane-tools">' +
          '<input id="atlas-tbl-search" type="text" placeholder="在 Atlas 中搜索表名（如 dwd_ / product）" value="' + escapeHtml(state.tableSearchDraft) + '" />' +
          '<button type="button" id="atlas-btn-fetch-tbls" class="action-btn"' + (entry.loading ? " disabled" : "") + '>' + fetchBtnText + '</button>' +
          '<button type="button" id="atlas-tbl-select-all" class="action-btn ghost"' + (activeWhole ? " disabled" : "") + '>全选当前列表</button>' +
          '<button type="button" id="atlas-tbl-clear" class="action-btn ghost"' + (activeWhole || pickedList.length === 0 ? " disabled" : "") + '>清空本库</button>' +
        '</div>' +
        '<div class="atlas-quick-add">' +
          '<input id="atlas-manual-tbl" type="text" placeholder="手动添加表名（支持逗号分隔）" value="' + escapeHtml(state.manualTblDraft) + '"' + (activeWhole ? " disabled" : "") + ' />' +
          '<button type="button" id="atlas-add-tbl-btn" class="action-btn ghost"' + (activeWhole ? " disabled" : "") + '>+ 添加</button>' +
        '</div>' +
        '<div id="atlas-tbl-list" class="atlas-list">' + tblRowsHtml + '</div>';
    }

    var missingDepHtml = "";
    if (!state.dependencies.requests || (state.config.auth_mode === "kerberos" && !state.dependencies.requests_kerberos)) {
      var missing = [];
      if (!state.dependencies.requests) missing.push("requests");
      if (state.config.auth_mode === "kerberos" && !state.dependencies.requests_kerberos) missing.push("requests_kerberos");
      missingDepHtml = '<div class="atlas-inline-banner is-error">当前运行环境缺少依赖：' + escapeHtml(missing.join(", ")) + '（CML 环境中通常已预装）。</div>';
    }

    var connBadge = state.connMsg
      ? '<span class="atlas-conn-msg' + (state.connIsError ? ' is-error' : '') + '">' + escapeHtml(state.connMsg) + '</span>'
      : '';
    var saveFeedback = state.saveMsg
      ? '<span class="atlas-conn-msg' + (state.saveIsError ? ' is-error' : '') + '">' + escapeHtml(state.saveMsg) + '</span>'
      : '';

    var activeEntry = state.activeDb ? getDbEntry(state.activeDb) : null;
    var activeCountText = activeEntry && activeEntry.loaded
      ? (" · " + activeEntry.tables.length + (activeEntry.approx > activeEntry.tables.length ? (" / ~" + activeEntry.approx) : "") + " 表")
      : "";

    modal.innerHTML =
      '<div class="atlas-modal-head">' +
        '<div>' +
          '<h2 id="atlas-modal-title" class="atlas-modal-title">Apache Atlas 元数据同步</h2>' +
          '<p class="atlas-modal-sub">配置 Database / Table 白名单并直接从 Atlas 拉取表结构与真实血缘</p>' +
        '</div>' +
        '<button type="button" id="atlas-modal-close" class="icon-btn" title="关闭 (Esc)">✕</button>' +
      '</div>' +
      '<div class="atlas-modal-body">' +
        missingDepHtml +
        '<div class="atlas-conn-row">' +
          '<input id="atlas-url-input" class="mono" type="text" placeholder="' + escapeHtml(state.detectedUrl || "http://atlas-host:31000") + '" value="' + escapeHtml(state.config.atlas_url) + '" />' +
          '<select id="atlas-auth-mode" aria-label="认证方式">' +
            '<option value="kerberos"' + (state.config.auth_mode === "kerberos" ? " selected" : "") + '>Kerberos</option>' +
            '<option value="none"' + (state.config.auth_mode === "none" ? " selected" : "") + '>无认证</option>' +
          '</select>' +
          '<button type="button" id="atlas-btn-connect" class="action-btn"' + (state.connLoading ? " disabled" : "") + '>' +
            (state.connLoading ? "连接中..." : "连接并加载库") +
          '</button>' +
        '</div>' +
        (connBadge ? '<div class="atlas-conn-status">' + connBadge + '</div>' : '') +
        '<div class="atlas-chips">' + renderChipsHtml() + '</div>' +
        '<div class="atlas-picker-grid">' +
          '<div class="atlas-pane">' +
            '<div class="atlas-pane-title">Database 白名单 <span>' + allDbs.length + '</span></div>' +
            '<div class="atlas-pane-tools">' +
              '<input id="atlas-db-search" type="text" placeholder="筛选 Database 名称..." value="' + escapeHtml(state.dbFilter) + '" />' +
            '</div>' +
            '<div class="atlas-quick-add">' +
              '<input id="atlas-manual-db" type="text" placeholder="手动添加库名（支持逗号分隔）" value="' + escapeHtml(state.manualDbDraft) + '" />' +
              '<button type="button" id="atlas-add-db-btn" class="action-btn ghost">+ 添加</button>' +
            '</div>' +
            '<div id="atlas-db-list" class="atlas-list">' + dbRowsHtml + '</div>' +
          '</div>' +
          '<div class="atlas-pane">' +
            '<div class="atlas-pane-title">Table 白名单' + (state.activeDb ? (' · ' + escapeHtml(state.activeDb)) : '') + '<span>' + escapeHtml(activeCountText) + '</span></div>' +
            rightPaneHtml +
          '</div>' +
        '</div>' +
        '<div class="atlas-options-grid">' +
          '<label class="rule-field">整库表名通配符（可选，支持 * / %，留空不限制）' +
            '<input id="atlas-include-pat" class="mono" type="text" placeholder="例如: ods_*, dwd_%" value="' + escapeHtml(state.config.table_include_patterns.join(", ")) + '" />' +
          '</label>' +
          '<label class="rule-field">排除表规则（可选，支持 * / %，对整库和单表均生效）' +
            '<input id="atlas-exclude-pat" class="mono" type="text" placeholder="例如: tmp_*, %_bak" value="' + escapeHtml(state.config.table_exclude_patterns.join(", ")) + '" />' +
          '</label>' +
          '<label class="rule-field">快照版本名（可选，留空自动使用当日日期）' +
            '<input id="atlas-version-input" class="mono" type="text" placeholder="' + escapeHtml(todayDateStr()) + '" value="' + escapeHtml(state.versionLabel) + '" />' +
          '</label>' +
          '<label class="rule-field">最大表数上限' +
            '<input id="atlas-max-tables" type="number" min="1" max="5000" value="' + escapeHtml(state.config.max_tables) + '" />' +
          '</label>' +
          '<label class="rule-field">分层策略（Layer）' +
            '<select id="atlas-layer-strategy">' +
              '<option value="auto"' + (state.config.layer_strategy === "auto" ? " selected" : "") + '>智能分层（规则 → Atlas 标签 → 数仓前缀 → Schema/表前缀）</option>' +
              '<option value="schema"' + (state.config.layer_strategy === "schema" ? " selected" : "") + '>按 Database / Schema 分层</option>' +
              '<option value="prefix"' + (state.config.layer_strategy === "prefix" ? " selected" : "") + '>按表名前缀分层（前 2 段，如 DEP_ACCOUNT）</option>' +
              '<option value="lineage"' + (state.config.layer_strategy === "lineage" ? " selected" : "") + '>按血缘层级分层（L0 → L1 → L2...）</option>' +
              '<option value="dw_only"' + (state.config.layer_strategy === "dw_only" ? " selected" : "") + '>仅识别 Atlas 标签与标准数仓前缀（ODS/DIM/DWD/DWS/ADS）</option>' +
            '</select>' +
          '</label>' +
          '<label class="rule-field atlas-field-wide">自定义分层规则（可选，每行一条，支持 * / % 通配符）' +
            '<textarea id="atlas-layer-rules" rows="2" placeholder="例如：&#10;raw_*, stg_* = STG&#10;mart_db.* = MART">' + escapeHtml(state.layerRulesDraft) + '</textarea>' +
          '</label>' +
        '</div>' +
        '<div class="atlas-check-row">' +
          '<label class="rule-checkbox"><input id="atlas-opt-lineage" type="checkbox"' + (state.config.include_lineage ? " checked" : "") + ' /><span>获取表级血缘 (Atlas Lineage)</span></label>' +
          '<label class="rule-checkbox"><input id="atlas-opt-skip-empty" type="checkbox"' + (state.config.skip_empty_tables ? " checked" : "") + ' /><span>跳过 0 字段空表</span></label>' +
        '</div>' +
        '<div id="atlas-progress-slot">' + renderProgressHtml() + '</div>' +
      '</div>' +
      '<div class="atlas-modal-footer">' +
        '<div class="atlas-footer-left">' +
          '<span>已选 <b>' + totals.dbCount + '</b> 个整库 + <b>' + totals.tableCount + '</b> 张指定表</span>' +
          saveFeedback +
        '</div>' +
        '<div class="atlas-footer-actions">' +
          '<button type="button" id="atlas-btn-save" class="action-btn ghost"' + (isRunning ? " disabled" : "") + '>仅保存白名单</button>' +
          '<button type="button" id="atlas-btn-sync" class="action-btn primary-btn"' + (isRunning ? " disabled" : "") + '>' +
            (isRunning ? "同步中..." : "保存并立即同步") +
          '</button>' +
        '</div>' +
      '</div>';

    bindModalEvents(modal);

    var nextDbList = document.getElementById("atlas-db-list");
    if (nextDbList) nextDbList.scrollTop = dbScrollTop;
    var nextTblList = document.getElementById("atlas-tbl-list");
    if (nextTblList) nextTblList.scrollTop = tblScrollTop;

    if (activeId) {
      var restored = document.getElementById(activeId);
      if (restored && typeof restored.focus === "function") {
        restored.focus();
        if (selStart !== null && typeof restored.setSelectionRange === "function") {
          try { restored.setSelectionRange(selStart, selEnd); } catch (e) {}
        }
      }
    }
  }

  function bindModalEvents(modal) {
    var closeBtn = document.getElementById("atlas-modal-close");
    if (closeBtn) closeBtn.addEventListener("click", closeModal);

    var urlInput = document.getElementById("atlas-url-input");
    if (urlInput) urlInput.addEventListener("input", function (e) { state.config.atlas_url = e.target.value; });

    var authSel = document.getElementById("atlas-auth-mode");
    if (authSel) authSel.addEventListener("change", function (e) {
      state.config.auth_mode = e.target.value;
      renderModal();
    });

    var connectBtn = document.getElementById("atlas-btn-connect");
    if (connectBtn) connectBtn.addEventListener("click", testAndLoadDatabases);

    var clearAllBtn = document.getElementById("atlas-clear-all");
    if (clearAllBtn) clearAllBtn.addEventListener("click", clearAllWhitelist);

    modal.querySelectorAll("[data-remove-db]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        toggleWholeDb(btn.getAttribute("data-remove-db"), false);
      });
    });
    modal.querySelectorAll("[data-clear-db-tbls]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        clearDbTables(btn.getAttribute("data-clear-db-tbls"));
      });
    });
    modal.querySelectorAll("[data-jump-db]").forEach(function (el) {
      el.addEventListener("click", function () {
        selectActiveDb(el.getAttribute("data-jump-db"));
      });
    });

    var dbSearch = document.getElementById("atlas-db-search");
    if (dbSearch) dbSearch.addEventListener("input", function (e) {
      state.dbFilter = e.target.value;
      renderModal();
    });

    var manualDb = document.getElementById("atlas-manual-db");
    if (manualDb) {
      manualDb.addEventListener("input", function (e) { state.manualDbDraft = e.target.value; });
      manualDb.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); addManualDbs(); }
      });
    }
    var addDbBtn = document.getElementById("atlas-add-db-btn");
    if (addDbBtn) addDbBtn.addEventListener("click", addManualDbs);

    modal.querySelectorAll("[data-whole-db]").forEach(function (cb) {
      cb.addEventListener("change", function () {
        toggleWholeDb(cb.getAttribute("data-whole-db"), cb.checked);
      });
    });
    modal.querySelectorAll("[data-select-db]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        selectActiveDb(btn.getAttribute("data-select-db"));
      });
    });
    modal.querySelectorAll("[data-load-db]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var dbName = btn.getAttribute("data-load-db");
        state.activeDb = dbName;
        var entry = getDbEntry(dbName);
        state.tableSearchDraft = entry.query || "";
        loadTablesForDb(dbName, entry.query || "", false);
      });
    });

    var switchTblModeBtn = document.getElementById("atlas-switch-to-tables");
    if (switchTblModeBtn) {
      switchTblModeBtn.addEventListener("click", function () {
        if (state.activeDb) toggleWholeDb(state.activeDb, false);
      });
    }

    var fetchTblsBtn = document.getElementById("atlas-btn-fetch-tbls");
    if (fetchTblsBtn) {
      fetchTblsBtn.addEventListener("click", function () {
        if (state.activeDb) loadTablesForDb(state.activeDb, state.tableSearchDraft, false);
      });
    }
    var fetchTblsEmptyBtn = document.getElementById("atlas-btn-fetch-tbls-empty");
    if (fetchTblsEmptyBtn) {
      fetchTblsEmptyBtn.addEventListener("click", function () {
        if (state.activeDb) loadTablesForDb(state.activeDb, state.tableSearchDraft, false);
      });
    }

    var tblSearch = document.getElementById("atlas-tbl-search");
    if (tblSearch) {
      tblSearch.addEventListener("input", function (e) {
        state.tableSearchDraft = e.target.value;
        debouncedTableSearch(state.activeDb, state.tableSearchDraft);
      });
    }

    var selAllBtn = document.getElementById("atlas-tbl-select-all");
    if (selAllBtn) selAllBtn.addEventListener("click", function () {
      if (!state.activeDb || isWholeDbSelected(state.activeDb)) return;
      var entry = getDbEntry(state.activeDb);
      var mapKey = findMapKeyCI(state.config.tables, state.activeDb) || state.activeDb;
      var list = state.config.tables[mapKey] ? state.config.tables[mapKey].slice() : [];
      var seen = {};
      list.forEach(function (t) { seen[t.toLowerCase()] = true; });
      entry.tables.forEach(function (t) {
        if (!seen[t.name.toLowerCase()]) {
          list.push(t.name);
          seen[t.name.toLowerCase()] = true;
        }
      });
      if (list.length > 0) state.config.tables[mapKey] = list;
      renderModal();
    });

    var clearTblBtn = document.getElementById("atlas-tbl-clear");
    if (clearTblBtn) clearTblBtn.addEventListener("click", function () {
      if (state.activeDb) clearDbTables(state.activeDb);
    });

    var manualTbl = document.getElementById("atlas-manual-tbl");
    if (manualTbl) {
      manualTbl.addEventListener("input", function (e) { state.manualTblDraft = e.target.value; });
      manualTbl.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { e.preventDefault(); addManualTables(); }
      });
    }
    var addTblBtn = document.getElementById("atlas-add-tbl-btn");
    if (addTblBtn) addTblBtn.addEventListener("click", addManualTables);

    modal.querySelectorAll("[data-table-name]").forEach(function (cb) {
      cb.addEventListener("change", function () {
        if (state.activeDb) toggleTable(state.activeDb, cb.getAttribute("data-table-name"), cb.checked);
      });
    });

    var moreBtn = document.getElementById("atlas-load-more-tbls");
    if (moreBtn) moreBtn.addEventListener("click", function () {
      if (state.activeDb) loadTablesForDb(state.activeDb, state.tableSearchDraft, true);
    });

    var incInput = document.getElementById("atlas-include-pat");
    if (incInput) incInput.addEventListener("input", function (e) {
      state.config.table_include_patterns = parsePatternText(e.target.value);
    });
    var excInput = document.getElementById("atlas-exclude-pat");
    if (excInput) excInput.addEventListener("input", function (e) {
      state.config.table_exclude_patterns = parsePatternText(e.target.value);
    });
    var verInput = document.getElementById("atlas-version-input");
    if (verInput) verInput.addEventListener("input", function (e) {
      state.versionLabel = e.target.value;
    });
    var maxInput = document.getElementById("atlas-max-tables");
    if (maxInput) maxInput.addEventListener("input", function (e) {
      var n = parseInt(e.target.value, 10);
      if (!isNaN(n) && n > 0) state.config.max_tables = Math.min(5000, n);
    });
    var layerStratSel = document.getElementById("atlas-layer-strategy");
    if (layerStratSel) layerStratSel.addEventListener("change", function (e) {
      state.config.layer_strategy = e.target.value;
    });
    var layerRulesTa = document.getElementById("atlas-layer-rules");
    if (layerRulesTa) layerRulesTa.addEventListener("input", function (e) {
      state.layerRulesDraft = e.target.value;
      state.config.layer_rules = parseLayerRulesText(e.target.value);
    });
    var linCb = document.getElementById("atlas-opt-lineage");
    if (linCb) linCb.addEventListener("change", function (e) { state.config.include_lineage = e.target.checked; });
    var skipCb = document.getElementById("atlas-opt-skip-empty");
    if (skipCb) skipCb.addEventListener("change", function (e) { state.config.skip_empty_tables = e.target.checked; });

    var saveBtn = document.getElementById("atlas-btn-save");
    if (saveBtn) saveBtn.addEventListener("click", saveConfigOnly);

    var syncBtn = document.getElementById("atlas-btn-sync");
    if (syncBtn) syncBtn.addEventListener("click", saveAndSync);

    var cancelBtn = document.getElementById("atlas-btn-cancel");
    if (cancelBtn) cancelBtn.addEventListener("click", cancelSync);
  }

  function addManualDbs() {
    var names = parsePatternText(state.manualDbDraft);
    if (names.length === 0) return;
    names.forEach(function (name) {
      if (!findKeyCI(state.config.databases, name)) state.config.databases.push(name);
    });
    state.manualDbDraft = "";
    var targetDb = names[names.length - 1];
    state.activeDb = targetDb;
    var entry = getDbEntry(targetDb);
    state.tableSearchDraft = entry.query || "";
    if (getEffectiveUrl() && !entry.loaded && !entry.loading) {
      loadTablesForDb(targetDb, entry.query || "", false);
    } else {
      renderModal();
    }
  }

  function addManualTables() {
    if (!state.activeDb || isWholeDbSelected(state.activeDb)) return;
    var names = parsePatternText(state.manualTblDraft);
    if (names.length === 0) return;
    var mapKey = findMapKeyCI(state.config.tables, state.activeDb) || state.activeDb;
    var list = state.config.tables[mapKey] ? state.config.tables[mapKey].slice() : [];
    names.forEach(function (name) {
      if (!findKeyCI(list, name)) list.push(name);
    });
    state.config.tables[mapKey] = list;
    state.manualTblDraft = "";
    renderModal();
  }

  function openModal() {
    state.open = true;
    state.saveMsg = "";
    state.saveIsError = false;
    renderModal();
    if (!state.initialized) {
      loadConfig(true);
    } else if (state.syncStatus && state.syncStatus.state === "running") {
      pollSyncStatus();
    } else if (getEffectiveUrl() && state.databases.length === 0 && !state.connLoading) {
      testAndLoadDatabases();
    }
  }

  function closeModal() {
    state.open = false;
    renderModal();
  }

  function init(options) {
    var opts = options || {};
    state.onSynced = typeof opts.onSynced === "function" ? opts.onSynced : null;
    var openBtn = document.getElementById("btn-atlas-sync");
    if (openBtn) openBtn.addEventListener("click", openModal);
    var backdrop = document.getElementById("atlas-modal-backdrop");
    if (backdrop) backdrop.addEventListener("click", closeModal);
    // Sync topbar button if a job is already running on page reload.
    pollSyncStatus();
  }

  var api = {
    init: init,
    open: openModal,
    close: closeModal,
    isOpen: function () { return state.open; }
  };

  global.AtlasSyncUI = api;
})(typeof window !== "undefined" ? window : globalThis);
