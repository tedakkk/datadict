class HiveScene3D {
  constructor(canvas, tooltipEl, onSelectTable) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tooltipEl = tooltipEl;
    this.onSelectTable = onSelectTable;
    this.nodes = [];
    this.edges = [];
    this.layers = [];
    this.activeStrata = [];
    this.edgeMode = "all";
    this.hasSource = true;
    this.highlightVersion = "";
    this.layout = "layer";
    this.autoRotate = true;
    this.showParticles = true;
    this.yaw = 0.55; this.pitch = 0.36; this.zoom = 1.0;
    this.targetYaw = null; this.targetPitch = null;
    this.velYaw = 0; this.velPitch = 0;
    this.dragging = false; this.dragDist = 0; this.lastX = 0; this.lastY = 0;
    this.pinching = false; this.wasPinching = false; this.pinchDist = 0; this._lastTouchTime = 0;
    this.hoverId = null; this.selectedId = null; this.matchedIds = null; this.time = 0;
    this.isActive = true; this._rafId = null;
    this.layerColors = { ODS: "#38bdf8", DIM: "#a78bfa", DWD: "#2dd4bf", DWS: "#fbbf24", ADS: "#fb7185", OTHER: "#94a3b8" };
    this._bindEvents();
    this._resize();
    this._loop();
  }

  setData(tables, edges, layers, meta) {
    var prev = {};
    this.nodes.forEach(function (n) { prev[n.id] = n; });
    this.nodes = tables.map(function (t) {
      var old = prev[t.id];
      return Object.assign({}, t, {
        x: old ? old.x : (Math.random() - 0.5) * 260, y: old ? old.y : (Math.random() - 0.5) * 200, z: old ? old.z : (Math.random() - 0.5) * 260,
        tx: 0, ty: 0, tz: 0, sx: 0, sy: 0, depth: 0, scale: 1,
        radius: Math.max(9, Math.min(20, 7 + t.column_count * 1.15))
      });
    });
    this.edges = edges || [];
    this.layers = layers || [];
    var colorMap = { OTHER: "#94a3b8" };
    this.layers.forEach(function (l) { colorMap[l.id] = l.color || "#94a3b8"; });
    this.layerColors = colorMap;
    this.hasSource = meta && meta.has_source !== undefined ? meta.has_source : true;
    this.edgeMode = (meta && meta.default_edge_mode) || "all";
    this.computeTargets();
  }

  setLayout(layout) { this.layout = layout; this.computeTargets(); }
  setEdgeMode(mode) { this.edgeMode = mode || "all"; }
  setHighlightVersion(ver) { this.highlightVersion = ver || ""; }
  setSearchMatches(idSet) { this.matchedIds = idSet && idSet.size ? idSet : null; }
  setActive(active) {
    this.isActive = Boolean(active);
    if (this.isActive && !document.hidden) {
      this._resize();
      if (this._rafId === null) this._loop();
    } else if (!this.isActive && this._rafId !== null) {
      cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
  }
  resetCamera() { this.targetYaw = 0.55; this.targetPitch = 0.36; this.zoom = 1.0; this.selectedId = null; }

  _visibleEdges() {
    var mode = this.edgeMode;
    if (mode === "lineage") {
      return this.edges.filter(function (e) { return !e.kind || e.kind === "lineage"; });
    }
    if (mode === "key") {
      return this.edges.filter(function (e) { return e.kind === "key"; });
    }
    var lineagePairs = {};
    var out = [];
    this.edges.forEach(function (e) {
      if (!e.kind || e.kind === "lineage") {
        var pk = e.source < e.target ? (e.source + "\0" + e.target) : (e.target + "\0" + e.source);
        lineagePairs[pk] = true;
        out.push(e);
      }
    });
    this.edges.forEach(function (e) {
      if (e.kind === "key") {
        var pk = e.source < e.target ? (e.source + "\0" + e.target) : (e.target + "\0" + e.source);
        if (!lineagePairs[pk]) out.push(e);
      }
    });
    return out;
  }

  focusTable(id) {
    this.selectedId = id;
    var node = this.nodes.find(function (n) { return n.id === id; });
    if (node) {
      this.targetYaw = Math.atan2(-node.tx, node.tz);
      this.targetPitch = Math.max(-0.55, Math.min(0.65, -node.ty / 340 + 0.2));
      this.autoRotate = false;
    }
  }

  computeTargets() {
    var self = this, groups = {};
    this.nodes.forEach(function (n) {
      var k = self.layout === "layer"
        ? n.layer
        : (self.layout === "schema" ? n.schema : (self.layout === "prefix" ? (n.prefix || "(无前缀)") : n.primary_source));
      (groups[k] = groups[k] || []).push(n);
    });
    var keys = Object.keys(groups);
    this.activeStrata = [];
    if (this.layout === "layer") {
      var layerMetaMap = {};
      var order = [];
      this.layers.forEach(function (l) {
        layerMetaMap[l.id] = l;
        order.push(l.id);
      });
      keys.forEach(function (k) {
        if (order.indexOf(k) === -1) order.push(k);
      });
      var orderedKeys = order.filter(function (k) { return Boolean(groups[k]); });
      var count = orderedKeys.length;
      var span = count <= 1 ? 0 : Math.min(200, (count - 1) * 48);
      orderedKeys.forEach(function (k, li) {
        var list = groups[k];
        var y = count <= 1 ? 0 : (-span + (2 * span * li) / (count - 1));
        var r = list.length === 1 ? 0 : Math.min(210, 95 + list.length * 24);
        if (list.length <= 10) {
          list.forEach(function (n, idx) {
            var a = (idx / Math.max(1, list.length)) * Math.PI * 2 + 0.4;
            n.tx = Math.cos(a) * r; n.tz = Math.sin(a) * r; n.ty = y;
          });
        } else {
          var innerCount = Math.ceil(list.length * 0.4);
          var outerCount = list.length - innerCount;
          var rOuter = Math.min(230, 125 + Math.sqrt(list.length) * 20);
          var rInner = rOuter * 0.58;
          list.forEach(function (n, idx) {
            if (idx < innerCount) {
              var ia = (idx / Math.max(1, innerCount)) * Math.PI * 2 + 0.25;
              n.tx = Math.cos(ia) * rInner; n.tz = Math.sin(ia) * rInner; n.ty = y;
            } else {
              var oi = idx - innerCount;
              var oa = (oi / Math.max(1, outerCount)) * Math.PI * 2 + 0.7;
              n.tx = Math.cos(oa) * rOuter; n.tz = Math.sin(oa) * rOuter; n.ty = y;
            }
          });
          r = rOuter;
        }
        var meta = layerMetaMap[k];
        self.activeStrata.push({
          id: k,
          label: meta ? meta.label : k,
          color: meta ? meta.color : (self.layerColors[k] || "#94a3b8"),
          y: y,
          radius: Math.max(120, r + 18)
        });
      });
    } else {
      keys.forEach(function (k, gi) {
        var ga = (gi / Math.max(1, keys.length)) * Math.PI * 2, cx = Math.cos(ga) * 195, cz = Math.sin(ga) * 195;
        var list = groups[k];
        var maxHalfY = 170;
        var stepY = list.length <= 1 ? 0 : Math.min(38, (2 * maxHalfY) / (list.length - 1));
        var sr = list.length === 1 ? 0 : Math.min(88, 42 + Math.sqrt(list.length) * 9);
        list.forEach(function (n, idx) {
          var subA = (idx / Math.max(1, list.length)) * Math.PI * 2;
          n.tx = cx + Math.cos(subA) * sr; n.tz = cz + Math.sin(subA) * sr;
          n.ty = (idx - (list.length - 1) / 2) * stepY;
        });
      });
    }
  }

  _projectCamera(x1, y, z1, w, h) {
    var cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    var y2 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
    var fit = Math.min(1, w / 560);
    var scale = (720 * this.zoom * fit) / Math.max(140, 680 + z2);
    return { sx: w * 0.5 + x1 * scale, sy: h * 0.52 + y2 * scale, scale: scale, depth: z2 };
  }

  _project(x, y, z, w, h) {
    var cy = Math.cos(this.yaw), sy = Math.sin(this.yaw);
    var x1 = x * cy - z * sy, z1 = x * sy + z * cy;
    return this._projectCamera(x1, y, z1, w, h);
  }

  _relatedSet(focusId, visibleEdges) {
    var rel = new Set([focusId]);
    (visibleEdges || this._visibleEdges()).forEach(function (e) {
      if (e.source === focusId) rel.add(e.target);
      if (e.target === focusId) rel.add(e.source);
    });
    return rel;
  }

  _drawFrame() {
    var w = this.canvas.clientWidth, h = this.canvas.clientHeight;
    if (!w || !h) return;
    var ctx = this.ctx, light = document.documentElement.getAttribute("data-theme") === "light";
    ctx.clearRect(0, 0, w, h);
    this.time += 0.018;
    if (!this.dragging) {
      if (this.targetYaw !== null) {
        this.yaw += (this.targetYaw - this.yaw) * 0.09; this.pitch += (this.targetPitch - this.pitch) * 0.09;
        if (Math.abs(this.targetYaw - this.yaw) < 0.004) this.targetYaw = null;
      } else if (this.autoRotate) {
        this.yaw += 0.0028;
      } else {
        this.yaw += this.velYaw;
        this.pitch = Math.max(-1.05, Math.min(1.05, this.pitch + this.velPitch));
        this.velYaw *= 0.92; this.velPitch *= 0.92;
      }
    }
    var self = this, nodeMap = {};
    this.nodes.forEach(function (n) {
      n.x += (n.tx - n.x) * 0.085; n.y += (n.ty - n.y) * 0.085; n.z += (n.tz - n.z) * 0.085;
      var p = self._project(n.x, n.y, n.z, w, h);
      n.sx = p.sx; n.sy = p.sy; n.scale = p.scale; n.depth = p.depth; nodeMap[n.id] = n;
    });
    if (this.layout === "layer") this._drawStrata(ctx, w, h, light);
    var visibleEdges = this._visibleEdges();
    var activeId = this.hoverId || this.selectedId, rel = activeId ? this._relatedSet(activeId, visibleEdges) : null;
    var keyLabelsToDraw = [];

    visibleEdges.forEach(function (e, idx) {
      var a = nodeMap[e.source], b = nodeMap[e.target];
      if (!a || !b) return;
      var isLit = !rel || (e.source === activeId || e.target === activeId);
      var isKey = e.kind === "key";
      var mp = self._project((a.x + b.x) * 0.5, (a.y + b.y) * 0.5 - (isKey ? 18 : 32), (a.z + b.z) * 0.5, w, h);
      ctx.save();
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.quadraticCurveTo(mp.sx, mp.sy, b.sx, b.sy);
      if (isKey) {
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = isLit
          ? (light ? "rgba(13,148,136,0.52)" : "rgba(45,212,191,0.52)")
          : (light ? "rgba(100,116,139,0.12)" : "rgba(148,163,184,0.09)");
      } else {
        ctx.strokeStyle = isLit
          ? (light ? "rgba(2,132,199,0.52)" : "rgba(56,189,248,0.5)")
          : (light ? "rgba(100,116,139,0.12)" : "rgba(148,163,184,0.09)");
      }
      ctx.lineWidth = isLit && activeId ? 2.1 : 1.15;
      ctx.stroke();
      ctx.restore();
      if (self.showParticles && isLit) {
        if (isKey) {
          var pulse = 0.45 + 0.55 * Math.abs(Math.sin(self.time * 1.6 + idx * 0.7));
          var qx = 0.25 * a.sx + 0.5 * mp.sx + 0.25 * b.sx;
          var qy = 0.25 * a.sy + 0.5 * mp.sy + 0.25 * b.sy;
          ctx.save();
          ctx.globalAlpha = 0.35 + pulse * 0.55;
          ctx.beginPath();
          ctx.arc(qx, qy, 1.8 + pulse * 1.4, 0, Math.PI * 2);
          ctx.fillStyle = light ? "#0d9488" : "#2dd4bf";
          ctx.fill();
          ctx.restore();
        } else {
          var t = (self.time * 0.48 + idx * 0.23) % 1, it = 1 - t;
          ctx.beginPath();
          ctx.arc(it * it * a.sx + 2 * it * t * mp.sx + t * t * b.sx, it * it * a.sy + 2 * it * t * mp.sy + t * t * b.sy, 2.5, 0, Math.PI * 2);
          ctx.fillStyle = self.layerColors[b.layer] || "#38bdf8"; ctx.fill();
        }
      }
      if (isKey && activeId && isLit && e.keys && e.keys.length) {
        var extra = e.keys.length > 2 ? (" +" + (e.keys.length - 2)) : "";
        keyLabelsToDraw.push({
          text: e.keys.slice(0, 2).join(", ") + extra,
          x: 0.25 * a.sx + 0.5 * mp.sx + 0.25 * b.sx,
          y: 0.25 * a.sy + 0.5 * mp.sy + 0.25 * b.sy
        });
      }
    });

    this.nodes.slice().sort(function (a, b) { return b.depth - a.depth; }).forEach(function (n) {
      var color = self.layerColors[n.layer] || "#94a3b8", matched = !self.matchedIds || self.matchedIds.has(n.id), inRel = !rel || rel.has(n.id);
      var hv = self.highlightVersion;
      var isNewTbl = hv && n.added_in === hv;
      var hasNewCols = hv && !isNewTbl && Array.isArray(n.added_in_columns) && n.added_in_columns.indexOf(hv) !== -1;
      var verMatch = !hv || isNewTbl || hasNewCols;
      var r = Math.max(5, n.radius * n.scale);
      ctx.save();
      ctx.globalAlpha = (!matched || !inRel || !verMatch) ? 0.2 : Math.max(0.42, Math.min(1, 0.95 - n.depth / 750));
      if (isNewTbl) {
        ctx.beginPath(); ctx.arc(n.sx, n.sy, r + 6 + Math.sin(self.time * 4.5) * 2.5, 0, Math.PI * 2);
        ctx.strokeStyle = "#34d399"; ctx.lineWidth = 2.2; ctx.stroke();
      } else if (hasNewCols) {
        ctx.beginPath(); ctx.arc(n.sx, n.sy, r + 6 + Math.sin(self.time * 4.5) * 2.5, 0, Math.PI * 2);
        ctx.strokeStyle = "#fbbf24"; ctx.lineWidth = 2.0; ctx.stroke();
      } else if ((self.matchedIds && matched) || n.id === activeId) {
        ctx.beginPath(); ctx.arc(n.sx, n.sy, r + 5 + Math.sin(self.time * 4) * 2.5, 0, Math.PI * 2);
        ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke();
      }
      var grad = ctx.createRadialGradient(n.sx - r * 0.3, n.sy - r * 0.3, r * 0.1, n.sx, n.sy, r);
      grad.addColorStop(0, "#ffffff"); grad.addColorStop(0.35, color); grad.addColorStop(1, light ? "#1e293b" : "#090f1e");
      ctx.beginPath(); ctx.arc(n.sx, n.sy, r, 0, Math.PI * 2); ctx.fillStyle = grad; ctx.fill();
      if (isNewTbl || hasNewCols) {
        var tag = isNewTbl ? "NEW" : "+列";
        var tagColor = isNewTbl ? "#34d399" : "#fbbf24";
        ctx.font = "700 9px ui-monospace, SFMono-Regular, Menlo, monospace";
        var tw = ctx.measureText(tag).width + 8;
        var tx = n.sx + r * 0.65, ty = n.sy - r * 0.75;
        ctx.fillStyle = light ? "#0f172a" : "#06101d";
        ctx.beginPath();
        ctx.rect(tx - tw / 2, ty - 7, tw, 13);
        ctx.fill();
        ctx.strokeStyle = tagColor;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = tagColor;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(tag, tx, ty - 0.5);
        ctx.textBaseline = "alphabetic";
      }
      ctx.font = "500 12px -apple-system, BlinkMacSystemFont, sans-serif"; ctx.textAlign = "center";
      ctx.fillStyle = light ? "#0f172a" : "#e2e8f0"; ctx.fillText(n.table, n.sx, n.sy + r + 14);
      ctx.restore();
    });

    if (keyLabelsToDraw.length) {
      ctx.save();
      ctx.font = "500 10px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      keyLabelsToDraw.forEach(function (item) {
        var tw = ctx.measureText(item.text).width;
        var pw = tw + 10, ph = 16;
        ctx.fillStyle = light ? "rgba(255,255,255,0.9)" : "rgba(15,23,42,0.88)";
        ctx.strokeStyle = light ? "rgba(13,148,136,0.45)" : "rgba(45,212,191,0.45)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.rect(item.x - pw / 2, item.y - ph / 2, pw, ph);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = light ? "#0f766e" : "#5eead4";
        ctx.fillText(item.text, item.x, item.y);
      });
      ctx.restore();
    }
  }

  _drawStrata(ctx, w, h, light) {
    var self = this;
    var cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    this.activeStrata.forEach(function (s) {
      ctx.beginPath();
      for (var i = 0; i <= 48; i++) {
        var a = (i / 48) * Math.PI * 2, p = self._projectCamera(Math.cos(a) * s.radius, s.y, Math.sin(a) * s.radius, w, h);
        if (i === 0) ctx.moveTo(p.sx, p.sy); else ctx.lineTo(p.sx, p.sy);
      }
      ctx.strokeStyle = light ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.12)";
      ctx.lineWidth = 1;
      ctx.stroke();

      var sinT = Math.max(-0.95, Math.min(0.95, -(s.radius * cp) / Math.max(140, 680 + s.y * sp)));
      var cosT = Math.sqrt(1 - sinT * sinT);
      var rightPt = self._projectCamera(s.radius * cosT, s.y, s.radius * sinT, w, h);
      ctx.save();
      ctx.font = "600 11px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillStyle = s.color || (light ? "#475569" : "#94a3b8");
      ctx.globalAlpha = light ? 0.85 : 0.78;
      ctx.fillText(s.label, rightPt.sx + 8, rightPt.sy);
      ctx.restore();
    });
  }

  _pickNode(cx, cy, isTouch) {
    var rect = this.canvas.getBoundingClientRect(), x = cx - rect.left, y = cy - rect.top, hit = null;
    for (var i = this.nodes.length - 1; i >= 0; i--) {
      var n = this.nodes[i], r = Math.max(10, n.radius * n.scale + 5);
      if (Math.hypot(x - n.sx, y - n.sy) <= r && (!hit || n.depth < hit.depth)) hit = n;
    }
    if (!hit && isTouch) {
      var bestDist = Infinity;
      for (var j = this.nodes.length - 1; j >= 0; j--) {
        var tn = this.nodes[j], tr = Math.max(24, tn.radius * tn.scale + 12);
        var d = Math.hypot(x - tn.sx, y - tn.sy);
        if (d <= tr && (d < bestDist || (d === bestDist && hit && tn.depth < hit.depth))) {
          hit = tn;
          bestDist = d;
        }
      }
    }
    return hit;
  }

  _touchDistance(t0, t1) {
    return Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
  }

  _applyDrag(dx, dy) {
    this.dragDist += Math.hypot(dx, dy);
    this.yaw += dx * 0.0065;
    this.pitch = Math.max(-1.05, Math.min(1.05, this.pitch + dy * 0.0055));
    this.velYaw = dx * 0.004;
    this.velPitch = dy * 0.003;
    this.tooltipEl.classList.add("hidden");
  }

  _bindEvents() {
    var self = this;
    window.addEventListener("resize", function () { self._resize(); });
    window.addEventListener("orientationchange", function () {
      setTimeout(function () { self._resize(); }, 100);
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        if (self._rafId !== null) {
          cancelAnimationFrame(self._rafId);
          self._rafId = null;
        }
      } else if (self.isActive && self._rafId === null) {
        self._resize();
        self._loop();
      }
    });
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(function () { self._resize(); }).observe(this.canvas);
    }

    this.canvas.addEventListener("mousedown", function (e) {
      if (Date.now() - self._lastTouchTime < 700) return;
      self.dragging = true; self.dragDist = 0; self.targetYaw = null;
      self.velYaw = 0; self.velPitch = 0;
      self.lastX = e.clientX; self.lastY = e.clientY;
    });
    window.addEventListener("mousemove", function (e) {
      if (Date.now() - self._lastTouchTime < 700) return;
      if (self.dragging) {
        self._applyDrag(e.clientX - self.lastX, e.clientY - self.lastY);
        self.lastX = e.clientX; self.lastY = e.clientY;
        return;
      }
      var hit = self._pickNode(e.clientX, e.clientY);
      self.hoverId = hit ? hit.id : null; self.canvas.style.cursor = hit ? "pointer" : "grab";
      if (hit) {
        var esc = window.DataDictUtils.escapeHtml;
        var detailLine = (self.hasSource && hit.primary_source !== "Unknown")
          ? ("来源: " + esc(hit.primary_source))
          : ("关联表: " + Math.max(0, self._relatedSet(hit.id).size - 1));
        var verLine = hit.added_in
          ? ("<br/>新增版本: " + esc(hit.added_in) + (hit.new_columns_in_version > 0 ? (" · 本版 +" + hit.new_columns_in_version + " 列") : ""))
          : "";
        self.tooltipEl.innerHTML = "<strong>" + esc(hit.schema) + "." + esc(hit.table) + "</strong><br/>分层: " + esc(hit.layer) + " · 字段: " + hit.column_count + "<br/>" + detailLine + verLine;
        self.tooltipEl.classList.remove("hidden");
        var margin = 12;
        var tw = self.tooltipEl.offsetWidth || 200;
        var th = self.tooltipEl.offsetHeight || 80;
        var left = Math.min(Math.max(margin, e.clientX + 14), Math.max(margin, window.innerWidth - tw - margin));
        var top = Math.min(Math.max(margin, e.clientY + 14), Math.max(margin, window.innerHeight - th - margin));
        self.tooltipEl.style.left = left + "px";
        self.tooltipEl.style.top = top + "px";
      } else self.tooltipEl.classList.add("hidden");
    });
    window.addEventListener("mouseup", function (e) {
      if (Date.now() - self._lastTouchTime < 700) return;
      if (self.dragging && self.dragDist < 5) {
        self.velYaw = 0; self.velPitch = 0;
        var hit = self._pickNode(e.clientX, e.clientY);
        if (hit && self.onSelectTable) { self.selectedId = hit.id; self.onSelectTable(hit.id); }
      }
      self.dragging = false;
    });
    this.canvas.addEventListener("wheel", function (e) {
      e.preventDefault(); self.zoom = Math.max(0.4, Math.min(2.4, self.zoom - e.deltaY * 0.001));
    }, { passive: false });

    var preventGesture = function (e) { e.preventDefault(); };
    this.canvas.addEventListener("gesturestart", preventGesture, { passive: false });
    this.canvas.addEventListener("gesturechange", preventGesture, { passive: false });

    this.canvas.addEventListener("touchstart", function (e) {
      self._lastTouchTime = Date.now();
      e.preventDefault();
      if (document.activeElement && document.activeElement !== document.body && typeof document.activeElement.blur === "function") {
        document.activeElement.blur();
      }
      self.hoverId = null;
      self.tooltipEl.classList.add("hidden");
      if (e.touches.length >= 2) {
        self.pinching = true;
        self.wasPinching = true;
        self.dragging = true;
        self.targetYaw = null;
        self.velYaw = 0;
        self.velPitch = 0;
        self.pinchDist = self._touchDistance(e.touches[0], e.touches[1]);
      } else if (e.touches.length === 1) {
        var t = e.touches[0];
        self.dragging = true;
        self.pinching = false;
        self.wasPinching = false;
        self.pinchDist = 0;
        self.dragDist = 0;
        self.targetYaw = null;
        self.velYaw = 0;
        self.velPitch = 0;
        self.lastX = t.clientX;
        self.lastY = t.clientY;
      }
    }, { passive: false });

    this.canvas.addEventListener("touchmove", function (e) {
      self._lastTouchTime = Date.now();
      if (!self.dragging && e.touches.length < 2) return;
      e.preventDefault();
      if (e.touches.length >= 2) {
        var dist = self._touchDistance(e.touches[0], e.touches[1]);
        if (!self.pinching || self.pinchDist <= 0) {
          self.pinching = true;
          self.wasPinching = true;
          self.dragging = true;
          self.targetYaw = null;
          self.velYaw = 0;
          self.velPitch = 0;
          self.pinchDist = dist;
        } else if (dist > 0) {
          self.zoom = Math.max(0.4, Math.min(2.4, self.zoom * (dist / self.pinchDist)));
          self.pinchDist = dist;
        }
        self.tooltipEl.classList.add("hidden");
        return;
      }
      if (e.touches.length === 1 && self.dragging && !self.pinching) {
        var t = e.touches[0];
        self._applyDrag(t.clientX - self.lastX, t.clientY - self.lastY);
        self.lastX = t.clientX;
        self.lastY = t.clientY;
      }
    }, { passive: false });

    this.canvas.addEventListener("touchend", function (e) {
      self._lastTouchTime = Date.now();
      if (e.touches.length >= 2) {
        self.pinchDist = self._touchDistance(e.touches[0], e.touches[1]);
        return;
      }
      if (e.touches.length === 1) {
        self.pinching = false;
        self.pinchDist = 0;
        self.velYaw = 0;
        self.velPitch = 0;
        self.lastX = e.touches[0].clientX;
        self.lastY = e.touches[0].clientY;
        return;
      }
      if (!self.wasPinching && self.dragging && self.dragDist < 12 && e.changedTouches && e.changedTouches.length) {
        self.velYaw = 0;
        self.velPitch = 0;
        var ct = e.changedTouches[0];
        var hit = self._pickNode(ct.clientX, ct.clientY, true);
        if (hit && self.onSelectTable) {
          self.selectedId = hit.id;
          self.onSelectTable(hit.id);
        }
      }
      self.dragging = false;
      self.pinching = false;
      self.wasPinching = false;
      self.pinchDist = 0;
      self.hoverId = null;
    });

    this.canvas.addEventListener("touchcancel", function () {
      self._lastTouchTime = Date.now();
      self.dragging = false;
      self.pinching = false;
      self.wasPinching = false;
      self.pinchDist = 0;
      self.velYaw = 0;
      self.velPitch = 0;
      self.hoverId = null;
    });
  }

  _resize() {
    var dpr = window.devicePixelRatio || 1, w = this.canvas.clientWidth || window.innerWidth, h = this.canvas.clientHeight || (window.innerHeight - 60);
    this.canvas.width = Math.floor(w * dpr); this.canvas.height = Math.floor(h * dpr);
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  _loop() {
    if (!this.isActive || (typeof document !== "undefined" && document.hidden)) {
      this._rafId = null;
      return;
    }
    var self = this;
    this._drawFrame();
    this._rafId = requestAnimationFrame(function () { self._loop(); });
  }
}
