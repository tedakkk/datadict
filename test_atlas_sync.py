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
from atlas_client import AtlasClient, AtlasError, extract_upstream_lineage, parse_qualified_name
from atlas_config import (
    AtlasConfigStore,
    detect_atlas_url,
    matches_table_filter,
    normalize_config,
    parse_atlas_urls,
)
from atlas_sync import AtlasSyncManager, resolve_whitelist_tables, rows_to_csv_text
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


def main():
    test_atlas_config()
    test_kerberos_auth_init_with_mock()
    test_atlas_client_and_app_endpoints()
    test_helpers_and_node_syntax()
    print("ALL ATLAS SYNC CHECKS PASSED")


if __name__ == "__main__":
    main()
