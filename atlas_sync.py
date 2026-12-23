# -*- coding: utf-8 -*-
import concurrent.futures
import csv
import datetime
import io
import os
import sys
import threading
import time

from atlas_client import AtlasClient, AtlasError
from atlas_config import AtlasConfigStore, detect_atlas_url, matches_table_filter, normalize_config
from store_utils import utc_now_iso

CSV_FIELDNAMES = (
    "schema",
    "table",
    "columns",
    "column_comment",
    "data_type",
    "source",
    "logic_desc",
    "layer",
    "upstream",
)
SPECIFIC_TABLE_DIRECT_THRESHOLD = 15
LINEAGE_MAX_WORKERS = 6


def rows_to_csv_text(table_records, lineage_by_guid=None, skip_empty_tables=True):
    lin_map = lineage_by_guid if isinstance(lineage_by_guid, dict) else {}
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDNAMES, lineterminator="\n")
    writer.writeheader()

    table_count = 0
    column_count = 0
    skipped_empty = 0
    lineage_tables_count = 0

    for rec in table_records or []:
        cols = rec.get("columns") or []
        if not cols:
            if skip_empty_tables:
                skipped_empty += 1
            continue
        guid = rec.get("guid") or ""
        lin = lin_map.get(guid) or {}
        upstream_tables = lin.get("upstream_tables") or []
        external_sources = lin.get("external_sources") or []
        upstream_str = "; ".join(upstream_tables)
        source_str = external_sources[0] if external_sources else (upstream_tables[0] if upstream_tables else "")
        if upstream_tables or external_sources:
            lineage_tables_count += 1

        table_count += 1
        layer = rec.get("layer") or ""
        for col in cols:
            writer.writerow({
                "schema": rec.get("schema") or "",
                "table": rec.get("table") or "",
                "columns": col.get("name") or "",
                "column_comment": col.get("comment") or "",
                "data_type": col.get("data_type") or "",
                "source": source_str,
                "logic_desc": "",
                "layer": layer,
                "upstream": upstream_str,
            })
            column_count += 1

    return buf.getvalue(), {
        "table_count": table_count,
        "column_count": column_count,
        "skipped_empty_tables": skipped_empty,
        "lineage_tables_count": lineage_tables_count,
    }


def resolve_whitelist_tables(client, config, progress_cb=None):
    databases = config.get("databases") or []
    tables_map = config.get("tables") or {}
    if not databases and not tables_map:
        raise ValueError("请至少选择一个 Database 或 Table 白名单")

    include_patterns = config.get("table_include_patterns") or []
    exclude_patterns = config.get("table_exclude_patterns") or []
    max_tables = int(config.get("max_tables") or 500)

    whole_db_lower = set(db.lower() for db in databases)
    resolved = []
    seen_keys = set()
    warnings = []
    truncated = False

    def _add_table(summary):
        nonlocal truncated
        schema = summary.get("schema") or ""
        name = summary.get("name") or ""
        guid = summary.get("guid") or ""
        if not schema or not name or not guid:
            return
        key = (schema.lower(), name.lower())
        if key in seen_keys:
            return
        if len(resolved) >= max_tables:
            truncated = True
            return
        seen_keys.add(key)
        resolved.append(summary)

    total_steps = len(databases) + sum(1 for db in tables_map if db.lower() not in whole_db_lower)
    done_steps = 0

    for db in databases:
        if truncated:
            break
        offset = 0
        while not truncated:
            page = client.list_tables(db, query="", limit=200, offset=offset)
            page_tables = page.get("tables") or []
            for tbl in page_tables:
                if matches_table_filter(tbl.get("schema") or db, tbl.get("name") or "", include_patterns, exclude_patterns):
                    _add_table(tbl)
                    if truncated:
                        break
            if not page.get("has_more") or not page_tables:
                break
            offset += len(page_tables)
        done_steps += 1
        if progress_cb is not None:
            progress_cb(done_steps, max(1, total_steps), "已扫描整库 {0}（累计 {1} 张表）".format(db, len(resolved)))

    for db, tbl_list in tables_map.items():
        if db.lower() in whole_db_lower or truncated:
            continue
        wanted = []
        for tbl_name in tbl_list:
            # Explicitly picked tables ignore table_include_patterns, only honoring exclude patterns.
            if matches_table_filter(db, tbl_name, None, exclude_patterns):
                wanted.append(tbl_name)
        if not wanted:
            done_steps += 1
            continue

        if len(wanted) <= SPECIFIC_TABLE_DIRECT_THRESHOLD:
            for tbl_name in wanted:
                if truncated:
                    break
                summary = client.find_table(db, tbl_name)
                if summary is None:
                    warnings.append("未在 Atlas 中找到表：{0}.{1}".format(db, tbl_name))
                else:
                    _add_table(summary)
        else:
            wanted_lower = set(t.lower() for t in wanted)
            found_lower = set()
            offset = 0
            while not truncated:
                page = client.list_tables(db, query="", limit=200, offset=offset)
                page_tables = page.get("tables") or []
                for tbl in page_tables:
                    tname_lower = (tbl.get("name") or "").lower()
                    if tname_lower in wanted_lower:
                        found_lower.add(tname_lower)
                        _add_table(tbl)
                        if truncated:
                            break
                if not page.get("has_more") or not page_tables:
                    break
                offset += len(page_tables)
            for tbl_name in wanted:
                if tbl_name.lower() not in found_lower and not truncated:
                    warnings.append("未在 Atlas 中找到表：{0}.{1}".format(db, tbl_name))

        done_steps += 1
        if progress_cb is not None:
            progress_cb(done_steps, max(1, total_steps), "已解析库 {0} 的指定表（累计 {1} 张表）".format(db, len(resolved)))

    if truncated:
        warnings.append("命中表数量超过上限 ({0})，已截断；可调整最大表数或缩小白名单".format(max_tables))

    return resolved, warnings


def _default_client_factory(atlas_url, auth_mode):
    return AtlasClient(atlas_url, auth_mode=auth_mode)


class AtlasSyncManager(object):
    def __init__(self, config_store, version_store, client_factory=None):
        self.config_store = config_store
        self.version_store = version_store
        self.client_factory = client_factory or _default_client_factory
        self._lock = threading.Lock()
        self._status = {
            "state": "idle",
            "phase": "",
            "message": "",
            "current": 0,
            "total": 0,
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
        }

    def get_status(self):
        with self._lock:
            copy = dict(self._status)
            if isinstance(copy.get("result"), dict):
                copy["result"] = dict(copy["result"])
            return copy

    def _update_status(self, **kwargs):
        with self._lock:
            self._status.update(kwargs)

    def _prepare_config(self, override_config=None):
        base_cfg = self.config_store.get_config()
        if override_config is not None:
            merged = dict(base_cfg)
            merged.update(override_config)
            cfg = normalize_config(merged)
        else:
            cfg = normalize_config(base_cfg)
        if not cfg["atlas_url"]:
            cfg["atlas_url"] = detect_atlas_url()
        if not cfg["atlas_url"]:
            raise ValueError("请先配置 Apache Atlas URL")
        if not cfg["databases"] and not cfg["tables"]:
            raise ValueError("请至少选择一个 Database 或 Table 白名单")
        return cfg

    def start_sync(self, override_config=None, version_label=None):
        cfg = self._prepare_config(override_config=override_config)
        clean_version = str(version_label or "").strip() or None
        with self._lock:
            if self._status["state"] == "running":
                raise RuntimeError("同步任务正在运行中")
            self._status = {
                "state": "running",
                "phase": "resolving_tables",
                "message": "正在按白名单检索 Apache Atlas 库表...",
                "current": 0,
                "total": 0,
                "started_at": utc_now_iso(),
                "finished_at": None,
                "result": None,
                "error": None,
            }
            snapshot = dict(self._status)

        worker = threading.Thread(
            target=self._run_sync,
            args=(cfg, clean_version),
            daemon=True,
        )
        worker.start()
        return snapshot

    def _run_sync(self, config, version_label):
        start_ts = time.monotonic()
        try:
            client = self.client_factory(config["atlas_url"], config["auth_mode"])

            # Phase 1: resolve whitelist tables
            resolved, warnings = resolve_whitelist_tables(
                client,
                config,
                progress_cb=lambda cur, tot, msg: self._update_status(
                    phase="resolving_tables",
                    current=cur,
                    total=tot,
                    message=msg,
                ),
            )
            if not resolved:
                raise AtlasError("白名单未匹配到任何有效 hive_table，请检查库表名称或通配符规则")

            # Phase 2: bulk fetch table schemas & columns
            guids = [item["guid"] for item in resolved]
            self._update_status(
                phase="fetching_columns",
                current=0,
                total=len(guids),
                message="正在批量拉取 {0} 张表的字段结构...".format(len(guids)),
            )
            records, bulk_warnings = client.fetch_tables_bulk(
                guids,
                batch_size=15,
                progress_cb=lambda cur, tot: self._update_status(
                    phase="fetching_columns",
                    current=cur,
                    total=tot,
                    message="正在拉取字段结构 ({0}/{1})...".format(cur, tot),
                ),
            )
            warnings.extend(bulk_warnings)

            # Phase 3: fetch lineage for non-empty tables (or all when keeping empty)
            lineage_by_guid = {}
            target_for_lineage = [
                r for r in records
                if (r.get("columns") or not config.get("skip_empty_tables", True)) and r.get("guid")
            ]
            if config.get("include_lineage", True) and target_for_lineage:
                total_lin = len(target_for_lineage)
                done_lin = 0
                self._update_status(
                    phase="fetching_lineage",
                    current=0,
                    total=total_lin,
                    message="正在拉取表级血缘 (0/{0})...".format(total_lin),
                )
                with concurrent.futures.ThreadPoolExecutor(max_workers=LINEAGE_MAX_WORKERS) as pool:
                    future_map = {
                        pool.submit(client.fetch_table_lineage, r["guid"]): r
                        for r in target_for_lineage
                    }
                    for future in concurrent.futures.as_completed(future_map):
                        rec = future_map[future]
                        try:
                            lineage_by_guid[rec["guid"]] = future.result()
                        except Exception as exc:
                            warnings.append(
                                "拉取表 {0}.{1} 血缘失败：{2}".format(rec["schema"], rec["table"], exc)
                            )
                        done_lin += 1
                        self._update_status(
                            phase="fetching_lineage",
                            current=done_lin,
                            total=total_lin,
                            message="正在拉取表级血缘 ({0}/{1})...".format(done_lin, total_lin),
                        )

            # Phase 4: serialize CSV and save snapshot through VersionStore
            self._update_status(
                phase="saving_version",
                current=len(records),
                total=len(records),
                message="正在生成快照并写入版本库...",
            )
            csv_text, stats = rows_to_csv_text(
                records,
                lineage_by_guid=lineage_by_guid,
                skip_empty_tables=config.get("skip_empty_tables", True),
            )
            if stats["column_count"] == 0:
                raise AtlasError("匹配到的表均无有效字段（已跳过 {0} 张空表）".format(stats["skipped_empty_tables"]))

            today = datetime.datetime.now().strftime("%Y-%m-%d")
            filename = "atlas_sync_{0}.csv".format(today)
            vid = self.version_store.save_version(csv_text, filename, explicit_version=version_label)
            payload = self.version_store.build_payload(vid, None)
            lineage_edge_count = payload.get("stats", {}).get("lineage_edge_count", 0)

            duration_sec = round(time.monotonic() - start_ts, 2)
            result = {
                "version": vid,
                "filename": filename,
                "table_count": stats["table_count"],
                "column_count": stats["column_count"],
                "skipped_empty_tables": stats["skipped_empty_tables"],
                "lineage_tables_count": stats["lineage_tables_count"],
                "lineage_edge_count": lineage_edge_count,
                "warnings": warnings[:50],
                "duration_sec": duration_sec,
            }
            self._update_status(
                state="succeeded",
                phase="done",
                message="同步完成：{0} 张表，{1} 个字段，{2} 条血缘".format(
                    stats["table_count"], stats["column_count"], lineage_edge_count
                ),
                finished_at=utc_now_iso(),
                result=result,
                error=None,
            )
        except Exception as exc:
            self._update_status(
                state="failed",
                phase="error",
                message=str(exc),
                finished_at=utc_now_iso(),
                error=str(exc),
            )


def run_sync_cli():
    from parser import parse_csv_text
    from version_store import VersionStore

    base_dir = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
    versions_dir = os.environ.get("DATADICT_VERSIONS_DIR") or os.path.join(base_dir, "versions")
    config_path = os.environ.get("DATADICT_ATLAS_CONFIG_PATH") or os.path.join(versions_dir, "atlas_config.json")
    config_store = AtlasConfigStore(config_path)
    version_store = VersionStore(versions_dir, parse_csv_text)
    manager = AtlasSyncManager(config_store, version_store)

    version_label = sys.argv[1].strip() if len(sys.argv) > 1 else None
    try:
        manager.start_sync(version_label=version_label)
    except (ValueError, RuntimeError) as exc:
        print("Atlas sync error: {0}".format(exc), file=sys.stderr, flush=True)
        return 1

    last_msg = ""
    while True:
        st = manager.get_status()
        if st["message"] and st["message"] != last_msg:
            print("[{0}] {1}".format(st["phase"] or st["state"], st["message"]), flush=True)
            last_msg = st["message"]
        if st["state"] == "succeeded":
            res = st["result"] or {}
            print(
                "Saved version {0} ({1} tables, {2} columns, {3} lineage edges, {4}s)".format(
                    res.get("version"),
                    res.get("table_count"),
                    res.get("column_count"),
                    res.get("lineage_edge_count"),
                    res.get("duration_sec"),
                ),
                flush=True,
            )
            return 0
        if st["state"] == "failed":
            print("Atlas sync failed: {0}".format(st["error"]), file=sys.stderr, flush=True)
            return 1
        time.sleep(0.25)


if __name__ == "__main__":
    sys.exit(run_sync_cli())
