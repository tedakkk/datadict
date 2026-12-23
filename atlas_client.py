# -*- coding: utf-8 -*-
import importlib.util
import threading
from collections import deque

from atlas_config import parse_atlas_urls

FAILOVER_STATUS_CODES = frozenset([502, 503, 504])
MAX_LINEAGE_DEPTH = 4


class AtlasError(RuntimeError):
    def __init__(self, message, status_code=None):
        super(AtlasError, self).__init__(message)
        self.status_code = status_code


def check_atlas_dependencies():
    return {
        "requests": importlib.util.find_spec("requests") is not None,
        "requests_kerberos": importlib.util.find_spec("requests_kerberos") is not None,
    }


def parse_qualified_name(qname, fallback_db="", fallback_table=""):
    raw = str(qname or "").strip()
    if "@" in raw:
        raw = raw.split("@", 1)[0]
    if "." in raw:
        db, tbl = raw.split(".", 1)
        return (db.strip() or str(fallback_db or "").strip(), tbl.strip() or str(fallback_table or "").strip())
    return (str(fallback_db or "").strip(), raw or str(fallback_table or "").strip())


def _safe_str(val):
    if val is None:
        return ""
    return str(val).strip()


def _extract_error_message(resp):
    try:
        data = resp.json()
        if isinstance(data, dict):
            msg = data.get("errorMessage") or data.get("message") or data.get("error")
            if msg:
                return str(msg)[:240]
    except Exception:
        pass
    text = (getattr(resp, "text", "") or "").strip()
    if text:
        return text[:200]
    return "HTTP {0}".format(resp.status_code)


def _extract_table_summary(entity, fallback_db=""):
    attrs = entity.get("attributes") if isinstance(entity.get("attributes"), dict) else {}
    qname = _safe_str(attrs.get("qualifiedName"))
    raw_name = _safe_str(attrs.get("name")) or _safe_str(entity.get("displayText"))
    schema, parsed_tbl = parse_qualified_name(qname, fallback_db=fallback_db, fallback_table=raw_name)
    name = raw_name or parsed_tbl
    return {
        "guid": _safe_str(entity.get("guid")),
        "schema": schema,
        "name": name,
        "qualified_name": qname,
        "owner": _safe_str(attrs.get("owner")),
        "comment": _safe_str(attrs.get("comment") or attrs.get("description")),
    }


def _is_deleted_ref(ref_obj):
    if not isinstance(ref_obj, dict):
        return False
    ent_status = _safe_str(ref_obj.get("entityStatus")).upper()
    rel_status = _safe_str(ref_obj.get("relationshipStatus")).upper()
    status = _safe_str(ref_obj.get("status")).upper()
    return ent_status == "DELETED" or rel_status == "DELETED" or status == "DELETED"


def _to_position(val, fallback):
    try:
        if val is None or val == "":
            return fallback
        return int(val)
    except (TypeError, ValueError):
        return fallback


def _extract_table_record(ent, referred_entities):
    if not isinstance(ent, dict):
        return None
    if _safe_str(ent.get("status")).upper() == "DELETED":
        return None
    attrs = ent.get("attributes") if isinstance(ent.get("attributes"), dict) else {}
    rel = ent.get("relationshipAttributes") if isinstance(ent.get("relationshipAttributes"), dict) else {}
    ref_map = referred_entities if isinstance(referred_entities, dict) else {}

    qname = _safe_str(attrs.get("qualifiedName"))
    raw_name = _safe_str(attrs.get("name")) or _safe_str(ent.get("displayText"))
    schema, table = parse_qualified_name(qname, fallback_table=raw_name)
    if not schema or not table:
        return None

    layer = ""
    classifications = ent.get("classifications")
    if isinstance(classifications, list):
        for cls in classifications:
            if isinstance(cls, dict) and _safe_str(cls.get("typeName")):
                layer = _safe_str(cls.get("typeName"))
                break
    if not layer:
        meanings = ent.get("meanings")
        if isinstance(meanings, list):
            for m in meanings:
                if isinstance(m, dict) and _safe_str(m.get("displayText")):
                    layer = _safe_str(m.get("displayText"))
                    break

    raw_cols = rel.get("columns") if isinstance(rel.get("columns"), list) else None
    if not raw_cols:
        raw_cols = attrs.get("columns") if isinstance(attrs.get("columns"), list) else []
    raw_pkeys = rel.get("partitionKeys") if isinstance(rel.get("partitionKeys"), list) else None
    if not raw_pkeys:
        raw_pkeys = attrs.get("partitionKeys") if isinstance(attrs.get("partitionKeys"), list) else []

    def _collect(ref_list, is_partition):
        items = []
        for idx, col_ref in enumerate(ref_list or []):
            if _is_deleted_ref(col_ref):
                continue
            col_ent = None
            if isinstance(col_ref, dict):
                col_guid = _safe_str(col_ref.get("guid"))
                if col_guid and isinstance(ref_map.get(col_guid), dict):
                    col_ent = ref_map[col_guid]
                elif isinstance(col_ref.get("attributes"), dict):
                    col_ent = col_ref
            if not col_ent:
                continue
            if _safe_str(col_ent.get("status")).upper() == "DELETED":
                continue
            c_attrs = col_ent.get("attributes") if isinstance(col_ent.get("attributes"), dict) else {}
            col_name = _safe_str(c_attrs.get("name")) or _safe_str(col_ent.get("displayText"))
            if not col_name:
                continue
            data_type = _safe_str(c_attrs.get("type")) or _safe_str(c_attrs.get("dataType"))
            comment = _safe_str(c_attrs.get("comment"))
            pos = _to_position(c_attrs.get("position"), idx)
            items.append((pos, idx, {
                "name": col_name,
                "data_type": data_type,
                "comment": comment,
                "is_partition": is_partition,
            }))
        items.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in items]

    columns = []
    seen_cols = set()
    for col in _collect(raw_cols, False) + _collect(raw_pkeys, True):
        key = col["name"].lower()
        if key in seen_cols:
            continue
        seen_cols.add(key)
        columns.append(col)

    return {
        "guid": _safe_str(ent.get("guid")),
        "schema": schema,
        "table": table,
        "qualified_name": qname,
        "table_comment": _safe_str(attrs.get("comment") or attrs.get("description")),
        "layer": layer,
        "columns": columns,
    }


def _is_process_entity(entity):
    if not isinstance(entity, dict):
        return False
    tname = _safe_str(entity.get("typeName"))
    if tname == "Process" or "process" in tname.lower():
        return True
    return False


def _node_readable_source(entity):
    attrs = entity.get("attributes") if isinstance(entity.get("attributes"), dict) else {}
    return (
        _safe_str(entity.get("displayText"))
        or _safe_str(attrs.get("name"))
        or _safe_str(attrs.get("qualifiedName"))
    )


def extract_upstream_lineage(guid, lineage_payload):
    if not isinstance(lineage_payload, dict):
        return {"upstream_tables": [], "external_sources": []}
    guid_map = lineage_payload.get("guidEntityMap") if isinstance(lineage_payload.get("guidEntityMap"), dict) else {}
    relations = lineage_payload.get("relations") if isinstance(lineage_payload.get("relations"), list) else []

    reverse_adj = {}
    for rel in relations:
        if not isinstance(rel, dict):
            continue
        frm = _safe_str(rel.get("fromEntityId"))
        to = _safe_str(rel.get("toEntityId"))
        if frm and to:
            reverse_adj.setdefault(to, []).append(frm)

    upstream_tables = set()
    external_sources = set()
    visited = set([guid])
    queue = deque([(guid, 0)])

    while queue:
        cur_id, depth = queue.popleft()
        if depth >= MAX_LINEAGE_DEPTH:
            continue
        for src_id in reverse_adj.get(cur_id, ()):
            if src_id in visited:
                continue
            visited.add(src_id)
            ent = guid_map.get(src_id)
            if not isinstance(ent, dict):
                continue
            if _safe_str(ent.get("status")).upper() == "DELETED":
                continue
            if _is_process_entity(ent):
                queue.append((src_id, depth + 1))
                continue
            tname = _safe_str(ent.get("typeName")).lower()
            if tname == "hive_table":
                attrs = ent.get("attributes") if isinstance(ent.get("attributes"), dict) else {}
                qname = _safe_str(attrs.get("qualifiedName"))
                raw_name = _safe_str(attrs.get("name")) or _safe_str(ent.get("displayText"))
                schema, table = parse_qualified_name(qname, fallback_table=raw_name)
                if schema and table and src_id != guid:
                    upstream_tables.add("{0}.{1}".format(schema, table))
            else:
                src_label = _node_readable_source(ent)
                if src_label:
                    external_sources.add(src_label)

    return {
        "upstream_tables": sorted(upstream_tables),
        "external_sources": sorted(external_sources),
    }


class AtlasClient(object):
    def __init__(self, urls, auth_mode="kerberos", timeout=30, session_factory=None):
        if isinstance(urls, str):
            parsed_urls = parse_atlas_urls(urls)
        else:
            parsed_urls = parse_atlas_urls(",".join(urls or []))
        if not parsed_urls:
            raise ValueError("请先配置 Apache Atlas URL")
        self.urls = parsed_urls
        self.auth_mode = str(auth_mode or "kerberos").strip().lower()
        if self.auth_mode not in ("kerberos", "none"):
            raise ValueError("不支持的认证方式：{0}".format(self.auth_mode))
        self.timeout = int(timeout)
        self._session_factory = session_factory
        self._local = threading.local()
        self._active_lock = threading.Lock()
        self._active_url = parsed_urls[0]

    @property
    def active_url(self):
        with self._active_lock:
            return self._active_url

    def _set_active_url(self, url):
        with self._active_lock:
            self._active_url = url

    def _ordered_urls(self):
        active = self.active_url
        ordered = [active]
        for u in self.urls:
            if u != active:
                ordered.append(u)
        return ordered

    def _get_session(self):
        session = getattr(self._local, "session", None)
        if session is not None:
            return session
        if self._session_factory is not None:
            session = self._session_factory(self.auth_mode)
            self._local.session = session
            return session
        try:
            import requests
        except ImportError:
            raise AtlasError("缺少 Python 依赖 requests，无法连接 Apache Atlas")
        session = requests.Session()
        if self.auth_mode == "kerberos":
            try:
                from requests_kerberos import HTTPKerberosAuth, OPTIONAL
            except ImportError:
                raise AtlasError("缺少 Python 依赖 requests_kerberos，无法使用 Kerberos 认证连接 Atlas")
            # Keep kwargs minimal for compatibility with older requests_kerberos releases in CML.
            session.auth = HTTPKerberosAuth(mutual_authentication=OPTIONAL)
        self._local.session = session
        return session

    def _request_json(self, method, path, params=None, json_body=None):
        session = self._get_session()
        req_exc = Exception
        try:
            import requests
            req_exc = requests.exceptions.RequestException
        except ImportError:
            pass

        last_err = None
        for base_url in self._ordered_urls():
            url = base_url.rstrip("/") + path
            try:
                resp = session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    timeout=self.timeout,
                    allow_redirects=True,
                )
            except req_exc as exc:
                last_err = AtlasError("连接 Atlas ({0}) 失败：{1}".format(base_url, exc))
                continue

            if resp.status_code in FAILOVER_STATUS_CODES:
                last_err = AtlasError(
                    "Atlas ({0}) 暂不可用 (HTTP {1})".format(base_url, resp.status_code),
                    status_code=resp.status_code,
                )
                continue

            self._set_active_url(base_url)

            if resp.status_code == 401:
                raise AtlasError(
                    "Atlas 认证失败 (401)：Kerberos 票据可能已过期，请在 CML 中检查 klist / 重新 kinit",
                    status_code=401,
                )
            if resp.status_code == 403:
                raise AtlasError(
                    "Atlas 权限不足 (403)：请检查 Apache Ranger 中的 Atlas 实体读取权限",
                    status_code=403,
                )
            if resp.status_code >= 400:
                raise AtlasError(
                    "Atlas 请求失败 ({0})：{1}".format(resp.status_code, _extract_error_message(resp)),
                    status_code=resp.status_code,
                )
            try:
                return resp.json()
            except ValueError as exc:
                raise AtlasError("Atlas 返回了无效 JSON：{0}".format(exc), status_code=resp.status_code)

        if last_err is not None:
            raise last_err
        raise AtlasError("未能连接到任何配置的 Atlas 地址")

    def list_databases(self, limit=200, max_items=2000):
        page_size = max(1, min(500, int(limit)))
        offset = 0
        seen = set()
        dbs = []
        while offset < max_items:
            data = self._request_json(
                "GET",
                "/api/atlas/v2/search/basic",
                params={
                    "typeName": "hive_db",
                    "excludeDeletedEntities": "true",
                    "limit": page_size,
                    "offset": offset,
                },
            )
            entities = data.get("entities") if isinstance(data, dict) else None
            if not isinstance(entities, list) or not entities:
                break
            for ent in entities:
                if not isinstance(ent, dict):
                    continue
                attrs = ent.get("attributes") if isinstance(ent.get("attributes"), dict) else {}
                name = _safe_str(attrs.get("name")) or _safe_str(ent.get("displayText"))
                if not name:
                    qname = _safe_str(attrs.get("qualifiedName"))
                    name = qname.split("@", 1)[0].strip() if qname else ""
                if not name:
                    continue
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                dbs.append({
                    "name": name,
                    "guid": _safe_str(ent.get("guid")),
                    "qualified_name": _safe_str(attrs.get("qualifiedName")),
                    "owner": _safe_str(attrs.get("owner")),
                    "description": _safe_str(attrs.get("description") or attrs.get("comment")),
                })
            if len(entities) < page_size:
                break
            offset += len(entities)
        dbs.sort(key=lambda d: d["name"].lower())
        return dbs

    def list_tables(self, db_name, query="", limit=200, offset=0):
        db = str(db_name or "").strip()
        if not db:
            raise ValueError("请提供 database 名称")
        page_size = max(1, min(500, int(limit)))
        page_offset = max(0, int(offset))
        criteria = [
            {"attributeName": "qualifiedName", "operator": "startsWith", "attributeValue": db + "."},
        ]
        q = str(query or "").strip()
        if q:
            criteria.append({"attributeName": "name", "operator": "contains", "attributeValue": q})
        body = {
            "typeName": "hive_table",
            "excludeDeletedEntities": True,
            "limit": page_size,
            "offset": page_offset,
            "entityFilters": {
                "condition": "AND",
                "criterion": criteria,
            },
        }
        data = self._request_json("POST", "/api/atlas/v2/search/basic", json_body=body)
        entities = data.get("entities") if isinstance(data, dict) and isinstance(data.get("entities"), list) else []
        approx = data.get("approximateCount") if isinstance(data, dict) else None
        tables = []
        seen = set()
        db_lower = db.lower()
        for ent in entities:
            if not isinstance(ent, dict):
                continue
            summary = _extract_table_summary(ent, fallback_db=db)
            if not summary["name"] or summary["schema"].lower() != db_lower:
                continue
            key = summary["name"].lower()
            if key in seen:
                continue
            seen.add(key)
            tables.append(summary)
        tables.sort(key=lambda t: t["name"].lower())
        has_more = len(entities) >= page_size
        if isinstance(approx, int) and approx >= 0:
            has_more = (page_offset + len(entities)) < approx and len(entities) >= page_size
        return {
            "database": db,
            "tables": tables,
            "approximate_count": approx if isinstance(approx, int) else len(tables),
            "offset": page_offset,
            "limit": page_size,
            "has_more": has_more,
        }

    def find_table(self, db_name, table_name):
        db = str(db_name or "").strip()
        tbl = str(table_name or "").strip()
        if not db or not tbl:
            return None
        body = {
            "typeName": "hive_table",
            "excludeDeletedEntities": True,
            "limit": 10,
            "offset": 0,
            "entityFilters": {
                "condition": "AND",
                "criterion": [
                    {"attributeName": "qualifiedName", "operator": "startsWith", "attributeValue": db + "."},
                    {"attributeName": "name", "operator": "eq", "attributeValue": tbl},
                ],
            },
        }
        data = self._request_json("POST", "/api/atlas/v2/search/basic", json_body=body)
        entities = data.get("entities") if isinstance(data, dict) and isinstance(data.get("entities"), list) else []
        db_lower = db.lower()
        tbl_lower = tbl.lower()
        for ent in entities:
            if not isinstance(ent, dict):
                continue
            summary = _extract_table_summary(ent, fallback_db=db)
            if summary["schema"].lower() == db_lower and summary["name"].lower() == tbl_lower:
                return summary
        return None

    def fetch_tables_bulk(self, guids, batch_size=15, progress_cb=None):
        clean_guids = []
        seen = set()
        for g in guids or []:
            gid = _safe_str(g)
            if gid and gid not in seen:
                seen.add(gid)
                clean_guids.append(gid)
        total = len(clean_guids)
        records = []
        warnings = []
        done = 0
        size = max(1, int(batch_size))

        for start in range(0, total, size):
            batch = clean_guids[start:start + size]
            params = [("guid", g) for g in batch] + [
                ("minExtInfo", "false"),
                ("ignoreRelationships", "false"),
            ]
            try:
                data = self._request_json("GET", "/api/atlas/v2/entity/bulk", params=params)
                entities = data.get("entities") if isinstance(data, dict) and isinstance(data.get("entities"), list) else []
                ref_map = data.get("referredEntities") if isinstance(data, dict) and isinstance(data.get("referredEntities"), dict) else {}
                for ent in entities:
                    rec = _extract_table_record(ent, ref_map)
                    if rec is not None:
                        records.append(rec)
            except AtlasError as batch_exc:
                warnings.append("批量拉取表结构失败，已降级逐表重试：{0}".format(batch_exc))
                for gid in batch:
                    try:
                        detail = self._request_json(
                            "GET",
                            "/api/atlas/v2/entity/guid/{0}".format(gid),
                            params={"minExtInfo": "false", "ignoreRelationships": "false"},
                        )
                        ent = detail.get("entity") if isinstance(detail, dict) else None
                        ref_map = detail.get("referredEntities") if isinstance(detail, dict) else {}
                        rec = _extract_table_record(ent, ref_map)
                        if rec is not None:
                            records.append(rec)
                    except AtlasError as single_exc:
                        warnings.append("拉取实体 {0} 失败：{1}".format(gid, single_exc))
            done += len(batch)
            if progress_cb is not None:
                progress_cb(done, total)

        return records, warnings

    def fetch_table_lineage(self, guid):
        gid = _safe_str(guid)
        if not gid:
            return {"upstream_tables": [], "external_sources": []}
        data = self._request_json(
            "GET",
            "/api/atlas/v2/lineage/{0}".format(gid),
            params={"direction": "INPUT", "depth": 1},
        )
        return extract_upstream_lineage(gid, data)
