(function (global) {
  function escapeHtml(str) {
    return String(str === null || str === undefined ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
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

  function buildLayerColorMap(layers) {
    var map = {};
    (layers || []).forEach(function (l) { map[l.id] = l.color; });
    return map;
  }

  function layerBadgeStyle(layerId, layerColorMap) {
    var hex = (layerColorMap && layerColorMap[layerId]) || "#94a3b8";
    return "color:" + hex + ";background:" + hexToRgba(hex, 0.14) + ";border-color:" + hexToRgba(hex, 0.34) + ";";
  }

  function highlightText(text, query) {
    var raw = String(text === null || text === undefined ? "" : text);
    var q = String(query || "");
    if (!q) return escapeHtml(raw);
    var escaped = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    var re = new RegExp(escaped, "gi");
    var out = "";
    var lastIdx = 0;
    var match;
    while ((match = re.exec(raw)) !== null) {
      out += escapeHtml(raw.slice(lastIdx, match.index));
      out += "<mark>" + escapeHtml(match[0]) + "</mark>";
      lastIdx = match.index + match[0].length;
      if (match[0].length === 0) break;
    }
    out += escapeHtml(raw.slice(lastIdx));
    return out;
  }

  function debounce(fn, delayMs) {
    var timer = null;
    return function () {
      var ctx = this;
      var args = arguments;
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        timer = null;
        fn.apply(ctx, args);
      }, delayMs);
    };
  }

  function fetchJson(url, options) {
    return fetch(url, options)
      .then(function (r) {
        return r.text().then(function (text) {
          var parsed = null;
          try {
            parsed = text ? JSON.parse(text) : {};
          } catch (e) {
            parsed = null;
          }
          if (!r.ok) {
            return {
              ok: false,
              status: r.status,
              data: parsed,
              error: (parsed && parsed.error) ? parsed.error : ("请求失败 (" + r.status + ")")
            };
          }
          return {
            ok: true,
            status: r.status,
            data: parsed || {},
            error: null
          };
        });
      })
      .catch(function () {
        return {
          ok: false,
          status: 0,
          data: null,
          error: "网络请求失败，请检查服务是否运行"
        };
      });
  }

  var api = {
    escapeHtml: escapeHtml,
    hexToRgba: hexToRgba,
    buildLayerColorMap: buildLayerColorMap,
    layerBadgeStyle: layerBadgeStyle,
    highlightText: highlightText,
    debounce: debounce,
    fetchJson: fetchJson
  };

  global.DataDictUtils = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
