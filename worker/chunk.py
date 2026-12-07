"""Split extracted, PII-tokenized pages into search-ready chunks with full metadata."""

import hashlib
import re
from datetime import datetime, timezone

MAX_CHARS = 1500
OVERLAP_CHARS = 200          # ~13% of MAX_CHARS, carried as whole lines

# Who may see what. In a bank this comes from the entitlements system, not code.
ALL_STAFF = ["teller", "loan_officer", "analyst", "compliance"]
ROLE_POLICY = {
    ("public", None): ALL_STAFF,
    ("internal", None): ALL_STAFF,
    ("restricted", "procedure"): ["compliance"],
    ("restricted", None): ["loan_officer", "compliance"],
}


def allowed_roles(sensitivity, doc_type):
    return ROLE_POLICY.get((sensitivity, doc_type)) or ROLE_POLICY[(sensitivity, None)]


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _split_long_line(line):
    """A single line longer than MAX_CHARS: split at sentence ends, then hard-split."""
    parts, buf = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", line):
        if len(buf) + len(sentence) + 1 > MAX_CHARS and buf:
            parts.append(buf.strip()); buf = ""
        while len(sentence) > MAX_CHARS:
            parts.append(sentence[:MAX_CHARS]); sentence = sentence[MAX_CHARS:]
        buf += sentence + " "
    if buf.strip():
        parts.append(buf.strip())
    return parts


def _text_pieces(text):
    """Yield (section, text) pieces: section-aware, size-capped, with line overlap."""
    section, lines, size = None, [], 0

    def flush(carry):
        nonlocal lines, size
        if lines:
            yield section, "\n".join(lines)
        kept, kept_size = [], 0
        if carry:
            for l in reversed(lines):
                if kept_size + len(l) > OVERLAP_CHARS:
                    break
                kept.insert(0, l); kept_size += len(l) + 1
        lines, size = kept, kept_size

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):                 # heading marked by extract.py (font-based)
            yield from flush(carry=False)          # new topic: no overlap across sections
            line = line[3:].strip()
            section = line
        for piece in (_split_long_line(line) if len(line) > MAX_CHARS else [line]):
            if size + len(piece) + 1 > MAX_CHARS and lines:
                yield from flush(carry=True)
            lines.append(piece); size += len(piece) + 1
    yield from flush(carry=False)


def _table_pieces(table_md):
    """Split a markdown table between rows; every piece repeats the header."""
    rows = table_md.splitlines()
    header, body = rows[:2], rows[2:]
    piece, size = [], sum(map(len, header))
    for row in body:
        if size + len(row) > MAX_CHARS and piece:
            yield "\n".join(header + piece)
            piece, size = [], sum(map(len, header))
        piece.append(row); size += len(row) + 1
    yield "\n".join(header + piece)


def chunk_document(pages, doc):
    """doc = {doc_id, version, key, sensitivity, doc_type, effective_date, job_id}"""
    roles = allowed_roles(doc["sensitivity"], doc["doc_type"])
    now = datetime.now(timezone.utc).isoformat()
    chunks, n = [], 0
    for page in pages:
        pieces = [(sec, txt, "text") for sec, txt in _text_pieces(page["text"])]
        pieces += [(None, t, "table") for table in page["tables"] for t in _table_pieces(table)]
        for section, text, kind in pieces:
            header = f"{doc['title']} ({doc['doc_id']} v{doc['version']}) · page {page['page']}"
            if section:
                header += f" · Section: {section}"
            embed_text = f"{header}\n{text}"
            chunks.append({
                "chunk_id": f"{doc['doc_id']}:v{doc['version']}:p{page['page']}:c{n}",
                "doc_id": doc["doc_id"], "title": doc["title"], "version": str(doc["version"]), "source_key": doc["key"],
                "page": page["page"], "section": section, "kind": kind,
                "text": text, "embed_text": embed_text,
                "content_hash": _hash(embed_text),          # header change -> re-embed
                "sensitivity": doc["sensitivity"], "doc_type": doc["doc_type"], "allowed_roles": roles,
                "effective_date": doc.get("effective_date"),
                "extract_method": page["method"], "ocr_confidence": page.get("ocr_confidence"),
                "is_active": True, "embed_status": "pending",
                "job_id": doc.get("job_id"), "ingested_at": now,
            })
            n += 1
    return chunks
