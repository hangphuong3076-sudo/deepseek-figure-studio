import io
import re
import zipfile
from contextlib import contextmanager
from pathlib import PurePosixPath
import xml.etree.ElementTree as ET


MAX_ZIP_MEMBERS = 4096
MAX_ZIP_EXPANDED_BYTES = 300 * 1024 * 1024
MAX_ZIP_MEMBER_BYTES = 200 * 1024 * 1024
MAX_ZIP_RATIO = 200
MAX_XML_BYTES = 64 * 1024 * 1024


@contextmanager
def open_safe_zip(raw):
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError("ZIP 容器无效") from exc
    try:
        members = archive.infolist()
        if len(members) > MAX_ZIP_MEMBERS:
            raise ValueError("ZIP 成员数超过安全上限")
        total = 0
        seen = set()
        for member in members:
            name = member.filename
            path = PurePosixPath(name)
            if ("\\" in name or ":" in name.split("/", 1)[0] or path.is_absolute()
                    or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))):
                raise ValueError("ZIP 成员路径不安全")
            if name in seen:
                raise ValueError("ZIP 成员路径重复")
            seen.add(name)
            if member.flag_bits & 1:
                raise ValueError("不支持加密 ZIP 成员")
            if member.file_size > MAX_ZIP_MEMBER_BYTES:
                raise ValueError("ZIP 单个成员解压后超过安全上限")
            total += member.file_size
            if total > MAX_ZIP_EXPANDED_BYTES:
                raise ValueError("ZIP 解压后总大小超过安全上限")
            if member.file_size and (
                    not member.compress_size
                    or member.file_size / member.compress_size > MAX_ZIP_RATIO):
                raise ValueError("ZIP 成员压缩比超过安全上限")
        yield archive
    finally:
        archive.close()


def parse_xml(raw):
    if len(raw) > MAX_XML_BYTES:
        raise ValueError("XML 文件超过安全上限")
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError("XML DTD/entity 声明不允许")
    try:
        if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
            scan = raw.decode("utf-32")
        elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            scan = raw.decode("utf-16")
        elif raw.startswith(b"<\x00\x00\x00"):
            scan = raw.decode("utf-32-le")
        elif raw.startswith(b"\x00\x00\x00<"):
            scan = raw.decode("utf-32-be")
        elif raw.startswith(b"<\x00"):
            scan = raw.decode("utf-16-le")
        elif raw.startswith(b"\x00<"):
            scan = raw.decode("utf-16-be")
        else:
            scan = raw.decode("latin-1")
    except UnicodeDecodeError as exc:
        raise ValueError("XML 字符编码无效") from exc
    scan_upper = scan.upper()
    if "<!DOCTYPE" in scan_upper or "<!ENTITY" in scan_upper:
        raise ValueError("XML DTD/entity 声明不允许")
    declaration = re.search(br"(?i)<\?xml[^>]*encoding\s*=\s*['\"]([^'\"]+)['\"]", raw[:256])
    if declaration and declaration.group(1).lower() in (b"gb2312", b"gbk", b"gb18030"):
        try:
            text = raw.decode(declaration.group(1).decode("ascii"))
        except (LookupError, UnicodeDecodeError) as exc:
            raise ValueError("XML 字符编码无效") from exc
        text = re.sub(r"(?i)(encoding\s*=\s*['\"])[^'\"]+(['\"])",
                      r"\1UTF-8\2", text, count=1)
        raw = text.encode("utf-8")
        if len(raw) > MAX_XML_BYTES:
            raise ValueError("XML 文件超过安全上限")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("XML 文件无效") from exc
