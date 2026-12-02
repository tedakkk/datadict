# -*- coding: utf-8 -*-
import csv, io, json, os, posixpath, re
from collections import Counter, OrderedDict
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import unquote

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_CSV = os.path.join(BASE_DIR, "sample_data.csv")
HEADER_ALIASES = {
    "schema": "schema", "db": "schema", "database": "schema",
    "table": "table", "table_name": "table",
    "columns": "columns", "column": "columns", "column_name": "columns",
    "column comment": "column_comment", "column_comment": "column_comment", "comment": "column_comment",
    "data type": "data_type", "data_type": "data_type", "type": "data_type",
    "source": "source",
    "logic desc": "logic_desc", "logic_desc": "logic_desc", "logic": "logic_desc",
}


def infer_layer(schema, table):
    target = (schema + "_" + table).lower()
    for prefix in ("ods", "dim", "dwd", "dws", "ads"):
        if target.startswith(prefix) or ("_" + prefix) in target:
            return prefix.upper()
    return "OTHER"


def normalize_row(raw_row):
    norm = {k: "" for k in ("schema", "table", "columns", "column_comment", "data_type", "source", "logic_desc")}
    for k, v in raw_row.items():
        if k is not None:
            key = HEADER_ALIASES.get(k.strip().lower().replace("-", "_"))
            if key:
                norm[key] = (v or "").strip()
    return norm


def parse_csv_text(text, filename="sample_data.csv"):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows, tables_map = [], OrderedDict()
    for raw in reader:
        row = normalize_row(raw)
        if not row["schema"] or not row["table"] or not row["columns"]:
            continue
        tid = "{0}.{1}".format(row["schema"], row["table"])
        layer = infer_layer(row["schema"], row["table"])
        row["table_id"], row["layer"] = tid, layer
        rows.append(row)
        if tid not in tables_map:
            tables_map[tid] = {
                "id": tid, "schema": row["schema"], "table": row["table"], "layer": layer,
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

    known_full = set(tables_map.keys())
    short_to_full = {}
    for tid, t in tables_map.items():
        short_to_full.setdefault(t["table"].lower(), []).append(tid)

    edges_set = set()
    for row in rows:
        dst = row["table_id"]
        hay = (row["source"] + " " + row["logic_desc"]).lower()
        for src in known_full:
            if src != dst and src.lower() in hay:
                edges_set.add((src, dst))
        for short_name, full_ids in short_to_full.items():
            if len(full_ids) == 1 and full_ids[0] != dst:
                if re.search(r"(?<![a-z0-9_])" + re.escape(short_name) + r"(?![a-z0-9_])", hay):
                    edges_set.add((full_ids[0], dst))

    tables = []
    for t in tables_map.values():
        cnt = t["column_count"]
        t["comment_coverage"] = round((t["commented_count"] * 100.0 / cnt), 1) if cnt else 0.0
        t["primary_source"] = t["sources"][0] if t["sources"] else "Unknown"
        tables.append(t)

    total_cols = len(rows)
    commented_cols = sum(1 for r in rows if r["column_comment"])
    return {
        "filename": filename,
        "tables": tables,
        "columns": rows,
        "edges": [{"source": s, "target": d} for s, d in sorted(edges_set)],
        "stats": {
            "table_count": len(tables),
            "column_count": total_cols,
            "schema_count": len(set(t["schema"] for t in tables)),
            "edge_count": len(edges_set),
            "comment_coverage": round((commented_cols * 100.0 / total_cols), 1) if total_cols else 0.0,
            "layers": dict(Counter(t["layer"] for t in tables)),
        },
    }


def load_sample_data():
    with open(SAMPLE_CSV, "r", encoding="utf-8-sig") as f:
        return parse_csv_text(f.read(), "sample_data.csv")


APP_STATE = {"data": load_sample_data()}


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class DataDictHandler(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        clean = posixpath.normpath(unquote(path.split("?", 1)[0].split("#", 1)[0]))
        parts = [p for p in clean.split("/") if p and p not in (".", "..")]
        return os.path.join(BASE_DIR, *parts) if parts else BASE_DIR

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/api/meta":
            self._send_json(200, APP_STATE["data"])
            return
        if self.path == "/":
            self.path = "/index.html"
        super(DataDictHandler, self).do_GET()

    def do_POST(self):
        route = self.path.split("?")[0]
        if route == "/api/reset":
            APP_STATE["data"] = load_sample_data()
            self._send_json(200, APP_STATE["data"])
            return
        if route == "/api/upload":
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace")
            filename = unquote(self.headers.get("X-Filename", "uploaded.csv"))
            parsed = parse_csv_text(text, filename)
            if parsed["stats"]["column_count"] == 0:
                self._send_json(400, {"error": "CSV 中未解析到有效字段，请检查表头是否包含 schema, table, columns"})
                return
            APP_STATE["data"] = parsed
            self._send_json(200, parsed)
            return
        self._send_json(404, {"error": "Not found"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print("Hive DataDict running at http://localhost:{0}".format(port))
    ThreadingHTTPServer(("0.0.0.0", port), DataDictHandler).serve_forever()
