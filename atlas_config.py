# -*- coding: utf-8 -*-
import json
import os
import re
import threading
from urllib.parse import urlparse

from filter_store import normalize_pattern_list
from store_utils import atomic_write_text, utc_now_iso

DEFAULT_CONFIG_SEARCH_DIRS = (
    "/etc/hive",
    "/etc/spark",
    "/etc/atlas",
    "/etc/hadoop",
    "/opt/cloudera",
)
VALID_AUTH_MODES = ("kerberos", "none")
VALID_LAYER_STRATEGIES = ("auto", "schema", "prefix", "lineage", "dw_only")
MAX_DETECT_FILE_BYTES = 2 * 1024 * 1024
MAX_DETECT_DEPTH = 4
MIN_MAX_TABLES = 1
MAX_MAX_TABLES = 5000
DEFAULT_MAX_TABLES = 500

ATLAS_REST_LINE_RE = re.compile(r"atlas\.rest\.address", re.IGNORECASE)
URL_TOKEN_RE = re.compile(r"https?://[^\s,<\"']+", re.IGNORECASE)


def _is_candidate_config_file(filename):
    lower = (filename or "").lower()
    return (
        lower == "atlas-application.properties"
        or lower.endswith(".properties")
        or lower.endswith("-site.xml")
        or lower.endswith(".conf")
    )


def parse_atlas_urls(raw_url):
    text = str(raw_url or "").strip()
    if not text:
        return []
    parts = re.split(r"[\s,;]+", text)
    urls = []
    seen = set()
    for part in parts:
        token = part.strip().rstrip("/")
        if not token:
            continue
        parsed = urlparse(token)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise ValueError("无效的 Atlas URL：{0}（仅支持 http:// 或 https:// 地址）".format(part.strip()))
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        urls.append(token)
    return urls


def detect_atlas_url(environ=None, search_dirs=None):
    env = os.environ if environ is None else environ
    for env_key in ("DATADICT_ATLAS_URL", "ATLAS_URL"):
        raw = str(env.get(env_key) or "").strip()
        if raw:
            try:
                urls = parse_atlas_urls(raw)
                if urls:
                    return ",".join(urls)
            except ValueError:
                pass

    dirs = DEFAULT_CONFIG_SEARCH_DIRS if search_dirs is None else search_dirs
    found = []
    seen = set()
    for base_dir in dirs:
        if not base_dir or not os.path.isdir(base_dir):
            continue
        base_depth = base_dir.rstrip(os.sep).count(os.sep)
        for root, dirnames, filenames in os.walk(base_dir):
            cur_depth = root.rstrip(os.sep).count(os.sep) - base_depth
            if cur_depth >= MAX_DETECT_DEPTH:
                dirnames[:] = []
            for fname in sorted(filenames):
                if not _is_candidate_config_file(fname):
                    continue
                fpath = os.path.join(root, fname)
                if not os.path.isfile(fpath) or os.path.islink(fpath):
                    continue
                try:
                    if os.path.getsize(fpath) > MAX_DETECT_FILE_BYTES:
                        continue
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                except OSError:
                    continue
                lines = content.splitlines()
                for idx, line in enumerate(lines):
                    if not ATLAS_REST_LINE_RE.search(line):
                        continue
                    snippet = line
                    # XML properties commonly place <value> on the following line.
                    if idx + 1 < len(lines) and not URL_TOKEN_RE.search(snippet):
                        snippet = snippet + " " + lines[idx + 1]
                    for match in URL_TOKEN_RE.findall(snippet):
                        candidate = match.rstrip("/").rstrip(".,;]")
                        try:
                            parsed = parse_atlas_urls(candidate)
                        except ValueError:
                            continue
                        for u in parsed:
                            key = u.lower()
                            if key not in seen:
                                seen.add(key)
                                found.append(u)
                if found:
                    return ",".join(found)
    return ""


def compile_wildcard_patterns(patterns):
    compiled = []
    for raw in normalize_pattern_list(patterns):
        escaped = re.escape(raw)
        # Match label_engine.js semantics: % and * match .*, _ stays literal, case-insensitive.
        body = re.sub(r"(?:\\[*%]|[*%])+", ".*", escaped)
        compiled.append((
            "." in raw,
            re.compile("^" + body + "$", re.IGNORECASE),
        ))
    return compiled


def matches_table_filter(schema, table, include_patterns=None, exclude_patterns=None):
    inc = compile_wildcard_patterns(include_patterns)
    exc = compile_wildcard_patterns(exclude_patterns)
    tbl = str(table or "")
    full = "{0}.{1}".format(str(schema or ""), tbl)
    if inc:
        matched_inc = any((rx.match(full) if has_dot else rx.match(tbl)) for has_dot, rx in inc)
        if not matched_inc:
            return False
    if exc:
        matched_exc = any((rx.match(full) if has_dot else rx.match(tbl)) for has_dot, rx in exc)
        if matched_exc:
            return False
    return True


def _dedup_names(raw_items):
    if raw_items is None:
        items = []
    elif isinstance(raw_items, (list, tuple)):
        items = list(raw_items)
    elif isinstance(raw_items, str):
        items = re.split(r"[\r\n,，;；]+", raw_items)
    else:
        items = [str(raw_items)]
    result = []
    seen = set()
    for item in items:
        name = str(item or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result


def _normalize_tables_map(raw_tables):
    if raw_tables is None:
        return {}
    if not isinstance(raw_tables, dict):
        raise ValueError("tables 白名单必须是对象格式（{db: [table, ...]}）")
    normalized = {}
    db_key_map = {}
    for raw_db, raw_tbls in raw_tables.items():
        db_name = str(raw_db or "").strip()
        if not db_name:
            continue
        tbls = _dedup_names(raw_tbls)
        if not tbls:
            continue
        db_lower = db_name.lower()
        if db_lower in db_key_map:
            canonical_db = db_key_map[db_lower]
            existing = normalized[canonical_db]
            seen = set(t.lower() for t in existing)
            for t in tbls:
                if t.lower() not in seen:
                    existing.append(t)
                    seen.add(t.lower())
        else:
            db_key_map[db_lower] = db_name
            normalized[db_name] = tbls
    return normalized


def _parse_bool(value, default):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lower = value.strip().lower()
        if lower in ("true", "1", "yes", "on"):
            return True
        if lower in ("false", "0", "no", "off"):
            return False
    return bool(value)


def normalize_layer_rules(raw):
    entries = []
    if raw is None:
        return entries
    if isinstance(raw, str):
        for chunk in re.split(r"[\r\n;；]+", raw):
            line = chunk.strip()
            if not line:
                continue
            m = re.match(r"^(.*?)(?:->|=|:)(.*)$", line)
            if not m:
                continue
            left, right = m.group(1).strip(), m.group(2).strip()
            if not left or not right:
                continue
            for pat in re.split(r"[,，]+", left):
                p = pat.strip()
                if p:
                    entries.append({"pattern": p, "layer": right})
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                left = str(item.get("pattern") or "").strip()
                right = str(item.get("layer") or "").strip()
                if left and right:
                    for pat in re.split(r"[,，]+", left):
                        p = pat.strip()
                        if p:
                            entries.append({"pattern": p, "layer": right})
            elif isinstance(item, str):
                entries.extend(normalize_layer_rules(item))
    else:
        raise ValueError("layer_rules 格式无效")

    deduped = []
    seen = set()
    for e in entries:
        key = (e["pattern"].lower(), e["layer"].lower())
        if key in seen:
            continue
        seen.add(key)
        deduped.append(e)
    return deduped


def match_layer_rule(schema, table, layer_rules):
    rules = normalize_layer_rules(layer_rules)
    if not rules:
        return ""
    sc = str(schema or "")
    tbl = str(table or "")
    full = "{0}.{1}".format(sc, tbl)
    for rule in rules:
        pat = rule["pattern"]
        compiled = compile_wildcard_patterns([pat])
        if not compiled:
            continue
        has_dot, rx = compiled[0]
        if has_dot:
            if rx.match(full):
                return rule["layer"]
        else:
            if rx.match(tbl) or rx.match(sc):
                return rule["layer"]
    return ""


def normalize_config(payload):
    if payload is None:
        raw = {}
    elif isinstance(payload, dict):
        raw = payload
    else:
        raise ValueError("无效的 Atlas 配置数据")

    raw_url = str(raw.get("atlas_url") or "").strip()
    atlas_url = ",".join(parse_atlas_urls(raw_url)) if raw_url else ""

    auth_mode = str(raw.get("auth_mode") or "kerberos").strip().lower()
    if auth_mode not in VALID_AUTH_MODES:
        raise ValueError("不支持的认证方式：{0}（仅支持 kerberos 或 none）".format(auth_mode))

    databases = _dedup_names(raw.get("databases"))
    tables = _normalize_tables_map(raw.get("tables"))
    table_include_patterns = normalize_pattern_list(raw.get("table_include_patterns"))
    table_exclude_patterns = normalize_pattern_list(raw.get("table_exclude_patterns"))
    include_lineage = _parse_bool(raw.get("include_lineage"), True)
    skip_empty_tables = _parse_bool(raw.get("skip_empty_tables"), True)

    raw_max = raw.get("max_tables", DEFAULT_MAX_TABLES)
    try:
        max_tables = int(raw_max) if raw_max not in (None, "") else DEFAULT_MAX_TABLES
    except (TypeError, ValueError):
        raise ValueError("max_tables 必须是整数")
    max_tables = max(MIN_MAX_TABLES, min(MAX_MAX_TABLES, max_tables))

    layer_strategy = str(raw.get("layer_strategy") or "auto").strip().lower()
    if layer_strategy not in VALID_LAYER_STRATEGIES:
        raise ValueError(
            "不支持的分层策略：{0}（可选：{1}）".format(layer_strategy, ", ".join(VALID_LAYER_STRATEGIES))
        )
    layer_rules = normalize_layer_rules(raw.get("layer_rules"))

    return {
        "atlas_url": atlas_url,
        "auth_mode": auth_mode,
        "databases": databases,
        "tables": tables,
        "table_include_patterns": table_include_patterns,
        "table_exclude_patterns": table_exclude_patterns,
        "include_lineage": include_lineage,
        "skip_empty_tables": skip_empty_tables,
        "max_tables": max_tables,
        "layer_strategy": layer_strategy,
        "layer_rules": layer_rules,
    }


def default_config():
    cfg = normalize_config({})
    cfg["updated_at"] = None
    return cfg


class AtlasConfigStore(object):
    def __init__(self, config_path):
        self.config_path = os.path.abspath(config_path)
        self._lock = threading.Lock()

    def _read_unlocked(self):
        if not os.path.isfile(self.config_path):
            return default_config()
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return default_config()
        if not isinstance(data, dict):
            return default_config()
        try:
            cfg = normalize_config(data)
        except ValueError:
            cfg = normalize_config({})
        cfg["updated_at"] = data.get("updated_at")
        return cfg

    def get_config(self):
        with self._lock:
            return dict(self._read_unlocked())

    def save_config(self, payload):
        cfg = normalize_config(payload)
        cfg["updated_at"] = utc_now_iso()
        with self._lock:
            atomic_write_text(self.config_path, json.dumps(cfg, ensure_ascii=False, indent=2))
            return dict(cfg)
