(function (global) {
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

  var api = {
    parsePatterns: parsePatterns,
    compilePattern: compilePattern,
    compileList: compileList,
    matchesList: matchesList,
    matchesTablePattern: matchesTablePattern,
    matchesAntiJoin: matchesAntiJoin,
    ciCompare: ciCompare,
    evaluateLabelRule: evaluateLabelRule,
    sortResultRows: sortResultRows,
    sanitizeTsvCell: sanitizeTsvCell,
    exportRowsToTsv: exportRowsToTsv,
    quoteCsvCell: quoteCsvCell,
    exportRowsToCsv: exportRowsToCsv
  };

  global.LabelStatsEngine = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
