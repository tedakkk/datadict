# -*- coding: utf-8 -*-
import concurrent.futures
import importlib.util
import threading
import time
from collections import deque

from atlas_config import parse_atlas_urls

FAILOVER_STATUS_CODES = frozenset([502, 503, 504])
MAX_LINEAGE_DEPTH = 4


class AtlasError(RuntimeError):
    def __init__(self, message, status_code=None, error_kind="unknown"):
        super(AtlasError, self).__init__(message)
        self.status_code = status_code
        self.error_kind = error_kind


def _classify_request_exception(exc):
    req_excs = None
    try:
        import requests
        req_excs = requests.exceptions
    except ImportError:
        pass
    msg = str(exc or "").lower()
    # Check ReadTimeout before ConnectTimeout/ConnectionError because ConnectTimeout inherits both.
    if (req_excs is not None and isinstance(exc, req_excs.ReadTimeout)) or "read timed out" in msg:
        return "read_timeout"
    if (req_excs is not None and isinstance(exc, req_excs.ConnectTimeout)) or "connect timeout" in msg:
        return "unreachable"
    unreachable_tokens = (
        "connection refused",
        "errno 111",
        "failed to establish a new connection",
        "newconnectionerror",
        "name or service not known",
        "nodename nor servname",
        "temporary failure in name resolution",
        "no route to host",
    )
    if any(tok in msg for tok in unreachable_tokens):
        return "unreachable"
    reset_tokens = (
        "remotedisconnected",
        "remote end closed connection",
        "connection aborted",
        "connection reset",
        "broken pipe",
    )
    if any(tok in msg for tok in reset_tokens):
        return "connection_reset"
    if req_excs is not None and isinstance(exc, req_excs.ConnectionError):
        return "unreachable"
    if req_excs is not None and isinstance(exc, req_excs.Timeout):
        return "read_timeout"
    return "network"


def _is_stopped(cancel_event=None, abort_event=None):
    return (
        (cancel_event is not None and cancel_event.is_set())
        or (abort_event is not None and abort_event.is_set())
    )


def _wait_backoff(delay, cancel_event=None, abort_event=None):
    remaining = max(0.0, float(delay or 0.0))
    if remaining <= 0.0:
        return _is_stopped(cancel_event, abort_event)
    while remaining > 0.0:
        if _is_stopped(cancel_event, abort_event):
            return True
        step = min(0.1, remaining)
        if cancel_event is not None:
            cancel_event.wait(step)
        elif abort_event is not None:
            abort_event.wait(step)
        else:
            time.sleep(step)
        remaining -= step
    return _is_stopped(cancel_event, abort_event)


def _empty_batch_meta():
    return {"throttled_size": None, "unreachable_err": None, "network_failed": False}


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
    if not layer:
        labels = ent.get("labels")
        if isinstance(labels, list):
            for lbl in labels:
                if isinstance(lbl, str) and lbl.strip():
                    layer = lbl.strip()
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
    def __init__(
        self,
        urls,
        auth_mode="kerberos",
        timeout=60,
        lineage_timeout=15,
        session_factory=None,
        retry_delay_sec=2.5,
        request_interval_sec=0.0,
    ):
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
        self.timeout = float(timeout)
        self.lineage_timeout = float(lineage_timeout)
        self.retry_delay_sec = max(0.0, float(retry_delay_sec))
        self.request_interval_sec = max(0.0, float(request_interval_sec))
        self._session_factory = session_factory
        self._local = threading.local()
        self._sessions = []
        self._sessions_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_url = parsed_urls[0]

    def close(self):
        with self._sessions_lock:
            sessions = list(self._sessions)
            self._sessions = []
        for sess in sessions:
            close_fn = getattr(sess, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
        self._local = threading.local()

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
            with self._sessions_lock:
                self._sessions.append(session)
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
        with self._sessions_lock:
            self._sessions.append(session)
        return session

    def _request_json(self, method, path, params=None, json_body=None, timeout=None):
        session = self._get_session()
        read_timeout = self.timeout if timeout is None else float(timeout)
        connect_timeout = min(10.0, read_timeout)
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
                    timeout=(connect_timeout, read_timeout),
                    allow_redirects=True,
                )
            except req_exc as exc:
                kind = _classify_request_exception(exc)
                last_err = AtlasError("连接 Atlas ({0}) 失败：{1}".format(base_url, exc), error_kind=kind)
                continue

            if resp.status_code in FAILOVER_STATUS_CODES:
                kind = "read_timeout" if resp.status_code == 504 else "unreachable"
                last_err = AtlasError(
                    "Atlas ({0}) 暂不可用 (HTTP {1})".format(base_url, resp.status_code),
                    status_code=resp.status_code,
                    error_kind=kind,
                )
                continue

            self._set_active_url(base_url)

            if resp.status_code == 401:
                raise AtlasError(
                    "Atlas 认证失败 (401)：Kerberos 票据可能已过期，请在 CML 中检查 klist / 重新 kinit",
                    status_code=401,
                    error_kind="auth",
                )
            if resp.status_code == 403:
                raise AtlasError(
                    "Atlas 权限不足 (403)：请检查 Apache Ranger 中的 Atlas 实体读取权限",
                    status_code=403,
                    error_kind="auth",
                )
            if resp.status_code >= 400:
                raise AtlasError(
                    "Atlas 请求失败 ({0})：{1}".format(resp.status_code, _extract_error_message(resp)),
                    status_code=resp.status_code,
                    error_kind="http",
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
        if page_offset == 0 and not q and not entities and db != db.lower():
            retry_body = {
                "typeName": "hive_table",
                "excludeDeletedEntities": True,
                "limit": page_size,
                "offset": 0,
                "entityFilters": {
                    "condition": "AND",
                    "criterion": [
                        {"attributeName": "qualifiedName", "operator": "startsWith", "attributeValue": db.lower() + "."},
                    ],
                },
            }
            data = self._request_json("POST", "/api/atlas/v2/search/basic", json_body=retry_body)
            entities = data.get("entities") if isinstance(data, dict) and isinstance(data.get("entities"), list) else []
        approx = data.get("approximateCount") if isinstance(data, dict) else None
        raw_count = len(entities)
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
        has_more = raw_count >= page_size
        if isinstance(approx, int) and approx >= 0:
            has_more = (page_offset + raw_count) < approx and raw_count >= page_size
        return {
            "database": db,
            "tables": tables,
            "approximate_count": approx if isinstance(approx, int) else len(tables),
            "offset": page_offset,
            "limit": page_size,
            "raw_count": raw_count,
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

    def _request_entity_chunk(self, chunk):
        if len(chunk) == 1:
            gid = chunk[0]
            detail = self._request_json(
                "GET",
                "/api/atlas/v2/entity/guid/{0}".format(gid),
                params={"minExtInfo": "false", "ignoreRelationships": "false"},
            )
            ent = detail.get("entity") if isinstance(detail, dict) else None
            ref_map = detail.get("referredEntities") if isinstance(detail, dict) else {}
            rec = _extract_table_record(ent, ref_map)
            return [rec] if rec is not None else []

        params = [("guid", g) for g in chunk] + [
            ("minExtInfo", "false"),
            ("ignoreRelationships", "false"),
        ]
        data = self._request_json("GET", "/api/atlas/v2/entity/bulk", params=params)
        entities = data.get("entities") if isinstance(data, dict) and isinstance(data.get("entities"), list) else []
        ref_map = data.get("referredEntities") if isinstance(data, dict) and isinstance(data.get("referredEntities"), dict) else {}
        recs = []
        for ent in entities:
            rec = _extract_table_record(ent, ref_map)
            if rec is not None:
                recs.append(rec)
        return recs

    def _fetch_batch_internal(self, chunk, cancel_event=None, abort_event=None):
        if _is_stopped(cancel_event, abort_event) or not chunk:
            return [], [], _empty_batch_meta()
        try:
            recs = self._request_entity_chunk(chunk)
            return recs, [], _empty_batch_meta()
        except AtlasError as exc:
            if _is_stopped(cancel_event, abort_event):
                return [], [], _empty_batch_meta()
            if exc.error_kind == "auth":
                raise exc
            if exc.error_kind in ("unreachable", "connection_reset"):
                if _wait_backoff(self.retry_delay_sec, cancel_event, abort_event):
                    return [], [], _empty_batch_meta()
                try:
                    recs = self._request_entity_chunk(chunk)
                    return recs, [], _empty_batch_meta()
                except AtlasError as retry_exc:
                    if _is_stopped(cancel_event, abort_event):
                        return [], [], _empty_batch_meta()
                    if retry_exc.error_kind == "auth":
                        raise retry_exc
                    if retry_exc.error_kind == "unreachable":
                        if len(chunk) == 1:
                            warn = "拉取实体 {0} 失败：{1}".format(chunk[0], retry_exc)
                        else:
                            warn = "批量拉取 {0} 张表失败（Atlas 不可达，跳过二分）：{1}".format(len(chunk), retry_exc)
                        return [], [warn], {
                            "throttled_size": None,
                            "unreachable_err": retry_exc,
                            "network_failed": True,
                        }
                    exc = retry_exc

            if len(chunk) == 1:
                return [], ["拉取实体 {0} 失败：{1}".format(chunk[0], exc)], {
                    "throttled_size": 1 if exc.error_kind in ("read_timeout", "connection_reset") else None,
                    "unreachable_err": None,
                    "network_failed": exc.error_kind in ("read_timeout", "connection_reset", "network"),
                }

            if exc.error_kind in ("read_timeout", "connection_reset", "network"):
                if _wait_backoff(self.retry_delay_sec, cancel_event, abort_event):
                    return [], [], _empty_batch_meta()

            mid = len(chunk) // 2
            left_recs, left_warns, left_meta = self._fetch_batch_internal(
                chunk[:mid], cancel_event=cancel_event, abort_event=abort_event
            )
            if left_meta["unreachable_err"] is not None or _is_stopped(cancel_event, abort_event):
                right_recs, right_warns, right_meta = [], [], _empty_batch_meta()
            else:
                right_recs, right_warns, right_meta = self._fetch_batch_internal(
                    chunk[mid:], cancel_event=cancel_event, abort_event=abort_event
                )

            throttled_candidates = [
                v for v in (
                    max(1, mid) if exc.error_kind in ("read_timeout", "connection_reset") else None,
                    left_meta["throttled_size"],
                    right_meta["throttled_size"],
                )
                if v is not None
            ]
            throttled = min(throttled_candidates) if throttled_candidates else None
            unreach_err = left_meta["unreachable_err"] or right_meta["unreachable_err"]
            combined_recs = left_recs + right_recs
            network_failed = (len(combined_recs) == 0) and (
                exc.error_kind in ("read_timeout", "connection_reset", "network")
                or left_meta["network_failed"]
                or right_meta["network_failed"]
            )
            warns = ["批量拉取 {0} 张表失败，已二分重试：{1}".format(len(chunk), exc)]
            warns.extend(left_warns)
            warns.extend(right_warns)
            return combined_recs, warns, {
                "throttled_size": throttled,
                "unreachable_err": unreach_err,
                "network_failed": network_failed,
            }

    def _fetch_batch_with_bisect(self, chunk, cancel_event=None):
        recs, warns, _ = self._fetch_batch_internal(chunk, cancel_event=cancel_event)
        return recs, warns

    def fetch_tables_bulk(
        self,
        guids,
        batch_size=3,
        max_workers=1,
        progress_cb=None,
        cancel_event=None,
        max_consecutive_unreachable=2,
        max_consecutive_network_failures=6,
    ):
        clean_guids = []
        seen = set()
        for g in guids or []:
            gid = _safe_str(g)
            if gid and gid not in seen:
                seen.add(gid)
                clean_guids.append(gid)
        total = len(clean_guids)
        if total == 0:
            return [], []
        size = max(1, int(batch_size))
        workers = max(1, int(max_workers))
        max_unreach = max(1, int(max_consecutive_unreachable))
        max_net_fail = max(1, int(max_consecutive_network_failures))

        cursor = 0
        current_batch_size = size
        active_workers = workers
        consecutive_unreachable = 0
        consecutive_network_failures = 0
        abort_event = threading.Event()
        abort_err = None
        auth_err = None

        records = []
        warnings = []
        done = 0
        progress_lock = threading.Lock()

        def _handle_outcome(chunk_len, recs, warns, meta):
            nonlocal done, current_batch_size, active_workers
            nonlocal consecutive_unreachable, consecutive_network_failures, abort_err
            with progress_lock:
                records.extend(recs)
                warnings.extend(warns)
                done += chunk_len
                cur_done = done
            if meta.get("throttled_size") is not None:
                current_batch_size = max(1, min(current_batch_size, int(meta["throttled_size"])))
                active_workers = 1
            if meta.get("unreachable_err") is not None:
                active_workers = 1
                consecutive_unreachable += 1
                consecutive_network_failures += 1
                if consecutive_unreachable >= max_unreach:
                    if abort_err is None:
                        abort_err = meta["unreachable_err"]
                    abort_event.set()
            elif meta.get("network_failed"):
                consecutive_unreachable = 0
                consecutive_network_failures += 1
                if consecutive_network_failures >= max_net_fail:
                    if abort_err is None:
                        abort_err = AtlasError(
                            warns[-1] if warns else "Atlas 连续请求超时/失败",
                            error_kind="read_timeout",
                        )
                    abort_event.set()
            else:
                consecutive_unreachable = 0
                if recs or not warns:
                    consecutive_network_failures = 0
            if progress_cb is not None and not _is_stopped(cancel_event, abort_event):
                progress_cb(cur_done, total)

        if workers == 1 or total <= size:
            while cursor < total and not _is_stopped(cancel_event, abort_event):
                if done > 0 and self.request_interval_sec > 0:
                    if _wait_backoff(self.request_interval_sec, cancel_event, abort_event):
                        break
                chunk = clean_guids[cursor:cursor + current_batch_size]
                cursor += len(chunk)
                try:
                    recs, warns, meta = self._fetch_batch_internal(
                        chunk, cancel_event=cancel_event, abort_event=abort_event
                    )
                except AtlasError as exc:
                    if exc.error_kind == "auth":
                        if auth_err is None:
                            auth_err = exc
                        abort_event.set()
                        break
                    recs, warns, meta = [], ["批量拉取分片异常：{0}".format(exc)], _empty_batch_meta()
                _handle_outcome(len(chunk), recs, warns, meta)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                pending = {}

                def _submit_next():
                    nonlocal cursor
                    if _is_stopped(cancel_event, abort_event):
                        return False
                    if len(pending) >= active_workers or cursor >= total:
                        return False
                    if done > 0 and self.request_interval_sec > 0:
                        if _wait_backoff(self.request_interval_sec, cancel_event, abort_event):
                            return False
                    chunk = clean_guids[cursor:cursor + current_batch_size]
                    cursor += len(chunk)
                    fut = pool.submit(self._fetch_batch_internal, chunk, cancel_event, abort_event)
                    pending[fut] = len(chunk)
                    return True

                while _submit_next():
                    pass

                while pending:
                    done_futs, _ = concurrent.futures.wait(
                        list(pending.keys()),
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    for fut in done_futs:
                        ch_len = pending.pop(fut)
                        try:
                            recs, warns, meta = fut.result()
                        except AtlasError as exc:
                            if exc.error_kind == "auth":
                                if auth_err is None:
                                    auth_err = exc
                                abort_event.set()
                                continue
                            recs, warns, meta = [], ["批量拉取分片异常：{0}".format(exc)], _empty_batch_meta()
                        except Exception as exc:
                            recs, warns, meta = [], ["批量拉取分片异常：{0}".format(exc)], _empty_batch_meta()
                        _handle_outcome(ch_len, recs, warns, meta)
                    while _submit_next():
                        pass

        if cancel_event is not None and cancel_event.is_set():
            return records, warnings
        if auth_err is not None:
            raise auth_err
        if abort_err is not None:
            raise AtlasError(
                "Atlas 服务连接中断，已拉取 {0}/{1} 张表，剩余 {2} 张未拉取（已停止重试以保护版本库）：{3}".format(
                    len(records), total, max(0, total - len(records)), abort_err
                ),
                status_code=getattr(abort_err, "status_code", None),
                error_kind=getattr(abort_err, "error_kind", "unreachable"),
            )
        return records, warnings

    def fetch_table_lineage(self, guid):
        gid = _safe_str(guid)
        if not gid:
            return {"upstream_tables": [], "external_sources": []}
        data = self._request_json(
            "GET",
            "/api/atlas/v2/lineage/{0}".format(gid),
            params={"direction": "INPUT", "depth": 1},
            timeout=self.lineage_timeout,
        )
        return extract_upstream_lineage(gid, data)
