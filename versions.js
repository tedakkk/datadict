(function (global) {
  var escapeHtml = global.DataDictUtils.escapeHtml;

  var diffSelection = { from: "", to: "" };
  var diffReqSeq = 0;

  function renderDiffBody(container, diff, activeVersion, actions) {
    var s = diff.summary;
    var isViewingTarget = activeVersion === diff.to_version;
    var parts = [
      '<div class="kpi-grid">' +
        '<div class="kpi-card"><div class="kpi-label">新增表</div><div class="kpi-value" style="color:var(--new)">+' + s.added_tables + '</div></div>' +
        '<div class="kpi-card"><div class="kpi-label">移除表</div><div class="kpi-value" style="color:var(--ads)">-' + s.removed_tables + '</div></div>' +
        '<div class="kpi-card"><div class="kpi-label">已有表新增字段</div><div class="kpi-value" style="color:var(--dws)">+' + s.added_columns_on_existing + '</div></div>' +
        '<div class="kpi-card"><div class="kpi-label">已有表移除字段</div><div class="kpi-value" style="color:var(--ads)">-' + s.removed_columns_on_existing + '</div></div>' +
      '</div>'
    ];

    if (!s.added_tables && !s.removed_tables && !s.added_columns_on_existing && !s.removed_columns_on_existing) {
      parts.push('<div class="kpi-card">两个版本的表结构与字段完全一致，无新增或移除变更。</div>');
      container.innerHTML = parts.join("");
      return;
    }

    if (diff.added_tables.length) {
      parts.push(
        '<div class="diff-section">' +
          '<div class="diff-section-title"><span>新增表</span><span class="badge badge-new">+' + diff.added_tables.length + '</span></div>' +
          '<div class="table-wrap"><table class="data-table"><thead><tr>' +
            '<th>Schema.Table</th><th>分层</th><th>字段数</th><th>首次出现</th>' + (isViewingTarget ? '<th>操作</th>' : '') +
          '</tr></thead><tbody>' +
          diff.added_tables.map(function (t) {
            return (
              '<tr' + (isViewingTarget ? (' data-open-table="' + escapeHtml(t.id) + '" style="cursor:pointer"') : '') + '>' +
                '<td class="mono"><strong>' + escapeHtml(t.id) + '</strong></td>' +
                '<td><span class="badge badge-ver">' + escapeHtml(t.layer) + '</span></td>' +
                '<td class="mono">' + t.column_count + '</td>' +
                '<td><span class="badge badge-new">' + escapeHtml(t.added_in) + '</span></td>' +
                (isViewingTarget ? ('<td><button class="mini-link" data-focus-table="' + escapeHtml(t.id) + '">3D 定位</button></td>') : '') +
              '</tr>'
            );
          }).join("") +
          '</tbody></table></div>' +
        '</div>'
      );
    }

    if (diff.added_columns_on_existing.length) {
      parts.push(
        '<div class="diff-section">' +
          '<div class="diff-section-title"><span>已有表新增字段</span><span class="badge badge-mod">+' + diff.added_columns_on_existing.length + '</span></div>' +
          '<div class="table-wrap"><table class="data-table"><thead><tr>' +
            '<th>表名</th><th>新增字段</th><th>数据类型</th><th>注释</th>' +
          '</tr></thead><tbody>' +
          diff.added_columns_on_existing.map(function (c) {
            return (
              '<tr' + (isViewingTarget ? (' data-open-table="' + escapeHtml(c.table_id) + '" style="cursor:pointer"') : '') + '>' +
                '<td class="mono">' + escapeHtml(c.table_id) + '</td>' +
                '<td class="mono"><strong>' + escapeHtml(c.columns) + '</strong></td>' +
                '<td><span class="badge">' + escapeHtml(c.data_type || "—") + '</span></td>' +
                '<td>' + (c.column_comment ? escapeHtml(c.column_comment) : '<span style="color:var(--muted)">—</span>') + '</td>' +
              '</tr>'
            );
          }).join("") +
          '</tbody></table></div>' +
        '</div>'
      );
    }

    if (diff.removed_tables.length) {
      parts.push(
        '<div class="diff-section">' +
          '<div class="diff-section-title"><span>移除表</span><span class="badge badge-removed">-' + diff.removed_tables.length + '</span></div>' +
          '<div class="table-wrap"><table class="data-table"><thead><tr>' +
            '<th>Schema.Table</th><th>分层</th><th>原字段数</th>' +
          '</tr></thead><tbody>' +
          diff.removed_tables.map(function (t) {
            return (
              '<tr>' +
                '<td class="mono"><strong>' + escapeHtml(t.id) + '</strong></td>' +
                '<td><span class="badge badge-ver">' + escapeHtml(t.layer) + '</span></td>' +
                '<td class="mono">' + t.column_count + '</td>' +
              '</tr>'
            );
          }).join("") +
          '</tbody></table></div>' +
        '</div>'
      );
    }

    if (diff.removed_columns_on_existing.length) {
      parts.push(
        '<div class="diff-section">' +
          '<div class="diff-section-title"><span>已有表移除字段</span><span class="badge badge-removed">-' + diff.removed_columns_on_existing.length + '</span></div>' +
          '<div class="table-wrap"><table class="data-table"><thead><tr>' +
            '<th>表名</th><th>移除字段</th><th>原数据类型</th><th>原注释</th>' +
          '</tr></thead><tbody>' +
          diff.removed_columns_on_existing.map(function (c) {
            return (
              '<tr>' +
                '<td class="mono">' + escapeHtml(c.table_id) + '</td>' +
                '<td class="mono"><strong>' + escapeHtml(c.columns) + '</strong></td>' +
                '<td><span class="badge">' + escapeHtml(c.data_type || "—") + '</span></td>' +
                '<td>' + (c.column_comment ? escapeHtml(c.column_comment) : '<span style="color:var(--muted)">—</span>') + '</td>' +
              '</tr>'
            );
          }).join("") +
          '</tbody></table></div>' +
        '</div>'
      );
    }

    container.innerHTML = parts.join("");
    container.querySelectorAll("[data-focus-table]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        actions.focus3D(btn.getAttribute("data-focus-table"));
      });
    });
    container.querySelectorAll("[data-open-table]").forEach(function (el) {
      el.addEventListener("click", function () {
        actions.openDrawer(el.getAttribute("data-open-table"));
      });
    });
  }

  function loadAndRenderDiff(fromVer, toVer, state, actions) {
    var resultEl = document.getElementById("diff-result");
    if (!resultEl) return;
    if (fromVer === toVer) {
      resultEl.innerHTML = '<div class="kpi-card">请选择两个不同的版本进行对比。</div>';
      return;
    }
    var seq = ++diffReqSeq;
    resultEl.innerHTML = '<div class="kpi-card" style="color:var(--muted)">正在计算版本差异…</div>';
    fetch("/api/versions/diff?from=" + encodeURIComponent(fromVer) + "&to=" + encodeURIComponent(toVer))
      .then(function (r) { return r.json(); })
      .then(function (diff) {
        if (seq !== diffReqSeq) return;
        if (diff.error) {
          resultEl.innerHTML = '<div class="kpi-card">' + escapeHtml(diff.error) + '</div>';
          return;
        }
        renderDiffBody(resultEl, diff, state.data.version, actions);
      })
      .catch(function () {
        if (seq !== diffReqSeq) return;
        resultEl.innerHTML = '<div class="kpi-card">加载版本差异失败，请重试。</div>';
      });
  }

  function renderVersions(state, actions) {
    var container = document.getElementById("versions-content");
    if (!container || !state.data) return;

    var versions = state.data.versions || [];
    var activeVersion = state.data.version;

    if (!versions.length) {
      container.innerHTML =
        '<div class="kpi-card version-empty">' +
          '<h3>尚未导入历史版本快照</h3>' +
          '<p>导入文件名如 <code class="mono">Data_Dict_2026-12-10.csv</code> 的 CSV 后，系统会自动提取日期作为版本号并持久化保存在本地，用于追踪每张表和每个字段首次出现的版本及跨版本 Diff。</p>' +
          '<button id="btn-empty-upload" class="action-btn">立即导入 CSV</button>' +
        '</div>';
      var uploadBtn = document.getElementById("btn-empty-upload");
      if (uploadBtn) {
        uploadBtn.addEventListener("click", function () {
          document.getElementById("csv-upload").click();
        });
      }
      return;
    }

    var timelineHtml = versions.slice().reverse().map(function (v) {
      var isActive = v.id === activeVersion;
      var deltas = [];
      if (v.is_baseline) {
        deltas.push('<span class="badge badge-ver">基线版本</span>');
      } else {
        if (v.new_table_count > 0) deltas.push('<span class="badge badge-new">+' + v.new_table_count + ' 表</span>');
        if (v.new_column_count > 0) deltas.push('<span class="badge badge-mod">+' + v.new_column_count + ' 字段</span>');
        if (v.removed_table_count > 0) deltas.push('<span class="badge badge-removed">-' + v.removed_table_count + ' 表</span>');
        if (v.removed_column_count > 0) deltas.push('<span class="badge badge-removed">-' + v.removed_column_count + ' 字段</span>');
        if (!deltas.length) deltas.push('<span class="badge badge-ver">无结构变更</span>');
      }
      return (
        '<article class="version-card' + (isActive ? ' active' : '') + '" data-version-id="' + escapeHtml(v.id) + '">' +
          '<div class="version-card-head">' +
            '<div>' +
              '<div class="version-card-title mono">' + escapeHtml(v.label) + (isActive ? ' <span class="badge badge-new">当前</span>' : '') + '</div>' +
              '<div class="version-card-file" title="' + escapeHtml(v.filename) + '">' + escapeHtml(v.filename) + '</div>' +
            '</div>' +
            '<div class="version-card-meta mono">' + v.table_count + ' 表 · ' + v.column_count + ' 字段</div>' +
          '</div>' +
          '<div class="version-card-deltas">' + deltas.join("") + '</div>' +
          '<div class="version-card-actions">' +
            '<button class="mini-link" data-highlight-ver="' + escapeHtml(v.id) + '">3D 高亮新增</button>' +
            '<button class="mini-link mini-link-danger" data-delete-ver="' + escapeHtml(v.id) + '">删除</button>' +
          '</div>' +
        '</article>'
      );
    }).join("");

    var diffHtml = "";
    if (versions.length === 1) {
      var only = versions[0];
      diffHtml =
        '<div class="kpi-card">' +
          '<div class="chart-title"><span>版本差异对比</span></div>' +
          '<p style="color:var(--muted);line-height:1.6">当前仅 1 个版本（<span class="mono">' + escapeHtml(only.label) + '</span>，共 ' + only.table_count + ' 张表 / ' + only.column_count + ' 个字段），再导入一个新日期 CSV 即可自动对比新增/移除的表与字段。</p>' +
        '</div>';
    } else {
      var ids = versions.map(function (v) { return v.id; });
      if (ids.indexOf(diffSelection.from) === -1 || ids.indexOf(diffSelection.to) === -1 || diffSelection.from === diffSelection.to) {
        var activeIdx = ids.indexOf(activeVersion);
        if (activeIdx > 0) {
          diffSelection.from = ids[activeIdx - 1];
          diffSelection.to = ids[activeIdx];
        } else {
          diffSelection.from = ids[ids.length - 2];
          diffSelection.to = ids[ids.length - 1];
        }
      }
      var opts = function (selected) {
        return versions.map(function (v) {
          return '<option value="' + escapeHtml(v.id) + '"' + (v.id === selected ? ' selected' : '') + '>' + escapeHtml(v.label) + ' (' + escapeHtml(v.filename) + ')</option>';
        }).join("");
      };
      diffHtml =
        '<div class="diff-panel">' +
          '<div class="diff-toolbar">' +
            '<span class="chart-title" style="margin:0">版本差异对比</span>' +
            '<div class="filter-group">' +
              '<label class="diff-label">基准版本 <select id="diff-from-select">' + opts(diffSelection.from) + '</select></label>' +
              '<span style="color:var(--muted)">→</span>' +
              '<label class="diff-label">目标版本 <select id="diff-to-select">' + opts(diffSelection.to) + '</select></label>' +
            '</div>' +
          '</div>' +
          '<div id="diff-result"></div>' +
        '</div>';
    }

    container.innerHTML =
      '<div class="versions-layout">' +
        '<div class="chart-title"><span>版本时间线 (' + versions.length + ')</span><span style="font-size:12px;color:var(--muted);font-weight:400">点击卡片切换当前查看版本</span></div>' +
        '<div class="version-timeline">' + timelineHtml + '</div>' +
        diffHtml +
      '</div>';

    container.querySelectorAll("[data-version-id]").forEach(function (card) {
      card.addEventListener("click", function () {
        actions.selectVersion(card.getAttribute("data-version-id"));
      });
    });
    container.querySelectorAll("[data-highlight-ver]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        actions.highlightVersionIn3D(btn.getAttribute("data-highlight-ver"));
      });
    });
    container.querySelectorAll("[data-delete-ver]").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var vid = btn.getAttribute("data-delete-ver");
        if (window.confirm("确定删除版本快照 " + vid + " 吗？删除后将自动重算其余版本的新增归属。")) {
          actions.deleteVersion(vid);
        }
      });
    });

    var fromSel = document.getElementById("diff-from-select");
    var toSel = document.getElementById("diff-to-select");
    if (fromSel && toSel) {
      var onChangeDiff = function () {
        diffSelection.from = fromSel.value;
        diffSelection.to = toSel.value;
        loadAndRenderDiff(diffSelection.from, diffSelection.to, state, actions);
      };
      fromSel.addEventListener("change", onChangeDiff);
      toSel.addEventListener("change", onChangeDiff);
      loadAndRenderDiff(diffSelection.from, diffSelection.to, state, actions);
    }
  }

  global.VersionsUI = { renderVersions: renderVersions };
})(window);
