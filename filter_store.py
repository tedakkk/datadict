# -*- coding: utf-8 -*-
import datetime
import json
import os
import re
import threading
import uuid

SPLIT_RE = re.compile(r"[\r\n,，;；]+")


def _utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_text(path, text):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp_path, path)


def normalize_pattern_list(raw):
    if raw is None:
        items = []
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    elif isinstance(raw, str):
        items = SPLIT_RE.split(raw)
    else:
        items = SPLIT_RE.split(str(raw))

    result = []
    seen = set()
    for item in items:
        token = str(item or "").strip()
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
            token = token[1:-1].strip()
        if not token:
            continue
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(token)
    return result


class FilterRuleStore(object):
    def __init__(self, rules_path):
        self.rules_path = os.path.abspath(rules_path)
        self._lock = threading.Lock()

    def _read_unlocked(self):
        if not os.path.isfile(self.rules_path):
            return {"active_rule_id": None, "rules": []}
        with open(self.rules_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"active_rule_id": None, "rules": []}
        raw_rules = data.get("rules")
        rules = [r for r in raw_rules if isinstance(r, dict) and r.get("id")] if isinstance(raw_rules, list) else []
        valid_ids = set(r["id"] for r in rules)
        active = data.get("active_rule_id")
        if active not in valid_ids:
            active = None
        return {"active_rule_id": active, "rules": rules}

    def _write_unlocked(self, data):
        _atomic_write_text(self.rules_path, json.dumps(data, ensure_ascii=False, indent=2))

    def list_rules(self):
        with self._lock:
            return self._read_unlocked()

    def save_rule(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("无效的规则数据")
        name = str(payload.get("name") or "").strip()[:120]
        if not name:
            raise ValueError("请输入规则名称")
        description = str(payload.get("description") or "").strip()[:500]
        req_id = str(payload.get("id") or "").strip() or None
        now_iso = _utc_now_iso()

        fields = {
            "name": name,
            "description": description,
            "schema_include": normalize_pattern_list(payload.get("schema_include")),
            "schema_exclude": normalize_pattern_list(payload.get("schema_exclude")),
            "table_include": normalize_pattern_list(payload.get("table_include")),
            "table_exclude": normalize_pattern_list(payload.get("table_exclude")),
            "col_include": normalize_pattern_list(payload.get("col_include")),
            "col_exclude": normalize_pattern_list(payload.get("col_exclude")),
            "anti_join_enabled": bool(payload.get("anti_join_enabled", False)),
            "anti_join_patterns": normalize_pattern_list(payload.get("anti_join_patterns")),
        }

        with self._lock:
            data = self._read_unlocked()
            rules = data["rules"]
            saved = None
            if req_id:
                for idx, existing in enumerate(rules):
                    if existing.get("id") == req_id:
                        saved = dict(fields)
                        saved["id"] = req_id
                        saved["created_at"] = existing.get("created_at") or now_iso
                        saved["updated_at"] = now_iso
                        rules[idx] = saved
                        break
            if saved is None:
                saved = dict(fields)
                saved["id"] = "rule_" + uuid.uuid4().hex[:10]
                saved["created_at"] = now_iso
                saved["updated_at"] = now_iso
                rules.append(saved)
            data["active_rule_id"] = saved["id"]
            self._write_unlocked(data)
            return {
                "rule": saved,
                "active_rule_id": data["active_rule_id"],
                "rules": list(rules),
            }

    def select_rule(self, rule_id):
        rid = str(rule_id or "").strip() or None
        with self._lock:
            data = self._read_unlocked()
            if rid is not None:
                ids = set(r["id"] for r in data["rules"])
                if rid not in ids:
                    raise KeyError("Filter rule not found: {0}".format(rid))
            data["active_rule_id"] = rid
            self._write_unlocked(data)
            return data

    def delete_rule(self, rule_id):
        rid = str(rule_id or "").strip()
        with self._lock:
            data = self._read_unlocked()
            remaining = []
            found = False
            for r in data["rules"]:
                if r.get("id") == rid:
                    found = True
                else:
                    remaining.append(r)
            if not found:
                raise KeyError("Filter rule not found: {0}".format(rid))
            data["rules"] = remaining
            if data.get("active_rule_id") == rid:
                data["active_rule_id"] = remaining[-1]["id"] if remaining else None
            self._write_unlocked(data)
            return data
