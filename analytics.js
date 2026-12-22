(function (global) {
  var escapeHtml = global.DataDictUtils.escapeHtml;

  function countBy(items, keyFn) {
    var map = {};
    items.forEach(function (item) {
      var k = keyFn(item) || "未知";
      map[k] = (map[k] || 0) + 1;
    });
    return Object.keys(map)
      .map(function (k) { return { label: k, value: map[k] }; })
      .sort(function (a, b) { return b.value - a.value; });
  }

  function buildBarPanel(title, hint, rows, filterKey, colorFn, onDrill, drillMode) {
    var maxVal = Math.max.apply(null, rows.map(function (r) { return r.value; }).concat([1]));
    var fullHint = rows.length > 10 ? (hint + " · 仅展示前 10 / 共 " + rows.length + " 项") : hint;
    var card = document.createElement("div");
    card.className = "chart-card";
    card.innerHTML =
      '<div class="chart-title"><span>' + escapeHtml(title) + '</span><span style="font-size:12px;color:var(--muted);font-weight:400">' + escapeHtml(fullHint) + "</span></div>" +
      rows.slice(0, 10).map(function (r) {
        var pct = Math.round((r.value / (r.max || maxVal)) * 100);
        var color = colorFn ? colorFn(r.label) : "var(--accent)";
        var valText = r.display || (r.value + "");
        var safeLabel = escapeHtml(r.label);
        return (
          '<div class="bar-row" data-key="' + escapeHtml(filterKey) + '" data-val="' + safeLabel + '">' +
            '<span class="bar-label" title="' + safeLabel + '">' + safeLabel + "</span>" +
            '<div class="bar-track"><div class="bar-fill" style="width:' + pct + "%;background:" + color + '"></div></div>' +
            '<span class="bar-val">' + escapeHtml(valText) + "</span>" +
          "</div>"
        );
      }).join("");

    if (onDrill && filterKey) {
      card.querySelectorAll(".bar-row").forEach(function (el) {
        el.addEventListener("click", function () {
          onDrill(el.getAttribute("data-key"), el.getAttribute("data-val"), drillMode);
        });
      });
    }
    return card;
  }

  function renderAnalytics(data, onDrill) {
    var s = data.stats;
    var layerColorMap = {};
    (data.layers || []).forEach(function (l) { layerColorMap[l.id] = l.color; });
    var lineageCnt = s.lineage_edge_count || 0;
    var keyCnt = s.key_edge_count || 0;
    var edgeKpi = (lineageCnt > 0 && keyCnt > 0)
      ? { label: "血缘 / 关联", value: lineageCnt + " / " + keyCnt }
      : (lineageCnt > 0
        ? { label: "血缘连线数", value: lineageCnt }
        : { label: "字段关联数", value: keyCnt });
    document.getElementById("kpi-grid").innerHTML = [
      { label: "数据表总数", value: s.table_count },
      { label: "字段总数量", value: s.column_count },
      { label: "Schema 库数", value: s.schema_count },
      edgeKpi,
      { label: "字段注释完整率", value: s.comment_coverage + "%" }
    ].map(function (k) {
      return '<div class="kpi-card"><div class="kpi-label">' + escapeHtml(k.label) + '</div><div class="kpi-value">' + escapeHtml(k.value) + "</div></div>";
    }).join("");

    var grid = document.getElementById("charts-grid");
    grid.innerHTML = "";

    var byLayer = countBy(data.tables, function (t) { return t.layer; });
    grid.appendChild(buildBarPanel("按 Layer 统计 (表数)", "点击下钻检索", byLayer, "layer", function (l) {
      return layerColorMap[l] || "var(--accent)";
    }, onDrill, "tables"));

    var byLayerCols = countBy(data.columns, function (c) { return c.layer; });
    grid.appendChild(buildBarPanel("按 Layer 统计 (字段数)", "点击下钻检索", byLayerCols, "layer", function (l) {
      return layerColorMap[l] || "var(--accent)";
    }, onDrill, "columns"));

    var bySchema = countBy(data.columns, function (c) { return c.schema; });
    grid.appendChild(buildBarPanel("按 Schema 统计 (字段数)", "点击下钻检索", bySchema, "schema", null, onDrill, "columns"));

    var byType = countBy(data.columns, function (c) { return c.data_type; });
    grid.appendChild(buildBarPanel("字段数据类型分布", "点击下钻检索", byType, "type", function () {
      return "var(--dwd)";
    }, onDrill, "columns"));

    var schemaCovMap = {};
    data.columns.forEach(function (c) {
      var item = schemaCovMap[c.schema] || (schemaCovMap[c.schema] = { total: 0, ok: 0 });
      item.total += 1;
      if (c.column_comment) item.ok += 1;
    });
    var covRows = Object.keys(schemaCovMap).map(function (sc) {
      var pct = Math.round((schemaCovMap[sc].ok * 100) / schemaCovMap[sc].total);
      return { label: sc, value: pct, max: 100, display: pct + "%" };
    }).sort(function (a, b) { return a.value - b.value; });

    grid.appendChild(buildBarPanel("各 Schema 注释完整率", "点击查看缺失表", covRows, "schema", function (sc) {
      var item = schemaCovMap[sc];
      var pct = item ? (item.ok * 100) / item.total : 100;
      return pct < 90 ? "var(--ads)" : "var(--dwd)";
    }, onDrill, "tables"));

    if ((s.added_in_versions || []).length > 1) {
      var byAddedIn = countBy(data.columns, function (c) { return c.added_in; });
      grid.appendChild(buildBarPanel("按新增版本统计 (字段数)", "点击下钻检索", byAddedIn, "addedIn", function () {
        return "var(--new)";
      }, onDrill, "columns"));
    }
  }

  global.AnalyticsUI = { renderAnalytics: renderAnalytics };
})(window);
