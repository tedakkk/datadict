# -*- coding: utf-8 -*-
import json
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request

import app as datadict_app
from filter_store import FilterRuleStore, normalize_pattern_list

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def test_normalize_pattern_list():
    assert normalize_pattern_list(None) == []
    assert normalize_pattern_list("") == []
    assert normalize_pattern_list(
        " 'as_of_dt', 'last_update_date' , \"rmno\"\nCUSTOMERID; as_of_dt，'%_id' "
    ) == ["as_of_dt", "last_update_date", "rmno", "CUSTOMERID", "%_id"]
    assert normalize_pattern_list(["'a'", "A", "  \"b\"  ", ""]) == ["a", "b"]


def test_filter_rule_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        rules_path = os.path.join(tmpdir, "nested", "filter_rules.json")
        store = FilterRuleStore(rules_path)
        assert store.list_rules() == {"active_rule_id": None, "rules": []}

        try:
            store.save_rule({"name": "   "})
            raise AssertionError("Expected ValueError for blank name")
        except ValueError:
            pass

        saved1 = store.save_rule({
            "name": "Rule One",
            "description": "first",
            "table_include": "'biz_account%', biz_customer%",
            "table_exclude": ["biz_customer_campaign"],
            "col_exclude": "'as_of_dt','last_update_date','rmno','customerid','%_id'",
            "anti_join_enabled": False,
            "anti_join_patterns": "ref_imh",
        })
        r1 = saved1["rule"]
        assert r1["id"].startswith("rule_")
        assert saved1["active_rule_id"] == r1["id"]
        assert r1["table_include"] == ["biz_account%", "biz_customer%"]
        assert r1["col_exclude"] == ["as_of_dt", "last_update_date", "rmno", "customerid", "%_id"]

        created_at = r1["created_at"]
        updated = store.save_rule({
            "id": r1["id"],
            "name": "Rule One Edited",
            "table_include": "biz_account%, biz_customer%, biz_product%",
            "anti_join_enabled": True,
            "anti_join_patterns": ["ref_imh"],
        })
        assert len(updated["rules"]) == 1
        assert updated["rule"]["id"] == r1["id"]
        assert updated["rule"]["created_at"] == created_at
        assert updated["rule"]["name"] == "Rule One Edited"
        assert updated["rule"]["anti_join_enabled"] is True

        saved2 = store.save_rule({"name": "Rule Two", "schema_include": "dwd_%"})
        r2 = saved2["rule"]
        assert saved2["active_rule_id"] == r2["id"]
        assert len(saved2["rules"]) == 2

        # Reload from disk
        reloaded = FilterRuleStore(rules_path)
        listed = reloaded.list_rules()
        assert listed["active_rule_id"] == r2["id"]
        assert len(listed["rules"]) == 2

        # Select & clear
        sel = reloaded.select_rule(r1["id"])
        assert sel["active_rule_id"] == r1["id"]
        cleared = reloaded.select_rule(None)
        assert cleared["active_rule_id"] is None

        try:
            reloaded.select_rule("missing_id")
            raise AssertionError("Expected KeyError for unknown rule id")
        except KeyError:
            pass

        # Delete active falls back to remaining[-1]
        reloaded.select_rule(r2["id"])
        after_del = reloaded.delete_rule(r2["id"])
        assert after_del["active_rule_id"] == r1["id"]
        assert [r["id"] for r in after_del["rules"]] == [r1["id"]]

        after_del_all = reloaded.delete_rule(r1["id"])
        assert after_del_all == {"active_rule_id": None, "rules": []}


def _http_json(url, method="GET", body=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_http_api():
    orig_store = datadict_app.FILTER_STORE
    with tempfile.TemporaryDirectory() as tmpdir:
        datadict_app.FILTER_STORE = FilterRuleStore(os.path.join(tmpdir, "rules.json"))
        server = datadict_app.ThreadingHTTPServer(("127.0.0.1", 0), datadict_app.DataDictHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:{0}".format(port)

            st, data = _http_json(base + "/api/filter-rules")
            assert st == 200 and data == {"active_rule_id": None, "rules": []}

            st, err = _http_json(base + "/api/filter-rules", "POST", {"name": ""})
            assert st == 400 and "error" in err

            st, created = _http_json(base + "/api/filter-rules", "POST", {
                "name": "API Rule",
                "table_include": "ods_%, dwd_%",
                "col_exclude": "'dt', '%_id'",
            })
            assert st == 200
            rid = created["rule"]["id"]
            assert created["active_rule_id"] == rid
            assert created["rule"]["col_exclude"] == ["dt", "%_id"]

            st, updated = _http_json(base + "/api/filter-rules", "POST", {
                "id": rid,
                "name": "API Rule Updated",
                "table_include": "dwd_%",
            })
            assert st == 200 and len(updated["rules"]) == 1
            assert updated["rule"]["name"] == "API Rule Updated"

            st, sel_err = _http_json(base + "/api/filter-rules/select", "POST", {"id": "nope"})
            assert st == 404

            st, sel_ok = _http_json(base + "/api/filter-rules/select", "POST", {"id": None})
            assert st == 200 and sel_ok["active_rule_id"] is None

            st, sel_ok2 = _http_json(base + "/api/filter-rules/select", "POST", {"id": rid})
            assert st == 200 and sel_ok2["active_rule_id"] == rid

            st, del_res = _http_json(base + "/api/filter-rules/delete", "POST", {"id": rid})
            assert st == 200 and del_res == {"active_rule_id": None, "rules": []}

            st, created2 = _http_json(base + "/api/filter-rules", "POST", {"name": "Delete Via REST"})
            assert st == 200
            rid2 = created2["rule"]["id"]

            st, del_rest = _http_json(base + "/api/filter-rules/" + rid2, "DELETE")
            assert st == 200 and del_rest == {"active_rule_id": None, "rules": []}
        finally:
            server.shutdown()
            server.server_close()
            datadict_app.FILTER_STORE = orig_store


def test_label_stats_js_engine():
    sample_data = datadict_app.load_sample_data()
    js_script = r"""
const assert = require("assert");
const ui = require(process.argv[1]);
const sampleData = JSON.parse(process.argv[2]);

// Pattern parsing: quotes, Chinese/ASCII separators, dedup
assert.deepStrictEqual(
  ui.parsePatterns("'as_of_dt','last_update_date', \"rmno\"\nCUSTOMERID；as_of_dt，'%_id'"),
  ["as_of_dt", "last_update_date", "rmno", "CUSTOMERID", "%_id"]
);

// Synthetic dataset mirroring the SQL WHERE/LEFT JOIN pattern with generic names
const synth = {
  tables: [
    { id: "mart.biz_product_info", schema: "mart", table: "biz_product_info", layer: "Product" },
    { id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", layer: "Account" },
    { id: "mart.biz_customer_campaign", schema: "mart", table: "biz_customer_campaign", layer: "Customer" },
    { id: "mart.other_table", schema: "mart", table: "other_table", layer: "OTHER" },
    { id: "mart.biz_merge_empty", schema: "mart", table: "biz_merge_empty", layer: "OTHER" },
    { id: "ref_imh.existing_labels", schema: "ref_imh", table: "existing_labels", layer: "OTHER" }
  ],
  columns: [
    // biz_account_info: keeps balance, is_paid, valid_flag, shared_col (case-insensitive dup counted once)
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "as_of_dt" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "LAST_UPDATE_DATE" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "rmno" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "CustomerID" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "acct_id" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "balance" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "BALANCE" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "is_paid" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "valid_flag" },
    { table_id: "mart.biz_account_info", schema: "mart", table: "biz_account_info", columns: "shared_col" },
    // biz_product_info: keeps shared_col, sku_tier
    { table_id: "mart.biz_product_info", schema: "mart", table: "biz_product_info", columns: "prod_id" },
    { table_id: "mart.biz_product_info", schema: "mart", table: "biz_product_info", columns: "shared_col" },
    { table_id: "mart.biz_product_info", schema: "mart", table: "biz_product_info", columns: "sku_tier" },
    // Excluded by table_exclude
    { table_id: "mart.biz_customer_campaign", schema: "mart", table: "biz_customer_campaign", columns: "camp_score" },
    // Excluded by table_include
    { table_id: "mart.other_table", schema: "mart", table: "other_table", columns: "other_col" },
    // Scope-matched but 0 labels left after column exclude
    { table_id: "mart.biz_merge_empty", schema: "mart", table: "biz_merge_empty", columns: "merge_id" },
    // Reference table for anti-join
    { table_id: "ref_imh.existing_labels", schema: "ref_imh", table: "existing_labels", columns: "SHARED_COL" }
  ]
};

const baseRule = {
  table_include: ["biz_account%", "biz_customer%", "biz_product%", "biz_merge%"],
  table_exclude: ["biz_customer_campaign"],
  col_exclude: ["'as_of_dt'", "'last_update_date'", "'rmno'", "'customerid'", "'%_id'"],
  anti_join_enabled: false,
  anti_join_patterns: ["ref_imh"]
};

const resOff = ui.evaluateLabelRule(synth, baseRule);
// Default sort: table_name ASC
assert.deepStrictEqual(resOff.rows.map(r => r.table), ["biz_account_info", "biz_product_info"]);
assert.strictEqual(resOff.rows[0].label_count, 4); // balance, is_paid, valid_flag, shared_col (valid_flag & is_paid survive literal _)
assert.deepStrictEqual(resOff.rows[0].matched_cols, ["balance", "is_paid", "shared_col", "valid_flag"]);
assert.strictEqual(resOff.rows[1].label_count, 2); // shared_col, sku_tier
assert.strictEqual(resOff.summary.total_label_sum, 6);
assert.strictEqual(resOff.summary.distinct_label_count, 5); // shared_col deduped across tables
assert.strictEqual(resOff.summary.matched_table_count, 2);
assert.strictEqual(resOff.summary.total_table_count, 3); // includes biz_merge_empty
assert.strictEqual(resOff.summary.zero_label_table_count, 1);
assert.strictEqual(resOff.summary.anti_join_excluded_sum, 0);

// Anti-join ON: shared_col excluded across both tables
const resOn = ui.evaluateLabelRule(synth, Object.assign({}, baseRule, { anti_join_enabled: true }));
assert.strictEqual(resOn.rows[0].label_count, 3);
assert.strictEqual(resOn.rows[1].label_count, 1);
assert.strictEqual(resOn.summary.total_label_sum, 4);
assert.strictEqual(resOn.summary.distinct_label_count, 4);
assert.strictEqual(resOn.summary.anti_join_excluded_sum, 2);
assert.strictEqual(resOn.summary.anti_join_ref_col_count, 1);
assert.ok(resOn.rows[0].excluded_cols.some(e => e.name === "shared_col" && e.reason === "anti_join"));

// Sort count_desc
const sortedDesc = ui.sortResultRows(resOff.rows, "count_desc");
assert.deepStrictEqual(sortedDesc.map(r => r.label_count), [4, 2]);

// Export TSV & CSV
const tsv = ui.exportRowsToTsv(resOff.rows, resOff.summary);
assert.ok(tsv.includes("schema\ttable_name\tlabel_count\ttotal_columns\texcluded_columns"));
assert.ok(tsv.includes("mart\tbiz_account_info\t4\t9\t5"));
assert.ok(tsv.includes("TOTAL\t2 tables (5 distinct)\t6\t13\t7"));

const csv = ui.exportRowsToCsv(resOff.rows, resOff.summary);
assert.ok(csv.startsWith("\ufeffschema,table_name,label_count,total_columns,excluded_columns\r\n"));
assert.ok(csv.includes("mart,biz_account_info,4,9,5"));

// Run against real sample_data.csv
const sampleRes = ui.evaluateLabelRule(sampleData, {
  schema_include: ["dws_%"],
  col_exclude: ["dt", "%_id"]
});
assert.ok(sampleRes.rows.length > 0);
assert.ok(sampleRes.summary.total_label_sum >= sampleRes.summary.distinct_label_count);
assert.ok(sampleRes.rows.every(r => r.schema.startsWith("dws_")));
console.log("JS_OK tables=" + sampleRes.summary.matched_table_count + " labels=" + sampleRes.summary.total_label_sum);
"""
    proc = subprocess.run(
        ["node", "-e", js_script, os.path.join(BASE_DIR, "label_stats.js"), json.dumps(sample_data)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError("Node check failed:\nSTDOUT: {0}\nSTDERR: {1}".format(proc.stdout, proc.stderr))
    assert "JS_OK" in proc.stdout


def main():
    test_normalize_pattern_list()
    test_filter_rule_store()
    test_http_api()
    test_label_stats_js_engine()
    print("ALL FILTER RULE CHECKS PASSED")


if __name__ == "__main__":
    main()
