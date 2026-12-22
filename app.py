# -*- coding: utf-8 -*-
import csv, io, json, os, posixpath, re
from collections import Counter, OrderedDict
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, unquote, urlparse

from filter_store import FilterRuleStore
from version_store import VersionStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_CSV = os.path.join(BASE_DIR, "sample_data.csv")
HEADER_ALIASES = {
    "schema": "schema", "db": "schema", "database": "schema",
    "table": "table", "table_name": "table",
    "columns": "columns", "column": "columns", "column_name": "columns",
    "column_comment": "column_comment", "comment": "column_comment",
    "data_type": "data_type", "type": "data_type",
    "source": "source",
    "logic_desc": "logic_desc", "logic": "logic_desc",
    "layer": "layer", "tier": "layer", "domain": "layer", "category": "layer", "subject": "layer",
    "分层": "layer", "层级": "layer", "主题域": "layer",
    "upstream": "upstream", "related_tables": "upstream", "related_table": "upstream",
    "parent_table": "upstream", "parent": "upstream", "上游表": "upstream", "关联表": "upstream",
}

CANONICAL_KEYS = (
    "schema", "table", "columns", "column_comment", "data_type",
    "source", "logic_desc", "layer", "upstream",
)

STANDARD_DW_LAYERS = ("ADS", "DWS", "DWD", "DIM", "ODS", "OTHER")
STANDARD_DW_SET = set(STANDARD_DW_LAYERS)
STANDARD_LAYER_META = {
    "ODS": ("#38bdf8", "ODS 贴源层"),
    "DIM": ("#a78bfa", "DIM 维度层"),
    "DWD": ("#2dd4bf", "DWD 明细层"),
    "DWS": ("#fbbf24", "DWS 汇总层"),
    "ADS": ("#fb7185", "ADS 应用层"),
    "OTHER": ("#94a3b8", "OTHER"),
}
CUSTOM_LAYER_PALETTE = [
    "#38bdf8", "#2dd4bf", "#a78bfa", "#fbbf24", "#fb7185",
    "#60a5fa", "#34d399", "#f472b6", "#fb923c", "#c084fc",
]

GENERIC_NON_KEY_COLS = set([
    "id", "dt", "pt", "ds", "p_date", "biz_date", "etl_date", "load_date", "data_date",
    "snap_date", "stat_date", "run_date", "as_of_date", "bus_date", "create_time",
    "update_time", "created_at", "updated_at", "etl_time", "seq", "seq_no", "row_id",
    "batch_id", "batch_no", "job_id", "etl_batch_id", "etl_job_id", "source_id",
    "src_sys_cd", "src_sys_id", "sys_id", "sys_cd", "tenant_id", "org_id", "org_cd",
    "branch_id", "branch_cd", "branch_no", "dept_id", "dept_cd", "ccy_cd", "currency_cd",
    "currency_code", "curr_cd", "status", "status_cd", "status_code", "sts_cd", "type_cd",
    "type_code", "flag", "ind", "country_cd", "country_code", "region_cd", "city_code",
    "channel_cd", "channel_code", "operator_id", "create_user_id", "update_user_id",
    "created_by", "updated_by", "version", "ver_no",
])
NON_KEY_PREFIXES = ("etl_", "create_", "update_", "load_", "audit_")
NON_KEY_SUFFIXES = (
    "_dt", "_date", "_time", "_ts", "_amt", "_cnt", "_qty", "_rate",
    "_pct", "_flag", "_ind", "_status", "_sts", "_desc", "_name", "_nm",
)
KEY_SUFFIX_RE = re.compile(r"(?:^|_)(?:id|no|num|nbr|code|cd|key|cif|acct|cust|prod|card)$")
KEY_COMPACT_RE = re.compile(
    r"(?:cust|customer|acct|account|prod|product|txn|tran|trans|card|cif|user|order|sku|loan|dep|deposit|client|party|contract|policy)(?:id|no|num|nbr|cd|code|key)$"
)
STEM_STRIP_RE = re.compile(r"_?(?:id|no|num|nbr|code|cd|key)$")


def infer_layer(schema, table):
    schema_lower = (schema or "").lower()
    table_lower = (table or "").lower()
    tokens = set(t for t in re.split(r"[^a-z0-9]+", schema_lower + "_" + table_lower) if t)
    for prefix in ("ods", "dim", "dwd", "dws", "ads"):
        if prefix in tokens:
            return prefix.upper()
    keyword_layers = (
        (("transaction", "txn", "trans"), "Transaction"),
        (("account", "acct"), "Account"),
        (("product", "prod"), "Product"),
        (("customer", "cust"), "Customer"),
    )
    for keywords, label in keyword_layers:
        if any(kw in table_lower for kw in keywords):
            return label
    schema_tokens = set(t for t in re.split(r"[^a-z0-9]+", schema_lower) if t)
    if schema_lower == "sas" or "sas" in schema_tokens:
        return "SAS"
    return "OTHER"


def is_candidate_key_column(col_name):
    col = (col_name or "").strip().lower()
    if not col or col in GENERIC_NON_KEY_COLS:
        return False
    if col.startswith(NON_KEY_PREFIXES) or col.endswith(NON_KEY_SUFFIXES):
        return False
    return bool(KEY_SUFFIX_RE.search(col) or KEY_COMPACT_RE.search(col))


def normalize_row(raw_row):
    norm = {k: "" for k in CANONICAL_KEYS}
    for k, v in raw_row.items():
        if k is not None:
            norm_key = re.sub(r"[\s\-]+", "_", k.strip().lower())
            key = HEADER_ALIASES.get(norm_key)
            if key:
                norm[key] = (v or "").strip()
    return norm


def build_key_edges(rows, tables_map):
    col_to_tables_set = {}
    for row in rows:
        col = row["columns"].strip().lower()
        if is_candidate_key_column(col):
            col_to_tables_set.setdefault(col, set()).add(row["table_id"])

    total_tables = len(tables_map)
    max_tables = total_tables if total_tables < 10 else max(8, int(total_tables * 0.45))

    pair_info = {}
    for col in sorted(col_to_tables_set.keys()):
        tids = sorted(col_to_tables_set[col])
        if len(tids) < 2 or len(tids) > max_tables:
            continue
        stem = STEM_STRIP_RE.sub("", col)
        hubs = []
        if len(stem) >= 3:
            for tid in tids:
                t = tables_map[tid]
                if stem in t["table"].lower() or stem in t["layer"].lower():
                    hubs.append(tid)

        pairs_to_add = []
        if len(tids) == 2:
            if len(hubs) == 1:
                other = tids[1] if tids[0] == hubs[0] else tids[0]
                pairs_to_add.append((hubs[0], other, True))
            else:
                pairs_to_add.append((tids[0], tids[1], False))
        elif 1 <= len(hubs) <= 2:
            for h in hubs:
                for other in tids:
                    if other != h:
                        pairs_to_add.append((h, other, True))
        elif len(tids) <= 6:
            for i in range(len(tids)):
                for j in range(i + 1, len(tids)):
                    pairs_to_add.append((tids[i], tids[j], False))
        else:
            continue

        for src, dst, is_hub_oriented in pairs_to_add:
            pair_key = (src, dst) if src < dst else (dst, src)
            entry = pair_info.get(pair_key)
            if entry is None:
                pair_info[pair_key] = {
                    "source": src,
                    "target": dst,
                    "has_hub": is_hub_oriented,
                    "keys": set([col]),
                }
            else:
                if is_hub_oriented and not entry["has_hub"]:
                    entry["source"] = src
                    entry["target"] = dst
                    entry["has_hub"] = True
                entry["keys"].add(col)

    edges = []
    for entry in pair_info.values():
        sorted_keys = sorted(entry["keys"])
        edges.append({
            "source": entry["source"],
            "target": entry["target"],
            "kind": "key",
            "keys": sorted_keys,
            "label": "关联键: " + ", ".join(sorted_keys),
        })
    edges.sort(key=lambda e: (e["source"], e["target"]))
    return edges


def parse_csv_text(text, filename="sample_data.csv"):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows, tables_map = [], OrderedDict()
    explicit_layer_by_tid = {}
    has_explicit_layer = False
    for raw in reader:
        row = normalize_row(raw)
        if not row["schema"] or not row["table"] or not row["columns"]:
            continue
        tid = "{0}.{1}".format(row["schema"], row["table"])
        row["table_id"] = tid
        if row["layer"]:
            has_explicit_layer = True
            if tid not in explicit_layer_by_tid:
                explicit_layer_by_tid[tid] = row["layer"]
        rows.append(row)
        if tid not in tables_map:
            table_name = row["table"]
            prefix = (table_name.split("_", 1)[0].lower() + "_*") if "_" in table_name else "(无前缀)"
            tables_map[tid] = {
                "id": tid, "schema": row["schema"], "table": table_name, "layer": "",
                "prefix": prefix,
                "column_count": 0, "commented_count": 0, "sources": [], "data_types": [],
            }
        t = tables_map[tid]
        t["column_count"] += 1
        if row["column_comment"]:
            t["commented_count"] += 1
        if row["source"] and row["source"] not in t["sources"]:
            t["sources"].append(row["source"])
        if row["data_type"] and row["data_type"] not in t["data_types"]:
            t["data_types"].append(row["data_type"])

    canonical_layers = {}
    seen_layers = []
    for tid, t in tables_map.items():
        raw_layer = explicit_layer_by_tid.get(tid) or infer_layer(t["schema"], t["table"])
        lower = raw_layer.lower()
        if lower in ("ods", "dim", "dwd", "dws", "ads", "other"):
            display_layer = lower.upper()
        else:
            display_layer = canonical_layers.setdefault(lower, raw_layer)
        t["layer"] = display_layer
        if display_layer not in seen_layers:
            seen_layers.append(display_layer)

    for row in rows:
        row["layer"] = tables_map[row["table_id"]]["layer"]

    known_full = set(tables_map.keys())
    short_to_full = {}
    for tid, t in tables_map.items():
        short_to_full.setdefault(t["table"].lower(), []).append(tid)

    lineage_set = set()
    for row in rows:
        dst = row["table_id"]
        hay = " ".join([row["source"], row["logic_desc"], row["upstream"]]).lower()
        if not hay.strip():
            continue
        for src in known_full:
            if src != dst and src.lower() in hay:
                lineage_set.add((src, dst))
        for short_name, full_ids in short_to_full.items():
            if len(full_ids) == 1 and full_ids[0] != dst:
                if re.search(r"(?<![a-z0-9_])" + re.escape(short_name) + r"(?![a-z0-9_])", hay):
                    lineage_set.add((full_ids[0], dst))

    lineage_edges = [
        {"source": s, "target": d, "kind": "lineage", "keys": [], "label": "血缘依赖"}
        for s, d in sorted(lineage_set)
    ]
    key_edges = build_key_edges(rows, tables_map)
    all_edges = lineage_edges + key_edges

    tables = []
    for t in tables_map.values():
        cnt = t["column_count"]
        t["comment_coverage"] = round((t["commented_count"] * 100.0 / cnt), 1) if cnt else 0.0
        t["primary_source"] = t["sources"][0] if t["sources"] else "Unknown"
        tables.append(t)

    layer_counts = Counter(t["layer"] for t in tables)
    if set(seen_layers).issubset(STANDARD_DW_SET):
        ordered_layer_ids = [lid for lid in STANDARD_DW_LAYERS if lid in seen_layers]
    else:
        ordered_layer_ids = [lid for lid in seen_layers if lid != "OTHER"]
        if "OTHER" in seen_layers:
            ordered_layer_ids.append("OTHER")

    layers_meta = []
    custom_idx = 0
    for lid in ordered_layer_ids:
        if lid in STANDARD_LAYER_META:
            color, label = STANDARD_LAYER_META[lid]
        else:
            color = CUSTOM_LAYER_PALETTE[custom_idx % len(CUSTOM_LAYER_PALETTE)]
            custom_idx += 1
            label = lid
        layers_meta.append({
            "id": lid,
            "label": label,
            "color": color,
            "count": layer_counts[lid],
        })

    total_cols = len(rows)
    commented_cols = sum(1 for r in rows if r["column_comment"])
    has_source = any(bool(r["source"]) for r in rows)
    has_logic = any(bool(r["logic_desc"]) for r in rows)
    lineage_count = len(lineage_edges)
    key_count = len(key_edges)
    default_edge_mode = "lineage" if lineage_count > 0 else ("key" if key_count > 0 else "all")
    return {
        "filename": filename,
        "tables": tables,
        "columns": rows,
        "layers": layers_meta,
        "edges": all_edges,
        "stats": {
            "table_count": len(tables),
            "column_count": total_cols,
            "schema_count": len(set(t["schema"] for t in tables)),
            "edge_count": lineage_count if lineage_count > 0 else key_count,
            "lineage_edge_count": lineage_count,
            "key_edge_count": key_count,
            "default_edge_mode": default_edge_mode,
            "has_source": has_source,
            "has_logic": has_logic,
            "has_explicit_layer": has_explicit_layer,
            "comment_coverage": round((commented_cols * 100.0 / total_cols), 1) if total_cols else 0.0,
            "layers": dict(layer_counts),
        },
    }


def load_sample_data():
    with open(SAMPLE_CSV, "r", encoding="utf-8-sig") as f:
        return parse_csv_text(f.read(), "sample_data.csv")


VERSIONS_DIR = os.environ.get("DATADICT_VERSIONS_DIR") or os.path.join(BASE_DIR, "versions")
VERSION_STORE = VersionStore(VERSIONS_DIR, parse_csv_text)
RULES_PATH = os.environ.get("DATADICT_RULES_PATH") or os.path.join(VERSIONS_DIR, "filter_rules.json")
FILTER_STORE = FilterRuleStore(RULES_PATH)


def get_current_payload(version_id=None):
    if version_id == "__sample__":
        return VERSION_STORE.build_payload(None, load_sample_data())
    if version_id:
        return VERSION_STORE.build_payload(version_id, None)
    active = VERSION_STORE.get_active_version()
    if active:
        return VERSION_STORE.build_payload(active, None)
    return VERSION_STORE.build_payload(None, load_sample_data())


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class DataDictHandler(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        clean = posixpath.normpath(unquote(path.split("?", 1)[0].split("#", 1)[0]))
        parts = [p for p in clean.split("/") if p and p not in (".", "..")]
        return os.path.join(BASE_DIR, *parts) if parts else BASE_DIR

    def end_headers(self):
        if not self.path.split("?")[0].startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super(DataDictHandler, self).end_headers()

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def do_GET(self):
        parsed_url = urlparse(self.path)
        route = parsed_url.path
        query = parse_qs(parsed_url.query)
        if route == "/api/meta":
            vid = (query.get("version") or [None])[0]
            try:
                self._send_json(200, get_current_payload(vid))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if route == "/api/filter-rules":
            self._send_json(200, FILTER_STORE.list_rules())
            return
        if route == "/api/versions":
            active, summaries = VERSION_STORE.list_summaries()
            self._send_json(200, {"active_version": active, "versions": summaries})
            return
        if route == "/api/versions/diff":
            from_id = (query.get("from") or [""])[0].strip()
            to_id = (query.get("to") or [""])[0].strip()
            if not from_id or not to_id:
                self._send_json(400, {"error": "请提供 from 和 to 版本参数"})
                return
            try:
                diff = VERSION_STORE.compute_diff(from_id, to_id)
                self._send_json(200, diff)
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if self.path == "/":
            self.path = "/index.html"
        super(DataDictHandler, self).do_GET()

    def do_POST(self):
        route = urlparse(self.path).path
        if route == "/api/reset":
            VERSION_STORE.set_active_version(None)
            self._send_json(200, get_current_payload("__sample__"))
            return
        if route == "/api/upload":
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or "0"))
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace")
            filename = unquote(self.headers.get("X-Filename", "uploaded.csv"))
            explicit_version = unquote(self.headers.get("X-Version", "")).strip() or None
            try:
                vid = VERSION_STORE.save_version(text, filename, explicit_version=explicit_version)
                self._send_json(200, VERSION_STORE.build_payload(vid, None))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if route == "/api/versions/select":
            body = self._read_json_body()
            if body is None:
                self._send_json(400, {"error": "无效的 JSON 请求体"})
                return
            vid = body.get("version")
            if vid == "__sample__" or not vid:
                VERSION_STORE.set_active_version(None)
                self._send_json(200, get_current_payload("__sample__"))
                return
            try:
                VERSION_STORE.set_active_version(vid)
                self._send_json(200, VERSION_STORE.build_payload(vid, None))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if route == "/api/filter-rules":
            body = self._read_json_body()
            if body is None:
                self._send_json(400, {"error": "无效的 JSON 请求体"})
                return
            try:
                self._send_json(200, FILTER_STORE.save_rule(body))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if route == "/api/filter-rules/select":
            body = self._read_json_body()
            if body is None:
                self._send_json(400, {"error": "无效的 JSON 请求体"})
                return
            try:
                self._send_json(200, FILTER_STORE.select_rule(body.get("id") or None))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if route == "/api/filter-rules/delete":
            body = self._read_json_body()
            if body is None or not body.get("id"):
                self._send_json(400, {"error": "请提供要删除的规则 id"})
                return
            try:
                self._send_json(200, FILTER_STORE.delete_rule(body["id"]))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if route == "/api/versions/delete":
            body = self._read_json_body()
            if body is None or not body.get("version"):
                self._send_json(400, {"error": "请提供要删除的 version 参数"})
                return
            try:
                VERSION_STORE.delete_version(body["version"])
                self._send_json(200, get_current_payload(None))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        self._send_json(404, {"error": "Not found"})

    def do_DELETE(self):
        route = urlparse(self.path).path
        rule_prefix = "/api/filter-rules/"
        if route.startswith(rule_prefix):
            rid = unquote(route[len(rule_prefix):]).strip()
            if not rid:
                self._send_json(400, {"error": "缺少规则 id"})
                return
            try:
                self._send_json(200, FILTER_STORE.delete_rule(rid))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        prefix = "/api/versions/"
        if route.startswith(prefix):
            vid = unquote(route[len(prefix):]).strip()
            if not vid:
                self._send_json(400, {"error": "缺少版本号"})
                return
            try:
                VERSION_STORE.delete_version(vid)
                self._send_json(200, get_current_payload(None))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        self._send_json(404, {"error": "Not found"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print("Hive DataDict running at http://localhost:{0}".format(port))
    ThreadingHTTPServer(("0.0.0.0", port), DataDictHandler).serve_forever()
