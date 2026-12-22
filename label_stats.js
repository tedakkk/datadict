(function (global) {
  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function hexToRgba(hex, alpha) {
    var clean = String(hex || "").replace("#", "");
    if (clean.length === 3) {
      clean = clean[0] + clean[0] + clean[1] + clean[1] + clean[2] + clean[2];
    }
    if (clean.length !== 6) return "rgba(148,163,184," + alpha + ")";
    var r = parseInt(clean.slice(0, 2), 16);
    var g = parseInt(clean.slice(2, 4), 16);
    var b = parseInt(clean.slice(4, 6), 16);
    if (isNaN(r) || isNaN(g) || isNaN(b)) return "rgba(148,163,184," + alpha + ")";
    return "rgba(" + r + "," + g + "," + b + "," + alpha + ")";
  }

  function parsePatterns(input) {
    var rawItems;
    if (Array.isArray(input)) {
      rawItems = input;
    } else if (input === null || input === undefined) {
      rawItems = [];
    } else {
      rawItems = String(input).split(/[\r\n,，;；]+/);
    }
    var result = [];
    var seen = {};
    for (var i = 0; i < rawItems.length; i++) {
      var token = String(rawItems[i] || "").trim();
      if (token.length >= 2 && token.charAt(0) === token.charAt(token.length - 1) && (token.charAt(0) === "'" || token.charAt(0) === '"')) {
        token = token.slice(1, -1).trim();
      }
      if (!token) continue;
      var key = token.toLowerCase();
      if (seen[key]) continue;
      seen[key] = true;
      result.push(token);
    }
    return result;
  }

  function compilePattern(raw) {
    var escaped = String(raw).replace(/[.+?^${}()|[\]\\]/g, "\\$&");
    var body = escaped.replace(/[%*]+/g, ".*");
    return {
      raw: String(raw),
      hasDot: String(raw).indexOf(".") !== -1,
      regex: new RegExp("^" + body + "$", "i")
    };
  }

  function compileList(input) {
    return parsePatterns(input).map(compilePattern);
  }

  function matchesList(value, compiledList) {
    var s = String(value || "");
    for (var i = 0; i < compiledList.length; i++) {
      if (compiledList[i].regex.test(s)) return true;
    }
    return false;
  }

  function matchesTablePattern(schema, table, compiledList) {
    var full = String(schema || "") + "." + String(table || "");
    var tbl = String(table || "");
    for (var i = 0; i < compiledList.length; i++) {
      var p = compiledList[i];
      if (p.hasDot ? p.regex.test(full) : p.regex.test(tbl)) return true;
    }
    return false;
  }

  function matchesAntiJoin(schema, table, compiledList) {
    var sc = String(schema || "");
    var tbl = String(table || "");
    var full = sc + "." + tbl;
    for (var i = 0; i < compiledList.length; i++) {
      var p = compiledList[i];
      if (p.hasDot ? p.regex.test(full) : (p.regex.test(sc) || p.regex.test(tbl))) return true;
    }
    return false;
  }

  function ciCompare(a, b) {
    var al = String(a || "").toLowerCase();
    var bl = String(b || "").toLowerCase();
    if (al < bl) return -1;
    if (al > bl) return 1;
    return 0;
  }

  function evaluateLabelRule(data, rule) {
    var columns = (data && Array.isArray(data.columns)) ? data.columns : [];
    var tables = (data && Array.isArray(data.tables)) ? data.tables : [];
    var r = rule || {};

    var tableLayerMap = {};
    for (var t = 0; t < tables.length; t++) {
      tableLayerMap[tables[t].id] = tables[t].layer || "OTHER";
    }

    var schemaInc = compileList(r.schema_include);
    var schemaExc = compileList(r.schema_exclude);
    var tableInc = compileList(r.table_include);
    var tableExc = compileList(r.table_exclude);
    var colInc = compileList(r.col_include);
    var colExc = compileList(r.col_exclude);
    var antiJoinEnabled = Boolean(r.anti_join_enabled);
    var antiJoinCompiled = antiJoinEnabled ? compileList(r.anti_join_patterns) : [];

    var antiJoinCols = {};
    var antiJoinRefColCount = 0;
    if (antiJoinEnabled && antiJoinCompiled.length > 0) {
      for (var i = 0; i < columns.length; i++) {
        var refCol = columns[i];
        var refName = String(refCol.columns || "").trim();
        if (!refName) continue;
        if (matchesAntiJoin(refCol.schema, refCol.table, antiJoinCompiled)) {
          var rk = refName.toLowerCase();
          if (!antiJoinCols[rk]) {
            antiJoinCols[rk] = true;
            antiJoinRefColCount += 1;
          }
        }
      }
    }

    var buckets = {};
    var globalDistinct = {};
    for (var j = 0; j < columns.length; j++) {
      var c = columns[j];
      var schema = String(c.schema || "");
      var table = String(c.table || "");
      var colName = String(c.columns || "").trim();
      if (!schema || !table || !colName) continue;

      if (schemaInc.length > 0 && !matchesList(schema, schemaInc)) continue;
      if (schemaExc.length > 0 && matchesList(schema, schemaExc)) continue;
      if (tableInc.length > 0 && !matchesTablePattern(schema, table, tableInc)) continue;
      if (tableExc.length > 0 && matchesTablePattern(schema, table, tableExc)) continue;

      var tid = c.table_id || (schema + "." + table);
      var bucket = buckets[tid];
      if (!bucket) {
        bucket = {
          table_id: tid,
          schema: schema,
          table: table,
          layer: c.layer || tableLayerMap[tid] || "OTHER",
          seenCols: {},
          matchedMap: {},
          excludedMap: {},
          antiJoinExcluded: 0
        };
        buckets[tid] = bucket;
      }

      var colKey = colName.toLowerCase();
      if (bucket.seenCols[colKey]) continue;
      bucket.seenCols[colKey] = colName;

      var reason = "";
      if (colInc.length > 0 && !matchesList(colName, colInc)) {
        reason = "col_include";
      } else if (colExc.length > 0 && matchesList(colName, colExc)) {
        reason = "col_exclude";
      } else if (antiJoinCols[colKey]) {
        reason = "anti_join";
      }

      if (reason) {
        bucket.excludedMap[colKey] = { name: colName, reason: reason };
        if (reason === "anti_join") bucket.antiJoinExcluded += 1;
      } else {
        bucket.matchedMap[colKey] = colName;
        globalDistinct[colKey] = true;
      }
    }

    var bucketIds = Object.keys(buckets);
    var rows = [];
    var zeroLabelTableCount = 0;
    var totalLabelSum = 0;
    var totalColumnsSum = 0;
    var excludedColumnsSum = 0;
    var antiJoinExcludedSum = 0;

    for (var k = 0; k < bucketIds.length; k++) {
      var b = buckets[bucketIds[k]];
      var totalCols = Object.keys(b.seenCols).length;
      var matchedCols = Object.keys(b.matchedMap).map(function (mk) { return b.matchedMap[mk]; }).sort(ciCompare);
      var excludedCols = Object.keys(b.excludedMap).map(function (ek) { return b.excludedMap[ek]; }).sort(function (a, c2) {
        return ciCompare(a.name, c2.name);
      });

      totalColumnsSum += totalCols;
      excludedColumnsSum += excludedCols.length;
      antiJoinExcludedSum += b.antiJoinExcluded;

      if (matchedCols.length === 0) {
        zeroLabelTableCount += 1;
        continue;
      }

      totalLabelSum += matchedCols.length;
      rows.push({
        table_id: b.table_id,
        schema: b.schema,
        table: b.table,
        layer: b.layer,
        label_count: matchedCols.length,
        total_columns: totalCols,
        excluded_columns: excludedCols.length,
        anti_join_excluded: b.antiJoinExcluded,
        matched_cols: matchedCols,
        excluded_cols: excludedCols
      });
    }

    rows = sortResultRows(rows, "table_asc");

    return {
      rows: rows,
      summary: {
        matched_table_count: rows.length,
        total_table_count: bucketIds.length,
        zero_label_table_count: zeroLabelTableCount,
        total_label_sum: totalLabelSum,
        distinct_label_count: Object.keys(globalDistinct).length,
        total_columns_sum: totalColumnsSum,
        excluded_columns_sum: excludedColumnsSum,
        anti_join_excluded_sum: antiJoinExcludedSum,
        anti_join_ref_col_count: antiJoinRefColCount
      }
    };
  }

  function sortResultRows(rows, sortBy) {
    var list = (rows || []).slice();
    list.sort(function (a, b) {
      if (sortBy === "count_desc") {
        if (b.label_count !== a.label_count) return b.label_count - a.label_count;
      }
      var tblCmp = ciCompare(a.table, b.table);
      if (tblCmp !== 0) return tblCmp;
      return ciCompare(a.schema, b.schema);
    });
    return list;
  }

  function sanitizeTsvCell(val) {
    return String(val === null || val === undefined ? "" : val).replace(/[\t\r\n]+/g, " ");
  }

  function exportRowsToTsv(rows, summary) {
    var s = summary || {};
    var lines = ["schema\ttable_name\tlabel_count\ttotal_columns\texcluded_columns"];
    (rows || []).forEach(function (r) {
      lines.push([
        sanitizeTsvCell(r.schema),
        sanitizeTsvCell(r.table),
        r.label_count,
        r.total_columns,
        r.excluded_columns
      ].join("\t"));
    });
    lines.push([
      "TOTAL",
      (s.matched_table_count !== undefined ? s.matched_table_count : (rows || []).length) + " tables (" + (s.distinct_label_count || 0) + " distinct)",
      s.total_label_sum || 0,
      s.total_columns_sum || 0,
      s.excluded_columns_sum || 0
    ].join("\t"));
    return lines.join("\n");
  }

  function quoteCsvCell(val) {
    var s = String(val === null || val === undefined ? "" : val);
    if (/[",\r\n]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  function exportRowsToCsv(rows, summary) {
    var s = summary || {};
    var lines = ["schema,table_name,label_count,total_columns,excluded_columns"];
    (rows || []).forEach(function (r) {
      lines.push([
        quoteCsvCell(r.schema),
        quoteCsvCell(r.table),
        r.label_count,
        r.total_columns,
        r.excluded_columns
      ].join(","));
    });
    lines.push([
      "TOTAL",
      quoteCsvCell((s.matched_table_count !== undefined ? s.matched_table_count : (rows || []).length) + " tables (" + (s.distinct_label_count || 0) + " distinct)"),
      s.total_label_sum || 0,
      s.total_columns_sum || 0,
      s.excluded_columns_sum || 0
    ].join(","));
    return "\ufeff" + lines.join("\r\n");
  }

  function emptyRuleDraft() {
    return {
      id: null,
      name: "",
      description: "",
      schema_include: [],
      schema_exclude: [],
      table_include: [],
      table_exclude: [],
      col_include: [],
      col_exclude: [],
      anti_join_enabled: false,
      anti_join_patterns: []
    };
  }

  function cloneRule(rule) {
    if (!rule) return emptyRuleDraft();
    return {
      id: rule.id || null,
      name: rule.name || "",
      description: rule.description || "",
      schema_include: parsePatterns(rule.schema_include),
      schema_exclude: parsePatterns(rule.schema_exclude),
      table_include: parsePatterns(rule.table_include),
      table_exclude: parsePatterns(rule.table_exclude),
      col_include: parsePatterns(rule.col_include),
      col_exclude: parsePatterns(rule.col_exclude),
      anti_join_enabled: Boolean(rule.anti_join_enabled),
      anti_join_patterns: parsePatterns(rule.anti_join_patterns)
    };
  }

  var uiState = {
    rules: [],
    activeRuleId: null,
    editingRuleId: null,
    draft: emptyRuleDraft(),
    dirty: false,
    editorOpen: false,
    sortBy: "table_asc",
    resultSearch: "",
    expandedIds: {},
    statusMsg: "",
    statusIsError: false,
    statusTimer: null,
    lastState: null,
    lastActions: null,
    lastEval: null,
    shellMounted: false
  };

  function findRuleById(id) {
    if (!id) return null;
    for (var i = 0; i < uiState.rules.length; i++) {
      if (uiState.rules[i].id === id) return uiState.rules[i];
    }
    return null;
  }

  function formatPatternField(arr) {
    return Array.isArray(arr) ? arr.join(", ") : String(arr || "");
  }

  function setStatus(msg, isError) {
    uiState.statusMsg = msg || "";
    uiState.statusIsError = Boolean(isError);
    if (uiState.statusTimer) {
      clearTimeout(uiState.statusTimer);
      uiState.statusTimer = null;
    }
    ["label-status-msg", "label-editor-msg"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) {
        el.textContent = uiState.statusMsg;
        el.classList.toggle("is-error", uiState.statusIsError);
        el.classList.toggle("hidden", !uiState.statusMsg);
      }
    });
    if (uiState.statusMsg && !isError) {
      uiState.statusTimer = setTimeout(function () {
        uiState.statusMsg = "";
        ["label-status-msg", "label-editor-msg"].forEach(function (id) {
          var target = document.getElementById(id);
          if (target) target.classList.add("hidden");
        });
      }, 2800);
    }
  }

  function syncEditorInputs() {
    var d = uiState.draft;
    var map = {
      "lr-name": d.name || "",
      "lr-desc": d.description || "",
      "lr-schema-include": formatPatternField(d.schema_include),
      "lr-schema-exclude": formatPatternField(d.schema_exclude),
      "lr-table-include": formatPatternField(d.table_include),
      "lr-table-exclude": formatPatternField(d.table_exclude),
      "lr-col-include": formatPatternField(d.col_include),
      "lr-col-exclude": formatPatternField(d.col_exclude),
      "lr-antijoin-patterns": formatPatternField(d.anti_join_patterns)
    };
    Object.keys(map).forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.value = map[id];
    });
    var chk = document.getElementById("lr-antijoin-enabled");
    if (chk) chk.checked = Boolean(d.anti_join_enabled);
    var antiRow = document.getElementById("lr-antijoin-wrap");
    if (antiRow) antiRow.classList.toggle("is-disabled", !d.anti_join_enabled);

    var saveAsBtn = document.getElementById("btn-lr-save-as");
    var deleteBtn = document.getElementById("btn-lr-delete");
    var hasEditing = Boolean(uiState.editingRuleId);
    if (saveAsBtn) saveAsBtn.classList.toggle("hidden", !hasEditing);
    if (deleteBtn) deleteBtn.classList.toggle("hidden", !hasEditing);
  }

  function readDraftFromInputs() {
    var getVal = function (id) {
      var el = document.getElementById(id);
      return el ? el.value : "";
    };
    var chk = document.getElementById("lr-antijoin-enabled");
    uiState.draft = {
      id: uiState.editingRuleId,
      name: getVal("lr-name"),
      description: getVal("lr-desc"),
      schema_include: parsePatterns(getVal("lr-schema-include")),
      schema_exclude: parsePatterns(getVal("lr-schema-exclude")),
      table_include: parsePatterns(getVal("lr-table-include")),
      table_exclude: parsePatterns(getVal("lr-table-exclude")),
      col_include: parsePatterns(getVal("lr-col-include")),
      col_exclude: parsePatterns(getVal("lr-col-exclude")),
      anti_join_enabled: Boolean(chk && chk.checked),
      anti_join_patterns: parsePatterns(getVal("lr-antijoin-patterns"))
    };
    var antiRow = document.getElementById("lr-antijoin-wrap");
    if (antiRow) antiRow.classList.toggle("is-disabled", !uiState.draft.anti_join_enabled);
  }

  function setRulesPayload(payload) {
    var p = payload || {};
    uiState.rules = Array.isArray(p.rules) ? p.rules : [];
    uiState.activeRuleId = p.active_rule_id || null;
    var active = findRuleById(uiState.activeRuleId);
    if (active) {
      uiState.editingRuleId = active.id;
      uiState.draft = cloneRule(active);
    } else {
      uiState.editingRuleId = null;
      uiState.draft = emptyRuleDraft();
    }
    uiState.dirty = false;
    if (uiState.shellMounted) {
      syncEditorInputs();
      updateDynamicAreas();
    }
  }

  function applyRuleSelection(ruleId) {
    var selected = findRuleById(ruleId);
    uiState.activeRuleId = selected ? selected.id : null;
    uiState.editingRuleId = selected ? selected.id : null;
    uiState.draft = cloneRule(selected);
    uiState.dirty = false;
    uiState.expandedIds = {};
    syncEditorInputs();
    updateDynamicAreas();
    fetch("/api/filter-rules/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: uiState.activeRuleId })
    })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (res && !res.error && Array.isArray(res.rules)) {
          uiState.rules = res.rules;
          uiState.activeRuleId = res.active_rule_id || null;
          renderRuleBar();
        }
      })
      .catch(function () {});
  }

  function parseRuleResponse(r) {
    return r.text().then(function (text) {
      var res = null;
      try {
        res = text ? JSON.parse(text) : {};
      } catch (e) {
        res = null;
      }
      if (!r.ok) {
        if (r.status === 404) {
          return { error: "后端未加载规则接口 (404)，请重启 python3 app.py" };
        }
        return { error: (res && res.error) ? res.error : ("请求失败 (" + r.status + ")") };
      }
      return res || {};
    });
  }

  function saveDraft(saveAsNew) {
    readDraftFromInputs();
    var body = {
      id: saveAsNew ? null : uiState.editingRuleId,
      name: String(uiState.draft.name || "").trim(),
      description: String(uiState.draft.description || "").trim(),
      schema_include: uiState.draft.schema_include,
      schema_exclude: uiState.draft.schema_exclude,
      table_include: uiState.draft.table_include,
      table_exclude: uiState.draft.table_exclude,
      col_include: uiState.draft.col_include,
      col_exclude: uiState.draft.col_exclude,
      anti_join_enabled: uiState.draft.anti_join_enabled,
      anti_join_patterns: uiState.draft.anti_join_patterns
    };
    if (!body.name) {
      setStatus("请先填写规则名称", true);
      var nameEl = document.getElementById("lr-name");
      if (nameEl) nameEl.focus();
      return;
    }
    fetch("/api/filter-rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
      .then(parseRuleResponse)
      .then(function (res) {
        if (res.error) {
          setStatus(res.error, true);
          return;
        }
        uiState.editorOpen = false;
        setRulesPayload(res);
        setStatus(saveAsNew ? "已另存为新规则" : "规则已保存", false);
      })
      .catch(function () {
        setStatus("保存失败，请检查服务连接", true);
      });
  }

  function deleteCurrentRule() {
    var rid = uiState.editingRuleId;
    if (!rid) return;
    var target = findRuleById(rid);
    var label = target ? target.name : rid;
    if (!window.confirm("确定删除筛选规则「" + label + "」吗？")) return;
    fetch("/api/filter-rules/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: rid })
    })
      .then(parseRuleResponse)
      .then(function (res) {
        if (res.error) {
          setStatus(res.error, true);
          return;
        }
        uiState.expandedIds = {};
        setRulesPayload(res);
        setStatus("已删除规则", false);
      })
      .catch(function () {
        setStatus("删除失败，请重试", true);
      });
  }

  function copyTextFallback(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "readonly");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      setStatus("已复制 TSV 到剪贴板", false);
    } catch (e) {
      setStatus("复制失败，请使用导出 CSV", true);
    }
    document.body.removeChild(ta);
  }

  function copyTsv() {
    if (!uiState.lastEval) return;
    var text = exportRowsToTsv(getSortedRows(), uiState.lastEval.summary);
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(text).then(function () {
        setStatus("已复制 TSV 到剪贴板", false);
      }, function () {
        copyTextFallback(text);
      });
    } else {
      copyTextFallback(text);
    }
  }

  function downloadCsv() {
    if (!uiState.lastEval) return;
    var csv = exportRowsToCsv(getSortedRows(), uiState.lastEval.summary);
    var safeName = String(uiState.draft.name || "label_stats").trim().replace(/[^\w\u4e00-\u9fa5-]+/g, "_").slice(0, 48) || "label_stats";
    var blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "label_stats_" + safeName + ".csv";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    setStatus("已导出 CSV", false);
  }

  function getSortedRows() {
    if (!uiState.lastEval) return [];
    return sortResultRows(uiState.lastEval.rows, uiState.sortBy);
  }

  function buildLayerColorMap() {
    var map = {};
    var layers = (uiState.lastState && uiState.lastState.data && uiState.lastState.data.layers) || [];
    for (var i = 0; i < layers.length; i++) {
      map[layers[i].id] = layers[i].color;
    }
    return map;
  }

  function renderRuleBar() {
    var barEl = document.getElementById("label-rule-bar");
    if (!barEl) return;
    var parts = [];
    if (uiState.rules.length === 0) {
      parts.push('<span class="rule-empty-hint">暂无已保存规则 — 点击「+ 新建规则」配置并保存筛选条件</span>');
    } else {
      for (var i = 0; i < uiState.rules.length; i++) {
        var r = uiState.rules[i];
        var isActive = uiState.editingRuleId === r.id;
        parts.push(
          '<button type="button" class="rule-chip' + (isActive ? " active" : "") + '" data-rule-id="' + escapeHtml(r.id) + '" title="' + escapeHtml(r.description || r.name) + '">' +
            escapeHtml(r.name) +
            (isActive && uiState.dirty ? ' <span class="rule-dirty-dot" title="未保存修改">*</span>' : "") +
          "</button>"
        );
      }
      if (!uiState.editingRuleId) {
        parts.push('<span class="rule-chip active is-draft">新规则草稿 *</span>');
      }
    }
    barEl.innerHTML = parts.join("");
    barEl.querySelectorAll("[data-rule-id]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        applyRuleSelection(btn.getAttribute("data-rule-id"));
      });
    });

    var toggleBtn = document.getElementById("btn-lr-toggle-editor");
    if (toggleBtn) {
      toggleBtn.textContent = uiState.editorOpen ? "收起编辑" : "编辑规则";
    }
    var editorEl = document.getElementById("label-rule-editor");
    if (editorEl) {
      editorEl.classList.toggle("hidden", !uiState.editorOpen);
    }
  }

  function renderRuleSummary() {
    var el = document.getElementById("label-rule-summary");
    if (!el) return;
    var d = uiState.draft;
    var badges = [];
    var pushGroup = function (label, arr, cls) {
      if (arr && arr.length > 0) {
        badges.push('<span class="badge ' + cls + '">' + label + ": " + escapeHtml(arr.join(", ")) + "</span>");
      }
    };
    pushGroup("Schema 包含", d.schema_include, "badge-ver");
    pushGroup("Schema 排除", d.schema_exclude, "badge-removed");
    pushGroup("表包含", d.table_include, "badge-new");
    pushGroup("表排除", d.table_exclude, "badge-removed");
    pushGroup("字段包含", d.col_include, "badge-new");
    pushGroup("字段排除", d.col_exclude, "badge-removed");
    if (d.anti_join_enabled) {
      var refText = d.anti_join_patterns.length ? d.anti_join_patterns.join(", ") : "未填写匹配表";
      badges.push('<span class="badge badge-mod">反连接排除: ' + escapeHtml(refText) + "</span>");
    }
    if (!badges.length) {
      el.innerHTML = '<span class="rule-summary-empty">未设置过滤条件（统计当前数据集全部表与全部字段）</span>';
    } else {
      el.innerHTML = badges.join("");
    }
  }

  function renderKpis(summary) {
    var el = document.getElementById("label-stats-kpis");
    if (!el) return;
    var tableSub = summary.zero_label_table_count > 0
      ? ("范围内共 " + summary.total_table_count + " 表 · " + summary.zero_label_table_count + " 表归零")
      : ("范围内共 " + summary.total_table_count + " 张表");
    var exclSub = summary.anti_join_excluded_sum > 0
      ? ("含反连接排除 " + summary.anti_join_excluded_sum + " 个")
      : ("表总字段 " + summary.total_columns_sum);
    el.innerHTML = [
      { label: "按表合计 Label 数", value: summary.total_label_sum, sub: "COUNT(DISTINCT col) 累加" },
      { label: "跨表去重 Label 数", value: summary.distinct_label_count, sub: "全局 lower(col_name) 去重" },
      { label: "命中表数", value: summary.matched_table_count, sub: tableSub },
      { label: "已排除字段数", value: summary.excluded_columns_sum, sub: exclSub }
    ].map(function (k) {
      return (
        '<div class="label-kpi-card">' +
          '<div class="kpi-label">' + escapeHtml(k.label) + "</div>" +
          '<div class="label-kpi-value">' + k.value + "</div>" +
          '<div class="label-kpi-sub">' + escapeHtml(k.sub) + "</div>" +
        "</div>"
      );
    }).join("");
  }

  function renderTable(evalRes) {
    var wrap = document.getElementById("label-stats-table-wrap");
    var countHint = document.getElementById("label-result-count");
    if (!wrap) return;

    var allRows = sortResultRows(evalRes.rows, uiState.sortBy);
    var q = uiState.resultSearch.trim().toLowerCase();
    var displayRows = !q ? allRows : allRows.filter(function (r) {
      var hay = (r.schema + " " + r.table + " " + r.table_id + " " + r.layer).toLowerCase();
      return hay.indexOf(q) !== -1;
    });

    if (countHint) {
      countHint.textContent = q
        ? ("显示 " + displayRows.length + " / " + allRows.length + " 表")
        : ("共 " + allRows.length + " 表");
    }

    if (!displayRows.length) {
      wrap.innerHTML = '<div class="label-empty-table">' +
        (allRows.length === 0 ? "当前规则下无命中表，请放宽表名或字段筛选条件。" : "未找到匹配的表名，请调整筛选关键词。") +
        "</div>";
      return;
    }

    var maxCount = Math.max.apply(null, allRows.map(function (r) { return r.label_count; }).concat([1]));
    var layerColorMap = buildLayerColorMap();
    var s = evalRes.summary;
    var colSpan = 8;

    var bodyHtml = displayRows.map(function (r, idx) {
      var pct = Math.max(2, Math.round((r.label_count / maxCount) * 100));
      var hex = layerColorMap[r.layer] || "#94a3b8";
      var layerStyle = "color:" + hex + ";background:" + hexToRgba(hex, 0.14) + ";border-color:" + hexToRgba(hex, 0.34) + ";";
      var isExpanded = Boolean(uiState.expandedIds[r.table_id]);

      var rowHtml =
        '<tr class="label-data-row">' +
          '<td class="mono muted-cell">' + (idx + 1) + "</td>" +
          '<td class="mono">' + escapeHtml(r.schema) + "</td>" +
          '<td class="mono"><button type="button" class="table-link-btn" data-open-table="' + escapeHtml(r.table_id) + '">' + escapeHtml(r.table) + "</button></td>" +
          '<td><span class="badge" style="' + layerStyle + '">' + escapeHtml(r.layer) + "</span></td>" +
          '<td><div class="label-bar-cell"><span class="mono label-num">' + r.label_count + '</span><div class="bar-track"><div class="bar-fill" style="width:' + pct + "%;background:" + hex + '"></div></div></div></td>' +
          '<td class="mono muted-cell">' + r.total_columns + "</td>" +
          '<td class="mono">' + (r.excluded_columns > 0 ? '<span class="excluded-num">-' + r.excluded_columns + "</span>" : '<span class="muted-cell">0</span>') + "</td>" +
          '<td class="label-row-actions">' +
            '<button type="button" class="mini-link" data-toggle-detail="' + escapeHtml(r.table_id) + '">' + (isExpanded ? "收起" : "明细") + "</button>" +
            '<button type="button" class="mini-link" data-open-table="' + escapeHtml(r.table_id) + '">表详情</button>' +
          "</td>" +
        "</tr>";

      if (isExpanded) {
        var matchedChips = r.matched_cols.map(function (col) {
          return '<span class="col-chip mono">' + escapeHtml(col) + "</span>";
        }).join("");
        var excludedChips = r.excluded_cols.map(function (ec) {
          var isAnti = ec.reason === "anti_join";
          var tag = isAnti ? " · 反连接" : (ec.reason === "col_include" ? " · 未匹配包含" : "");
          return '<span class="col-chip col-chip-excluded' + (isAnti ? " col-chip-antijoin" : "") + ' mono">' + escapeHtml(ec.name) + tag + "</span>";
        }).join("");
        rowHtml +=
          '<tr class="label-detail-row"><td colspan="' + colSpan + '">' +
            '<div class="label-detail-block">' +
              '<div class="label-detail-title">保留的 Label 字段 (' + r.matched_cols.length + ")</div>" +
              '<div class="col-chip-list">' + matchedChips + "</div>" +
            "</div>" +
            (r.excluded_cols.length > 0
              ? ('<div class="label-detail-block">' +
                  '<div class="label-detail-title">已排除字段 (' + r.excluded_cols.length + ")</div>" +
                  '<div class="col-chip-list">' + excludedChips + "</div>" +
                "</div>")
              : "") +
          "</td></tr>";
      }
      return rowHtml;
    }).join("");

    wrap.innerHTML =
      '<div class="table-wrap"><table class="data-table label-stats-table"><thead><tr>' +
        "<th>#</th><th>Schema</th><th>Table</th><th>分层</th><th>Label 数</th><th>表总字段</th><th>已排除</th><th>操作</th>" +
      "</tr></thead><tbody>" + bodyHtml + "</tbody>" +
      "<tfoot><tr class='label-total-row'>" +
        '<td colspan="4"><strong>合计（全规则范围）</strong> · 跨表去重 <strong class="mono">' + s.distinct_label_count + "</strong> 个</td>" +
        '<td class="mono"><strong>' + s.total_label_sum + "</strong></td>" +
        '<td class="mono">' + s.total_columns_sum + "</td>" +
        '<td class="mono">-' + s.excluded_columns_sum + "</td>" +
        "<td></td>" +
      "</tr></tfoot></table></div>";

    wrap.querySelectorAll("[data-open-table]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (uiState.lastActions && uiState.lastActions.openDrawer) {
          uiState.lastActions.openDrawer(btn.getAttribute("data-open-table"));
        }
      });
    });
    wrap.querySelectorAll("[data-toggle-detail]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var tid = btn.getAttribute("data-toggle-detail");
        uiState.expandedIds[tid] = !uiState.expandedIds[tid];
        if (uiState.lastEval) renderTable(uiState.lastEval);
      });
    });
  }

  function updateDynamicAreas() {
    renderRuleBar();
    renderRuleSummary();
    if (!uiState.lastState || !uiState.lastState.data) return;
    var evalRes = evaluateLabelRule(uiState.lastState.data, uiState.draft);
    uiState.lastEval = evalRes;
    renderKpis(evalRes.summary);
    renderTable(evalRes);
  }

  function mountShell(root) {
    root.innerHTML =
      '<section class="label-stats-card">' +
        '<div class="label-card-head">' +
          '<div class="label-card-title-wrap">' +
            '<h2 class="label-card-title">Label 数量统计</h2>' +
            '<span class="label-card-sub">按保存的筛选规则统计各表 COUNT(DISTINCT lower(col_name))</span>' +
            '<span id="label-status-msg" class="label-status-msg hidden"></span>' +
          "</div>" +
          '<div class="label-head-actions">' +
            '<button type="button" id="btn-lr-new" class="action-btn">+ 新建规则</button>' +
            '<button type="button" id="btn-lr-toggle-editor" class="action-btn ghost">编辑规则</button>' +
            '<button type="button" id="btn-lr-copy" class="action-btn ghost">复制表格</button>' +
            '<button type="button" id="btn-lr-export" class="action-btn ghost">导出 CSV</button>' +
          "</div>" +
        "</div>" +
        '<div id="label-rule-bar" class="rule-chips"></div>' +
        '<div id="label-rule-summary" class="rule-summary-strip"></div>' +
        '<div id="label-rule-editor" class="label-rule-editor hidden">' +
          '<div class="rule-grid">' +
            '<label class="rule-field"><span>规则名称 *</span><input id="lr-name" type="text" placeholder="例如：客户画像 Label 统计" maxlength="120" /></label>' +
            '<label class="rule-field"><span>备注说明</span><input id="lr-desc" type="text" placeholder="可选：记录筛选口径说明" maxlength="500" /></label>' +
            '<label class="rule-field"><span>表名包含 (OR，支持 % / * 通配)</span><textarea id="lr-table-include" rows="2" placeholder="例如：ods_%, dwd_order%（留空表示全部表）"></textarea></label>' +
            '<label class="rule-field"><span>表名排除 (支持 % / * 通配)</span><textarea id="lr-table-exclude" rows="2" placeholder="例如：dwd_temp_%, test_table"></textarea></label>' +
            '<label class="rule-field"><span>字段名排除 (NOT IN / NOT LIKE，可粘贴引号)</span><textarea id="lr-col-exclude" rows="2" placeholder="例如：dt, create_time, %_id"></textarea></label>' +
            '<label class="rule-field"><span>字段名包含 (可选，留空表示不限)</span><textarea id="lr-col-include" rows="2" placeholder="例如：tag_%, flag_%"></textarea></label>' +
            '<label class="rule-field"><span>Schema 包含 (可选)</span><input id="lr-schema-include" type="text" placeholder="例如：dwd_%, dws_%" /></label>' +
            '<label class="rule-field"><span>Schema 排除 (可选)</span><input id="lr-schema-exclude" type="text" placeholder="例如：tmp_%, ods_%" /></label>' +
          "</div>" +
          '<div class="rule-antijoin-row">' +
            '<label class="rule-checkbox"><input id="lr-antijoin-enabled" type="checkbox" /><span>启用反连接排除同名字段 (LEFT JOIN ... IS NULL)</span></label>' +
            '<div id="lr-antijoin-wrap" class="rule-antijoin-input-wrap is-disabled">' +
              '<input id="lr-antijoin-patterns" type="text" placeholder="参考 Schema / 表匹配，例如：ods_ref, dim_% 或 schema.table" />' +
            "</div>" +
          "</div>" +
          '<div class="rule-editor-hint">通配符说明：<code>%</code> 或 <code>*</code> 匹配任意字符，<code>_</code> 按字面下划线匹配（<code>%_id</code> 不会误排 <code>valid</code>），大小写不敏感；支持直接粘贴 <code>\'col_a\', \'col_b\'</code>，多值用逗号或换行分隔。</div>' +
          '<div class="rule-editor-actions">' +
            '<button type="button" id="btn-lr-save" class="action-btn primary-btn">保存规则</button>' +
            '<button type="button" id="btn-lr-save-as" class="action-btn ghost hidden">另存为新规则</button>' +
            '<button type="button" id="btn-lr-reset" class="action-btn ghost">重置修改</button>' +
            '<span id="label-editor-msg" class="label-status-msg hidden"></span>' +
            '<button type="button" id="btn-lr-delete" class="action-btn ghost danger-btn hidden">删除规则</button>' +
          "</div>" +
        "</div>" +
        '<div id="label-stats-kpis" class="label-summary-grid"></div>' +
        '<div class="label-table-toolbar">' +
          '<div class="label-search-box">' +
            '<input id="label-result-search" type="text" placeholder="在统计结果中筛选 Schema 或表名..." autocomplete="off" />' +
            '<span id="label-result-count" class="label-result-count"></span>' +
          "</div>" +
          '<div class="segmented" id="label-sort-switcher">' +
            '<button type="button" class="seg-btn active" data-sort="table_asc">表名 A-Z</button>' +
            '<button type="button" class="seg-btn" data-sort="count_desc">Label 数降序</button>' +
          "</div>" +
        "</div>" +
        '<div id="label-stats-table-wrap"></div>' +
      "</section>";

    var onEditorInput = function () {
      readDraftFromInputs();
      uiState.dirty = true;
      updateDynamicAreas();
    };
    [
      "lr-name", "lr-desc", "lr-schema-include", "lr-schema-exclude",
      "lr-table-include", "lr-table-exclude", "lr-col-include", "lr-col-exclude",
      "lr-antijoin-patterns"
    ].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.addEventListener("input", onEditorInput);
    });
    var chk = document.getElementById("lr-antijoin-enabled");
    if (chk) chk.addEventListener("change", onEditorInput);

    document.getElementById("btn-lr-new").addEventListener("click", function () {
      uiState.editingRuleId = null;
      uiState.draft = emptyRuleDraft();
      uiState.dirty = false;
      uiState.editorOpen = true;
      uiState.expandedIds = {};
      syncEditorInputs();
      updateDynamicAreas();
      var nameEl = document.getElementById("lr-name");
      if (nameEl) nameEl.focus();
    });
    document.getElementById("btn-lr-toggle-editor").addEventListener("click", function () {
      uiState.editorOpen = !uiState.editorOpen;
      renderRuleBar();
    });
    document.getElementById("btn-lr-copy").addEventListener("click", copyTsv);
    document.getElementById("btn-lr-export").addEventListener("click", downloadCsv);
    document.getElementById("btn-lr-save").addEventListener("click", function () { saveDraft(false); });
    document.getElementById("btn-lr-save-as").addEventListener("click", function () { saveDraft(true); });
    document.getElementById("btn-lr-reset").addEventListener("click", function () {
      uiState.draft = cloneRule(findRuleById(uiState.editingRuleId));
      uiState.dirty = false;
      syncEditorInputs();
      updateDynamicAreas();
      setStatus("已重置修改", false);
    });
    document.getElementById("btn-lr-delete").addEventListener("click", deleteCurrentRule);

    var resSearch = document.getElementById("label-result-search");
    resSearch.addEventListener("input", function (e) {
      uiState.resultSearch = e.target.value;
      if (uiState.lastEval) renderTable(uiState.lastEval);
    });

    document.querySelectorAll("#label-sort-switcher [data-sort]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        uiState.sortBy = btn.getAttribute("data-sort");
        document.querySelectorAll("#label-sort-switcher [data-sort]").forEach(function (b) {
          b.classList.toggle("active", b.getAttribute("data-sort") === uiState.sortBy);
        });
        if (uiState.lastEval) renderTable(uiState.lastEval);
      });
    });

    uiState.shellMounted = true;
    syncEditorInputs();
  }

  function render(state, actions) {
    uiState.lastState = state;
    uiState.lastActions = actions;
    var root = document.getElementById("label-stats-root");
    if (!root) return;
    if (!uiState.shellMounted) {
      mountShell(root);
    }
    updateDynamicAreas();
  }

  var api = {
    parsePatterns: parsePatterns,
    compilePattern: compilePattern,
    matchesTablePattern: matchesTablePattern,
    matchesAntiJoin: matchesAntiJoin,
    evaluateLabelRule: evaluateLabelRule,
    sortResultRows: sortResultRows,
    exportRowsToTsv: exportRowsToTsv,
    exportRowsToCsv: exportRowsToCsv,
    setRulesPayload: setRulesPayload,
    render: render
  };

  global.LabelStatsUI = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
