class HiveScene3D {
  constructor(canvas, tooltipEl, onSelectTable) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.tooltipEl = tooltipEl;
    this.onSelectTable = onSelectTable;
    this.nodes = [];
    this.edges = [];
    this.layout = "layer";
    this.autoRotate = true;
    this.showParticles = true;
    this.yaw = 0.55; this.pitch = 0.36; this.zoom = 1.0;
    this.targetYaw = null; this.targetPitch = null;
    this.velYaw = 0; this.velPitch = 0;
    this.dragging = false; this.dragDist = 0; this.lastX = 0; this.lastY = 0;
    this.hoverId = null; this.selectedId = null; this.matchedIds = null; this.time = 0;
    this.layerColors = { ODS: "#38bdf8", DIM: "#a78bfa", DWD: "#2dd4bf", DWS: "#fbbf24", ADS: "#fb7185", OTHER: "#94a3b8" };
    this._bindEvents();
    this._resize();
    this._loop();
  }

  setData(tables, edges) {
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
    this.computeTargets();
  }

  setLayout(layout) { this.layout = layout; this.computeTargets(); }
  setSearchMatches(idSet) { this.matchedIds = idSet && idSet.size ? idSet : null; }
  resetCamera() { this.targetYaw = 0.55; this.targetPitch = 0.36; this.zoom = 1.0; this.selectedId = null; }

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
      var k = self.layout === "layer" ? n.layer : (self.layout === "schema" ? n.schema : n.primary_source);
      (groups[k] = groups[k] || []).push(n);
    });
    var keys = Object.keys(groups);
    if (this.layout === "layer") {
      var order = ["ADS", "DWS", "DWD", "DIM", "ODS", "OTHER"];
      var yMap = { ADS: -175, DWS: -85, DWD: 5, DIM: 95, ODS: 180, OTHER: 220 };
      keys.sort(function (a, b) { return order.indexOf(a) - order.indexOf(b); }).forEach(function (k) {
        var list = groups[k], r = list.length === 1 ? 0 : Math.min(210, 95 + list.length * 24);
        list.forEach(function (n, idx) {
          var a = (idx / Math.max(1, list.length)) * Math.PI * 2 + 0.4;
          n.tx = Math.cos(a) * r; n.tz = Math.sin(a) * r; n.ty = yMap[k] !== undefined ? yMap[k] : 0;
        });
      });
    } else {
      keys.forEach(function (k, gi) {
        var ga = (gi / Math.max(1, keys.length)) * Math.PI * 2, cx = Math.cos(ga) * 195, cz = Math.sin(ga) * 195;
        groups[k].forEach(function (n, idx, list) {
          var subA = (idx / Math.max(1, list.length)) * Math.PI * 2, sr = list.length === 1 ? 0 : 52;
          n.tx = cx + Math.cos(subA) * sr; n.tz = cz + Math.sin(subA) * sr;
          n.ty = (idx - (list.length - 1) / 2) * 44;
        });
      });
    }
  }

  _project(x, y, z, w, h) {
    var cy = Math.cos(this.yaw), sy = Math.sin(this.yaw), cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    var x1 = x * cy - z * sy, z1 = x * sy + z * cy;
    var y2 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
    var scale = (720 * this.zoom) / Math.max(140, 680 + z2);
    return { sx: w * 0.5 + x1 * scale, sy: h * 0.52 + y2 * scale, scale: scale, depth: z2 };
  }

  _relatedSet(focusId) {
    var rel = new Set([focusId]);
    this.edges.forEach(function (e) { if (e.source === focusId) rel.add(e.target); if (e.target === focusId) rel.add(e.source); });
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
        this.yaw += this.velYaw; this.pitch += this.velPitch; this.velYaw *= 0.92; this.velPitch *= 0.92;
      }
    }
    var self = this, nodeMap = {};
    this.nodes.forEach(function (n) {
      n.x += (n.tx - n.x) * 0.085; n.y += (n.ty - n.y) * 0.085; n.z += (n.tz - n.z) * 0.085;
      var p = self._project(n.x, n.y, n.z, w, h);
      n.sx = p.sx; n.sy = p.sy; n.scale = p.scale; n.depth = p.depth; nodeMap[n.id] = n;
    });
    if (this.layout === "layer") this._drawStrata(ctx, w, h, light);
    var activeId = this.hoverId || this.selectedId, rel = activeId ? this._relatedSet(activeId) : null;

    this.edges.forEach(function (e, idx) {
      var a = nodeMap[e.source], b = nodeMap[e.target];
      if (!a || !b) return;
      var isLit = !rel || (e.source === activeId || e.target === activeId);
      var mp = self._project((a.x + b.x) * 0.5, (a.y + b.y) * 0.5 - 32, (a.z + b.z) * 0.5, w, h);
      ctx.beginPath(); ctx.moveTo(a.sx, a.sy); ctx.quadraticCurveTo(mp.sx, mp.sy, b.sx, b.sy);
      ctx.strokeStyle = isLit ? (light ? "rgba(2,132,199,0.52)" : "rgba(56,189,248,0.5)") : (light ? "rgba(100,116,139,0.12)" : "rgba(148,163,184,0.09)");
      ctx.lineWidth = isLit && activeId ? 2.1 : 1.15; ctx.stroke();
      if (self.showParticles && isLit) {
        var t = (self.time * 0.48 + idx * 0.23) % 1, it = 1 - t;
        ctx.beginPath();
        ctx.arc(it * it * a.sx + 2 * it * t * mp.sx + t * t * b.sx, it * it * a.sy + 2 * it * t * mp.sy + t * t * b.sy, 2.5, 0, Math.PI * 2);
        ctx.fillStyle = self.layerColors[b.layer] || "#38bdf8"; ctx.fill();
      }
    });

    this.nodes.slice().sort(function (a, b) { return b.depth - a.depth; }).forEach(function (n) {
      var color = self.layerColors[n.layer] || "#94a3b8", matched = !self.matchedIds || self.matchedIds.has(n.id), inRel = !rel || rel.has(n.id);
      var r = Math.max(5, n.radius * n.scale);
      ctx.save();
      ctx.globalAlpha = (!matched || !inRel) ? 0.22 : Math.max(0.42, Math.min(1, 0.95 - n.depth / 750));
      if ((self.matchedIds && matched) || n.id === activeId) {
        ctx.beginPath(); ctx.arc(n.sx, n.sy, r + 5 + Math.sin(self.time * 4) * 2.5, 0, Math.PI * 2);
        ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke();
      }
      var grad = ctx.createRadialGradient(n.sx - r * 0.3, n.sy - r * 0.3, r * 0.1, n.sx, n.sy, r);
      grad.addColorStop(0, "#ffffff"); grad.addColorStop(0.35, color); grad.addColorStop(1, light ? "#1e293b" : "#090f1e");
      ctx.beginPath(); ctx.arc(n.sx, n.sy, r, 0, Math.PI * 2); ctx.fillStyle = grad; ctx.fill();
      ctx.font = "500 12px -apple-system, BlinkMacSystemFont, sans-serif"; ctx.textAlign = "center";
      ctx.fillStyle = light ? "#0f172a" : "#e2e8f0"; ctx.fillText(n.table, n.sx, n.sy + r + 14);
      ctx.restore();
    });
  }

  _drawStrata(ctx, w, h, light) {
    var self = this;
    [-175, -85, 5, 95, 180].forEach(function (y) {
      ctx.beginPath();
      for (var i = 0; i <= 36; i++) {
        var a = (i / 36) * Math.PI * 2, p = self._project(Math.cos(a) * 225, y, Math.sin(a) * 225, w, h);
        if (i === 0) ctx.moveTo(p.sx, p.sy); else ctx.lineTo(p.sx, p.sy);
      }
      ctx.strokeStyle = light ? "rgba(15,23,42,0.07)" : "rgba(148,163,184,0.1)"; ctx.lineWidth = 1; ctx.stroke();
    });
  }

  _pickNode(cx, cy) {
    var rect = this.canvas.getBoundingClientRect(), x = cx - rect.left, y = cy - rect.top, hit = null;
    for (var i = this.nodes.length - 1; i >= 0; i--) {
      var n = this.nodes[i], r = Math.max(10, n.radius * n.scale + 5);
      if (Math.hypot(x - n.sx, y - n.sy) <= r && (!hit || n.depth < hit.depth)) hit = n;
    }
    return hit;
  }

  _bindEvents() {
    var self = this;
    window.addEventListener("resize", function () { self._resize(); });
    this.canvas.addEventListener("mousedown", function (e) {
      self.dragging = true; self.dragDist = 0; self.targetYaw = null; self.lastX = e.clientX; self.lastY = e.clientY;
    });
    window.addEventListener("mousemove", function (e) {
      if (self.dragging) {
        var dx = e.clientX - self.lastX, dy = e.clientY - self.lastY;
        self.dragDist += Math.hypot(dx, dy); self.yaw += dx * 0.0065;
        self.pitch = Math.max(-1.05, Math.min(1.05, self.pitch + dy * 0.0055));
        self.velYaw = dx * 0.004; self.velPitch = dy * 0.003; self.lastX = e.clientX; self.lastY = e.clientY;
        self.tooltipEl.classList.add("hidden"); return;
      }
      var hit = self._pickNode(e.clientX, e.clientY);
      self.hoverId = hit ? hit.id : null; self.canvas.style.cursor = hit ? "pointer" : "grab";
      if (hit) {
        self.tooltipEl.innerHTML = "<strong>" + hit.schema + "." + hit.table + "</strong><br/>分层: " + hit.layer + " · 字段: " + hit.column_count + "<br/>来源: " + hit.primary_source;
        self.tooltipEl.style.left = (e.clientX + 14) + "px"; self.tooltipEl.style.top = (e.clientY + 14) + "px";
        self.tooltipEl.classList.remove("hidden");
      } else self.tooltipEl.classList.add("hidden");
    });
    window.addEventListener("mouseup", function (e) {
      if (self.dragging && self.dragDist < 5) {
        var hit = self._pickNode(e.clientX, e.clientY);
        if (hit && self.onSelectTable) { self.selectedId = hit.id; self.onSelectTable(hit.id); }
      }
      self.dragging = false;
    });
    this.canvas.addEventListener("wheel", function (e) {
      e.preventDefault(); self.zoom = Math.max(0.55, Math.min(2.1, self.zoom - e.deltaY * 0.001));
    }, { passive: false });
  }

  _resize() {
    var dpr = window.devicePixelRatio || 1, w = this.canvas.clientWidth || window.innerWidth, h = this.canvas.clientHeight || (window.innerHeight - 60);
    this.canvas.width = Math.floor(w * dpr); this.canvas.height = Math.floor(h * dpr);
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  _loop() { var self = this; this._drawFrame(); requestAnimationFrame(function () { self._loop(); }); }
}
