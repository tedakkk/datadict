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
    this.activeClusters = [];
    this.sceneRadius = 220;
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
    var nCount = tables.length;
    var densityScale = nCount <= 20 ? 1 : Math.max(0.62, 1 - (nCount - 20) * 0.008);
    this.nodes = tables.map(function (t) {
      var old = prev[t.id];
      var rawR = 7 + Math.log2(1 + Math.max(0, t.column_count)) * 2.4;
      return Object.assign({}, t, {
        x: old ? old.x : (Math.random() - 0.5) * 260, y: old ? old.y : (Math.random() - 0.5) * 200, z: old ? old.z : (Math.random() - 0.5) * 260,
        tx: 0, ty: 0, tz: 0, sx: 0, sy: 0, depth: 0, scale: 1,
        radius: Math.max(6, Math.min(18, rawR)) * densityScale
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

  _camDist() {
    return Math.max(680, (this.sceneRadius || 220) * 2.55);
  }

  _placeFibonacciSphere(list, cx, cy, cz, radius) {
    var n = list.length;
    var goldenAngle = Math.PI * (3 - Math.sqrt(5));
    for (var i = 0; i < n; i++) {
      var yNorm = n === 1 ? 0 : 1 - (2 * (i + 0.5)) / n;
      var ringR = Math.sqrt(Math.max(0, 1 - yNorm * yNorm));
      var theta = goldenAngle * i;
      list[i].tx = cx + Math.cos(theta) * ringR * radius;
      list[i].ty = cy + yNorm * radius;
      list[i].tz = cz + Math.sin(theta) * ringR * radius;
    }
  }

  _placeConcentricRings(list, y) {
    var n = list.length;
    if (n === 0) return 0;
    if (n === 1) {
      list[0].tx = 0; list[0].ty = y; list[0].tz = 0;
      return 0;
    }
    if (n <= 10) {
      var r = Math.max(95, (n * 74) / (Math.PI * 2));
      for (var i = 0; i < n; i++) {
        var a = (i / n) * Math.PI * 2 + 0.4;
        list[i].tx = Math.cos(a) * r;
        list[i].ty = y;
        list[i].tz = Math.sin(a) * r;
      }
      return r;
    }
    var caps = [];
    var totalCap = 0;
    while (totalCap < n) {
      var cap = 8 + caps.length * 7;
      caps.push(cap);
      totalCap += cap;
    }
    var counts = caps.map(function (c) {
      return Math.max(1, Math.floor((n * c) / totalCap));
    });
    var assigned = counts.reduce(function (acc, c) { return acc + c; }, 0);
    var ri = counts.length - 1;
    while (assigned < n) {
      counts[ri] += 1;
      assigned += 1;
      ri = ri === 0 ? counts.length - 1 : ri - 1;
    }
    ri = 0;
    while (assigned > n) {
      if (counts[ri] > 1) {
        counts[ri] -= 1;
        assigned -= 1;
      }
      ri = (ri + 1) % counts.length;
    }
    var cursor = 0;
    var prevR = 0;
    for (var rIdx = 0; rIdx < counts.length; rIdx++) {
      var cnt = counts[rIdx];
      var ringR = Math.max(rIdx === 0 ? 96 : prevR + 82, (cnt * 72) / (Math.PI * 2));
      var phase = 0.25 + rIdx * 0.45;
      for (var j = 0; j < cnt; j++) {
        var ang = (j / cnt) * Math.PI * 2 + phase;
        var dy = cnt > 10 ? ((j % 2) - 0.5) * 16 : 0;
        var node = list[cursor++];
        node.tx = Math.cos(ang) * ringR;
        node.ty = y + dy;
        node.tz = Math.sin(ang) * ringR;
      }
      prevR = ringR;
    }
    return prevR;
  }

  focusTable(id) {
    this.selectedId = id;
    var node = this.nodes.find(function (n) { return n.id === id; });
    if (node) {
      this.targetYaw = Math.atan2(-node.tx, node.tz);
      var pitchScale = Math.max(340, (this.sceneRadius || 220) * 1.25);
      this.targetPitch = Math.max(-0.55, Math.min(0.65, -node.ty / pitchScale + 0.2));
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
    this.activeClusters = [];
    if (this.layout === "layer") {
      var layerMetaMap = {};
      var order = [];
      (this.layers || []).forEach(function (l) {
        layerMetaMap[l.id] = l;
        order.push(l.id);
      });
      keys.forEach(function (k) {
        if (order.indexOf(k) === -1) order.push(k);
      });
      var orderedKeys = order.filter(function (k) { return Boolean(groups[k]); });
      var count = orderedKeys.length;
      if (count === 1 && groups[orderedKeys[0]].length > 14) {
        var onlyLayerKey = orderedKeys[0];
        var onlyLayerList = groups[onlyLayerKey];
        var sphereR = Math.min(360, 155 + Math.sqrt(onlyLayerList.length) * 22);
        this._placeFibonacciSphere(onlyLayerList, 0, 0, 0, sphereR);
        var onlyMeta = layerMetaMap[onlyLayerKey];
        this.activeStrata.push({
          id: onlyLayerKey,
          label: onlyMeta ? onlyMeta.label : onlyLayerKey,
          color: onlyMeta ? onlyMeta.color : ((this.layerColors && this.layerColors[onlyLayerKey]) || "#94a3b8"),
          y: 0,
          radius: sphereR + 18
        });
      } else {
        var maxLayerSize = 0;
        orderedKeys.forEach(function (k) {
          if (groups[k].length > maxLayerSize) maxLayerSize = groups[k].length;
        });
        var layerGap = Math.min(115, Math.max(78, 62 + maxLayerSize * 1.4));
        var span = count <= 1 ? 0 : Math.min(280, ((count - 1) * layerGap) / 2);
        orderedKeys.forEach(function (k, li) {
          var list = groups[k];
          var y = count <= 1 ? 0 : (-span + (2 * span * li) / (count - 1));
          var r = self._placeConcentricRings(list, y);
          var meta = layerMetaMap[k];
          self.activeStrata.push({
            id: k,
            label: meta ? meta.label : k,
            color: meta ? meta.color : ((self.layerColors && self.layerColors[k]) || "#94a3b8"),
            y: y,
            radius: Math.max(120, r + 18)
          });
        });
      }
    } else if (keys.length === 1) {
      var singleKey = keys[0];
      var singleList = groups[singleKey];
      var singleR;
      if (singleList.length > 10) {
        singleR = Math.min(360, 155 + Math.sqrt(singleList.length) * 22);
        this._placeFibonacciSphere(singleList, 0, 0, 0, singleR);
      } else {
        singleR = Math.max(95, this._placeConcentricRings(singleList, 0));
      }
      this.activeClusters.push({ label: singleKey, count: singleList.length, x: 0, y: -(singleR + 24), z: 0 });
    } else if (keys.length > 1) {
      var clusterRadii = {};
      var maxClusterR = 0;
      keys.forEach(function (k) {
        var len = groups[k].length;
        var cr = len === 1 ? 22 : (len <= 4 ? 44 : Math.min(145, 42 + Math.sqrt(len) * 20));
        clusterRadii[k] = cr;
        if (cr > maxClusterR) maxClusterR = cr;
      });
      var twoRings = keys.length > 8;
      var ringA = twoRings ? Math.ceil(keys.length / 2) : keys.length;
      var ringB = twoRings ? keys.length - ringA : 0;
      var halfH = twoRings ? Math.max(85, maxClusterR + 28) : 0;
      var gap = twoRings ? 54 : 60;
      var orbitR = Math.max(195, (maxClusterR * 2 + gap) / (2 * Math.sin(Math.PI / Math.max(2, ringA))));
      keys.forEach(function (k, gi) {
        var inSecond = twoRings && gi >= ringA;
        var ringCount = inSecond ? ringB : ringA;
        var ringIdx = inSecond ? gi - ringA : gi;
        var phase = inSecond ? Math.PI / Math.max(2, ringB) : 0;
        var ga = (ringIdx / Math.max(1, ringCount)) * Math.PI * 2 + phase;
        var cx = Math.cos(ga) * orbitR;
        var cz = Math.sin(ga) * orbitR;
        var cy = twoRings ? (inSecond ? halfH : -halfH) : 0;
        var list = groups[k];
        var cr = clusterRadii[k];
        if (list.length === 1) {
          list[0].tx = cx; list[0].ty = cy; list[0].tz = cz;
        } else if (list.length <= 4) {
          list.forEach(function (n, idx) {
            var subA = (idx / list.length) * Math.PI * 2;
            n.tx = cx + Math.cos(subA) * cr;
            n.ty = cy;
            n.tz = cz + Math.sin(subA) * cr;
          });
        } else {
          self._placeFibonacciSphere(list, cx, cy, cz, cr);
        }
        self.activeClusters.push({ label: k, count: list.length, x: cx, y: cy - cr - 18, z: cz });
      });
    }

    var maxSceneR = 220;
    this.nodes.forEach(function (n) {
      var d = Math.hypot(n.tx, n.ty, n.tz) + 28;
      if (d > maxSceneR) maxSceneR = d;
    });
    this.activeStrata.forEach(function (s) {
      var d = Math.hypot(s.radius, s.y) + 24;
      if (d > maxSceneR) maxSceneR = d;
    });
    this.sceneRadius = maxSceneR;
  }

  _projectCamera(x1, y, z1, w, h) {
    var cp = Math.cos(this.pitch), sp = Math.sin(this.pitch);
    var y2 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
    var camDist = this._camDist();
    var targetR = Math.min(w * 0.42, h * 0.40);
    var baseFocal = Math.min(camDist * 1.12, (targetR * camDist) / Math.max(220, this.sceneRadius || 220));
    var scale = (baseFocal * this.zoom) / Math.max(140, camDist + z2);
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
    var denseAmbient = visibleEdges.length > 35 && !activeId;
    var litAlpha = activeId ? 0.62 : (denseAmbient ? 0.26 : 0.52);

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
          ? (light ? "rgba(13,148,136," + litAlpha + ")" : "rgba(45,212,191," + litAlpha + ")")
          : (light ? "rgba(100,116,139,0.12)" : "rgba(148,163,184,0.09)");
      } else {
        ctx.strokeStyle = isLit
          ? (light ? "rgba(2,132,199," + litAlpha + ")" : "rgba(56,189,248," + (activeId ? 0.62 : (denseAmbient ? 0.26 : 0.5)) + ")")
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

    var depthFadeRange = Math.max(750, (this.sceneRadius || 220) * 2.6);
    var labelCandidates = [];
    this.nodes.slice().sort(function (a, b) { return b.depth - a.depth; }).forEach(function (n) {
      var color = self.layerColors[n.layer] || "#94a3b8", matched = !self.matchedIds || self.matchedIds.has(n.id), inRel = !rel || rel.has(n.id);
      var hv = self.highlightVersion;
      var isNewTbl = hv && n.added_in === hv;
      var hasNewCols = hv && !isNewTbl && Array.isArray(n.added_in_columns) && n.added_in_columns.indexOf(hv) !== -1;
      var verMatch = !hv || isNewTbl || hasNewCols;
      var isDimmed = !matched || !inRel || !verMatch;
      var alpha = isDimmed ? 0.2 : Math.max(0.42, Math.min(1, 0.95 - n.depth / depthFadeRange));
      var r = Math.max(5, n.radius * n.scale);
      ctx.save();
      ctx.globalAlpha = alpha;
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
      ctx.restore();

      if (!isDimmed || self.nodes.length <= 20) {
        var isPriority = (n.id === activeId)
          || (self.matchedIds && matched)
          || isNewTbl
          || hasNewCols
          || (rel && activeId && rel.has(n.id));
        labelCandidates.push({
          text: n.table,
          sx: n.sx,
          sy: n.sy + r + 14,
          depth: n.depth,
          alpha: alpha,
          priority: isPriority ? 0 : 1
        });
      }
    });

    if (labelCandidates.length) {
      labelCandidates.sort(function (a, b) {
        if (a.priority !== b.priority) return a.priority - b.priority;
        return a.depth - b.depth;
      });
      var placedBoxes = [];
      var shouldTruncate = this.nodes.length > 24;
      ctx.save();
      ctx.font = "500 12px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.textAlign = "center";
      ctx.fillStyle = light ? "#0f172a" : "#e2e8f0";
      labelCandidates.forEach(function (item) {
        var txt = (item.priority > 0 && shouldTruncate && item.text.length > 26)
          ? (item.text.slice(0, 24) + "…")
          : item.text;
        var wTxt = ctx.measureText(txt).width;
        var pad = 4;
        var box = {
          x1: item.sx - wTxt * 0.5 - pad,
          y1: item.sy - 11 - pad,
          x2: item.sx + wTxt * 0.5 + pad,
          y2: item.sy + 3 + pad
        };
        if (item.priority > 0) {
          for (var bi = 0; bi < placedBoxes.length; bi++) {
            var pb = placedBoxes[bi];
            if (box.x1 < pb.x2 && box.x2 > pb.x1 && box.y1 < pb.y2 && box.y2 > pb.y1) {
              return;
            }
          }
        }
        placedBoxes.push(box);
        ctx.globalAlpha = item.priority === 0 ? 1 : item.alpha;
        ctx.fillText(txt, item.sx, item.sy);
      });
      ctx.restore();
    }

    if (this.layout !== "layer" && this.activeClusters.length) {
      ctx.save();
      ctx.font = "600 11px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = light ? "rgba(51,65,85,0.82)" : "rgba(148,163,184,0.8)";
      this.activeClusters.forEach(function (c) {
        var cp = self._project(c.x, c.y, c.z, w, h);
        ctx.fillText(c.label + " (" + c.count + ")", cp.sx, cp.sy);
      });
      ctx.restore();
    }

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

      var camDist = self._camDist();
      var sinT = Math.max(-0.95, Math.min(0.95, -(s.radius * cp) / Math.max(140, camDist + s.y * sp)));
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
      e.preventDefault(); self.zoom = Math.max(0.35, Math.min(3.2, self.zoom - e.deltaY * 0.001));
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
          self.zoom = Math.max(0.35, Math.min(3.2, self.zoom * (dist / self.pinchDist)));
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

if (typeof module !== "undefined" && module.exports) {
  module.exports = HiveScene3D;
}
