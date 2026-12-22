# -*- coding: utf-8 -*-
import http.client
import json
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request

import app as datadict_app
import parser as dd_parser
from version_store import VersionStore, extract_version_info

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _http_req(port, path, method="GET", body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = dict(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, raw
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
    parsed = json.loads(raw.decode("utf-8")) if raw else {}
    return status, parsed


def test_parser_infer_layer():
    assert dd_parser.infer_layer("dw_mart", "dwd_from_ods_order") == "DWD"
    assert dd_parser.infer_layer("ods_trade", "t_order") == "ODS"
    assert dd_parser.infer_layer("dw", "dws_user_summary") == "DWS"
    assert dd_parser.infer_layer("ads_bi", "kpi_board") == "ADS"
    # No banking or SAS false positives
    assert dd_parser.infer_layer("analytics", "prod_metrics") == "OTHER"
    assert dd_parser.infer_layer("app_cfg", "custom_cfg") == "OTHER"
    assert dd_parser.infer_layer("sas", "foo") == "OTHER"
    assert dd_parser.infer_layer("analytics", "transaction_log") == "OTHER"


def test_parser_normalize_row():
    row = dd_parser.normalize_row({
        "库名": "dwd_core",
        "表名": "dwd_user_di",
        "字段名": "user_id",
        "数据类型": "BIGINT",
        "字段注释": "用户ID",
    })
    assert row["schema"] == "dwd_core"
    assert row["table"] == "dwd_user_di"
    assert row["columns"] == "user_id"
    assert row["data_type"] == "BIGINT"
    assert row["column_comment"] == "用户ID"

    # Empty canonical header does not overwrite non-empty alias; non-empty canonical wins
    row2 = dd_parser.normalize_row({
        "type": "STRING",
        "data_type": "",
        "comment": "alias comment",
        "column_comment": "canonical comment",
    })
    assert row2["data_type"] == "STRING"
    assert row2["column_comment"] == "canonical comment"

    row3 = dd_parser.normalize_row({
        "column_comment": "canonical first",
        "comment": "alias later",
    })
    assert row3["column_comment"] == "canonical first"


def test_parser_dedup_lineage_layers_and_keys():
    csv_text = "\n".join([
        "schema,table,columns,column_comment,data_type,source,logic_desc,layer,upstream",
        "ods,order,order_id,订单ID,BIGINT,,,,",
        "ods,order_item,item_id,明细ID,BIGINT,,,,",
        "ods,order_item,order_id,,BIGINT,,,,",
        "ods,order_item,ORDER_ID,关联订单ID,BIGINT,ods.order_item_src,,",
        "dwd,dwd_fact_order,fact_id,事实ID,BIGINT,ods.order_item,from ods_order_info_di.order_id,,",
        "raw_ext,ods_order_info_di,order_id,原订单ID,BIGINT,,,,",
        "mart,custom_tbl,device_id,设备ID,STRING,,,CustomDomain,",
        "mart,session_tbl,deviceid,设备ID,STRING,,,CustomDomain,",
        "mart,org_tbl_a,org_id,组织ID,STRING,,,DWS,",
        "mart,org_tbl_b,org_id,组织ID,STRING,,,ADS,",
        "mart,flag_tbl_a,valid,有效,INT,,,DIM,",
        "mart,flag_tbl_b,status_cd,状态,STRING,,,OTHER,",
        "mart,flag_tbl_b,valid,有效,INT,,,OTHER,",
        "mart,flag_tbl_a,status_cd,状态,STRING,,,DIM,",
    ])
    parsed = dd_parser.parse_csv_text(csv_text, "test.csv")

    # Deduped column count for ods.order_item: item_id + order_id (not 3)
    order_item_tbl = [t for t in parsed["tables"] if t["id"] == "ods.order_item"][0]
    assert order_item_tbl["column_count"] == 2
    assert order_item_tbl["commented_count"] == 2
    assert order_item_tbl["comment_coverage"] == 100.0
    assert "ods.order_item_src" in order_item_tbl["sources"]

    # Lineage word boundary: ods.order_item does NOT match ods.order; ods_order_info_di.order_id DOES match
    lineage_pairs = set((e["source"], e["target"]) for e in parsed["edges"] if e["kind"] == "lineage")
    assert ("ods.order_item", "dwd.dwd_fact_order") in lineage_pairs
    assert ("raw_ext.ods_order_info_di", "dwd.dwd_fact_order") in lineage_pairs
    assert ("ods.order", "dwd.dwd_fact_order") not in lineage_pairs

    # Mixed DW + custom layer ordering keeps ADS -> DWS -> DWD -> DIM -> ODS -> custom -> OTHER
    layer_ids = [l["id"] for l in parsed["layers"]]
    assert layer_ids == ["ADS", "DWS", "DWD", "DIM", "ODS", "CustomDomain", "OTHER"], layer_ids

    # Key heuristics
    assert dd_parser.is_candidate_key_column("device_id") is True
    assert dd_parser.is_candidate_key_column("deviceid") is True
    assert dd_parser.is_candidate_key_column("org_id") is True
    assert dd_parser.is_candidate_key_column("valid") is False
    assert dd_parser.is_candidate_key_column("status_cd") is False

    key_cols = set(k for e in parsed["edges"] if e["kind"] == "key" for k in e["keys"])
    assert "org_id" in key_cols
    assert "valid" not in key_cols
    assert "status_cd" not in key_cols


def test_version_store():
    v_bad_year = extract_version_info("dump_0001_01_01.csv")
    assert not v_bad_year["sort_key"].startswith("1:"), v_bad_year
    v_date = extract_version_info("Data_Dict_2026-12-10.csv")
    assert v_date["id"] == "2026-12-10" and v_date["sort_key"] == "1:2026-12-10"
    v_semver = extract_version_info("dict_v1.2.csv")
    assert v_semver["id"] == "v1.2" and v_semver["sort_key"] == "2:0001.0002"

    with tempfile.TemporaryDirectory() as tmpdir:
        store = VersionStore(tmpdir, dd_parser.parse_csv_text)

        # Path traversal guard
        try:
            store._safe_csv_path("../escape.csv")
            raise AssertionError("Expected ValueError for path traversal")
        except ValueError:
            pass

        csv_v2 = "\n".join([
            "schema,table,columns,column_comment,data_type",
            "ods,t1,a,col a,STRING",
            "ods,t1,b,col b,STRING",
            "ods,t2,x,col x,STRING",
            "ods,t2,X,dup x,STRING",
        ])
        csv_v1 = "\n".join([
            "schema,table,columns,column_comment,data_type",
            "ods,t1,a,col a,STRING",
        ])
        # Out-of-order upload: v2 first, then v1
        vid2 = store.save_version(csv_v2, "dict_2026-12-20.csv")
        vid1 = store.save_version(csv_v1, "dict_2026-12-10.csv")
        assert (vid1, vid2) == ("2026-12-10", "2026-12-20")

        payload_v2 = store.build_payload(vid2)
        t1 = [t for t in payload_v2["tables"] if t["id"] == "ods.t1"][0]
        t2 = [t for t in payload_v2["tables"] if t["id"] == "ods.t2"][0]
        assert t1["added_in"] == "2026-12-10"
        assert t1["new_columns_in_version"] == 1
        assert t2["added_in"] == "2026-12-20"
        assert t2["is_new_in_version"] is True

        diff = store.compute_diff(vid1, vid2)
        assert diff["summary"]["added_tables"] == 1
        assert diff["summary"]["added_columns_on_existing"] == 1
        # Deduplicated t2 count is 1, so total_added_columns = 1 + 1 = 2
        assert diff["summary"]["total_added_columns"] == 2

        # Re-uploading non-date version preserves sort_key and filename
        store.save_version(csv_v1, "alpha_release.csv")
        store.save_version(csv_v2, "beta_release.csv")
        entries_before = {e["id"]: e for e in store.list_entries()}
        sk_alpha = entries_before["alpha_release"]["sort_key"]
        file_alpha = entries_before["alpha_release"]["file"]
        assert sk_alpha.startswith("3:")
        store.save_version(csv_v2, "alpha_release.csv")
        entries_after = {e["id"]: e for e in store.list_entries()}
        assert entries_after["alpha_release"]["sort_key"] == sk_alpha
        assert entries_after["alpha_release"]["file"] == file_alpha

        # Delete active version falls back to remaining latest
        store.set_active_version("beta_release")
        next_active = store.delete_version("beta_release")
        assert next_active is not None and next_active != "beta_release"


def test_app_listen_addr_and_http():
    assert datadict_app.resolve_listen_addr({}) == ("127.0.0.1", 8080)
    assert datadict_app.resolve_listen_addr({"CDSW_APP_PORT": "8090", "PORT": "8080"}) == ("127.0.0.1", 8090)
    assert datadict_app.resolve_listen_addr({"PORT": "9000"}) == ("127.0.0.1", 9000)
    assert datadict_app.resolve_listen_addr({"HOST": "0.0.0.0", "CDSW_APP_PORT": "8090"}) == ("0.0.0.0", 8090)

    orig_versions = datadict_app.VERSION_STORE
    orig_sample = datadict_app.SAMPLE_CSV
    orig_max_json = datadict_app.MAX_JSON_BYTES
    with tempfile.TemporaryDirectory() as tmpdir:
        datadict_app.VERSION_STORE = VersionStore(os.path.join(tmpdir, "versions"), dd_parser.parse_csv_text)
        datadict_app.MAX_JSON_BYTES = 128
        server = datadict_app.ThreadingHTTPServer(("127.0.0.1", 0), datadict_app.DataDictHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Health check & CML root probes
            for path in ("/healthz", "/", "/?probe=1", "/index.html", "/utils.js", "/label_engine.js", "/style.css"):
                st_get, _ = _http_req(port, path, "GET")
                st_head, head_body = _http_req(port, path, "HEAD")
                assert st_get == 200, (path, st_get)
                assert st_head == 200 and head_body == b"", (path, st_head)

            # Static allowlist blocks sensitive files and directories (GET & HEAD)
            for blocked in ("/app.py", "/versions/manifest.json", "/.git/config", "/versions/", "/sample_data.csv"):
                st_get, _ = _http_req(port, blocked, "GET")
                st_head, _ = _http_req(port, blocked, "HEAD")
                assert st_get in (403, 404), (blocked, st_get)
                assert st_head in (403, 404), (blocked, st_head)

            # Missing sample_data.csv gracefully returns empty payload
            datadict_app.SAMPLE_CSV = os.path.join(tmpdir, "does_not_exist.csv")
            st, empty_meta = _http_json(port, "/api/meta")
            assert st == 200 and empty_meta["stats"]["table_count"] == 0

            # Upload, list, diff, select, delete, reset
            csv1 = "schema,table,columns,column_comment,data_type\nods,t1,c1,comment,STRING\n"
            csv2 = "schema,table,columns,column_comment,data_type\nods,t1,c1,comment,STRING\nods,t1,c2,comment2,INT\n"
            st, up1 = _http_json(port, "/api/upload", "POST", csv1.encode("utf-8"), {"X-Filename": "d_2026-12-01.csv"})
            assert st == 200 and up1["version"] == "2026-12-01"
            st, up2 = _http_json(port, "/api/upload", "POST", csv2.encode("utf-8"), {"X-Filename": "d_2026-12-02.csv"})
            assert st == 200 and up2["version"] == "2026-12-02"

            st, vers = _http_json(port, "/api/versions")
            assert st == 200 and len(vers["versions"]) == 2 and vers["active_version"] == "2026-12-02"

            st, diff = _http_json(port, "/api/versions/diff?from=2026-12-01&to=2026-12-02")
            assert st == 200 and diff["summary"]["added_columns_on_existing"] == 1

            st, sel = _http_json(port, "/api/versions/select", "POST", {"version": "2026-12-01"})
            assert st == 200 and sel["version"] == "2026-12-01"

            st, reset_res = _http_json(port, "/api/reset", "POST")
            assert st == 200 and reset_res["version"] is None

            st, del_res = _http_json(port, "/api/versions/delete", "POST", {"version": "2026-12-01"})
            assert st == 200

            # Invalid Content-Length -> 400; oversized body -> 413
            st_bad_cl, _ = _http_json(port, "/api/versions/select", "POST", b"{}", {"Content-Length": "abc"})
            assert st_bad_cl == 400, st_bad_cl
            big_body = json.dumps({"version": "x" * 200}).encode("utf-8")
            st_big, _ = _http_json(port, "/api/versions/select", "POST", big_body)
            assert st_big == 413, st_big
        finally:
            server.shutdown()
            server.server_close()
            datadict_app.VERSION_STORE = orig_versions
            datadict_app.SAMPLE_CSV = orig_sample
            datadict_app.MAX_JSON_BYTES = orig_max_json


def test_node_utils_and_engine_parity():
    js_script = r"""
const assert = require("assert");
const utils = require(process.argv[1]);
const engine = require(process.argv[2]);
const statsUi = require(process.argv[3]);

assert.strictEqual(utils.escapeHtml("MAP<STRING,STRING>"), "MAP&lt;STRING,STRING&gt;");
assert.strictEqual(utils.escapeHtml("a'b\"c&d"), "a&#39;b&quot;c&amp;d");

// Must NOT corrupt HTML entities when searching "lt" or "gt"
const hlLt = utils.highlightText("ARRAY<STRING>", "lt");
assert.strictEqual(hlLt, "ARRAY&lt;STRING&gt;");
assert.ok(!hlLt.includes("&<mark>lt</mark>;"));

// Searching "<string>" highlights the raw match and escapes it safely
const hlTag = utils.highlightText("ARRAY<STRING>", "<string>");
assert.strictEqual(hlTag, "ARRAY<mark>&lt;STRING&gt;</mark>");

// Searching "&" matches and escapes properly
const hlAmp = utils.highlightText("a & b", "&");
assert.strictEqual(hlAmp, "a <mark>&amp;</mark> b");

// Re-export parity between label_engine.js and label_stats.js
for (const fnName of [
  "parsePatterns",
  "compilePattern",
  "matchesTablePattern",
  "matchesAntiJoin",
  "evaluateLabelRule",
  "sortResultRows",
  "exportRowsToTsv",
  "exportRowsToCsv"
]) {
  assert.strictEqual(typeof engine[fnName], "function");
  assert.strictEqual(statsUi[fnName], engine[fnName], "Mismatch for " + fnName);
}

console.log("NODE_CORE_OK");
"""
    proc = subprocess.run(
        [
            "node",
            "-e",
            js_script,
            os.path.join(BASE_DIR, "utils.js"),
            os.path.join(BASE_DIR, "label_engine.js"),
            os.path.join(BASE_DIR, "label_stats.js"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError("Node core check failed:\nSTDOUT: {0}\nSTDERR: {1}".format(proc.stdout, proc.stderr))
    assert "NODE_CORE_OK" in proc.stdout


def test_node_scene3d_layout():
    js_script = r"""
const assert = require("assert");
const HiveScene3D = require(process.argv[1]);

function minPairDist(nodes) {
  let minD = Infinity;
  for (let i = 0; i < nodes.length; i++) {
    for (let j = i + 1; j < nodes.length; j++) {
      const d = Math.hypot(
        nodes[i].tx - nodes[j].tx,
        nodes[i].ty - nodes[j].ty,
        nodes[i].tz - nodes[j].tz
      );
      if (d < minD) minD = d;
    }
  }
  return minD;
}

function assertFinite(nodes) {
  for (const n of nodes) {
    assert.ok(Number.isFinite(n.tx) && Number.isFinite(n.ty) && Number.isFinite(n.tz));
  }
}

function makeScene(nodes, layout, layers) {
  return {
    nodes,
    layout,
    layers: layers || [],
    layerColors: {},
    activeStrata: [],
    activeClusters: [],
    sceneRadius: 220,
    _placeFibonacciSphere: HiveScene3D.prototype._placeFibonacciSphere,
    _placeConcentricRings: HiveScene3D.prototype._placeConcentricRings
  };
}

// 1. 49 tables all in 1 layer (OTHER) -> Fibonacci sphere
const nodes1 = Array.from({ length: 49 }, (_, i) => ({
  id: "db.t" + i, schema: "db", table: "t" + i, layer: "OTHER", prefix: "t_*", primary_source: "Unknown"
}));
const s1 = makeScene(nodes1, "layer", [{ id: "OTHER", label: "OTHER", color: "#94a3b8" }]);
HiveScene3D.prototype.computeTargets.call(s1);
assertFinite(s1.nodes);
const ys1 = s1.nodes.map(n => n.ty);
const minD1 = minPairDist(s1.nodes);
assert.ok(s1.sceneRadius > 260, "sceneRadius=" + s1.sceneRadius);
assert.ok(Math.max(...ys1) - Math.min(...ys1) > 300, "ySpan=" + (Math.max(...ys1) - Math.min(...ys1)));
assert.ok(minD1 > 90, "minD1=" + minD1);

// 2. 49 tables across 5 layers (including dense 25-table layer)
const layerSizes = [
  ["ADS", 4], ["DWS", 6], ["DWD", 25], ["DIM", 6], ["ODS", 8]
];
const nodes2 = [];
let idx2 = 0;
for (const [lid, cnt] of layerSizes) {
  for (let k = 0; k < cnt; k++) {
    nodes2.push({ id: "db.t" + idx2, schema: "db", table: "t" + idx2, layer: lid, prefix: "t_*", primary_source: "s" + (k % 3) });
    idx2++;
  }
}
const s2 = makeScene(nodes2, "layer", layerSizes.map(([id]) => ({ id, label: id, color: "#38bdf8" })));
HiveScene3D.prototype.computeTargets.call(s2);
assertFinite(s2.nodes);
const minD2 = minPairDist(s2.nodes);
assert.strictEqual(s2.activeStrata.length, 5);
assert.ok(minD2 > 60, "minD2=" + minD2);

// 3. 49 tables in 1 schema -> centered around origin with Fibonacci sphere
const nodes3 = Array.from({ length: 49 }, (_, i) => ({
  id: "only_schema.t" + i, schema: "only_schema", table: "t" + i, layer: "OTHER", prefix: "t_*", primary_source: "Unknown"
}));
const s3 = makeScene(nodes3, "schema", []);
HiveScene3D.prototype.computeTargets.call(s3);
assertFinite(s3.nodes);
const avgX3 = s3.nodes.reduce((a, n) => a + n.tx, 0) / s3.nodes.length;
const minD3 = minPairDist(s3.nodes);
assert.ok(Math.abs(avgX3) < 30, "avgX3=" + avgX3);
assert.ok(minD3 > 90, "minD3=" + minD3);
assert.strictEqual(s3.activeClusters.length, 1);

// 4. 49 tables across 5 schemas -> 5 separated clusters
const nodes4 = Array.from({ length: 49 }, (_, i) => ({
  id: "s" + (i % 5) + ".t" + i, schema: "s" + (i % 5), table: "t" + i, layer: "OTHER", prefix: "t_*", primary_source: "Unknown"
}));
const s4 = makeScene(nodes4, "schema", []);
HiveScene3D.prototype.computeTargets.call(s4);
assertFinite(s4.nodes);
const minD4 = minPairDist(s4.nodes);
assert.strictEqual(s4.activeClusters.length, 5);
assert.ok(minD4 > 40, "minD4=" + minD4);

console.log(
  "SCENE3D_OK minD1=" + minD1.toFixed(1) +
  " minD2=" + minD2.toFixed(1) +
  " minD3=" + minD3.toFixed(1) +
  " minD4=" + minD4.toFixed(1)
);
"""
    proc = subprocess.run(
        ["node", "-e", js_script, os.path.join(BASE_DIR, "scene3d.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError("Node scene3d check failed:\nSTDOUT: {0}\nSTDERR: {1}".format(proc.stdout, proc.stderr))
    assert "SCENE3D_OK" in proc.stdout


def main():
    test_parser_infer_layer()
    test_parser_normalize_row()
    test_parser_dedup_lineage_layers_and_keys()
    test_version_store()
    test_app_listen_addr_and_http()
    test_node_utils_and_engine_parity()
    test_node_scene3d_layout()
    print("ALL CORE CHECKS PASSED")


if __name__ == "__main__":
    main()
