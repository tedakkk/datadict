# -*- coding: utf-8 -*-
import csv
import io
import re
from collections import Counter, OrderedDict

HEADER_ALIASES = {
    "schema": "schema", "db": "schema", "database": "schema",
    "db_name": "schema", "database_name": "schema", "schema_name": "schema",
    "库名": "schema", "数据库": "schema", "数据库名": "schema",
    "table": "table", "table_name": "table",
    "tbl": "table", "tbl_name": "table", "表名": "table", "数据表": "table",
    "columns": "columns", "column": "columns", "column_name": "columns",
    "col": "columns", "col_name": "columns", "field": "columns", "field_name": "columns",
    "字段": "columns", "字段名": "columns", "列名": "columns",
    "column_comment": "column_comment", "comment": "column_comment",
    "col_comment": "column_comment", "field_comment": "column_comment",
    "description": "column_comment", "desc": "column_comment",
    "字段注释": "column_comment", "字段说明": "column_comment", "注释": "column_comment", "备注": "column_comment",
    "data_type": "data_type", "type": "data_type",
    "col_type": "data_type", "column_type": "data_type", "field_type": "data_type",
    "数据类型": "data_type", "字段类型": "data_type", "类型": "data_type",
    "source": "source", "data_source": "source", "src": "source",
    "来源": "source", "数据源": "source",
    "logic_desc": "logic_desc", "logic": "logic_desc",
    "logic_description": "logic_desc", "etl_logic": "logic_desc",
    "加工逻辑": "logic_desc", "逻辑说明": "logic_desc", "计算逻辑": "logic_desc",
    "layer": "layer", "tier": "layer", "domain": "layer", "category": "layer", "subject": "layer",
    "分层": "layer", "层级": "layer", "主题域": "layer",
    "upstream": "upstream", "related_tables": "upstream", "related_table": "upstream",
    "parent_table": "upstream", "parent": "upstream", "上游表": "upstream", "关联表": "upstream",
}

CANONICAL_KEYS = (
    "schema", "table", "columns", "column_comment", "data_type",
    "source", "logic_desc", "layer", "upstream",
)

DW_PREFIXES = ("ods", "dim", "dwd", "dws", "ads")
DW_ORDER = ("ADS", "DWS", "DWD", "DIM", "ODS")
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
    "src_sys_cd", "src_sys_id", "sys_id", "sys_cd",
    "ccy_cd", "currency_cd", "currency_code", "curr_cd",
    "status", "status_cd", "status_code", "sts_cd", "type_cd", "type_code",
    "flag", "ind", "country_cd", "country_code", "region_cd", "city_code",
    "channel_cd", "channel_code", "operator_id", "create_user_id", "update_user_id",
    "created_by", "updated_by", "version", "ver_no",
])
NON_KEY_PREFIXES = ("etl_", "create_", "update_", "load_", "audit_")
NON_KEY_SUFFIXES = (
    "_dt", "_date", "_time", "_ts", "_amt", "_cnt", "_qty", "_rate",
    "_pct", "_flag", "_ind", "_status", "_sts", "_desc", "_name", "_nm",
)
KEY_SUFFIX_RE = re.compile(r"(?:^|_)(?:id|no|num|nbr|code|cd|key)$")
KEY_COMPACT_RE = re.compile(
    r"(?:cust|customer|acct|account|prod|product|item|txn|tran|trans|pay|card|cif|user|member|"
    r"order|sku|loan|dep|deposit|client|party|contract|policy|device|session|event|store|shop|"
    r"merchant|vendor|supplier|campaign|project|task|ticket|asset|patient|student|emp|employee|"
    r"staff|org|dept|branch)(?:id|no|num|nbr|cd|code|key)$"
)
STEM_STRIP_RE = re.compile(r"_?(?:id|no|num|nbr|code|cd|key)$")
DOTTED_IDENT_RE = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")


def infer_layer(schema, table):
    schema_lower = (schema or "").lower()
    table_lower = (table or "").lower()
    table_tokens = [t for t in re.split(r"[^a-z0-9]+", table_lower) if t]
    schema_tokens = [t for t in re.split(r"[^a-z0-9]+", schema_lower) if t]

    if table_tokens and table_tokens[0] in DW_PREFIXES:
        return table_tokens[0].upper()
    if schema_tokens and schema_tokens[0] in DW_PREFIXES:
        return schema_tokens[0].upper()
    for token in table_tokens:
        if token in DW_PREFIXES:
            return token.upper()
    for token in schema_tokens:
        if token in DW_PREFIXES:
            return token.upper()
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
    canonical_filled = set()
    for k, v in raw_row.items():
        if k is None:
            continue
        norm_key = re.sub(r"[\s\-]+", "_", k.strip().lower())
        key = HEADER_ALIASES.get(norm_key)
        if not key:
            continue
        val = (v or "").strip()
        if not val:
            continue
        if norm_key == key:
            norm[key] = val
            canonical_filled.add(key)
        elif key not in canonical_filled and not norm[key]:
            norm[key] = val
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
    rows = []
    row_by_key = {}
    tables_map = OrderedDict()
    explicit_layer_by_tid = {}
    lineage_texts_by_tid = {}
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

        if tid not in tables_map:
            table_name = row["table"]
            prefix = (table_name.split("_", 1)[0].lower() + "_*") if "_" in table_name else "(无前缀)"
            tables_map[tid] = {
                "id": tid, "schema": row["schema"], "table": table_name, "layer": "",
                "prefix": prefix,
                "column_count": 0, "commented_count": 0, "sources": [], "data_types": [],
            }
        t = tables_map[tid]
        if row["source"] and row["source"] not in t["sources"]:
            t["sources"].append(row["source"])
        if row["data_type"] and row["data_type"] not in t["data_types"]:
            t["data_types"].append(row["data_type"])

        hay = " ".join([row["source"], row["logic_desc"], row["upstream"]]).strip().lower()
        if hay:
            lineage_texts_by_tid.setdefault(tid, set()).add(hay)

        col_key = (tid, row["columns"].lower())
        existing = row_by_key.get(col_key)
        if existing is not None:
            for meta_key in ("column_comment", "data_type", "source", "logic_desc", "upstream"):
                if not existing[meta_key] and row[meta_key]:
                    existing[meta_key] = row[meta_key]
        else:
            row_by_key[col_key] = row
            rows.append(row)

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
        t = tables_map[row["table_id"]]
        row["layer"] = t["layer"]
        t["column_count"] += 1
        if row["column_comment"]:
            t["commented_count"] += 1

    full_lower_map = {tid.lower(): tid for tid in tables_map}
    short_to_full = {}
    for tid, t in tables_map.items():
        short_to_full.setdefault(t["table"].lower(), []).append(tid)
    unique_short_map = {
        short: fids[0] for short, fids in short_to_full.items() if len(fids) == 1
    }

    lineage_set = set()
    for dst, hay_set in lineage_texts_by_tid.items():
        for hay in hay_set:
            for tok in DOTTED_IDENT_RE.findall(hay):
                parts = tok.split(".")
                if len(parts) == 1:
                    src = unique_short_map.get(parts[0])
                    if src and src != dst:
                        lineage_set.add((src, dst))
                else:
                    matched_full = False
                    for i in range(len(parts) - 1):
                        pair = "{0}.{1}".format(parts[i], parts[i + 1])
                        src = full_lower_map.get(pair)
                        if src:
                            matched_full = True
                            if src != dst:
                                lineage_set.add((src, dst))
                    if not matched_full and len(parts) == 2:
                        src = unique_short_map.get(parts[0])
                        if src and src != dst:
                            lineage_set.add((src, dst))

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
    ordered_layer_ids = (
        [lid for lid in DW_ORDER if lid in seen_layers]
        + [lid for lid in seen_layers if lid not in STANDARD_DW_SET]
        + (["OTHER"] if "OTHER" in seen_layers else [])
    )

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
