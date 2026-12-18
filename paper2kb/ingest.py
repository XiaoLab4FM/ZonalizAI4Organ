"""Read local papers into deterministic Unicode text with paragraph offsets."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .__main__ import _unique_object


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _xml(raw):
    if b"<!ENTITY" in raw.upper():
        raise ValueError("不支持自定义 XML 实体")
    try:
        article = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("无法解析 JATS XML") from exc
    for node in article.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    meta = article.find("./front/article-meta")
    if article.tag != "article" or meta is None:
        raise ValueError("XML 须为单篇 JATS article")
    metadata = {"title": _text(meta.find("title-group/article-title"))}
    for node in meta.findall("article-id"):
        kind = node.get("pub-id-type")
        if kind in ("doi", "pmid", "pmc", "pmcid"):
            metadata["pmcid" if kind == "pmc" else kind] = _text(node)
    license_node = meta.find("permissions/license")
    if license_node is not None:
        metadata["license"] = license_node.get("{http://www.w3.org/1999/xlink}href") or _text(license_node)
    metadata["version"] = _text(meta.find("article-version"))
    paragraphs = []

    def visit(node, section):
        if node.tag == "sec":
            heading = _text(node.find("title")) or node.get("sec-type", "")
            section = " / ".join(x for x in (section, heading) if x)
        if node.tag in ("p", "tr", "disp-formula"):
            if node.tag == "tr":
                value = " | ".join(_text(cell) for cell in node)
            else:
                value = _text(node)
            if value:
                paragraphs.append((section or "Body", value))
            return
        for child in node:
            visit(child, section)

    for abstract in meta.findall("abstract"):
        visit(abstract, "Abstract")
    body = article.find("body")
    if body is not None:
        visit(body, "")
    rendered = "\n\n".join(value for _, value in paragraphs)
    spans, start = [], 0
    for section, value in paragraphs:
        end = start + len(value)
        spans.append({"section": section, "start": start, "end": end})
        start = end + 2
    return metadata, rendered, spans


def _plain(raw):
    full_text = raw.decode("utf-8")
    text = full_text.removeprefix("\ufeff")
    meta = {}
    if re.match(r"^---\r?\n", text):
        match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
        if not match:
            raise ValueError("元数据头缺少结束行 ---")
        header, text = match[1], text[match.end():]
        for line in header.splitlines():
            if not line.strip():
                continue
            key, colon, value = line.partition(":")
            key = key.strip().lower()
            if not colon or not key or key in meta:
                raise ValueError("元数据头须为不重复的 key: value")
            value = value.strip()
            if value.startswith('"') or (key in ("authors", "locations") and value.startswith("[")):
                meta[key] = json.loads(value)
            else:
                meta[key] = value.strip("'")
    spans, section = [], "Body"
    cursor = len(full_text) - len(text)
    start = None
    for line in text.splitlines(keepends=True) + [""]:
        heading = re.fullmatch(r"#{1,6}\s+(.+)", line.strip())
        if not line.strip() or heading:
            if start is not None:
                end = start + len(full_text[start:cursor].rstrip("\r\n"))
                spans.append({"section": section, "start": start, "end": end})
                start = None
            if heading:
                section = heading[1].strip()
                meta.setdefault("title", section)
        elif start is None:
            start = cursor
        cursor += len(line)
    return meta, full_text, spans


def read_paper(path):
    raw = path.read_bytes()
    xml = path.suffix.lower() == ".xml"
    meta, text, spans = (_xml if xml else _plain)(raw)
    sidecar = path.with_suffix(".json")
    if sidecar.is_symlink():
        raise ValueError("元数据不能是符号链接")
    if sidecar.is_file():
        extra = json.loads(sidecar.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(extra, dict):
            raise ValueError("元数据须为 JSON 对象")
        for key in ("doi", "pmid", "pmcid"):
            original = str(meta.get(key)).lower().removeprefix("pmc")
            if key in extra and meta.get(key) and str(extra[key]).lower().removeprefix("pmc") != original:
                raise ValueError("元数据与原文标识符冲突")
        meta.update(extra)
    if not spans:
        raise ValueError("无可读取的摘要或正文段落")
    meta["source"] = meta.get("source") or meta.get("source_url")
    meta["version"] = meta.get("version") or meta.get("published")
    fields = {}
    for key in ("doi", "pmid", "pmcid", "title", "license", "family", "version", "source", "published",
                "license_url", "copyright", "source_xml", "source_xml_sha256", "changes"):
        value = meta.get(key)
        if key == "pmid" and type(value) is int:
            value = str(value)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"元数据 {key} 须为文本")
        fields[key] = (value or "").strip() or None
    for key in ("authors", "locations"):
        values = meta.get(key, [])
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError(f"{key} 须为文本或文本列表")
        fields[key] = values
    if fields["doi"]:
        fields["doi"] = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", fields["doi"].lower())
    if fields["pmcid"]:
        fields["pmcid"] = "PMC" + fields["pmcid"].upper().removeprefix("PMC")
    if (not fields["title"] or not fields["license"]
            or not any(fields[k] for k in ("doi", "pmid", "pmcid"))):
        raise ValueError("须有 title、license 及 DOI、PMID、PMCID 至少一项")
    for key, pattern in (("doi", r"10\.\d{4,9}/\S+"), ("pmid", r"\d+"), ("pmcid", r"PMC\d+")):
        if fields[key] and not re.fullmatch(pattern, fields[key]):
            raise ValueError(f"{key} 格式错误")
    key = next(k for k in ("doi", "pmcid", "pmid") if fields[k])
    identity = f"{key}:{fields[key]}"
    fields["family"] = fields["family"] or f"provisional:{identity}"
    body = "\n\n".join(text[s["start"]:s["end"]] for s in spans)
    if len(fields["locations"]) == len(spans):
        for span, locator in zip(spans, fields["locations"]):
            span["source_locator"] = locator
    return {**fields, "id": identity, "file": path.name, "file_sha256": sha256(raw),
            "coordinate_space": "jats_rendered_text" if xml else "utf8_source_text",
            "body_sha256": sha256(body.encode()), "text_sha256": sha256(text.encode()),
            "text": text, "paragraphs": spans}


def read_papers(directory):
    directory = Path(directory)
    papers, seen = [], set()
    for path in sorted(directory.iterdir()):
        if path.name.startswith(".") or path.stem.lower() == "readme" or path.suffix.lower() not in {".md", ".txt", ".xml"}:
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError("只允许论文目录内的普通文件")
        try:
            paper = read_paper(path)
        except ValueError as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        keys = {(k, paper[k]) for k in ("pmcid", "pmid", "doi", "body_sha256") if paper[k]}
        if keys & seen:
            raise ValueError(f"{path.name}: 文献标识或正文重复，请保留一个确定版本")
        seen.update(keys)
        papers.append(paper)
    if not papers:
        raise ValueError("目录内没有可用的 XML、MD 或 TXT 论文")
    return papers
