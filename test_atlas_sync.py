# -*- coding: utf-8 -*-
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import app as datadict_app
import parser as dd_parser
from atlas_client import (
    AtlasClient,
    AtlasError,
    _classify_request_exception,
    _extract_table_record,
    extract_upstream_lineage,
    parse_qualified_name,
)
from atlas_config import (
    AtlasConfigStore,
    detect_atlas_url,
    match_layer_rule,
    matches_table_filter,
    normalize_config,
    normalize_layer_rules,
    parse_atlas_urls,
)
from atlas_sync import (
    BULK_BATCH_SIZE,
    BULK_MAX_WORKERS,
    LINEAGE_MAX_WORKERS,
    AtlasSyncManager,
    _default_client_factory,
    assign_table_layers,
    resolve_whitelist_tables,
    rows_to_csv_text,
)
from version_store import VersionStore

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _http_req(port, path, method="GET", body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=dict(headers or {}))
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _http_json(port, path, method="GET", body=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        else:
            data = body
    status, raw = _http_req(port, path, method=method, body=data, headers=hdrs)
    return status, (json.loads(raw.decode("utf-8")) if raw else {})


def _build_mock_atlas_fixture():
    dbs = [
        {"guid": "db-ods", "typeName": "hive_db", "attributes": {"name": "ods_fin", "qualifiedName": "ods_fin@cm", "owner": "etl"}},
        {"guid": "db-dsp", "typeName": "hive_db", "attributes": {"name": "dwd_mart", "qualifiedName": "dwd_mart@cm", "owner": "bi"}},
        {"guid": "db-def", "typeName": "hive_db", "attributes": {"name": "default", "qualifiedName": "default@cm", "owner": "hive"}},
    ]
    tables = [
        # Whole DB: ods_fin (includes a good table + an excluded temp table)
        {"guid": "t-ods-order", "typeName": "hive_table", "attributes": {"name": "ods_order_di", "qualifiedName": "ods_fin.ods_order_di@cm", "comment": "订单贴源表"}},
        {"guid": "t-ods-tmp", "typeName": "hive_table", "attributes": {"name": "tmp_stage_123", "qualifiedName": "ods_fin.tmp_stage_123@cm", "comment": "临时表"}},
        # Whole DB: dwd_mart (includes a valid table + a 0-column empty table)
        {"guid": "t-dsp-prod", "typeName": "hive_table", "attributes": {"name": "dwd_product_info", "qualifiedName": "dwd_mart.dwd_product_info@cm", "comment": "产品表"}},
        {"guid": "t-dsp-empty", "typeName": "hive_table", "attributes": {"name": "dwd_empty_stage", "qualifiedName": "dwd_mart.dwd_empty_stage@cm", "comment": "空表"}},
        # Specific table selection in default
        {"guid": "t-def-pick", "typeName": "hive_table", "attributes": {"name": "dim_channel", "qualifiedName": "default.dim_channel@cm", "comment": "渠道维表"}},
        {"guid": "t-def-other", "typeName": "hive_table", "attributes": {"name": "unrelated_tbl", "qualifiedName": "default.unrelated_tbl@cm", "comment": "无关表"}},
    ]
    # Add extra tables in dwd_mart to verify pagination with limit=1/2
    entities_detail = {
        "t-ods-order": {
            "entity": {
                "guid": "t-ods-order",
                "typeName": "hive_table",
                "status": "ACTIVE",
                "attributes": {"name": "ods_order_di", "qualifiedName": "ods_fin.ods_order_di@cm", "comment": "订单贴源表"},
                "classifications": [],
                "relationshipAttributes": {
                    "columns": [
                        {"guid": "c-o-2", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"},
                        {"guid": "c-o-1", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"},
                        {"guid": "c-o-del", "entityStatus": "DELETED", "relationshipStatus": "ACTIVE"},
                        {"guid": "c-o-reldel", "entityStatus": "ACTIVE", "relationshipStatus": "DELETED"},
                    ],
                    "partitionKeys": [
                        {"guid": "c-o-dt", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"},
                    ],
                },
            },
            "referredEntities": {
                "c-o-1": {"guid": "c-o-1", "status": "ACTIVE", "attributes": {"name": "order_id", "type": "bigint", "comment": "订单ID", "position": 0}},
                "c-o-2": {"guid": "c-o-2", "status": "ACTIVE", "attributes": {"name": "order_amt", "type": "DECIMAL(18,2)", "comment": None, "position": 1}},
                "c-o-del": {"guid": "c-o-del", "status": "DELETED", "attributes": {"name": "old_col", "type": "string", "comment": "已删字段", "position": 2}},
                "c-o-reldel": {"guid": "c-o-reldel", "status": "ACTIVE", "attributes": {"name": "unlinked_col", "type": "string", "comment": "断开关系", "position": 3}},
                "c-o-dt": {"guid": "c-o-dt", "status": "ACTIVE", "attributes": {"name": "as_of_dt", "type": "string", "comment": "分区日期", "position": 0}},
            },
        },
        "t-dsp-prod": {
            "entity": {
                "guid": "t-dsp-prod",
                "typeName": "hive_table",
                "status": "ACTIVE",
                "attributes": {"name": "dwd_product_info", "qualifiedName": "dwd_mart.dwd_product_info@cm", "comment": "产品表"},
                "classifications": [{"typeName": "DWD"}],
                "relationshipAttributes": {
                    "columns": [
                        {"guid": "c-p-1", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"},
                        {"guid": "c-p-2", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"},
                    ],
                    "partitionKeys": [
                        {"guid": "c-p-dt", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"},
                    ],
                },
            },
            "referredEntities": {
                "c-p-1": {"guid": "c-p-1", "status": "ACTIVE", "attributes": {"name": "order_id", "type": "bigint", "comment": "关联订单ID", "position": 0}},
                "c-p-2": {"guid": "c-p-2", "status": "ACTIVE", "attributes": {"name": "prod_cd", "type": "string", "comment": "产品代码", "position": 1}},
                "c-p-dt": {"guid": "c-p-dt", "status": "ACTIVE", "attributes": {"name": "dt", "type": "string", "comment": None, "position": 0}},
            },
        },
        "t-dsp-empty": {
            "entity": {
                "guid": "t-dsp-empty",
                "typeName": "hive_table",
                "status": "ACTIVE",
                "attributes": {"name": "dwd_empty_stage", "qualifiedName": "dwd_mart.dwd_empty_stage@cm", "comment": "空表"},
                "relationshipAttributes": {"columns": [], "partitionKeys": []},
            },
            "referredEntities": {},
        },
        "t-def-pick": {
            "entity": {
                "guid": "t-def-pick",
                "typeName": "hive_table",
                "status": "ACTIVE",
                "attributes": {"name": "dim_channel", "qualifiedName": "default.dim_channel@cm", "comment": "渠道维表"},
                "relationshipAttributes": {
                    "columns": [{"guid": "c-d-1", "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"}],
                    "partitionKeys": [],
                },
            },
            "referredEntities": {
                "c-d-1": {"guid": "c-d-1", "status": "ACTIVE", "attributes": {"name": "channel_id", "type": "string", "comment": "渠道ID", "position": 0}},
            },
        },
    }
    lineages = {
        "t-dsp-prod": {
            "baseEntityGuid": "t-dsp-prod",
            "guidEntityMap": {
                "t-dsp-prod": {"guid": "t-dsp-prod", "typeName": "hive_table", "status": "ACTIVE", "attributes": {"name": "dwd_product_info", "qualifiedName": "dwd_mart.dwd_product_info@cm"}},
                "proc-1": {"guid": "proc-1", "typeName": "hive_process", "status": "ACTIVE", "attributes": {"name": "etl_job_1"}},
                "t-ods-order": {"guid": "t-ods-order", "typeName": "hive_table", "status": "ACTIVE", "attributes": {"name": "ods_order_di", "qualifiedName": "ods_fin.ods_order_di@cm"}},
                "proc-2": {"guid": "proc-2", "typeName": "spark_process", "status": "ACTIVE", "attributes": {"name": "spark_load"}},
                "ext-hdfs": {"guid": "ext-hdfs", "typeName": "hdfs_path", "status": "ACTIVE", "displayText": "/data/raw/orders", "attributes": {"name": "/data/raw/orders", "qualifiedName": "hdfs:///data/raw/orders@cm"}},
                "proc-del": {"guid": "proc-del", "typeName": "hive_process", "status": "ACTIVE"},
                "t-deleted": {"guid": "t-deleted", "typeName": "hive_table", "status": "DELETED", "attributes": {"name": "deleted_src", "qualifiedName": "ods_fin.deleted_src@cm"}},
            },
            "relations": [
                {"fromEntityId": "t-ods-order", "toEntityId": "proc-1"},
                {"fromEntityId": "proc-1", "toEntityId": "t-dsp-prod"},
                {"fromEntityId": "ext-hdfs", "toEntityId": "proc-2"},
                {"fromEntityId": "proc-2", "toEntityId": "t-dsp-prod"},
                {"fromEntityId": "t-deleted", "toEntityId": "proc-del"},
                {"fromEntityId": "proc-del", "toEntityId": "t-dsp-prod"},
            ],
        },
        "t-ods-order": {"baseEntityGuid": "t-ods-order", "guidEntityMap": {}, "relations": []},
        "t-def-pick": {"baseEntityGuid": "t-def-pick", "guidEntityMap": {}, "relations": []},
    }
    return dbs, tables, entities_detail, lineages


def _start_mock_atlas_server(delay_lineage_sec=0.0):
    dbs, tables, entities_detail, lineages = _build_mock_atlas_fixture()

    class MockAtlasHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, code, payload):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/api/atlas/v2/search/basic":
                tname = (qs.get("typeName") or [""])[0]
                limit = int((qs.get("limit") or ["200"])[0])
                offset = int((qs.get("offset") or ["0"])[0])
                if tname == "hive_db":
                    page = dbs[offset:offset + limit]
                    self._send_json(200, {"entities": page, "approximateCount": len(dbs)})
                    return
                self._send_json(200, {"entities": [], "approximateCount": 0})
                return
            if parsed.path == "/api/atlas/v2/entity/bulk":
                guids = qs.get("guid") or []
                ents = []
                refs = {}
                for g in guids:
                    item = entities_detail.get(g)
                    if item:
                        ents.append(item["entity"])
                        refs.update(item["referredEntities"])
                self._send_json(200, {"entities": ents, "referredEntities": refs})
                return
            if parsed.path.startswith("/api/atlas/v2/entity/guid/"):
                gid = parsed.path.rsplit("/", 1)[-1]
                item = entities_detail.get(gid)
                if item:
                    self._send_json(200, item)
                else:
                    self._send_json(404, {"errorMessage": "Not found"})
                return
            if parsed.path.startswith("/api/atlas/v2/lineage/"):
                if delay_lineage_sec > 0:
                    time.sleep(delay_lineage_sec)
                gid = parsed.path.rsplit("/", 1)[-1]
                self._send_json(200, lineages.get(gid, {"baseEntityGuid": gid, "guidEntityMap": {}, "relations": []}))
                return
            self._send_json(404, {"errorMessage": "Unknown endpoint"})

        def do_POST(self):
            parsed = urlparse(self.path)
            if parsed.path != "/api/atlas/v2/search/basic":
                self._send_json(404, {"errorMessage": "Unknown endpoint"})
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            limit = int(body.get("limit") or 200)
            offset = int(body.get("offset") or 0)
            criteria = ((body.get("entityFilters") or {}).get("criterion") or [])
            matched = list(tables)
            for c in criteria:
                attr = c.get("attributeName")
                op = c.get("operator")
                val = str(c.get("attributeValue") or "")
                if attr == "qualifiedName" and op == "startsWith":
                    matched = [t for t in matched if t["attributes"]["qualifiedName"].lower().startswith(val.lower())]
                elif attr == "name" and op == "contains":
                    matched = [t for t in matched if val.lower() in t["attributes"]["name"].lower()]
                elif attr == "name" and op == "eq":
                    matched = [t for t in matched if t["attributes"]["name"].lower() == val.lower()]
            page = matched[offset:offset + limit]
            self._send_json(200, {"entities": page, "approximateCount": len(matched)})

    server = HTTPServer(("127.0.0.1", 0), MockAtlasHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, "http://127.0.0.1:{0}".format(port)


def test_atlas_config():
    # URL parsing & scheme validation
    urls = parse_atlas_urls("http://host1:31000/, https://host2:31443 , http://host1:31000")
    assert urls == ["http://host1:31000", "https://host2:31443"], urls
    for bad in ("file:///etc/passwd", "ftp://host:21", "not-a-url", "http://"):
        try:
            parse_atlas_urls(bad)
            raise AssertionError("Expected ValueError for " + bad)
        except ValueError:
            pass

    # Auto-detection from env and temp Cloudera files
    assert detect_atlas_url({"DATADICT_ATLAS_URL": "http://env1:31000/"}, search_dirs=[]) == "http://env1:31000"
    assert detect_atlas_url({"ATLAS_URL": "http://env2:31000"}, search_dirs=[]) == "http://env2:31000"
    with tempfile.TemporaryDirectory() as tmpdir:
        xml_path = os.path.join(tmpdir, "hive-site.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write("<property><name>atlas.rest.address</name>\n<value>http://a1:31000,http://a2:31000</value></property>\n")
        assert detect_atlas_url({}, search_dirs=[tmpdir]) == "http://a1:31000,http://a2:31000"

    # Wildcard matching parity (% / *, literal _, case-insensitive, db.table)
    assert matches_table_filter("dwd_mart", "dwd_prod_info", ["dwd_prod_*"], []) is True
    assert matches_table_filter("dwd_mart", "dwdXprod_info", ["dwd_prod_*"], []) is False
    assert matches_table_filter("ods_fin", "tmp_stage_123", [], ["tmp_stage_*"]) is False
    assert matches_table_filter("ods_fin", "valid", [], ["%_id"]) is True
    assert matches_table_filter("ods_fin", "cust_id", [], ["%_id"]) is False
    assert matches_table_filter("ods_fin", "tbl_a", ["ods_fin.tbl_%"], []) is True

    # Config normalization & persistence
    with tempfile.TemporaryDirectory() as tmpdir:
        store = AtlasConfigStore(os.path.join(tmpdir, "atlas_config.json"))
        initial = store.get_config()
        assert initial["auth_mode"] == "kerberos" and initial["databases"] == [] and initial["max_tables"] == 500
        saved = store.save_config({
            "atlas_url": "http://atlas1:31000/",
            "databases": ["ODS_FIN", "ods_fin", "dwd_mart"],
            "tables": {"default": ["dim_channel", "DIM_CHANNEL"], "empty_db": []},
            "table_exclude_patterns": "tmp_stage_*, %_tmp",
            "max_tables": 99999,
        })
        assert saved["atlas_url"] == "http://atlas1:31000"
        assert saved["databases"] == ["ODS_FIN", "dwd_mart"]
        assert saved["tables"] == {"default": ["dim_channel"]}
        assert saved["max_tables"] == 5000
        assert store.get_config()["updated_at"] is not None


def test_kerberos_auth_init_with_mock():
    created = {}

    class FakeAuth(object):
        def __init__(self, **kwargs):
            created["kwargs"] = kwargs

    fake_mod = types.ModuleType("requests_kerberos")
    fake_mod.HTTPKerberosAuth = FakeAuth
    fake_mod.OPTIONAL = "OPTIONAL_SENTINEL"

    orig_mod = sys.modules.get("requests_kerberos")
    sys.modules["requests_kerberos"] = fake_mod
    try:
        client = AtlasClient("http://atlas-mock:31000", auth_mode="kerberos")
        sess = client._get_session()
        assert isinstance(sess.auth, FakeAuth)
        assert created["kwargs"] == {"mutual_authentication": "OPTIONAL_SENTINEL"}, created["kwargs"]
    finally:
        if orig_mod is None:
            sys.modules.pop("requests_kerberos", None)
        else:
            sys.modules["requests_kerberos"] = orig_mod


def test_atlas_client_and_app_endpoints():
    server, atlas_url = _start_mock_atlas_server(delay_lineage_sec=0.05)
    orig_versions = datadict_app.VERSION_STORE
    orig_cfg = datadict_app.ATLAS_CONFIG_STORE
    orig_sync = datadict_app.ATLAS_SYNC_MANAGER
    orig_factory = datadict_app.ATLAS_CLIENT_FACTORY

    with tempfile.TemporaryDirectory() as tmpdir:
        vstore = VersionStore(os.path.join(tmpdir, "versions"), dd_parser.parse_csv_text)
        cstore = AtlasConfigStore(os.path.join(tmpdir, "versions", "atlas_config.json"))
        smanager = AtlasSyncManager(cstore, vstore, client_factory=lambda u, m: AtlasClient(u, auth_mode=m))
        datadict_app.VERSION_STORE = vstore
        datadict_app.ATLAS_CONFIG_STORE = cstore
        datadict_app.ATLAS_SYNC_MANAGER = smanager
        datadict_app.ATLAS_CLIENT_FACTORY = lambda u, m: AtlasClient(u, auth_mode=m)

        app_server = datadict_app.ThreadingHTTPServer(("127.0.0.1", 0), datadict_app.DataDictHandler)
        app_port = app_server.server_address[1]
        app_thread = threading.Thread(target=app_server.serve_forever, daemon=True)
        app_thread.start()
        try:
            # Static allowlist allows atlas_sync.js and blocks Python / config files
            st_js, _ = _http_req(app_port, "/atlas_sync.js", "GET")
            st_js_h, body_h = _http_req(app_port, "/atlas_sync.js", "HEAD")
            assert st_js == 200 and st_js_h == 200 and body_h == b""
            for blocked in ("/atlas_client.py", "/atlas_config.py", "/atlas_sync.py", "/versions/atlas_config.json"):
                st_b, _ = _http_req(app_port, blocked, "GET")
                assert st_b in (403, 404), (blocked, st_b)

            # Invalid URL scheme rejected
            st_bad, _ = _http_json(app_port, "/api/atlas/config", "POST", {"atlas_url": "file:///etc/passwd"})
            assert st_bad == 400, st_bad

            # Empty whitelist sync rejected
            st_empty, _ = _http_json(app_port, "/api/atlas/sync", "POST", {
                "config": {"atlas_url": atlas_url, "auth_mode": "none", "databases": [], "tables": {}}
            })
            assert st_empty == 400, st_empty

            # Get initial config & test connection
            st_cfg, cfg_res = _http_json(app_port, "/api/atlas/config")
            assert st_cfg == 200 and "dependencies" in cfg_res and "sync_status" in cfg_res

            st_test, test_res = _http_json(app_port, "/api/atlas/test", "POST", {
                "atlas_url": atlas_url,
                "auth_mode": "none",
            })
            assert st_test == 200 and test_res["database_count"] == 3, test_res

            st_dbs, dbs_res = _http_json(app_port, "/api/atlas/databases?atlas_url=" + atlas_url + "&auth_mode=none")
            assert st_dbs == 200 and [d["name"] for d in dbs_res["databases"]] == ["default", "dwd_mart", "ods_fin"]

            st_tbls, tbls_res = _http_json(
                app_port,
                "/api/atlas/tables?db=dwd_mart&q=product&atlas_url=" + atlas_url + "&auth_mode=none",
            )
            assert st_tbls == 200 and [t["name"] for t in tbls_res["tables"]] == ["dwd_product_info"]

            # Save config + trigger sync (whole DBs + exclude pattern + specific table)
            sync_body = {
                "config": {
                    "atlas_url": atlas_url,
                    "auth_mode": "none",
                    "databases": ["ods_fin", "dwd_mart"],
                    "tables": {"default": ["dim_channel", "missing_tbl"]},
                    "table_exclude_patterns": ["tmp_stage_*"],
                    "include_lineage": True,
                    "skip_empty_tables": True,
                    "max_tables": 100,
                },
                "save_config": True,
                "version": "2026-12-23",
            }
            st_sync, sync_res = _http_json(app_port, "/api/atlas/sync", "POST", sync_body)
            assert st_sync == 202 and sync_res["state"] == "running", (st_sync, sync_res)

            # Concurrent sync returns 409
            st_dup, _ = _http_json(app_port, "/api/atlas/sync", "POST", sync_body)
            assert st_dup == 409, st_dup

            # Poll until done
            final_status = None
            for _ in range(100):
                st_poll, poll_res = _http_json(app_port, "/api/atlas/sync/status")
                assert st_poll == 200
                if poll_res["state"] in ("succeeded", "failed"):
                    final_status = poll_res
                    break
                time.sleep(0.05)
            assert final_status is not None and final_status["state"] == "succeeded", final_status
            result = final_status["result"]
            assert result["version"] == "2026-12-23"
            assert result["table_count"] == 3, result
            assert result["skipped_empty_tables"] == 1, result
            assert result["lineage_edge_count"] == 1, result
            assert any("missing_tbl" in w for w in result["warnings"]), result["warnings"]

            # Verify /api/meta reflects exact synced tables, columns, comments, partition keys, deleted filtering, and lineage
            st_meta, meta = _http_json(app_port, "/api/meta")
            assert st_meta == 200 and meta["version"] == "2026-12-23"
            tids = sorted(t["id"] for t in meta["tables"])
            assert tids == ["default.dim_channel", "dwd_mart.dwd_product_info", "ods_fin.ods_order_di"], tids

            ods_cols = [c for c in meta["columns"] if c["table_id"] == "ods_fin.ods_order_di"]
            assert [c["columns"] for c in ods_cols] == ["order_id", "order_amt", "as_of_dt"], ods_cols
            amt_col = [c for c in ods_cols if c["columns"] == "order_amt"][0]
            assert amt_col["data_type"] == "DECIMAL(18,2)"
            assert amt_col["column_comment"] == ""

            dsp_tbl = [t for t in meta["tables"] if t["id"] == "dwd_mart.dwd_product_info"][0]
            assert dsp_tbl["layer"] == "DWD"
            assert "/data/raw/orders" in dsp_tbl["sources"]

            lineage_pairs = [(e["source"], e["target"]) for e in meta["edges"] if e["kind"] == "lineage"]
            assert lineage_pairs == [("ods_fin.ods_order_di", "dwd_mart.dwd_product_info")], lineage_pairs
        finally:
            app_server.shutdown()
            app_server.server_close()
            server.shutdown()
            server.server_close()
            datadict_app.VERSION_STORE = orig_versions
            datadict_app.ATLAS_CONFIG_STORE = orig_cfg
            datadict_app.ATLAS_SYNC_MANAGER = orig_sync
            datadict_app.ATLAS_CLIENT_FACTORY = orig_factory


def test_helpers_and_node_syntax():
    assert parse_qualified_name("db1.tbl_a@cm") == ("db1", "tbl_a")
    assert parse_qualified_name("db1.tbl_a") == ("db1", "tbl_a")

    lin = extract_upstream_lineage("t-self", {
        "guidEntityMap": {
            "t-self": {"guid": "t-self", "typeName": "hive_table", "status": "ACTIVE"},
            "p-1": {"guid": "p-1", "typeName": "Process", "status": "ACTIVE"},
            "p-2": {"guid": "p-2", "typeName": "hive_process", "status": "ACTIVE"},
        },
        "relations": [
            {"fromEntityId": "p-1", "toEntityId": "t-self"},
            {"fromEntityId": "p-2", "toEntityId": "p-1"},
            {"fromEntityId": "t-self", "toEntityId": "p-2"},
        ],
    })
    assert lin["upstream_tables"] == [] and lin["external_sources"] == []

    csv_text, stats = rows_to_csv_text([], {}, skip_empty_tables=True)
    assert stats["table_count"] == 0 and "schema,table,columns" in csv_text

    # Node syntax check on modified/new frontend JS files
    for js_file in ("atlas_sync.js", "app.js"):
        proc = subprocess.run(
            ["node", "--check", os.path.join(BASE_DIR, js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError("node --check failed for {0}:\n{1}".format(js_file, proc.stderr))


def test_raw_count_pagination_and_bisect_and_close():
    closed = []

    class FakeSession(object):
        def __init__(self, idx):
            self.idx = idx

        def close(self):
            closed.append(self.idx)

    counter = {"n": 0}

    def factory(_mode):
        counter["n"] += 1
        return FakeSession(counter["n"])

    client = AtlasClient("http://mock-atlas:31000", auth_mode="none", session_factory=factory)
    # Create sessions in two threads and verify close() closes all of them
    _ = client._get_session()
    t = threading.Thread(target=client._get_session)
    t.start()
    t.join()
    client.close()
    assert sorted(closed) == [1, 2], closed

    # raw_count pagination where one returned entity is from a wrong schema and filtered out
    pages = [
        {
            "entities": [
                {"guid": "g1", "typeName": "hive_table", "attributes": {"name": "t1", "qualifiedName": "dwd_mart.t1@cm"}},
                {"guid": "g-wrong", "typeName": "hive_table", "attributes": {"name": "t_bad", "qualifiedName": "other_db.t_bad@cm"}},
            ],
            "approximateCount": 3,
        },
        {
            "entities": [
                {"guid": "g2", "typeName": "hive_table", "attributes": {"name": "t2", "qualifiedName": "dwd_mart.t2@cm"}},
            ],
            "approximateCount": 3,
        },
    ]
    seen_offsets = []

    class PageClient(object):
        def list_tables(self, db, query="", limit=200, offset=0):
            seen_offsets.append(offset)
            raw = pages[0] if offset == 0 else pages[1]
            ents = raw["entities"]
            # Simulate AtlasClient.list_tables behavior
            kept = [
                {"guid": e["guid"], "schema": e["attributes"]["qualifiedName"].split(".")[0], "name": e["attributes"]["name"]}
                for e in ents
                if e["attributes"]["qualifiedName"].startswith(db + ".")
            ]
            return {
                "database": db,
                "tables": kept,
                "approximate_count": raw["approximateCount"],
                "offset": offset,
                "limit": limit,
                "raw_count": len(ents),
                "has_more": (offset + len(ents)) < raw["approximateCount"],
            }

    resolved, _ = resolve_whitelist_tables(PageClient(), {
        "databases": ["dwd_mart"],
        "tables": {},
        "table_include_patterns": [],
        "table_exclude_patterns": [],
        "max_tables": 50,
    })
    assert seen_offsets == [0, 2], seen_offsets
    assert [r["guid"] for r in resolved] == ["g1", "g2"], resolved

    # fetch_tables_bulk bisection fallback: batch with g-bad returns 500, others succeed
    bisect_calls = []

    class BisectClient(AtlasClient):
        def _request_json(self, method, path, params=None, json_body=None, timeout=None):
            bisect_calls.append((path, params))
            if path == "/api/atlas/v2/entity/bulk":
                guids = [v for k, v in params if k == "guid"]
                if "g-bad" in guids:
                    raise AtlasError("simulated 500", status_code=500)
                return {
                    "entities": [
                        {
                            "guid": g,
                            "status": "ACTIVE",
                            "attributes": {"name": g, "qualifiedName": "dwd_mart." + g + "@cm"},
                            "relationshipAttributes": {"columns": [], "partitionKeys": []},
                        }
                        for g in guids
                    ],
                    "referredEntities": {},
                }
            if path.endswith("/g-bad"):
                raise AtlasError("poison entity", status_code=500)
            gid = path.rsplit("/", 1)[-1]
            return {
                "entity": {
                    "guid": gid,
                    "status": "ACTIVE",
                    "attributes": {"name": gid, "qualifiedName": "dwd_mart." + gid + "@cm"},
                    "relationshipAttributes": {"columns": [], "partitionKeys": []},
                },
                "referredEntities": {},
            }

    bc = BisectClient("http://mock-atlas:31000", auth_mode="none")
    recs, warns = bc.fetch_tables_bulk(["g1", "g2", "g-bad", "g3"], batch_size=4, max_workers=1)
    assert sorted(r["guid"] for r in recs) == ["g1", "g2", "g3"], recs
    assert any("g-bad" in w for w in warns), warns
    assert any("二分重试" in w for w in warns), warns


def test_lineage_circuit_breaker_and_cancel():
    with tempfile.TemporaryDirectory() as tmpdir:
        vstore = VersionStore(os.path.join(tmpdir, "versions"), dd_parser.parse_csv_text)
        cstore = AtlasConfigStore(os.path.join(tmpdir, "versions", "atlas_config.json"))
        cstore.save_config({
            "atlas_url": "http://mock-atlas:31000",
            "auth_mode": "none",
            "databases": ["dwd_mart"],
            "tables": {},
            "include_lineage": True,
            "skip_empty_tables": True,
            "max_tables": 50,
        })

        # 1. Circuit breaker skips remaining slow/failing lineage calls while still saving columns
        lin_calls = {"count": 0}
        lin_lock = threading.Lock()
        closed_flag = {"closed": False}

        class SlowLineageClient(object):
            def list_tables(self, db, query="", limit=200, offset=0):
                tables = [{"guid": "g{0}".format(i), "schema": db, "name": "tbl_{0}".format(i)} for i in range(12)]
                return {"database": db, "tables": tables, "raw_count": len(tables), "has_more": False}

            def fetch_tables_bulk(self, guids, batch_size=8, max_workers=3, progress_cb=None, cancel_event=None):
                recs = [
                    {
                        "guid": g,
                        "schema": "dwd_mart",
                        "table": "tbl_" + g[1:],
                        "layer": "DWD",
                        "columns": [{"name": "id", "data_type": "STRING", "comment": "", "is_partition": False}],
                    }
                    for g in guids
                ]
                if progress_cb:
                    progress_cb(len(guids), len(guids))
                return recs, []

            def fetch_table_lineage(self, guid):
                with lin_lock:
                    lin_calls["count"] += 1
                time.sleep(0.05)
                raise AtlasError("lineage timeout", status_code=504)

            def close(self):
                closed_flag["closed"] = True

        manager = AtlasSyncManager(
            cstore,
            vstore,
            client_factory=lambda u, m: SlowLineageClient(),
            lineage_max_consecutive_failures=3,
        )
        manager.start_sync(version_label="2026-12-23")
        final_st = None
        for _ in range(100):
            st = manager.get_status()
            if st["state"] in ("succeeded", "failed", "cancelled"):
                final_st = st
                break
            time.sleep(0.03)
        assert final_st is not None and final_st["state"] == "succeeded", final_st
        assert closed_flag["closed"] is True
        assert final_st["result"]["table_count"] == 12
        assert final_st["result"]["skipped_lineage_count"] == 12, final_st["result"]
        assert lin_calls["count"] < 12, lin_calls
        assert any("熔断" in w for w in final_st["result"]["warnings"]), final_st["result"]["warnings"]

        # 2. Cancel endpoint cancels an active sync cleanly
        orig_versions = datadict_app.VERSION_STORE
        orig_cfg = datadict_app.ATLAS_CONFIG_STORE
        orig_sync = datadict_app.ATLAS_SYNC_MANAGER
        gate = threading.Event()

        class BlockingClient(SlowLineageClient):
            def fetch_table_lineage(self, guid):
                gate.wait(timeout=2.0)
                return {"upstream_tables": [], "external_sources": []}

        cancel_mgr = AtlasSyncManager(cstore, vstore, client_factory=lambda u, m: BlockingClient())
        datadict_app.VERSION_STORE = vstore
        datadict_app.ATLAS_CONFIG_STORE = cstore
        datadict_app.ATLAS_SYNC_MANAGER = cancel_mgr
        app_server = datadict_app.ThreadingHTTPServer(("127.0.0.1", 0), datadict_app.DataDictHandler)
        app_port = app_server.server_address[1]
        app_thread = threading.Thread(target=app_server.serve_forever, daemon=True)
        app_thread.start()
        try:
            st_c, _ = _http_json(app_port, "/api/atlas/sync/cancel", "POST", {})
            assert st_c == 409, st_c
            st_s, _ = _http_json(app_port, "/api/atlas/sync", "POST", {"version": "cancel-test"})
            assert st_s == 202, st_s
            time.sleep(0.1)
            st_cancel, cancel_res = _http_json(app_port, "/api/atlas/sync/cancel", "POST", {})
            assert st_cancel == 200 and cancel_res["state"] == "running", (st_cancel, cancel_res)
            gate.set()
            cancelled_st = None
            for _ in range(100):
                st_p, p_res = _http_json(app_port, "/api/atlas/sync/status")
                assert st_p == 200
                if p_res["state"] in ("cancelled", "succeeded", "failed"):
                    cancelled_st = p_res
                    break
                time.sleep(0.03)
            assert cancelled_st is not None and cancelled_st["state"] == "cancelled", cancelled_st
        finally:
            gate.set()
            app_server.shutdown()
            app_server.server_close()
            datadict_app.VERSION_STORE = orig_versions
            datadict_app.ATLAS_CONFIG_STORE = orig_cfg
            datadict_app.ATLAS_SYNC_MANAGER = orig_sync


def test_layer_strategies_and_atlas_labels():
    # normalize_layer_rules & match_layer_rule
    rules = normalize_layer_rules("raw_*, stg_* = STG\nmart_db.* -> MART\ncore_db: CORE\n")
    assert len(rules) == 4, rules
    assert match_layer_rule("any_db", "raw_order", rules) == "STG"
    assert match_layer_rule("any_db", "stg_user", rules) == "STG"
    assert match_layer_rule("mart_db", "kpi_1d", rules) == "MART"
    assert match_layer_rule("core_db", "acct", rules) == "CORE"
    assert match_layer_rule("other_db", "plain_tbl", rules) == ""

    # normalize_config validates layer_strategy
    cfg = normalize_config({"layer_strategy": "lineage", "layer_rules": "a_* = A"})
    assert cfg["layer_strategy"] == "lineage" and cfg["layer_rules"] == [{"pattern": "a_*", "layer": "A"}]
    try:
        normalize_config({"layer_strategy": "invalid_mode"})
        raise AssertionError("Expected ValueError for invalid layer_strategy")
    except ValueError:
        pass

    # Atlas 2.x labels extraction fallback when classifications/meanings are empty
    rec = _extract_table_record(
        {
            "guid": "t-lbl",
            "status": "ACTIVE",
            "attributes": {"name": "cust_tbl", "qualifiedName": "db1.cust_tbl@cm"},
            "classifications": [],
            "meanings": [],
            "labels": ["  ", "BRONZE"],
            "relationshipAttributes": {"columns": [], "partitionKeys": []},
        },
        {},
    )
    assert rec is not None and rec["layer"] == "BRONZE", rec

    sample_cols = [{"name": "id", "data_type": "STRING", "comment": "", "is_partition": False}]
    multi_db_recs = [
        {"guid": "g1", "schema": "alpha_db", "table": "t_base", "layer": "", "columns": sample_cols},
        {"guid": "g2", "schema": "beta_db", "table": "t_mid", "layer": "", "columns": sample_cols},
        {"guid": "g3", "schema": "gamma_db", "table": "t_top", "layer": "", "columns": sample_cols},
    ]
    lin_map = {
        "g1": {"upstream_tables": [], "external_sources": []},
        "g2": {"upstream_tables": ["alpha_db.t_base"], "external_sources": []},
        "g3": {"upstream_tables": ["beta_db.t_mid"], "external_sources": []},
    }

    # auto + multi-schema fallback -> schema names
    l_auto, _ = assign_table_layers(multi_db_recs, lin_map, layer_strategy="auto")
    assert l_auto[("alpha_db", "t_base")] == "alpha_db"
    assert l_auto[("beta_db", "t_mid")] == "beta_db"

    # auto + single-schema non-DW prefix fallback -> prefix names (2-token takes first segment)
    single_db_recs = [
        {"guid": "p1", "schema": "analytics", "table": "crm_user", "layer": "", "columns": sample_cols},
        {"guid": "p2", "schema": "analytics", "table": "fin_ledger", "layer": "", "columns": sample_cols},
    ]
    l_single, _ = assign_table_layers(single_db_recs, {}, layer_strategy="auto")
    assert l_single[("analytics", "crm_user")] == "CRM"
    assert l_single[("analytics", "fin_ledger")] == "FIN"

    # 3+ segment table names share first segment -> 2-segment prefix separates subdomains cleanly
    dep_recs = [
        {"guid": "d1", "schema": "banking", "table": "dep_account_cash", "layer": "", "columns": sample_cols},
        {"guid": "d2", "schema": "banking", "table": "dep_account_balance_di", "layer": "", "columns": sample_cols},
        {"guid": "d3", "schema": "banking", "table": "dep_txn_log", "layer": "", "columns": sample_cols},
        {"guid": "d4", "schema": "banking", "table": "plain", "layer": "", "columns": sample_cols},
    ]
    l_dep_auto, _ = assign_table_layers(dep_recs, {}, layer_strategy="auto")
    assert l_dep_auto[("banking", "dep_account_cash")] == "DEP_ACCOUNT"
    assert l_dep_auto[("banking", "dep_account_balance_di")] == "DEP_ACCOUNT"
    assert l_dep_auto[("banking", "dep_txn_log")] == "DEP_TXN"
    assert l_dep_auto[("banking", "plain")] == "OTHER"
    l_dep_pref, _ = assign_table_layers(dep_recs, {}, layer_strategy="prefix")
    assert l_dep_pref[("banking", "dep_account_cash")] == "DEP_ACCOUNT"
    assert l_dep_pref[("banking", "dep_txn_log")] == "DEP_TXN"
    assert l_dep_pref[("banking", "plain")] == "OTHER"

    # schema / prefix / dw_only / custom rules override
    l_schema, _ = assign_table_layers(single_db_recs, {}, layer_strategy="schema")
    assert l_schema[("analytics", "crm_user")] == "analytics"
    l_prefix, _ = assign_table_layers(multi_db_recs, {}, layer_strategy="prefix")
    assert l_prefix[("alpha_db", "t_base")] == "T"
    l_dw, _ = assign_table_layers(multi_db_recs, {}, layer_strategy="dw_only")
    assert l_dw[("alpha_db", "t_base")] == "OTHER"
    l_rule, _ = assign_table_layers(multi_db_recs, lin_map, layer_strategy="auto", layer_rules="beta_db.* = CURATED")
    assert l_rule[("beta_db", "t_mid")] == "CURATED"

    # lineage strategy orders L2 -> L1 -> L0 through parse_csv_text
    csv_lin, _ = rows_to_csv_text(multi_db_recs, lin_map, skip_empty_tables=True, layer_strategy="lineage")
    parsed_lin = dd_parser.parse_csv_text(csv_lin, "atlas_lin.csv")
    assert [l["id"] for l in parsed_lin["layers"]] == ["L2", "L1", "L0"], parsed_lin["layers"]


def test_bulk_resilience_and_circuit_breaker():
    import requests

    # 1. Error classification (ReadTimeout checked before ConnectTimeout/ConnectionError)
    assert _classify_request_exception(requests.exceptions.ReadTimeout("Read timed out.")) == "read_timeout"
    assert _classify_request_exception(requests.exceptions.ConnectTimeout("Connect timed out.")) == "unreachable"
    assert _classify_request_exception(requests.exceptions.ConnectionError("[Errno 111] Connection refused")) == "unreachable"
    assert _classify_request_exception(
        requests.exceptions.ConnectionError("('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")
    ) == "connection_reset"
    assert _classify_request_exception(requests.exceptions.RequestException("unexpected socket error")) == "network"

    def _make_entity(gid):
        return {
            "guid": gid,
            "status": "ACTIVE",
            "attributes": {"name": gid, "qualifiedName": "dwd_mart." + gid + "@cm"},
            "relationshipAttributes": {
                "columns": [{"guid": "c-" + gid, "entityStatus": "ACTIVE", "relationshipStatus": "ACTIVE"}],
                "partitionKeys": [],
            },
        }

    def _make_col_ref(gid):
        return {
            "c-" + gid: {
                "guid": "c-" + gid,
                "status": "ACTIVE",
                "attributes": {"name": "id", "type": "string", "comment": "", "position": 0},
            }
        }

    # 2. Adaptive batch shrink + concurrency downshift on read_timeout
    lock = threading.Lock()
    timeout_calls = []

    class ReadTimeoutClient(AtlasClient):
        def _request_json(self, method, path, params=None, json_body=None, timeout=None):
            if path == "/api/atlas/v2/entity/bulk":
                guids = [v for k, v in params if k == "guid"]
                with lock:
                    timeout_calls.append(list(guids))
                if len(guids) >= 4:
                    raise AtlasError("Read timed out", error_kind="read_timeout")
                refs = {}
                for g in guids:
                    refs.update(_make_col_ref(g))
                return {"entities": [_make_entity(g) for g in guids], "referredEntities": refs}
            gid = path.rsplit("/", 1)[-1]
            with lock:
                timeout_calls.append([gid])
            return {"entity": _make_entity(gid), "referredEntities": _make_col_ref(gid)}

    rt_guids = ["t{0}".format(i) for i in range(12)]
    rtc = ReadTimeoutClient("http://mock-atlas:31000", auth_mode="none", retry_delay_sec=0)
    rt_recs, _ = rtc.fetch_tables_bulk(rt_guids, batch_size=4, max_workers=2)
    assert sorted(r["guid"] for r in rt_recs) == sorted(rt_guids), rt_recs
    tail_guids = set(["t8", "t9", "t10", "t11"])
    tail_sizes = [len(call) for call in timeout_calls if any(g in tail_guids for g in call)]
    assert tail_sizes and max(tail_sizes) <= 2, (tail_sizes, timeout_calls)

    # 3. connection_reset single-retry recovery (no bisecting or single-entity calls)
    reset_stats = {"bulk": 0, "single": 0}

    class ResetRecoverClient(AtlasClient):
        def _request_json(self, method, path, params=None, json_body=None, timeout=None):
            if path == "/api/atlas/v2/entity/bulk":
                reset_stats["bulk"] += 1
                if reset_stats["bulk"] == 1:
                    raise AtlasError("RemoteDisconnected", error_kind="connection_reset")
                guids = [v for k, v in params if k == "guid"]
                refs = {}
                for g in guids:
                    refs.update(_make_col_ref(g))
                return {"entities": [_make_entity(g) for g in guids], "referredEntities": refs}
            reset_stats["single"] += 1
            raise AssertionError("Unexpected single-entity call: " + path)

    rr_guids = ["r0", "r1", "r2", "r3"]
    rrc = ResetRecoverClient("http://mock-atlas:31000", auth_mode="none", retry_delay_sec=0)
    rr_recs, rr_warns = rrc.fetch_tables_bulk(rr_guids, batch_size=4, max_workers=1)
    assert sorted(r["guid"] for r in rr_recs) == sorted(rr_guids), rr_recs
    assert rr_warns == [], rr_warns
    assert reset_stats == {"bulk": 2, "single": 0}, reset_stats

    # 4. unreachable skips bisecting, trips bulk circuit breaker, and prevents saving truncated snapshot
    with tempfile.TemporaryDirectory() as tmpdir:
        vstore = VersionStore(os.path.join(tmpdir, "versions"), dd_parser.parse_csv_text)
        cstore = AtlasConfigStore(os.path.join(tmpdir, "versions", "atlas_config.json"))
        cstore.save_config({
            "atlas_url": "http://mock-atlas:31000",
            "auth_mode": "none",
            "databases": ["dwd_mart"],
            "tables": {},
            "include_lineage": False,
            "skip_empty_tables": True,
            "max_tables": 50,
        })
        unreach_stats = {"bulk": 0, "single": 0, "attempts": {}}
        first_chunk_done = threading.Event()
        u_lock = threading.Lock()
        u_guids = ["u{0}".format(i) for i in range(20)]

        class UnreachableClient(AtlasClient):
            def list_tables(self, db, query="", limit=200, offset=0):
                tbls = [{"guid": g, "schema": db, "name": g} for g in u_guids]
                return {"database": db, "tables": tbls, "raw_count": len(tbls), "has_more": False}

            def _request_json(self, method, path, params=None, json_body=None, timeout=None):
                if path == "/api/atlas/v2/entity/bulk":
                    guids = tuple(v for k, v in params if k == "guid")
                    with u_lock:
                        unreach_stats["bulk"] += 1
                    if "u0" in guids:
                        refs = {}
                        for g in guids:
                            refs.update(_make_col_ref(g))
                        res = {"entities": [_make_entity(g) for g in guids], "referredEntities": refs}
                        first_chunk_done.set()
                        return res
                    # Ensure chunk 0 completes cleanly before subsequent chunks fail.
                    first_chunk_done.wait(timeout=1.0)
                    with u_lock:
                        cnt = unreach_stats["attempts"].get(guids, 0) + 1
                        unreach_stats["attempts"][guids] = cnt
                    if cnt == 1:
                        raise AtlasError("RemoteDisconnected", error_kind="connection_reset")
                    raise AtlasError("Connection refused", error_kind="unreachable")
                with u_lock:
                    unreach_stats["single"] += 1
                raise AssertionError("Unexpected single-entity call during unreachable outage: " + path)

        mgr = AtlasSyncManager(
            cstore,
            vstore,
            client_factory=lambda u, m: UnreachableClient(u, auth_mode=m, retry_delay_sec=0),
        )
        mgr.start_sync(version_label="should-not-save")
        final_st = None
        for _ in range(100):
            st = mgr.get_status()
            if st["state"] in ("succeeded", "failed", "cancelled"):
                final_st = st
                break
            time.sleep(0.03)
        assert final_st is not None and final_st["state"] == "failed", final_st
        assert "连接中断" in (final_st["error"] or ""), final_st
        assert unreach_stats["single"] == 0, unreach_stats
        assert unreach_stats["bulk"] == 5, unreach_stats
        assert vstore.list_entries() == [], vstore.list_entries()

    # 5. auth (401) fails fast without bisecting
    auth_calls = {"count": 0}

    class AuthFailClient(AtlasClient):
        def _request_json(self, method, path, params=None, json_body=None, timeout=None):
            auth_calls["count"] += 1
            raise AtlasError("Atlas 认证失败 (401)", status_code=401, error_kind="auth")

    afc = AuthFailClient("http://mock-atlas:31000", auth_mode="none", retry_delay_sec=0)
    try:
        afc.fetch_tables_bulk(["a0", "a1", "a2", "a3"], batch_size=4, max_workers=1)
        raise AssertionError("Expected AtlasError for 401")
    except AtlasError as exc:
        assert exc.status_code == 401 and exc.error_kind == "auth", exc
    assert auth_calls["count"] == 1, auth_calls

    # 6. Isolated single-entity 500 error still succeeds and reports failed_table_count == 1
    with tempfile.TemporaryDirectory() as tmpdir:
        vstore = VersionStore(os.path.join(tmpdir, "versions"), dd_parser.parse_csv_text)
        cstore = AtlasConfigStore(os.path.join(tmpdir, "versions", "atlas_config.json"))
        cstore.save_config({
            "atlas_url": "http://mock-atlas:31000",
            "auth_mode": "none",
            "databases": ["dwd_mart"],
            "tables": {},
            "include_lineage": False,
            "skip_empty_tables": True,
            "max_tables": 50,
        })
        iso_guids = ["s0", "s1", "s-bad", "s3"]

        class IsolatedErrorClient(AtlasClient):
            def list_tables(self, db, query="", limit=200, offset=0):
                tbls = [{"guid": g, "schema": db, "name": g} for g in iso_guids]
                return {"database": db, "tables": tbls, "raw_count": len(tbls), "has_more": False}

            def _request_json(self, method, path, params=None, json_body=None, timeout=None):
                if path == "/api/atlas/v2/entity/bulk":
                    guids = [v for k, v in params if k == "guid"]
                    if "s-bad" in guids:
                        raise AtlasError("simulated 500", status_code=500, error_kind="http")
                    refs = {}
                    for g in guids:
                        refs.update(_make_col_ref(g))
                    return {"entities": [_make_entity(g) for g in guids], "referredEntities": refs}
                gid = path.rsplit("/", 1)[-1]
                if gid == "s-bad":
                    raise AtlasError("poison entity", status_code=500, error_kind="http")
                return {"entity": _make_entity(gid), "referredEntities": _make_col_ref(gid)}

        iso_mgr = AtlasSyncManager(
            cstore,
            vstore,
            client_factory=lambda u, m: IsolatedErrorClient(u, auth_mode=m, retry_delay_sec=0),
        )
        iso_mgr.start_sync(version_label="iso-test")
        iso_st = None
        for _ in range(100):
            st = iso_mgr.get_status()
            if st["state"] in ("succeeded", "failed", "cancelled"):
                iso_st = st
                break
            time.sleep(0.03)
        assert iso_st is not None and iso_st["state"] == "succeeded", iso_st
        assert iso_st["result"]["table_count"] == 3, iso_st["result"]
        assert iso_st["result"]["failed_table_count"] == 1, iso_st["result"]
        assert "拉取失败" in iso_st["message"], iso_st["message"]

    # 7. Gentle low-pressure defaults and cancellable inter-batch pacing
    assert BULK_BATCH_SIZE == 3, BULK_BATCH_SIZE
    assert BULK_MAX_WORKERS == 1, BULK_MAX_WORKERS
    assert LINEAGE_MAX_WORKERS == 1, LINEAGE_MAX_WORKERS
    default_cli = _default_client_factory("http://mock-atlas:31000", "none")
    assert default_cli.timeout == 60.0, default_cli.timeout
    assert default_cli.lineage_timeout == 15.0, default_cli.lineage_timeout
    assert default_cli.retry_delay_sec == 2.5, default_cli.retry_delay_sec
    assert default_cli.request_interval_sec == 0.3, default_cli.request_interval_sec

    class PacingClient(AtlasClient):
        def _request_json(self, method, path, params=None, json_body=None, timeout=None):
            gid = path.rsplit("/", 1)[-1]
            return {"entity": _make_entity(gid), "referredEntities": _make_col_ref(gid)}

    cancel_ev = threading.Event()
    pc = PacingClient("http://mock-atlas:31000", auth_mode="none", request_interval_sec=5.0)
    timer = threading.Timer(0.05, cancel_ev.set)
    timer.start()
    t0 = time.monotonic()
    try:
        p_recs, _ = pc.fetch_tables_bulk(["p0", "p1"], batch_size=1, max_workers=1, cancel_event=cancel_ev)
    finally:
        timer.cancel()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, elapsed
    assert [r["guid"] for r in p_recs] == ["p0"], p_recs


def main():
    test_atlas_config()
    test_kerberos_auth_init_with_mock()
    test_atlas_client_and_app_endpoints()
    test_raw_count_pagination_and_bisect_and_close()
    test_bulk_resilience_and_circuit_breaker()
    test_lineage_circuit_breaker_and_cancel()
    test_layer_strategies_and_atlas_labels()
    test_helpers_and_node_syntax()
    print("ALL ATLAS SYNC CHECKS PASSED")


if __name__ == "__main__":
    main()
