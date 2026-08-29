"""Generates every deterministic fixture under `tests/fixtures/files/`
(TASK-0012 group (c), dispatch scope fence). Run once from the repo root:

    python3 -m tests.fixtures.files.generate

and commit the resulting files alongside this script — `tests/api/
test_parser_sandbox.py`/`test_parser_policy.py`/`test_file_processing.py`
read them as plain files, never regenerating them at test time, so the
fixtures are byte-for-byte stable across runs and reviewers.

Encrypted DOCX is deliberately NOT a real Office-encrypted file:
`python-docx` (this repo's only DOCX-writing dependency) cannot produce
the CFBF/`EncryptedPackage` container real Office encryption uses, and no
other OOXML-encryption library is in `[project.dependencies]` (dispatch
brief: "if python-docx can't, skip encrypted DOCX generation and
report"). `encrypted.docx` here is a SYNTHETIC fixture: the literal OLE
magic bytes (`D0 CF 11 E0 A1 B1 1A E1`) followed by arbitrary padding —
enough to exercise `parser_policy._ooxml_policy`'s magic-only encryption
check (which never opens the container, only inspects its first eight
bytes), but not openable by any real Office/CFBF reader. Documented here
and in the group (c) report rather than silently substituted.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_EICAR = (
    b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
)

# A classic "billion laughs"-shaped external-entity payload. Declared XML;
# `defusedxml` must refuse the ENTITY declaration outright (raise, never
# expand) when `parser_policy._xml_inertness_policy` parses it.
_XML_EXTERNAL_ENTITY = b"""<?xml version="1.0"?>
<!DOCTYPE foo [
  <!ENTITY xxe SYSTEM "file:///etc/passwd">
]>
<root>&xxe;</root>
"""

# An HTML document carrying the same DOCTYPE/ENTITY shape. `check_policy`
# never attempts DTD/entity parsing for `text/html` (only a magic-byte
# check), and the child's own HTML extraction uses `bs4`'s `html.parser`
# backend, which is not a DTD-aware parser and never resolves or expands
# an ENTITY declaration either -- both are "inert" by construction, which
# this fixture exercises without ever getting a chance to expand.
_HTML_ENTITY_BOMB = b"""<!DOCTYPE html [
  <!ENTITY lol "lol">
  <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
  <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
]>
<html><body><p>&lol3;</p></body></html>
"""


def _minimal_pdf_bytes(text: str = "Hello, world!") -> bytes:
    """A hand-built, minimal single-page PDF (no PDF-writing dependency
    needed for this much) -- one page, one content stream drawing
    `text`. Valid enough for `pypdf.PdfReader` to open, report one page,
    and extract the text back."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream_body = f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode("latin-1")
    stream_obj = b"<< /Length %d >>\nstream\n" % len(stream_body) + stream_body + b"\nendstream"
    objects.append(stream_obj)

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode("ascii"))
        out.write(body)
        out.write(b"\nendobj\n")
    xref_offset = out.tell()
    n = len(objects) + 1
    out.write(f"xref\n0 {n}\n".encode("ascii"))
    out.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode("ascii"))
    out.write(b"trailer\n")
    out.write(f"<< /Size {n} /Root 1 0 R >>\n".encode("ascii"))
    out.write(b"startxref\n")
    out.write(f"{xref_offset}\n".encode("ascii"))
    out.write(b"%%EOF")
    return out.getvalue()


def _write(name: str, data: bytes) -> None:
    (HERE / name).write_bytes(data)
    print(f"wrote {name} ({len(data)} bytes)")


def generate() -> None:
    # 1. plain text
    _write("plain.txt", b"This is a plain text fixture.\nSecond line.\n")

    # 2. UTF-16 text (BOM, little-endian) declared text/plain
    _write("utf16.txt", "UTF-16 fixture with an accented \u00e9 and euro \u20ac sign.\n".encode("utf-16"))

    # 3. markdown
    _write("markdown.md", b"# Heading\n\nSome *markdown* text.\n")

    # 4. html with entity bomb
    _write("entity_bomb.html", _HTML_ENTITY_BOMB)

    # 5. xml with external entity
    _write("external_entity.xml", _XML_EXTERNAL_ENTITY)

    # 6. tiny PDF
    pdf_bytes = _minimal_pdf_bytes()
    _write("tiny.pdf", pdf_bytes)

    # 7. encrypted PDF (real pypdf encryption)
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    writer.append(reader)
    writer.encrypt(user_password="secret", owner_password="secret-owner")
    encrypted_pdf = io.BytesIO()
    writer.write(encrypted_pdf)
    _write("encrypted.pdf", encrypted_pdf.getvalue())

    # 8. DOCX (real python-docx document)
    from docx import Document

    document = Document()
    document.add_paragraph("This is a DOCX fixture paragraph.")
    docx_buf = io.BytesIO()
    document.save(docx_buf)
    _write("document.docx", docx_buf.getvalue())

    # 9. "encrypted" DOCX -- synthetic OLE-magic-only fixture; see module
    # docstring. NOT a real Office-encrypted file.
    _write("encrypted_synthetic.docx", _OLE_MAGIC + b"\x00" * 504)

    # 10. ZIP
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("hello.txt", "hello from inside a zip\n")
        zf.writestr("notes.txt", "a second small member\n")
    _write("plain.zip", zip_buf.getvalue())

    # 11. nested ZIP (one member is itself a valid zip)
    inner_zip_buf = io.BytesIO()
    with zipfile.ZipFile(inner_zip_buf, "w") as inner:
        inner.writestr("inner.txt", "nested content\n")
    nested_buf = io.BytesIO()
    with zipfile.ZipFile(nested_buf, "w") as outer:
        outer.writestr("outer.txt", "outer content\n")
        outer.writestr("nested.zip", inner_zip_buf.getvalue())
    _write("nested.zip", nested_buf.getvalue())

    # 12. ZIP whose members sum past a small limit (tests pass a small
    # `max_decompressed_bytes` against this fixture's ~10 KiB total).
    oversized_buf = io.BytesIO()
    with zipfile.ZipFile(oversized_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big1.txt", "a" * 5000)
        zf.writestr("big2.txt", "b" * 5000)
    _write("oversized_members.zip", oversized_buf.getvalue())

    # 13. polyglot: PDF header on a .txt-declared body
    _write("polyglot.txt", pdf_bytes)

    # 14. EICAR text (plain text carrying the EICAR test string -- not a
    # real virus, the industry-standard antivirus self-test string)
    _write("eicar.txt", _EICAR)


if __name__ == "__main__":
    generate()
