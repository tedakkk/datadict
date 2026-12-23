# -*- coding: utf-8 -*-
import json
import os
import posixpath
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import TCPServer, ThreadingMixIn
from urllib.parse import parse_qs, unquote, urlparse

from atlas_client import AtlasClient, AtlasError, check_atlas_dependencies
from atlas_config import AtlasConfigStore, detect_atlas_url
from atlas_sync import AtlasSyncManager
from filter_store import FilterRuleStore
from parser import (
    CANONICAL_KEYS,
    CUSTOM_LAYER_PALETTE,
    HEADER_ALIASES,
    STANDARD_DW_LAYERS,
    STANDARD_DW_SET,
    STANDARD_LAYER_META,
    build_key_edges,
    infer_layer,
    is_candidate_key_column,
    normalize_row,
    parse_csv_text,
)
from version_store import VersionStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
SAMPLE_CSV = os.path.join(BASE_DIR, "sample_data.csv")
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = int(os.environ.get("DATADICT_MAX_UPLOAD_MB", "50")) * 1024 * 1024

STATIC_FILES = frozenset([
    "index.html",
    "style.css",
    "utils.js",
    "scene3d.js",
    "explorer.js",
    "label_engine.js",
    "label_stats.js",
    "analytics.js",
    "versions.js",
    "atlas_sync.js",
    "app.js",
])
ALLOWED_DOC_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".svg")


def resolve_listen_addr(environ=None):
    env = os.environ if environ is None else environ
    host = (env.get("HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port_str = (
        env.get("CDSW_APP_PORT")
        or env.get("PORT")
        or env.get("CDSW_READONLY_PORT")
        or "8080"
    ).strip()
    return (host, int(port_str))


def load_sample_data():
    if not os.path.isfile(SAMPLE_CSV):
        return parse_csv_text("", "sample_data.csv")
    with open(SAMPLE_CSV, "r", encoding="utf-8-sig") as f:
        return parse_csv_text(f.read(), "sample_data.csv")


VERSIONS_DIR = os.environ.get("DATADICT_VERSIONS_DIR") or os.path.join(BASE_DIR, "versions")
VERSION_STORE = VersionStore(VERSIONS_DIR, parse_csv_text)
RULES_PATH = os.environ.get("DATADICT_RULES_PATH") or os.path.join(VERSIONS_DIR, "filter_rules.json")
FILTER_STORE = FilterRuleStore(RULES_PATH)
ATLAS_CONFIG_PATH = os.environ.get("DATADICT_ATLAS_CONFIG_PATH") or os.path.join(VERSIONS_DIR, "atlas_config.json")
ATLAS_CONFIG_STORE = AtlasConfigStore(ATLAS_CONFIG_PATH)
ATLAS_CLIENT_FACTORY = None


def _make_atlas_client(atlas_url=None, auth_mode=None):
    saved = ATLAS_CONFIG_STORE.get_config()
    raw_url = str(atlas_url or "").strip() or saved.get("atlas_url") or detect_atlas_url()
    if not raw_url:
        raise ValueError("请先配置 Apache Atlas URL")
    mode = str(auth_mode or "").strip().lower() or saved.get("auth_mode") or "kerberos"
    if ATLAS_CLIENT_FACTORY is not None:
        return ATLAS_CLIENT_FACTORY(raw_url, mode)
    return AtlasClient(raw_url, auth_mode=mode)


ATLAS_SYNC_MANAGER = AtlasSyncManager(
    ATLAS_CONFIG_STORE,
    VERSION_STORE,
    client_factory=lambda url, mode: (
        ATLAS_CLIENT_FACTORY(url, mode) if ATLAS_CLIENT_FACTORY is not None else AtlasClient(url, auth_mode=mode)
    ),
)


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
    allow_reuse_address = True

    def server_bind(self):
        # Skip socket.getfqdn() inside HTTPServer.server_bind() to avoid DNS hangs in isolated containers (e.g. CML).
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


class DataDictHandler(SimpleHTTPRequestHandler):
    def _normalize_static_relpath(self, route):
        decoded = unquote(route.split("?", 1)[0].split("#", 1)[0])
        if "\\" in decoded:
            return None
        raw_parts = [p for p in decoded.split("/") if p]
        if any(p == ".." or p.startswith(".") for p in raw_parts):
            return None
        clean = posixpath.normpath(decoded)
        if clean in ("/", "."):
            return "index.html"
        rel = clean.lstrip("/")
        if not rel:
            return "index.html"
        parts = rel.split("/")
        if any(not p or p in (".", "..") or p.startswith(".") for p in parts):
            return None
        if rel in STATIC_FILES:
            return rel
        if len(parts) == 3 and parts[0] == "docs" and parts[1] == "screenshots":
            if parts[2].lower().endswith(ALLOWED_DOC_EXTS):
                return rel
        return None

    def translate_path(self, path):
        rel = self._normalize_static_relpath(urlparse(path).path)
        if rel is None:
            return os.path.join(BASE_DIR, "__forbidden__")
        return os.path.join(BASE_DIR, *rel.split("/"))

    def list_directory(self, path):
        self.send_error(403, "Directory listing disabled")
        return None

    def send_head(self):
        route = urlparse(self.path).path
        rel = self._normalize_static_relpath(route)
        if rel is None:
            self.send_error(404, "Not found")
            return None
        self.path = "/" + rel
        return super(DataDictHandler, self).send_head()

    def end_headers(self):
        route = urlparse(self.path).path
        if route != "/healthz" and not route.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super(DataDictHandler, self).end_headers()

    def _send_json(self, status, payload, head_only=False):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _read_body(self, max_bytes):
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len if raw_len != "" else "0")
        except (TypeError, ValueError):
            return None, 400, "无效的 Content-Length"
        if length < 0:
            return None, 400, "无效的 Content-Length"
        if length > max_bytes:
            return None, 413, "请求体过大"
        raw = self.rfile.read(length) if length > 0 else b""
        return raw, None, None

    def _read_json_body(self):
        raw, err_status, err_msg = self._read_body(MAX_JSON_BYTES)
        if err_status is not None:
            return None, err_status, err_msg
        if not raw:
            return {}, None, None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None, 400, "无效的 JSON 请求体"
        if not isinstance(payload, dict):
            return None, 400, "无效的 JSON 请求体"
        return payload, None, None

    def do_HEAD(self):
        if urlparse(self.path).path == "/healthz":
            self._send_json(200, {"status": "ok"}, head_only=True)
            return
        super(DataDictHandler, self).do_HEAD()

    def do_GET(self):
        parsed_url = urlparse(self.path)
        route = parsed_url.path
        query = parse_qs(parsed_url.query)
        if route == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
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
        if route == "/api/atlas/config":
            self._send_json(200, {
                "config": ATLAS_CONFIG_STORE.get_config(),
                "detected_url": detect_atlas_url(),
                "dependencies": check_atlas_dependencies(),
                "sync_status": ATLAS_SYNC_MANAGER.get_status(),
            })
            return
        if route == "/api/atlas/databases":
            raw_url = (query.get("atlas_url") or [None])[0]
            auth_mode = (query.get("auth_mode") or [None])[0]
            try:
                client = _make_atlas_client(atlas_url=raw_url, auth_mode=auth_mode)
                dbs = client.list_databases()
                self._send_json(200, {"active_url": client.active_url, "databases": dbs})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except AtlasError as exc:
                self._send_json(502, {"error": str(exc)})
            return
        if route == "/api/atlas/tables":
            db_name = (query.get("db") or [""])[0].strip()
            if not db_name:
                self._send_json(400, {"error": "请提供 db 参数"})
                return
            search_q = (query.get("q") or [""])[0]
            try:
                limit = int((query.get("limit") or ["200"])[0])
                offset = int((query.get("offset") or ["0"])[0])
            except ValueError:
                self._send_json(400, {"error": "limit 和 offset 必须是整数"})
                return
            limit = max(1, min(500, limit))
            offset = max(0, offset)
            raw_url = (query.get("atlas_url") or [None])[0]
            auth_mode = (query.get("auth_mode") or [None])[0]
            try:
                client = _make_atlas_client(atlas_url=raw_url, auth_mode=auth_mode)
                res = client.list_tables(db_name, query=search_q, limit=limit, offset=offset)
                self._send_json(200, res)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except AtlasError as exc:
                self._send_json(502, {"error": str(exc)})
            return
        if route == "/api/atlas/sync/status":
            self._send_json(200, ATLAS_SYNC_MANAGER.get_status())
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
        super(DataDictHandler, self).do_GET()

    def do_POST(self):
        route = urlparse(self.path).path
        if route == "/api/reset":
            VERSION_STORE.set_active_version(None)
            self._send_json(200, get_current_payload("__sample__"))
            return
        if route == "/api/upload":
            raw, err_status, err_msg = self._read_body(MAX_UPLOAD_BYTES)
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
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
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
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
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            try:
                self._send_json(200, FILTER_STORE.save_rule(body))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if route == "/api/atlas/config":
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            try:
                saved = ATLAS_CONFIG_STORE.save_config(body)
                self._send_json(200, {"config": saved})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if route == "/api/atlas/test":
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            try:
                client = _make_atlas_client(atlas_url=body.get("atlas_url"), auth_mode=body.get("auth_mode"))
                dbs = client.list_databases()
                self._send_json(200, {
                    "ok": True,
                    "active_url": client.active_url,
                    "databases": dbs,
                    "database_count": len(dbs),
                })
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except AtlasError as exc:
                self._send_json(502, {"error": str(exc)})
            return
        if route == "/api/atlas/sync":
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            config_keys = (
                "atlas_url", "auth_mode", "databases", "tables",
                "table_include_patterns", "table_exclude_patterns",
                "include_lineage", "skip_empty_tables", "max_tables",
                "layer_strategy", "layer_rules",
            )
            override_cfg = None
            if isinstance(body.get("config"), dict):
                override_cfg = body["config"]
            elif any(k in body for k in config_keys):
                override_cfg = {k: body[k] for k in config_keys if k in body}
            save_flag = body.get("save_config", True)
            try:
                if override_cfg is not None and save_flag:
                    merged = ATLAS_CONFIG_STORE.get_config()
                    merged.update(override_cfg)
                    saved = ATLAS_CONFIG_STORE.save_config(merged)
                    override_cfg = saved
                status = ATLAS_SYNC_MANAGER.start_sync(
                    override_config=override_cfg,
                    version_label=body.get("version"),
                )
                self._send_json(202, status)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            except RuntimeError as exc:
                self._send_json(409, {"error": str(exc)})
            return
        if route == "/api/atlas/sync/cancel":
            try:
                status = ATLAS_SYNC_MANAGER.cancel_sync()
                self._send_json(200, status)
            except RuntimeError as exc:
                self._send_json(409, {"error": str(exc)})
            return
        if route == "/api/filter-rules/select":
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            try:
                self._send_json(200, FILTER_STORE.select_rule(body.get("id") or None))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if route == "/api/filter-rules/delete":
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            if not body.get("id"):
                self._send_json(400, {"error": "请提供要删除的规则 id"})
                return
            try:
                self._send_json(200, FILTER_STORE.delete_rule(body["id"]))
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
            return
        if route == "/api/versions/delete":
            body, err_status, err_msg = self._read_json_body()
            if err_status is not None:
                self._send_json(err_status, {"error": err_msg})
                return
            if not body.get("version"):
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
    host, port = resolve_listen_addr()
    print("Hive DataDict running at http://{0}:{1}".format(host, port), flush=True)
    ThreadingHTTPServer((host, port), DataDictHandler).serve_forever()
