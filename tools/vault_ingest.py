#!/usr/bin/env python3
"""本地知识库入库校验、去重与受控更新；只写本地 Obsidian Markdown 文件。"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_VAULT = SCRIPT_DIR.parents[1]
DEFAULT_SCHEMA = SCRIPT_DIR / "字段规范.json"
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TAG = re.compile(r"^[\w\u4e00-\u9fff][\w\u4e00-\u9fff/-]*$", re.UNICODE)
IDENTIFIER = re.compile(r"^[^\s\x00-\x1f\x7f]+$")
FOOTER = re.compile(r"^(?:\[\[(\d{4}-\d{2}-\d{2})\|当天日记\]\] · )?\[\[首页\]\]$")
LINK = re.compile(r"\[\[([^\]]+)\]\]")
REVISION_LINE = re.compile(r"^v(\d+) · (\d{4}-\d{2}-\d{2}T[^ ]+) · (.+)$")


class IngestError(Exception):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def note_id(source_id: str) -> str:
    return "kb-" + sha256(source_id)[:12]


def iso_time(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IngestError("INVALID_FIELD", f"{field} 必须是带时区的 ISO 8601 时间")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise IngestError("INVALID_FIELD", f"{field} 不是有效的 ISO 8601 时间") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise IngestError("INVALID_FIELD", f"{field} 必须包含时区")
    return parsed.isoformat(timespec="seconds")


def current_time(value: str | None) -> str:
    if value is None:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    return iso_time(value, "--now")


def clean_text(value: Any, field: str, *, multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise IngestError("INVALID_FIELD", f"{field} 必须是字符串")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if CONTROL.search(value) or (not multiline and ("\n" in value or "\t" in value)):
        raise IngestError("INVALID_FIELD", f"{field} 含有不允许的控制字符或换行")
    return value


def require_keys(obj: Any, allowed: set[str], required: set[str], field: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise IngestError("INVALID_FIELD", f"{field} 必须是对象")
    extra = sorted(set(obj) - allowed)
    missing = sorted(required - set(obj))
    if extra:
        raise IngestError("UNKNOWN_FIELD", f"{field} 含有未知字段：{', '.join(extra)}")
    if missing:
        raise IngestError("MISSING_FIELD", f"{field} 缺少必填字段：{', '.join(missing)}")
    return obj


def fingerprint_key(content: str) -> str:
    text = unicodedata.normalize("NFKC", content).casefold()
    key = "".join(ch for ch in text if not ch.isspace() and not unicodedata.category(ch).startswith("P"))
    return key if key else text.strip()


class VaultIngestor:
    def __init__(self, root: Path | str | None = None, schema_path: Path | str | None = None):
        self.root = Path(root).resolve() if root else DEFAULT_VAULT
        self.schema_path = Path(schema_path) if schema_path else DEFAULT_SCHEMA
        try:
            self.schema = json.loads(self.schema_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IngestError("SCHEMA_ERROR", f"无法读取字段规范：{exc}") from exc
        self.limits = self.schema["limits"]
        self.types = self.schema["types"]
        self.version = self.schema["schema_version"]
        self.history_root = self.root / self.schema["history_directory"]
        if not self.root.is_dir():
            raise IngestError("VAULT_NOT_FOUND", f"知识库目录不存在：{self.root}")

    # ---------- 读取与索引 ----------
    def all_notes(self) -> list[Path]:
        return sorted(p for p in self.root.rglob("*.md") if not any(part.startswith(".") for part in p.relative_to(self.root).parts))

    def resolve_note(self, target: str) -> Path:
        root = self.root
        if "/" in target or "\\" in target:
            rel = target.replace("\\", "/")
            if rel.startswith("/") or ".." in Path(rel).parts:
                raise IngestError("INVALID_RELATED", f"关联笔记路径越界：{target}")
            path = root / (rel if rel.endswith(".md") else rel + ".md")
            try:
                path.resolve().relative_to(root)
            except ValueError as exc:
                raise IngestError("INVALID_RELATED", f"关联笔记路径越界：{target}") from exc
            if not path.is_file():
                raise IngestError("BROKEN_LINK", f"关联笔记不存在：{target}")
            return path
        matches = [p for p in self.all_notes() if p.stem == target]
        if not matches:
            raise IngestError("BROKEN_LINK", f"关联笔记不存在：{target}")
        if len(matches) > 1:
            raise IngestError("AMBIGUOUS_LINK", f"关联笔记标题不唯一，请改用相对路径：{target}")
        return matches[0]

    def relpath(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def link_target(self, path: Path) -> str:
        if len([p for p in self.all_notes() if p.stem == path.stem]) == 1:
            return path.stem
        return self.relpath(path)[:-3]

    def read_note(self, path: Path) -> tuple[dict[str, Any], str, str]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise IngestError("READ_FAILED", f"无法读取笔记：{self.relpath(path)}：{exc}") from exc
        match = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
        if not match:
            raise IngestError("INVALID_NOTE", f"缺少有效属性区：{self.relpath(path)}")
        try:
            fm = yaml.safe_load(match.group(1))
        except yaml.YAMLError as exc:
            raise IngestError("INVALID_NOTE", f"属性区不是有效 YAML：{self.relpath(path)}") from exc
        if not isinstance(fm, dict):
            raise IngestError("INVALID_NOTE", f"属性区必须是键值对象：{self.relpath(path)}")
        return fm, text[match.end():], text

    # ---------- 字段校验 ----------
    def normalize_payload(self, raw: Any) -> dict[str, Any]:
        lim = self.limits
        allowed = {"title", "type", "content", "source", "captured_at", "source_id", "tags", "sections", "related"}
        required = {"title", "type", "content", "source", "captured_at", "tags"}
        data = require_keys(raw, allowed, required, "入库载荷")

        title = clean_text(data["title"], "title").strip()
        if not title or len(title) > lim["title_max"]:
            raise IngestError("INVALID_TITLE", f"title 长度必须在 1–{lim['title_max']} 之间")
        if title.endswith(".") or any(c in title for c in '<>:"/\\|?*'):
            raise IngestError("INVALID_TITLE", "title 含有文件名不允许的字符")
        if title.split(".")[0].upper() in WINDOWS_RESERVED:
            raise IngestError("INVALID_TITLE", "title 是保留文件名")

        typ = clean_text(data["type"], "type").strip()
        if typ not in self.types:
            raise IngestError("INVALID_TYPE", f"不支持的 type：{typ}；可选：{', '.join(self.types)}")

        content = clean_text(data["content"], "content", multiline=True).strip("\n")
        if not content.strip():
            raise IngestError("INVALID_CONTENT", "content 不能为空")
        if len(content) > lim["content_max"]:
            raise IngestError("FIELD_TOO_LONG", f"content 超过 {lim['content_max']} 字符")

        source = clean_text(data["source"], "source").strip()
        if not source or len(source) > lim["source_max"]:
            raise IngestError("INVALID_FIELD", f"source 长度必须在 1–{lim['source_max']} 之间")

        captured_at = iso_time(data["captured_at"], "captured_at")

        raw_source_id = data.get("source_id")
        if raw_source_id is None:
            source_id = "auto:" + sha256(source + "|" + captured_at)[:16]
        else:
            source_id = clean_text(raw_source_id, "source_id").strip()
            if not source_id or len(source_id) > lim["source_id_max"] or not IDENTIFIER.fullmatch(source_id):
                raise IngestError("INVALID_FIELD", "source_id 必须是无空白、无控制字符的稳定标识")
        identifier = note_id(source_id)

        tags_raw = data["tags"]
        if not isinstance(tags_raw, list) or not (1 <= len(tags_raw) <= lim["tags_max"]):
            raise IngestError("INVALID_TAGS", f"tags 必须是包含 1–{lim['tags_max']} 项的列表")
        tags: list[str] = []
        folded: set[str] = set()
        for index, item in enumerate(tags_raw):
            tag = clean_text(item, f"tags[{index}]").strip()
            if not tag or len(tag) > lim["tag_max"] or not TAG.fullmatch(tag) or "//" in tag or tag.endswith("/"):
                raise IngestError("INVALID_TAGS", f"无效标签：{tag!r}")
            if tag.casefold() in folded:
                raise IngestError("INVALID_TAGS", f"标签重复：{tag}")
            folded.add(tag.casefold())
            tags.append(tag)

        sections_raw = data.get("sections", [])
        if not isinstance(sections_raw, list) or len(sections_raw) > lim["sections_max"]:
            raise IngestError("INVALID_SECTIONS", f"sections 必须是最多 {lim['sections_max']} 项的列表")
        sections: list[dict[str, str]] = []
        headings = {h.casefold() for h in self.schema["reserved_sections"]}
        for index, item in enumerate(sections_raw):
            entry = require_keys(item, {"heading", "body"}, {"heading", "body"}, f"sections[{index}]")
            heading = clean_text(entry["heading"], f"sections[{index}].heading").strip()
            body = clean_text(entry["body"], f"sections[{index}].body", multiline=True).strip("\n")
            if not heading or len(heading) > lim["section_heading_max"] or heading.startswith("#"):
                raise IngestError("INVALID_SECTIONS", f"sections[{index}].heading 无效")
            if heading.casefold() in headings:
                raise IngestError("INVALID_SECTIONS", f"章节标题保留或重复：{heading}")
            if not body.strip() or len(body) > lim["section_body_max"]:
                raise IngestError("INVALID_SECTIONS", f"sections[{index}].body 为空或超长")
            if re.search(r"(?m)^## ", body):
                raise IngestError("INVALID_SECTIONS", f"整理正文不得包含二级标题行：{heading}")
            headings.add(heading.casefold())
            sections.append({"heading": heading, "body": body})

        related_raw = data.get("related", [])
        if not isinstance(related_raw, list) or len(related_raw) > lim["related_max"]:
            raise IngestError("INVALID_RELATED", f"related 必须是最多 {lim['related_max']} 项的列表")
        related: list[dict[str, str]] = []
        seen_related: set[str] = set()
        for index, item in enumerate(related_raw):
            if isinstance(item, str):
                raw_target, note = item, ""
            else:
                entry = require_keys(item, {"target", "note"}, {"target"}, f"related[{index}]")
                raw_target, note = entry["target"], entry.get("note", "")
            target = clean_text(raw_target, f"related[{index}].target").strip()
            if target.lower().endswith(".md"):
                target = target[:-3]
            note = clean_text(note, f"related[{index}].note").strip()
            if not target or any(c in target for c in "[]|#^"):
                raise IngestError("INVALID_RELATED", f"related[{index}].target 格式无效")
            if len(note) > lim["related_note_max"]:
                raise IngestError("INVALID_RELATED", f"related[{index}].note 超过 {lim['related_note_max']} 字符")
            own = self.root / self.types[typ]["directory"] / (title + ".md")
            if target in {title, self.relpath(own)[:-3]}:
                raise IngestError("INVALID_RELATED", "related 不能指向当前笔记自身")
            resolved = self.resolve_note(target)
            if resolved == own:
                raise IngestError("INVALID_RELATED", "related 不能指向当前笔记自身")
            canonical = self.link_target(resolved)
            if canonical.casefold() in seen_related:
                raise IngestError("INVALID_RELATED", f"related 重复：{canonical}")
            seen_related.add(canonical.casefold())
            related.append({"target": canonical, "note": note})

        normalized = {
            "title": title, "type": typ, "status": self.types[typ]["status"],
            "source": source, "source_id": source_id, "captured_at": captured_at,
            "content": content, "tags": tags, "sections": sections, "related": related,
            "content_hash": sha256(content),
            "fingerprint": sha256(fingerprint_key(content)),
            "id": identifier,
        }
        normalized["payload_hash"] = self.payload_hash(normalized)
        return normalized

    def payload_hash(self, value: dict[str, Any]) -> str:
        identity = {
            "schema_version": self.version,
            "title": value["title"], "type": value["type"], "source": value["source"],
            "source_id": value["source_id"], "captured_at": value["captured_at"],
            "content": value["content"], "tags": value["tags"],
            "sections": value["sections"], "related": value["related"],
        }
        return sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")))

    # ---------- 渲染与解析 ----------
    def render_note(self, meta: dict[str, Any], norm: dict[str, Any]) -> str:
        fm = {
            "id": meta["id"], "规范版本": self.version, "类型": norm["type"], "状态": norm["status"],
            "来源": norm["source"], "来源ID": norm["source_id"], "记录时间": norm["captured_at"],
            "创建时间": meta["created_at"], "更新时间": meta["updated_at"], "修订": meta["revision"],
            "内容哈希": norm["content_hash"], "内容指纹": norm["fingerprint"], "入库哈希": norm["payload_hash"],
            "tags": norm["tags"],
        }
        if meta.get("suspects"):
            fm["疑似重复"] = "、".join(f"[[{target}]]" for target in meta["suspects"])
        fm["修订记录"] = meta.get("revision_log", [])
        front = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False, default_flow_style=False, width=160).rstrip("\n")
        raw_lines = ["> " + line if line else ">" for line in norm["content"].split("\n")]
        blocks = [f"# {norm['title']}", "## 原话\n\n" + "\n".join(raw_lines)]
        for section in norm["sections"]:
            blocks.append(f"## {section['heading']}\n\n{section['body']}")
        if norm["related"]:
            lines = ["- [[" + item["target"] + "]]" + (" " + item["note"] if item["note"] else "") for item in norm["related"]]
            blocks.append("## 相关笔记\n\n" + "\n".join(lines))
        if meta.get("revision_log"):
            blocks.append("## 修订记录\n\n" + "\n".join("- " + line for line in meta["revision_log"]))
        diary_date = datetime.fromisoformat(norm["captured_at"]).date().isoformat()
        footer = f"[[{diary_date}|当天日记]] · [[首页]]" if (self.root / "07_Diary" / f"{diary_date}.md").is_file() else "[[首页]]"
        return "---\n" + front + "\n---\n" + "\n\n".join(blocks) + "\n\n" + footer + "\n"

    def parse_note(self, path: Path, *, check_history: bool = False) -> dict[str, Any]:
        fm, body, text = self.read_note(path)
        rel = self.relpath(path)
        required = {"id", "规范版本", "类型", "状态", "来源", "来源ID", "记录时间", "创建时间", "更新时间", "修订", "内容哈希", "内容指纹", "入库哈希", "tags", "修订记录"}
        missing = sorted(required - set(fm))
        extra = sorted(set(fm) - required - {"疑似重复"})
        if missing or extra:
            raise IngestError("INVALID_NOTE", f"{rel} 属性不完整或含未知字段", {"missing": missing, "extra": extra})
        if fm["规范版本"] != self.version:
            raise IngestError("INVALID_NOTE", f"{rel} 规范版本不匹配")
        for key in ("id", "类型", "状态", "来源", "来源ID", "记录时间", "创建时间", "更新时间", "内容哈希", "内容指纹", "入库哈希"):
            if not isinstance(fm[key], str):
                raise IngestError("INVALID_NOTE", f"{rel} 属性 {key} 必须是字符串")
        if isinstance(fm["修订"], bool) or not isinstance(fm["修订"], int) or fm["修订"] < 1:
            raise IngestError("INVALID_NOTE", f"{rel} 修订必须是正整数")
        revision = fm["修订"]
        revision_log = fm["修订记录"]
        if not isinstance(revision_log, list) or len(revision_log) != revision - 1 or any(not isinstance(x, str) for x in revision_log):
            raise IngestError("INVALID_NOTE", f"{rel} 修订记录与修订号不一致")
        created = iso_time(fm["创建时间"], "创建时间")
        updated = iso_time(fm["更新时间"], "更新时间")
        if created != fm["创建时间"] or updated != fm["更新时间"]:
            raise IngestError("INVALID_NOTE", f"{rel} 时间格式未规范化")
        if datetime.fromisoformat(updated) < datetime.fromisoformat(created):
            raise IngestError("INVALID_NOTE", f"{rel} 更新时间早于创建时间")
        if revision == 1 and (created != updated or revision_log):
            raise IngestError("INVALID_NOTE", f"{rel} 第 1 版时间或修订记录不一致")
        if revision > 1:
            if not revision_log:
                raise IngestError("INVALID_NOTE", f"{rel} 缺少修订记录")
            match = REVISION_LINE.fullmatch(revision_log[-1])
            if not match or int(match.group(1)) != revision or match.group(2) != updated:
                raise IngestError("INVALID_NOTE", f"{rel} 最新修订记录与更新时间不一致")
            if check_history:
                for version in range(1, revision):
                    snapshot = self.history_root / fm["id"] / f"v{version:04d}.md"
                    if not snapshot.is_file():
                        raise IngestError("HISTORY_MISSING", f"{rel} 缺少历史快照：{self.relpath(snapshot)}")

        lines = body.strip("\n").split("\n")
        if not lines or not lines[0].startswith("# ") or not lines[0][2:].strip():
            raise IngestError("INVALID_NOTE", f"{rel} 缺少一级标题")
        title = lines[0][2:].strip()
        if len(lines) < 2 or lines[1] != "":
            raise IngestError("INVALID_NOTE", f"{rel} 一级标题后必须空一行")
        footer = lines[-1]
        footer_match = FOOTER.fullmatch(footer)
        if not footer_match:
            raise IngestError("INVALID_NOTE", f"{rel} 页脚入口无效")
        if not (self.root / "首页.md").is_file() and not any(p.stem == "首页" for p in self.all_notes()):
            raise IngestError("BROKEN_LINK", f"{rel} 页脚链接的首页不存在")
        rest = "\n".join(lines[2:-1]).rstrip("\n")
        parts = re.split(r"(?m)^## (.+)\n", rest)
        if parts[0].strip() or len(parts) < 3 or len(parts) % 2 == 0:
            raise IngestError("INVALID_NOTE", f"{rel} 正文结构无效")
        sections: list[dict[str, str]] = []
        related: list[dict[str, str]] = []
        parsed_revisions: list[str] = []
        raw_content: str | None = None
        seen_headings: set[str] = set()
        for index in range(1, len(parts), 2):
            heading = parts[index].strip()
            chunk = parts[index + 1]
            if chunk.startswith("\n"):
                chunk = chunk[1:]
            chunk = chunk.strip("\n")
            if not heading or heading in seen_headings:
                raise IngestError("INVALID_NOTE", f"{rel} 章节标题为空或重复：{heading}")
            seen_headings.add(heading)
            if heading == "原话":
                quote_lines = chunk.split("\n") if chunk else []
                decoded: list[str] = []
                for line in quote_lines:
                    if line == ">":
                        decoded.append("")
                    elif line.startswith("> "):
                        decoded.append(line[2:])
                    else:
                        raise IngestError("INVALID_NOTE", f"{rel} 原话区含有非引用行")
                raw_content = "\n".join(decoded)
            elif heading == "相关笔记":
                for line in chunk.split("\n"):
                    if not line.strip():
                        continue
                    item = re.match(r"^- \[\[([^\]]+)\]\](?: (.*))?$", line)
                    if not item:
                        raise IngestError("INVALID_NOTE", f"{rel} 相关笔记格式无效")
                    related.append({"target": item.group(1), "note": item.group(2) or ""})
            elif heading == "修订记录":
                for line in chunk.split("\n"):
                    if not line.startswith("- "):
                        raise IngestError("INVALID_NOTE", f"{rel} 修订记录格式无效")
                    parsed_revisions.append(line[2:])
            else:
                if not chunk.strip():
                    raise IngestError("INVALID_NOTE", f"{rel} 章节内容为空：{heading}")
                sections.append({"heading": heading, "body": chunk})
        if raw_content is None:
            raise IngestError("INVALID_NOTE", f"{rel} 缺少原话区")
        if parsed_revisions != revision_log:
            raise IngestError("INVALID_NOTE", f"{rel} 修订记录正文与属性不一致")
        if footer_match.group(1):
            if footer_match.group(1) != datetime.fromisoformat(fm["记录时间"]).date().isoformat():
                raise IngestError("INVALID_NOTE", f"{rel} 日记链接日期与记录时间不一致")
            diary = self.root / "07_Diary" / f"{footer_match.group(1)}.md"
            if not diary.is_file():
                raise IngestError("BROKEN_LINK", f"{rel} 页脚链接的当天日记不存在")

        raw_payload = {
            "title": title, "type": fm["类型"], "content": raw_content,
            "source": fm["来源"], "captured_at": fm["记录时间"], "source_id": fm["来源ID"],
            "tags": fm["tags"], "sections": sections, "related": related,
        }
        norm = self.normalize_payload(raw_payload)
        checks = {
            "id": ("id", norm["id"]), "类型": ("type", norm["type"]), "状态": ("status", norm["status"]),
            "来源": ("source", norm["source"]), "来源ID": ("source_id", norm["source_id"]),
            "记录时间": ("captured_at", norm["captured_at"]), "内容哈希": ("content_hash", norm["content_hash"]),
            "内容指纹": ("fingerprint", norm["fingerprint"]), "入库哈希": ("payload_hash", norm["payload_hash"]),
            "tags": ("tags", norm["tags"]),
        }
        for key, (norm_key, expected) in checks.items():
            if fm[key] != expected:
                raise IngestError("INVALID_NOTE", f"{rel} 属性 {key} 与正文校验结果不一致")
        if path.stem != norm["title"] or path.parent != self.root / self.types[norm["type"]]["directory"]:
            raise IngestError("INVALID_NOTE", f"{rel} 文件名或所在目录与字段不符")
        suspects = []
        if "疑似重复" in fm:
            raw_suspect = fm["疑似重复"]
            if not isinstance(raw_suspect, str):
                raise IngestError("INVALID_NOTE", f"{rel} 疑似重复必须是链接字符串")
            found = LINK.findall(raw_suspect)
            if not found or "、".join(f"[[{x}]]" for x in found) != raw_suspect:
                raise IngestError("INVALID_NOTE", f"{rel} 疑似重复链接格式无效")
            for item in found:
                target = self.resolve_note(item)
                if target == path:
                    raise IngestError("INVALID_NOTE", f"{rel} 疑似重复不能指向自身")
                suspects.append(self.link_target(target))
        text_links = LINK.findall(rest) + LINK.findall(footer)
        for raw_target in text_links:
            target = raw_target.split("|", 1)[0].split("#", 1)[0].split("^", 1)[0].strip()
            if not target:
                raise IngestError("INVALID_NOTE", f"{rel} 含有空链接")
            try:
                self.resolve_note(target)
            except IngestError as exc:
                raise IngestError("BROKEN_LINK", f"{rel} 含失效链接：{target}") from exc

        meta = {
            "id": fm["id"], "revision": revision, "created_at": created, "updated_at": updated,
            "revision_log": revision_log, "suspects": suspects,
        }
        return {"path": path, "rel": rel, "text": text, "norm": norm, "meta": meta}

    def load_managed(self) -> list[dict[str, Any]]:
        result = []
        for path in self.all_notes():
            try:
                fm, _, _ = self.read_note(path)
            except IngestError as exc:
                if exc.code == "INVALID_NOTE" and "缺少有效属性区" in exc.message:
                    continue
                raise
            if "id" in fm or "规范版本" in fm:
                result.append(self.parse_note(path))
        ids: dict[str, str] = {}
        hashes: dict[str, str] = {}
        for note in result:
            identifier, digest = note["meta"]["id"], note["norm"]["content_hash"]
            if identifier in ids:
                raise IngestError("DUPLICATE_ID", f"来源 ID 重复：{ids[identifier]} 与 {note['rel']}")
            if digest in hashes:
                raise IngestError("DUPLICATE_CONTENT", f"相同原话已存放在：{hashes[digest]} 与 {note['rel']}")
            ids[identifier] = note["rel"]
            hashes[digest] = note["rel"]
        return result

    # ---------- 写入保存 ----------
    def write_atomic(self, path: Path, text: str) -> None:
        temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
        try:
            with temp.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
        except OSError as exc:
            raise IngestError("WRITE_FAILED", f"写入失败：{self.relpath(path)}：{exc}") from exc
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass

    def receipt(self, status: str, note: dict[str, Any], **extra: Any) -> dict[str, Any]:
        norm = note["norm"]
        data = {
            "ok": True, "status": status, "id": note["meta"]["id"], "path": note["rel"],
            "title": norm["title"], "type": norm["type"], "revision": note["meta"]["revision"],
            "content_hash": norm["content_hash"], "payload_hash": norm["payload_hash"],
        }
        data.update(extra)
        return data

    def ingest(self, payload: Any, now: str | None = None) -> dict[str, Any]:
        norm = self.normalize_payload(copy.deepcopy(payload))
        timestamp = current_time(now)
        managed = self.load_managed()
        same_id = [n for n in managed if n["meta"]["id"] == norm["id"]]
        if len(same_id) > 1:
            raise IngestError("DUPLICATE_ID", "索引中发现重复的来源 ID")
        others = [n for n in managed if n["meta"]["id"] != norm["id"]]
        if same_id:
            return self._update(same_id[0], norm, timestamp, others)

        exact = [n for n in others if n["norm"]["content_hash"] == norm["content_hash"]]
        if exact:
            existing = exact[0]
            return self.receipt("duplicate_skipped", existing, reason="原话完全相同", duplicate_of=existing["rel"])
        near = [n for n in others if n["norm"]["fingerprint"] == norm["fingerprint"]]
        suspects = [self.link_target(n["path"]) for n in near]
        warnings = [f"疑似与「{n['norm']['title']}」重复（{n['rel']}）" for n in near]

        title = norm["title"]
        directory = self.types[norm["type"]]["directory"]
        folder = self.root / directory
        if not folder.is_dir():
            raise IngestError("MISSING_DIRECTORY", f"目标目录不存在：{directory}")
        target = folder / f"{title}.md"
        if any(p.stem == title for p in self.all_notes()):
            raise IngestError("TITLE_COLLISION", f"已有同名笔记，拒绝覆盖：{title}")
        if target.exists():
            raise IngestError("FILE_EXISTS", f"目标文件已存在，拒绝覆盖：{self.relpath(target)}")

        meta = {"id": norm["id"], "created_at": timestamp, "updated_at": timestamp, "revision": 1, "revision_log": [], "suspects": suspects}
        text = self.render_note(meta, norm)
        self.write_atomic(target, text)
        try:
            saved = self.parse_note(target)
            if saved["text"] != text:
                raise IngestError("VERIFY_FAILED", "读回内容与预期不一致")
        except Exception as exc:
            try:
                target.unlink()
            except OSError:
                pass
            if isinstance(exc, IngestError):
                raise IngestError("VERIFY_FAILED", f"读回校验失败，已回滚新文件：{exc.message}") from exc
            raise
        return self.receipt("created", saved, warnings=warnings, suspects=suspects)

    def _update(self, existing: dict[str, Any], norm: dict[str, Any], timestamp: str, others: list[dict[str, Any]]) -> dict[str, Any]:
        old, meta = existing["norm"], existing["meta"]
        if existing["norm"]["status"] != norm["status"]:
            raise IngestError("REVIEW_REQUIRED", "待审核或已审核状态与自动入库不一致，请人工处理")
        immutable = {"title": "标题", "type": "类型", "source": "来源", "source_id": "来源ID", "captured_at": "记录时间"}
        changed_immutable = [label for key, label in immutable.items() if old[key] != norm[key]]
        if changed_immutable:
            raise IngestError("IMMUTABLE_FIELD", f"同一来源的这些字段不可改：{'、'.join(changed_immutable)}；如需更换请新建来源")
        if old["payload_hash"] == norm["payload_hash"]:
            return self.receipt("unchanged", existing, warnings=[], message="已存在且内容一致，未改动")

        exact = [n for n in others if n["norm"]["content_hash"] == norm["content_hash"]]
        if exact:
            raise IngestError("DUPLICATE_CONFLICT", f"修改后的原话与另一篇笔记完全相同：{exact[0]['rel']}，未写入")
        near = [n for n in others if n["norm"]["fingerprint"] == norm["fingerprint"]]
        suspects = [self.link_target(n["path"]) for n in near]
        warnings = [f"疑似与「{n['norm']['title']}」重复（{n['rel']}）" for n in near]

        changed = []
        if old["content"] != norm["content"]:
            changed.append("原话")
        if old["tags"] != norm["tags"]:
            changed.append("标签")
        if old["sections"] != norm["sections"]:
            changed.append("整理内容")
        if old["related"] != norm["related"]:
            changed.append("相关笔记")
        new_revision = meta["revision"] + 1
        new_log = list(meta["revision_log"]) + [f"v{new_revision} · {timestamp} · 更新{'、'.join(changed)}"]
        new_meta = {"id": meta["id"], "created_at": meta["created_at"], "updated_at": timestamp, "revision": new_revision, "revision_log": new_log, "suspects": suspects}
        new_text = self.render_note(new_meta, norm)
        old_text = existing["text"]
        history = self.history_root / meta["id"] / f"v{meta['revision']:04d}.md"
        try:
            history.parent.mkdir(parents=True, exist_ok=True)
            if history.exists():
                if history.read_text(encoding="utf-8") != old_text:
                    raise IngestError("HISTORY_CONFLICT", f"历史快照已存在且内容不同：{self.relpath(history)}")
            else:
                with history.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(old_text)
                    handle.flush()
                    os.fsync(handle.fileno())
        except IngestError:
            raise
        except OSError as exc:
            raise IngestError("HISTORY_FAILED", f"历史快照保存失败，未改动原笔记：{exc}") from exc

        self.write_atomic(existing["path"], new_text)
        try:
            saved = self.parse_note(existing["path"])
            if saved["text"] != new_text:
                raise IngestError("VERIFY_FAILED", "读回内容与预期不一致")
        except Exception as exc:
            self.write_atomic(existing["path"], old_text)
            if isinstance(exc, IngestError):
                raise IngestError("VERIFY_FAILED", f"读回校验失败，已恢复旧版：{exc.message}") from exc
            raise
        return self.receipt("updated", saved, previous_revision=meta["revision"], changed=changed, history=self.relpath(history), warnings=warnings, suspects=suspects)

    def validate_only(self, payload: Any) -> dict[str, Any]:
        norm = self.normalize_payload(copy.deepcopy(payload))
        return {"ok": True, "status": "valid", "id": norm["id"], "type": norm["type"], "status_after_save": norm["status"], "content_hash": norm["content_hash"], "fingerprint": norm["fingerprint"], "payload_hash": norm["payload_hash"]}

    def check(self) -> dict[str, Any]:
        managed = self.load_managed()
        warnings = []
        fingerprint_seen: dict[str, str] = {}
        for note in managed:
            parsed = self.parse_note(note["path"], check_history=True)
            fp = parsed["norm"]["fingerprint"]
            if fp in fingerprint_seen:
                warnings.append(f"内容疑似重复：{fingerprint_seen[fp]} 与 {parsed['rel']}")
            else:
                fingerprint_seen[fp] = parsed["rel"]
        return {"ok": True, "status": "checked", "checked": len(managed), "notes": [{"id": n["meta"]["id"], "path": n["rel"], "revision": n["meta"]["revision"]} for n in managed], "warnings": warnings}


def read_payload(value: str) -> Any:
    try:
        text = sys.stdin.read() if value == "-" else Path(value).read_text(encoding="utf-8")
        return json.loads(text)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise IngestError("INVALID_JSON", f"无法读取 JSON 载荷：{exc}") from exc


def emit(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Obsidian 本地知识库字段校验、去重与更新")
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "ingest"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--input", required=True, help="JSON 载荷路径；用 - 从标准输入读取")
        cmd.add_argument("--now", help="仅用于测试或重放：带时区的 ISO 8601 时间")
    sub.add_parser("check")
    args = parser.parse_args(argv)
    try:
        ingestor = VaultIngestor(args.vault)
        if args.command == "validate":
            result = ingestor.validate_only(read_payload(args.input))
        elif args.command == "ingest":
            result = ingestor.ingest(read_payload(args.input), args.now)
        else:
            result = ingestor.check()
        emit(result)
        return 0
    except IngestError as exc:
        emit({"ok": False, "error": {"code": exc.code, "message": exc.message, "details": exc.details}})
        return 1
    except Exception as exc:
        emit({"ok": False, "error": {"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}"}})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
