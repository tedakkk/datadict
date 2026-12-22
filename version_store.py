# -*- coding: utf-8 -*-
import datetime
import json
import os
import re
import threading

from store_utils import atomic_write_text, utc_now_iso

DATE_SEP_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_./](\d{1,2})[-_./](\d{1,2})(?!\d)")
DATE_COMPACT_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)")
SEMVER_RE = re.compile(r"(?<![a-z0-9])(v\d+(?:\.\d+)*)(?![a-z0-9])", re.IGNORECASE)
SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _valid_date(year, month, day):
    try:
        datetime.date(year, month, day)
        return True
    except ValueError:
        return False


def _sanitize_version_filename(version_id):
    safe = SAFE_ID_RE.sub("_", version_id).strip("._")
    return (safe or "version") + ".csv"


def extract_version_info(filename, explicit_version=None):
    if explicit_version and explicit_version.strip():
        vid = explicit_version.strip()
        m = DATE_SEP_RE.search(vid)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if _valid_date(y, mo, d):
                norm = "{0:04d}-{1:02d}-{2:02d}".format(y, mo, d)
                return {"id": vid, "label": vid, "sort_key": "1:" + norm}
        m2 = DATE_COMPACT_RE.search(vid)
        if m2:
            y, mo, d = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
            if _valid_date(y, mo, d):
                norm = "{0:04d}-{1:02d}-{2:02d}".format(y, mo, d)
                return {"id": vid, "label": vid, "sort_key": "1:" + norm}
        m3 = SEMVER_RE.search(vid)
        if m3 and m3.group(1).lower() == vid.lower():
            parts = vid[1:].split(".")
            padded = ".".join("{0:04d}".format(int(p)) for p in parts)
            return {"id": vid.lower(), "label": vid.lower(), "sort_key": "2:" + padded}
        return {"id": vid, "label": vid, "sort_key": "3:" + utc_now_iso()}

    base = os.path.basename(filename or "")
    stem = os.path.splitext(base)[0].strip()

    m = DATE_SEP_RE.search(base)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if _valid_date(y, mo, d):
            vid = "{0:04d}-{1:02d}-{2:02d}".format(y, mo, d)
            return {"id": vid, "label": vid, "sort_key": "1:" + vid}

    m = DATE_COMPACT_RE.search(base)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if _valid_date(y, mo, d):
            vid = "{0:04d}-{1:02d}-{2:02d}".format(y, mo, d)
            return {"id": vid, "label": vid, "sort_key": "1:" + vid}

    m = SEMVER_RE.search(stem)
    if m:
        vid = m.group(1).lower()
        parts = vid[1:].split(".")
        padded = ".".join("{0:04d}".format(int(p)) for p in parts)
        return {"id": vid, "label": vid, "sort_key": "2:" + padded}

    if not stem or stem.lower() == "uploaded":
        vid = datetime.datetime.now().strftime("%Y-%m-%d")
        return {"id": vid, "label": vid, "sort_key": "1:" + vid}

    clean = SAFE_ID_RE.sub("_", stem).strip("._") or "version"
    return {"id": clean, "label": clean, "sort_key": "3:" + utc_now_iso()}


class VersionStore(object):
    def __init__(self, versions_dir, parser_fn):
        self.versions_dir = os.path.abspath(versions_dir)
        self.manifest_path = os.path.join(self.versions_dir, "manifest.json")
        self.parser_fn = parser_fn
        self._lock = threading.Lock()
        self._cache = {}

    def _safe_csv_path(self, filename):
        base_real = os.path.realpath(self.versions_dir)
        candidate = os.path.abspath(os.path.join(self.versions_dir, filename))
        cand_real = os.path.realpath(candidate)
        if not cand_real.startswith(base_real + os.sep):
            raise ValueError("Invalid snapshot path")
        return candidate

    def _read_manifest_unlocked(self):
        if not os.path.isfile(self.manifest_path):
            return {"versions": [], "active_version": None}
        with open(self.manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"versions": [], "active_version": None}
        versions = data.get("versions") if isinstance(data.get("versions"), list) else []
        return {
            "versions": versions,
            "active_version": data.get("active_version"),
        }

    def _write_manifest_unlocked(self, manifest):
        manifest["versions"] = self._sort_entries(manifest["versions"])
        atomic_write_text(self.manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))

    @staticmethod
    def _sort_entries(entries):
        return sorted(
            entries,
            key=lambda e: (e.get("sort_key", ""), e.get("uploaded_at", ""), e.get("id", "")),
        )

    def list_entries(self):
        with self._lock:
            return list(self._sort_entries(self._read_manifest_unlocked()["versions"]))

    def get_active_version(self):
        with self._lock:
            manifest = self._read_manifest_unlocked()
            entries = self._sort_entries(manifest["versions"])
            ids = [e["id"] for e in entries]
            active = manifest.get("active_version")
            if active in ids:
                return active
            return None

    def set_active_version(self, version_id):
        with self._lock:
            manifest = self._read_manifest_unlocked()
            if version_id is not None:
                ids = set(e["id"] for e in manifest["versions"])
                if version_id not in ids:
                    raise KeyError("Version not found: {0}".format(version_id))
            manifest["active_version"] = version_id
            self._write_manifest_unlocked(manifest)
            return version_id

    def save_version(self, csv_text, filename, explicit_version=None):
        parsed = self.parser_fn(csv_text, filename)
        if parsed["stats"]["column_count"] == 0:
            raise ValueError("CSV 中未解析到有效字段，请检查表头是否包含 schema, table, columns")

        info = extract_version_info(filename, explicit_version=explicit_version)
        vid = info["id"]
        disk_name = _sanitize_version_filename(vid)

        with self._lock:
            if not os.path.isdir(self.versions_dir):
                os.makedirs(self.versions_dir)
            manifest = self._read_manifest_unlocked()
            existing_entry = None
            for existing in manifest["versions"]:
                if existing["id"] == vid:
                    existing_entry = existing
                    break

            if existing_entry and existing_entry.get("file"):
                disk_name = existing_entry["file"]
            csv_path = self._safe_csv_path(disk_name)

            # Guard against distinct version IDs sanitizing to the same filename.
            for existing in manifest["versions"]:
                if existing["id"] != vid and existing.get("file") == disk_name:
                    suffix = 2
                    stem = os.path.splitext(disk_name)[0]
                    used = set(e.get("file") for e in manifest["versions"])
                    while "{0}_{1}.csv".format(stem, suffix) in used:
                        suffix += 1
                    disk_name = "{0}_{1}.csv".format(stem, suffix)
                    csv_path = self._safe_csv_path(disk_name)
                    break

            atomic_write_text(csv_path, csv_text)
            for k in list(self._cache.keys()):
                if k[0] == vid:
                    del self._cache[k]

            sort_key = info["sort_key"]
            if (
                existing_entry
                and sort_key.startswith("3:")
                and str(existing_entry.get("sort_key", "")).startswith("3:")
            ):
                sort_key = existing_entry["sort_key"]

            now_iso = utc_now_iso()
            entry = {
                "id": vid,
                "label": info["label"],
                "filename": os.path.basename(filename or disk_name),
                "file": disk_name,
                "sort_key": sort_key,
                "uploaded_at": now_iso,
                "table_count": parsed["stats"]["table_count"],
                "column_count": parsed["stats"]["column_count"],
            }
            updated = False
            for idx, existing in enumerate(manifest["versions"]):
                if existing["id"] == vid:
                    manifest["versions"][idx] = entry
                    updated = True
                    break
            if not updated:
                manifest["versions"].append(entry)
            manifest["active_version"] = vid
            self._write_manifest_unlocked(manifest)
            return vid

    def delete_version(self, version_id):
        with self._lock:
            manifest = self._read_manifest_unlocked()
            target = None
            remaining = []
            for e in manifest["versions"]:
                if e["id"] == version_id:
                    target = e
                else:
                    remaining.append(e)
            if target is None:
                raise KeyError("Version not found: {0}".format(version_id))

            disk_name = target.get("file")
            if disk_name:
                try:
                    csv_path = self._safe_csv_path(disk_name)
                    if os.path.isfile(csv_path):
                        os.remove(csv_path)
                except ValueError:
                    pass
            for k in list(self._cache.keys()):
                if k[0] == version_id:
                    del self._cache[k]

            remaining = self._sort_entries(remaining)
            manifest["versions"] = remaining
            if manifest.get("active_version") == version_id:
                manifest["active_version"] = remaining[-1]["id"] if remaining else None
            self._write_manifest_unlocked(manifest)
            return manifest["active_version"]

    def _load_parsed_unlocked(self, entry):
        csv_path = self._safe_csv_path(entry["file"])
        st = os.stat(csv_path)
        cache_key = (entry["id"], st.st_mtime_ns)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            text = f.read()
        parsed = self.parser_fn(text, entry.get("filename") or entry["file"])
        for k in list(self._cache.keys()):
            if k[0] == entry["id"]:
                del self._cache[k]
        self._cache[cache_key] = parsed
        return parsed

    def _compute_timeline_index_unlocked(self, entries):
        table_first_seen = {}
        col_first_seen = {}
        summaries = []
        parsed_by_id = {}
        prev_tids = set()
        prev_cks = set()

        for idx, entry in enumerate(entries):
            vid = entry["id"]
            parsed = self._load_parsed_unlocked(entry)
            parsed_by_id[vid] = parsed

            curr_tids = set(t["id"] for t in parsed["tables"])
            curr_cks = set((c["table_id"], c["columns"].lower()) for c in parsed["columns"])

            for tid in curr_tids:
                if tid not in table_first_seen:
                    table_first_seen[tid] = vid
            for ck in curr_cks:
                if ck not in col_first_seen:
                    col_first_seen[ck] = vid

            if idx == 0:
                new_tbl_cnt = len(curr_tids)
                new_col_cnt = len(curr_cks)
                rem_tbl_cnt = 0
                rem_col_cnt = 0
            else:
                new_tbl_cnt = sum(1 for tid in curr_tids if table_first_seen[tid] == vid)
                new_col_cnt = sum(1 for ck in curr_cks if col_first_seen[ck] == vid)
                rem_tbl_cnt = len(prev_tids - curr_tids)
                rem_col_cnt = len(prev_cks - curr_cks)

            summaries.append({
                "id": vid,
                "label": entry.get("label", vid),
                "filename": entry.get("filename", entry.get("file", "")),
                "uploaded_at": entry.get("uploaded_at", ""),
                "table_count": len(curr_tids),
                "column_count": len(curr_cks),
                "is_baseline": idx == 0,
                "new_table_count": new_tbl_cnt,
                "removed_table_count": rem_tbl_cnt,
                "new_column_count": new_col_cnt,
                "removed_column_count": rem_col_cnt,
            })
            prev_tids = curr_tids
            prev_cks = curr_cks

        return table_first_seen, col_first_seen, summaries, parsed_by_id

    @staticmethod
    def _build_diff(from_entry, to_entry, from_parsed, to_parsed, table_first_seen, col_first_seen):
        from_tables = {t["id"]: t for t in from_parsed["tables"]}
        to_tables = {t["id"]: t for t in to_parsed["tables"]}
        from_tids = set(from_tables.keys())
        to_tids = set(to_tables.keys())

        added_tids = sorted(to_tids - from_tids)
        removed_tids = sorted(from_tids - to_tids)
        common_tids = sorted(from_tids & to_tids)

        added_tables = [{
            "id": tid,
            "schema": to_tables[tid]["schema"],
            "table": to_tables[tid]["table"],
            "layer": to_tables[tid]["layer"],
            "column_count": to_tables[tid]["column_count"],
            "added_in": table_first_seen.get(tid, to_entry["id"]),
        } for tid in added_tids]

        removed_tables = [{
            "id": tid,
            "schema": from_tables[tid]["schema"],
            "table": from_tables[tid]["table"],
            "layer": from_tables[tid]["layer"],
            "column_count": from_tables[tid]["column_count"],
        } for tid in removed_tids]

        from_cols_map = {}
        for c in from_parsed["columns"]:
            from_cols_map.setdefault(c["table_id"], {})[c["columns"].lower()] = c
        to_cols_map = {}
        for c in to_parsed["columns"]:
            to_cols_map.setdefault(c["table_id"], {})[c["columns"].lower()] = c

        added_cols_existing = []
        removed_cols_existing = []
        for tid in common_tids:
            fc = from_cols_map.get(tid, {})
            tc = to_cols_map.get(tid, {})
            for col_key in sorted(set(tc.keys()) - set(fc.keys())):
                c = tc[col_key]
                added_cols_existing.append({
                    "table_id": tid,
                    "schema": c["schema"],
                    "table": c["table"],
                    "layer": c["layer"],
                    "columns": c["columns"],
                    "data_type": c["data_type"],
                    "column_comment": c["column_comment"],
                    "added_in": col_first_seen.get((tid, col_key), to_entry["id"]),
                })
            for col_key in sorted(set(fc.keys()) - set(tc.keys())):
                c = fc[col_key]
                removed_cols_existing.append({
                    "table_id": tid,
                    "schema": c["schema"],
                    "table": c["table"],
                    "layer": c["layer"],
                    "columns": c["columns"],
                    "data_type": c["data_type"],
                    "column_comment": c["column_comment"],
                })

        total_added_cols = len(added_cols_existing) + sum(len(to_cols_map.get(tid, {})) for tid in added_tids)
        total_removed_cols = len(removed_cols_existing) + sum(len(from_cols_map.get(tid, {})) for tid in removed_tids)
        return {
            "from_version": from_entry["id"],
            "to_version": to_entry["id"],
            "from_filename": from_entry.get("filename", from_entry.get("file", "")),
            "to_filename": to_entry.get("filename", to_entry.get("file", "")),
            "added_tables": added_tables,
            "removed_tables": removed_tables,
            "added_columns_on_existing": added_cols_existing,
            "removed_columns_on_existing": removed_cols_existing,
            "summary": {
                "added_tables": len(added_tables),
                "removed_tables": len(removed_tables),
                "added_columns_on_existing": len(added_cols_existing),
                "removed_columns_on_existing": len(removed_cols_existing),
                "total_added_columns": total_added_cols,
                "total_removed_columns": total_removed_cols,
            },
        }

    def list_summaries(self):
        with self._lock:
            manifest = self._read_manifest_unlocked()
            entries = self._sort_entries(manifest["versions"])
            active = manifest.get("active_version")
            ids = [e["id"] for e in entries]
            if active not in ids:
                active = None
            _, _, summaries, _ = self._compute_timeline_index_unlocked(entries)
            return active, summaries

    def compute_diff(self, from_id, to_id):
        with self._lock:
            manifest = self._read_manifest_unlocked()
            entries = self._sort_entries(manifest["versions"])
            entry_map = {e["id"]: e for e in entries}
            if from_id not in entry_map:
                raise KeyError("Version not found: {0}".format(from_id))
            if to_id not in entry_map:
                raise KeyError("Version not found: {0}".format(to_id))
            table_first_seen, col_first_seen, _, parsed_by_id = self._compute_timeline_index_unlocked(entries)
            return self._build_diff(
                entry_map[from_id], entry_map[to_id],
                parsed_by_id[from_id], parsed_by_id[to_id],
                table_first_seen, col_first_seen,
            )

    def build_payload(self, active_version_id=None, sample_payload=None):
        with self._lock:
            manifest = self._read_manifest_unlocked()
            entries = self._sort_entries(manifest["versions"])
            table_first_seen, col_first_seen, summaries, parsed_by_id = self._compute_timeline_index_unlocked(entries)

            if active_version_id is None:
                base = sample_payload
                tables = [
                    dict(t, added_in="", is_new_in_version=False, new_columns_in_version=0, added_in_columns=[])
                    for t in base["tables"]
                ]
                columns = [
                    dict(c, added_in="", is_new_in_version=False)
                    for c in base["columns"]
                ]
                stats = dict(base["stats"])
                stats["version_count"] = len(summaries)
                stats["new_table_count"] = 0
                stats["new_column_count"] = 0
                stats["added_in_versions"] = []
                return {
                    "filename": base["filename"],
                    "version": None,
                    "versions": summaries,
                    "version_diff": None,
                    "tables": tables,
                    "columns": columns,
                    "layers": [dict(l) for l in base["layers"]],
                    "edges": [dict(e) for e in base["edges"]],
                    "stats": stats,
                }

            entry_idx = None
            for i, e in enumerate(entries):
                if e["id"] == active_version_id:
                    entry_idx = i
                    break
            if entry_idx is None:
                raise KeyError("Version not found: {0}".format(active_version_id))

            base = parsed_by_id[active_version_id]
            version_order = [e["id"] for e in entries]
            version_pos = {vid: i for i, vid in enumerate(version_order)}

            cols_added_versions_by_tid = {}
            new_cols_count_by_tid = {}
            columns = []
            present_added_in = set()

            for c in base["columns"]:
                tid = c["table_id"]
                ck = (tid, c["columns"].lower())
                added_in = col_first_seen.get(ck, active_version_id)
                is_new_col = bool(entry_idx > 0 and added_in == active_version_id)
                cols_added_versions_by_tid.setdefault(tid, set()).add(added_in)
                present_added_in.add(added_in)
                if is_new_col:
                    new_cols_count_by_tid[tid] = new_cols_count_by_tid.get(tid, 0) + 1
                col_copy = dict(c)
                col_copy["added_in"] = added_in
                col_copy["is_new_in_version"] = is_new_col
                columns.append(col_copy)

            tables = []
            for t in base["tables"]:
                tid = t["id"]
                added_in = table_first_seen.get(tid, active_version_id)
                is_new_tbl = bool(entry_idx > 0 and added_in == active_version_id)
                present_added_in.add(added_in)
                col_vers = sorted(
                    cols_added_versions_by_tid.get(tid, set()),
                    key=lambda v: version_pos.get(v, 999999),
                )
                tbl_copy = dict(t)
                tbl_copy["added_in"] = added_in
                tbl_copy["is_new_in_version"] = is_new_tbl
                tbl_copy["new_columns_in_version"] = 0 if is_new_tbl else new_cols_count_by_tid.get(tid, 0)
                tbl_copy["added_in_columns"] = col_vers
                tables.append(tbl_copy)

            version_diff = None
            if entry_idx > 0:
                prev_entry = entries[entry_idx - 1]
                curr_entry = entries[entry_idx]
                version_diff = self._build_diff(
                    prev_entry, curr_entry,
                    parsed_by_id[prev_entry["id"]], base,
                    table_first_seen, col_first_seen,
                )

            ordered_added_in = sorted(present_added_in, key=lambda v: version_pos.get(v, 999999))
            stats = dict(base["stats"])
            stats["version_count"] = len(summaries)
            stats["new_table_count"] = summaries[entry_idx]["new_table_count"] if entry_idx > 0 else 0
            stats["new_column_count"] = summaries[entry_idx]["new_column_count"] if entry_idx > 0 else 0
            stats["added_in_versions"] = ordered_added_in

            return {
                "filename": base["filename"],
                "version": active_version_id,
                "versions": summaries,
                "version_diff": version_diff,
                "tables": tables,
                "columns": columns,
                "layers": [dict(l) for l in base["layers"]],
                "edges": [dict(e) for e in base["edges"]],
                "stats": stats,
            }
