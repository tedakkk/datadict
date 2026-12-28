# -*- coding: utf-8 -*-
import concurrent.futures
import csv
import datetime
import io
import os
import sys
import threading
import time

from atlas_client import AtlasClient, AtlasError, _wait_backoff
from atlas_config import (
    AtlasConfigStore,
    detect_atlas_url,
    match_layer_rule,
    matches_table_filter,
    normalize_config,
)
from parser import infer_layer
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
BULK_BATCH_SIZE = 3
BULK_MAX_WORKERS = 1
BULK_TIMEOUT_SEC = 60
BULK_RETRY_DELAY_SEC = 2.5
BULK_REQUEST_INTERVAL_SEC = 0.3
PHASE_COOLDOWN_SEC = 1.0
LINEAGE_MAX_WORKERS = 1
LINEAGE_TIMEOUT_SEC = 15
LINEAGE_REQUEST_INTERVAL_SEC = 0.2
LINEAGE_MAX_CONSECUTIVE_FAILURES = 10
MAX_SCAN_OFFSET = 20000
MAX_LINEAGE_LEVEL = 10


class SyncCancelledError(RuntimeError):
    pass


def _table_prefix_layer(table_name):
    raw = str(table_name or "").strip()
    parts = [p.strip() for p in raw.split("_") if p.strip()]
    if len(parts) >= 3:
        return "{0}_{1}".format(parts[0], parts[1]).upper()
    if len(parts) == 2:
        return parts[0].upper()
    return "OTHER"


def _compute_lineage_levels(records, lineage_by_guid):
    lin_map = lineage_by_guid if isinstance(lineage_by_guid, dict) else {}
    in_set_keys = set()
    up_map = {}
    for rec in records:
        key = ((rec.get("schema") or "").lower(), (rec.get("table") or "").lower())
        in_set_keys.add(key)
        guid = rec.get("guid") or ""
        lin = lin_map.get(guid) or {}
        ups = []
        for raw_up in (lin.get("upstream_tables") or []):
            if "." in raw_up:
                up_sc, up_tbl = raw_up.split(".", 1)
                up_key = (up_sc.strip().lower(), up_tbl.strip().lower())
                if up_key != key:
                    ups.append(up_key)
        up_map[key] = ups

    memo = {}
    visiting = set()

    def _level(node_key, depth):
        if node_key in memo:
            return memo[node_key]
        if node_key in visiting or depth >= MAX_LINEAGE_LEVEL:
            return 0
        visiting.add(node_key)
        in_set_ups = [u for u in up_map.get(node_key, ()) if u in in_set_keys]
        if not in_set_ups:
            lvl = 0
        else:
            lvl = min(MAX_LINEAGE_LEVEL, 1 + max(_level(u, depth + 1) for u in in_set_ups))
        visiting.remove(node_key)
        memo[node_key] = lvl
        return lvl

    for key in in_set_keys:
        _level(key, 0)
    return memo


def assign_table_layers(table_records, lineage_by_guid=None, layer_strategy="auto", layer_rules=None):
    records = list(table_records or [])
    strategy = str(layer_strategy or "auto").strip().lower()
    rules = layer_rules or []
    layer_by_key = {}
    ordered_records = list(records)

    def _rec_key(rec):
        return ((rec.get("schema") or "").lower(), (rec.get("table") or "").lower())

    def _fallback_label_mode(items):
        schemas = set((r.get("schema") or "").lower() for r in items if (r.get("schema") or "").strip())
        if len(schemas) > 1:
            return "schema"
        prefixes = set(_table_prefix_layer(r.get("table") or "") for r in items)
        non_other = [p for p in prefixes if p != "OTHER"]
        if len(non_other) > 1:
            return "prefix"
        return "other"

    if strategy == "schema":
        for rec in records:
            sc = rec.get("schema") or ""
            tbl = rec.get("table") or ""
            layer_by_key[_rec_key(rec)] = match_layer_rule(sc, tbl, rules) or sc or "OTHER"
        return layer_by_key, ordered_records

    if strategy == "prefix":
        for rec in records:
            sc = rec.get("schema") or ""
            tbl = rec.get("table") or ""
            layer_by_key[_rec_key(rec)] = match_layer_rule(sc, tbl, rules) or _table_prefix_layer(tbl)
        return layer_by_key, ordered_records

    if strategy == "dw_only":
        for rec in records:
            sc = rec.get("schema") or ""
            tbl = rec.get("table") or ""
            layer_by_key[_rec_key(rec)] = (
                match_layer_rule(sc, tbl, rules)
                or (rec.get("layer") or "").strip()
                or infer_layer(sc, tbl)
            )
        return layer_by_key, ordered_records

    if strategy == "lineage":
        levels = _compute_lineage_levels(records, lineage_by_guid)
        max_level = max(levels.values()) if levels else 0
        if max_level == 0:
            fb_mode = _fallback_label_mode(records)
            for rec in records:
                sc = rec.get("schema") or ""
                tbl = rec.get("table") or ""
                matched = match_layer_rule(sc, tbl, rules)
                if matched:
                    layer_by_key[_rec_key(rec)] = matched
                elif fb_mode == "schema":
                    layer_by_key[_rec_key(rec)] = sc or "OTHER"
                elif fb_mode == "prefix":
                    layer_by_key[_rec_key(rec)] = _table_prefix_layer(tbl)
                else:
                    layer_by_key[_rec_key(rec)] = "OTHER"
            return layer_by_key, ordered_records

        for rec in records:
            sc = rec.get("schema") or ""
            tbl = rec.get("table") or ""
            k = _rec_key(rec)
            layer_by_key[k] = match_layer_rule(sc, tbl, rules) or "L{0}".format(levels.get(k, 0))
        # Order highest lineage depth first so parser.py keeps downstream layers at top and L0 at bottom.
        ordered_records.sort(key=lambda r: (-levels.get(_rec_key(r), 0), (r.get("schema") or "").lower(), (r.get("table") or "").lower()))
        return layer_by_key, ordered_records

    # Default: "auto"
    unmatched = []
    for rec in records:
        sc = rec.get("schema") or ""
        tbl = rec.get("table") or ""
        k = _rec_key(rec)
        matched = match_layer_rule(sc, tbl, rules)
        if matched:
            layer_by_key[k] = matched
            continue
        atlas_layer = (rec.get("layer") or "").strip()
        if atlas_layer:
            layer_by_key[k] = atlas_layer
            continue
        dw_layer = infer_layer(sc, tbl)
        if dw_layer != "OTHER":
            layer_by_key[k] = dw_layer
            continue
        unmatched.append(rec)

    if unmatched:
        fb_mode = _fallback_label_mode(unmatched)
        for rec in unmatched:
            k = _rec_key(rec)
            if fb_mode == "schema":
                layer_by_key[k] = (rec.get("schema") or "") or "OTHER"
            elif fb_mode == "prefix":
                layer_by_key[k] = _table_prefix_layer(rec.get("table") or "")
            else:
                layer_by_key[k] = "OTHER"

    return layer_by_key, ordered_records


def rows_to_csv_text(
    table_records,
    lineage_by_guid=None,
    skip_empty_tables=True,
    layer_strategy="auto",
    layer_rules=None,
):
    lin_map = lineage_by_guid if isinstance(lineage_by_guid, dict) else {}
    active_records = [
        rec for rec in (table_records or [])
        if (rec.get("columns") or [])
    ]
    skipped_empty = sum(
        1 for rec in (table_records or [])
        if not (rec.get("columns") or []) and skip_empty_tables
    )
    layer_by_key, ordered_records = assign_table_layers(
        active_records,
        lineage_by_guid=lin_map,
        layer_strategy=layer_strategy,
        layer_rules=layer_rules,
    )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDNAMES, lineterminator="\n")
    writer.writeheader()

    table_count = 0
    column_count = 0
    lineage_tables_count = 0

    for rec in ordered_records:
        cols = rec.get("columns") or []
        guid = rec.get("guid") or ""
        lin = lin_map.get(guid) or {}
        upstream_tables = lin.get("upstream_tables") or []
        external_sources = lin.get("external_sources") or []
        upstream_str = "; ".join(upstream_tables)
        source_str = external_sources[0] if external_sources else (upstream_tables[0] if upstream_tables else "")
        if upstream_tables or external_sources:
            lineage_tables_count += 1

        table_count += 1
        sc = rec.get("schema") or ""
        tbl = rec.get("table") or ""
        layer = layer_by_key.get((sc.lower(), tbl.lower()), "")
        for col in cols:
            writer.writerow({
                "schema": sc,
                "table": tbl,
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


def resolve_whitelist_tables(client, config, progress_cb=None, cancel_event=None):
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

    def _check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise SyncCancelledError("同步已取消")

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
        _check_cancel()
        if truncated:
            break
        offset = 0
        while not truncated and offset < MAX_SCAN_OFFSET:
            _check_cancel()
            page = client.list_tables(db, query="", limit=200, offset=offset)
            page_tables = page.get("tables") or []
            raw_count = int(page.get("raw_count", len(page_tables)))
            for tbl in page_tables:
                if matches_table_filter(tbl.get("schema") or db, tbl.get("name") or "", include_patterns, exclude_patterns):
                    _add_table(tbl)
                    if truncated:
                        break
            if not page.get("has_more") or raw_count <= 0:
                break
            offset += raw_count
        done_steps += 1
        if progress_cb is not None:
            progress_cb(done_steps, max(1, total_steps), "已扫描整库 {0}（累计 {1} 张表）".format(db, len(resolved)))

    for db, tbl_list in tables_map.items():
        _check_cancel()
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
                _check_cancel()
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
            while not truncated and offset < MAX_SCAN_OFFSET:
                _check_cancel()
                page = client.list_tables(db, query="", limit=200, offset=offset)
                page_tables = page.get("tables") or []
                raw_count = int(page.get("raw_count", len(page_tables)))
                for tbl in page_tables:
                    tname_lower = (tbl.get("name") or "").lower()
                    if tname_lower in wanted_lower:
                        found_lower.add(tname_lower)
                        _add_table(tbl)
                        if truncated:
                            break
                if not page.get("has_more") or raw_count <= 0:
                    break
                offset += raw_count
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
    return AtlasClient(
        atlas_url,
        auth_mode=auth_mode,
        timeout=BULK_TIMEOUT_SEC,
        lineage_timeout=LINEAGE_TIMEOUT_SEC,
        retry_delay_sec=BULK_RETRY_DELAY_SEC,
        request_interval_sec=BULK_REQUEST_INTERVAL_SEC,
    )


class AtlasSyncManager(object):
    def __init__(
        self,
        config_store,
        version_store,
        client_factory=None,
        lineage_timeout=LINEAGE_TIMEOUT_SEC,
        lineage_max_consecutive_failures=LINEAGE_MAX_CONSECUTIVE_FAILURES,
        phase_cooldown_sec=PHASE_COOLDOWN_SEC,
        lineage_interval_sec=LINEAGE_REQUEST_INTERVAL_SEC,
    ):
        self.config_store = config_store
        self.version_store = version_store
        self.client_factory = client_factory or _default_client_factory
        self.lineage_timeout = float(lineage_timeout)
        self.lineage_max_consecutive_failures = max(1, int(lineage_max_consecutive_failures))
        self.phase_cooldown_sec = max(0.0, float(phase_cooldown_sec))
        self.lineage_interval_sec = max(0.0, float(lineage_interval_sec))
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._run_start_mono = None
        self._phase_start_mono = None
        self._status = {
            "state": "idle",
            "phase": "",
            "message": "",
            "current": 0,
            "total": 0,
            "elapsed_sec": 0.0,
            "rate": 0.0,
            "skipped_lineage_count": 0,
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
        }

    def get_status(self):
        now_mono = time.monotonic()
        with self._lock:
            copy = dict(self._status)
            if isinstance(copy.get("result"), dict):
                copy["result"] = dict(copy["result"])
            if copy["state"] == "running" and self._run_start_mono is not None:
                copy["elapsed_sec"] = round(max(0.0, now_mono - self._run_start_mono), 1)
                if self._phase_start_mono is not None and copy["current"] > 0:
                    phase_elapsed = max(0.001, now_mono - self._phase_start_mono)
                    copy["rate"] = round(copy["current"] / phase_elapsed, 1)
                else:
                    copy["rate"] = 0.0
            return copy

    def _update_status(self, **kwargs):
        now_mono = time.monotonic()
        with self._lock:
            new_phase = kwargs.get("phase")
            if new_phase is not None and new_phase != self._status.get("phase"):
                self._phase_start_mono = now_mono
                kwargs.setdefault("rate", 0.0)
            self._status.update(kwargs)

    def cancel_sync(self):
        with self._lock:
            if self._status["state"] != "running":
                raise RuntimeError("当前没有正在运行的同步任务")
            self._cancel_event.set()
            self._status["message"] = "正在取消同步..."
            copy = dict(self._status)
            if isinstance(copy.get("result"), dict):
                copy["result"] = dict(copy["result"])
            return copy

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
        now_mono = time.monotonic()
        with self._lock:
            if self._status["state"] == "running":
                raise RuntimeError("同步任务正在运行中")
            self._cancel_event.clear()
            self._run_start_mono = now_mono
            self._phase_start_mono = now_mono
            self._status = {
                "state": "running",
                "phase": "resolving_tables",
                "message": "正在按白名单检索 Apache Atlas 库表...",
                "current": 0,
                "total": 0,
                "elapsed_sec": 0.0,
                "rate": 0.0,
                "skipped_lineage_count": 0,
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

    def _check_cancelled(self):
        if self._cancel_event.is_set():
            raise SyncCancelledError("同步已取消")

    def _run_sync(self, config, version_label):
        start_ts = time.monotonic()
        client = None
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
                cancel_event=self._cancel_event,
            )
            self._check_cancelled()
            if not resolved:
                raise AtlasError("白名单未匹配到任何有效 hive_table，请检查库表名称或通配符规则")

            # Phase 2: bulk fetch table schemas & columns
            guids = [item["guid"] for item in resolved]
            self._update_status(
                phase="fetching_columns",
                current=0,
                total=len(guids),
                message="正在分批拉取 {0} 张表的字段结构...".format(len(guids)),
            )
            records, bulk_warnings = client.fetch_tables_bulk(
                guids,
                batch_size=BULK_BATCH_SIZE,
                max_workers=BULK_MAX_WORKERS,
                progress_cb=lambda cur, tot: self._update_status(
                    phase="fetching_columns",
                    current=cur,
                    total=tot,
                    message="正在拉取字段结构 ({0}/{1})...".format(cur, tot),
                ),
                cancel_event=self._cancel_event,
            )
            self._check_cancelled()
            warnings.extend(bulk_warnings)
            if not records:
                reason = bulk_warnings[0] if bulk_warnings else "请检查 Atlas 服务状态"
                raise AtlasError("未能从 Atlas 拉取到任何表结构：{0}".format(reason))
            failed_table_count = max(0, len(set(guids)) - len(records)) if bulk_warnings else 0

            # Phase 3: fetch lineage with bounded submission + consecutive failure circuit breaker
            lineage_by_guid = {}
            skipped_lineage_count = 0
            target_for_lineage = [
                r for r in records
                if (r.get("columns") or not config.get("skip_empty_tables", True)) and r.get("guid")
            ]
            if config.get("include_lineage", True) and target_for_lineage:
                total_lin = len(target_for_lineage)
                done_lin = 0
                consecutive_failures = 0
                circuit_open = False
                if self.phase_cooldown_sec > 0:
                    self._update_status(
                        phase="fetching_lineage",
                        current=0,
                        total=total_lin,
                        skipped_lineage_count=0,
                        message="字段拉取完成，短暂冷却后开始拉取血缘...",
                    )
                    _wait_backoff(self.phase_cooldown_sec, self._cancel_event)
                    self._check_cancelled()
                self._update_status(
                    phase="fetching_lineage",
                    current=0,
                    total=total_lin,
                    skipped_lineage_count=0,
                    message="正在拉取表级血缘 (0/{0})...".format(total_lin),
                )
                with concurrent.futures.ThreadPoolExecutor(max_workers=LINEAGE_MAX_WORKERS) as pool:
                    pending = {}
                    rec_iter = iter(target_for_lineage)

                    def _submit_next():
                        if self._cancel_event.is_set() or circuit_open:
                            return False
                        try:
                            rec = next(rec_iter)
                        except StopIteration:
                            return False
                        fut = pool.submit(client.fetch_table_lineage, rec["guid"])
                        pending[fut] = rec
                        return True

                    for _ in range(min(LINEAGE_MAX_WORKERS, total_lin)):
                        if not _submit_next():
                            break

                    while pending:
                        done_futs, _ = concurrent.futures.wait(
                            list(pending.keys()),
                            return_when=concurrent.futures.FIRST_COMPLETED,
                        )
                        for future in done_futs:
                            rec = pending.pop(future)
                            try:
                                lineage_by_guid[rec["guid"]] = future.result()
                                consecutive_failures = 0
                            except Exception as exc:
                                skipped_lineage_count += 1
                                consecutive_failures += 1
                                warnings.append(
                                    "拉取表 {0}.{1} 血缘超时/失败：{2}".format(rec["schema"], rec["table"], exc)
                                )
                                if not circuit_open and consecutive_failures >= self.lineage_max_consecutive_failures:
                                    circuit_open = True
                                    warnings.append(
                                        "血缘连续失败/超时达到 {0} 次，已自动熔断跳过剩余血缘查询（表字段结构不受影响）".format(
                                            self.lineage_max_consecutive_failures
                                        )
                                    )
                            done_lin += 1
                            self._update_status(
                                phase="fetching_lineage",
                                current=done_lin,
                                total=total_lin,
                                skipped_lineage_count=skipped_lineage_count,
                                message="正在拉取表级血缘 ({0}/{1})...".format(done_lin, total_lin),
                            )
                            if (
                                done_lin < total_lin
                                and not circuit_open
                                and not self._cancel_event.is_set()
                                and self.lineage_interval_sec > 0
                            ):
                                _wait_backoff(self.lineage_interval_sec, self._cancel_event)
                            if self._cancel_event.is_set():
                                for fut in list(pending.keys()):
                                    fut.cancel()
                                raise SyncCancelledError("同步已取消")
                            _submit_next()

                        if self._cancel_event.is_set():
                            for fut in list(pending.keys()):
                                fut.cancel()
                            raise SyncCancelledError("同步已取消")

                    if circuit_open:
                        remaining = total_lin - done_lin
                        if remaining > 0:
                            skipped_lineage_count += remaining
                            done_lin = total_lin
                            self._update_status(
                                phase="fetching_lineage",
                                current=done_lin,
                                total=total_lin,
                                skipped_lineage_count=skipped_lineage_count,
                                message="血缘熔断已跳过剩余 {0} 张表，继续保存字段结构...".format(remaining),
                            )

            self._check_cancelled()

            # Phase 4: serialize CSV and save snapshot through VersionStore
            self._update_status(
                phase="saving_version",
                current=len(records),
                total=len(records),
                skipped_lineage_count=skipped_lineage_count,
                message="正在生成快照并写入版本库...",
            )
            csv_text, stats = rows_to_csv_text(
                records,
                lineage_by_guid=lineage_by_guid,
                skip_empty_tables=config.get("skip_empty_tables", True),
                layer_strategy=config.get("layer_strategy", "auto"),
                layer_rules=config.get("layer_rules"),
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
                "failed_table_count": failed_table_count,
                "skipped_lineage_count": skipped_lineage_count,
                "lineage_tables_count": stats["lineage_tables_count"],
                "lineage_edge_count": lineage_edge_count,
                "warnings": warnings[:50],
                "duration_sec": duration_sec,
            }
            done_message = "同步完成：{0} 张表，{1} 个字段，{2} 条血缘".format(
                stats["table_count"], stats["column_count"], lineage_edge_count
            )
            if failed_table_count > 0:
                done_message += "（另有 {0} 张表拉取失败，请查看提醒）".format(failed_table_count)
            self._update_status(
                state="succeeded",
                phase="done",
                elapsed_sec=duration_sec,
                skipped_lineage_count=skipped_lineage_count,
                message=done_message,
                finished_at=utc_now_iso(),
                result=result,
                error=None,
            )
        except SyncCancelledError:
            duration_sec = round(time.monotonic() - start_ts, 2)
            self._update_status(
                state="cancelled",
                phase="cancelled",
                elapsed_sec=duration_sec,
                message="同步已取消",
                finished_at=utc_now_iso(),
                error=None,
            )
        except Exception as exc:
            duration_sec = round(time.monotonic() - start_ts, 2)
            self._update_status(
                state="failed",
                phase="error",
                elapsed_sec=duration_sec,
                message=str(exc),
                finished_at=utc_now_iso(),
                error=str(exc),
            )
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass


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
        if st["state"] == "cancelled":
            print("Atlas sync cancelled.", file=sys.stderr, flush=True)
            return 1
        if st["state"] == "failed":
            print("Atlas sync failed: {0}".format(st["error"]), file=sys.stderr, flush=True)
            return 1
        time.sleep(0.25)


if __name__ == "__main__":
    sys.exit(run_sync_cli())
