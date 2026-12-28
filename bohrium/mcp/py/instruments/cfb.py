"""Read-only MS-CFB subset, implemented from Microsoft's public specification.

Sections 2.2 (header), 2.3 (FAT), 2.4 (miniFAT), 2.5 (DIFAT),
2.6/2.6.1–3 (directory/storage/streams), 2.7 (user-defined streams).
References and deliberate limits: docs/references/ms/qgd.md.
"""
from array import array
import struct
import sys


MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
FREE = 0xFFFFFFFF
END = 0xFFFFFFFE
FAT = 0xFFFFFFFD
DIF = 0xFFFFFFFC


def _uints(raw):
    result = array("I")
    result.frombytes(raw)
    if sys.byteorder != "little":
        result.byteswap()
    return result


class CompoundFile:
    """Flatten a CFB directory tree and read streams by slash-separated path."""

    def __init__(self, raw):
        self.raw = memoryview(raw)
        if len(raw) < 512:
            raise ValueError("CFB 文件头被截断")
        if raw[:8] != MAGIC:
            raise ValueError("CFB 文件魔数无效，不是 OLE 复合文件")
        major, byte_order, shift, mini_shift = struct.unpack_from("<4H", raw, 26)
        if (major, shift) not in ((3, 9), (4, 12)) or byte_order != 0xFFFE or mini_shift != 6:
            raise ValueError("CFB 文件头版本、字节序或扇区大小无效")
        if any(raw[8:24]) or any(raw[34:40]):
            raise ValueError("CFB 文件头保留字段无效")
        self.version, self.sector_size = major, 1 << shift
        if len(raw) % self.sector_size or len(raw) < self.sector_size * 3:
            raise ValueError("CFB 文件被截断或扇区不完整")
        if major == 4 and any(raw[512:4096]):
            raise ValueError("CFB v4 文件头填充无效")
        self.sector_count = len(raw) // self.sector_size - 1
        ndir, nfat, directory, _, cutoff, mini_start, nmini, dif_start, ndif = struct.unpack_from(
            "<9I", raw, 40)
        if cutoff != 4096 or (major == 3 and ndir != 0):
            raise ValueError("CFB 文件头目录计数或 mini-stream 阈值无效")
        if not 0 < nfat <= self.sector_count or max(nmini, ndif, ndir) > self.sector_count:
            raise ValueError("CFB 分配表计数超出文件范围")

        # §2.5: 109 header entries, then (sector_size / 4 - 1) per DIFAT sector.
        fat_ids = [v for v in struct.unpack_from("<109I", raw, 76) if v != FREE]
        seen, current = set(), dif_start
        for _ in range(ndif):
            if current in seen:
                raise ValueError("CFB DIFAT 链存在循环")
            seen.add(current)
            values = _uints(self._sector(current))
            fat_ids.extend(v for v in values[:-1] if v != FREE)
            current = values[-1]
        if current != END or len(fat_ids) != nfat or len(set(fat_ids)) != nfat:
            raise ValueError("CFB DIFAT 链长度或 FAT 扇区计数无效")
        self.fat = _uints(b"".join(self._sector(i) for i in fat_ids))
        if len(self.fat) < self.sector_count:
            raise ValueError("CFB FAT 未覆盖全部文件扇区")
        if any(self.fat[i] != FAT for i in fat_ids) or any(self.fat[i] != DIF for i in seen):
            raise ValueError("CFB FAT/DIFAT 扇区标记无效")
        regular_owned = set(fat_ids) | seen

        directory_ids = self._chain(directory, self.fat, self.sector_count, "目录")
        self._claim(directory_ids, regular_owned, "目录")
        if major == 4 and len(directory_ids) != ndir:
            raise ValueError("CFB 目录扇区计数不一致")
        directory_raw = b"".join(self._sector(i) for i in directory_ids)
        self.entries = []
        for pos in range(0, len(directory_raw), 128):
            entry = directory_raw[pos:pos + 128]
            kind = entry[66]
            name = ""
            if kind:
                length = struct.unpack_from("<H", entry, 64)[0]
                if kind not in (1, 2, 5) or length < 2 or length > 64 or length % 2:
                    raise ValueError("CFB 目录项类型或名称长度无效")
                if entry[length - 2:length] != b"\0\0":
                    raise ValueError("CFB 目录名称缺少结束符")
                try:
                    name = entry[:length - 2].decode("utf-16le")
                except UnicodeDecodeError as exc:
                    raise ValueError("CFB 目录名称编码无效") from exc
                if not name or "/" in name or "\0" in name:
                    raise ValueError("CFB 目录名称无效")
            left, right, child = struct.unpack_from("<3I", entry, 68)
            start, size = struct.unpack_from("<IQ", entry, 116)
            if major == 3:
                size &= 0xFFFFFFFF  # §2.6.3: accept uninitialised high DWORD.
            self.entries.append((name, kind, left, right, child, start, size))
        if not self.entries or self.entries[0][1] != 5:
            raise ValueError("CFB 缺少根存储目录")
        self._streams = {}
        visited = {0}
        stack = [(self.entries[0][4], "")]
        # §2.6: siblings form a red-black tree; traversal needs no sort/balance assumptions.
        while stack:
            index, parent = stack.pop()
            if index == FREE:
                continue
            if index >= len(self.entries) or index in visited:
                raise ValueError("CFB 目录树存在循环、重复引用或越界")
            visited.add(index)
            name, kind, left, right, child, _, _ = self.entries[index]
            if kind not in (1, 2):
                raise ValueError("CFB 目录树引用了无效目录项")
            path = parent + name
            stack.extend(((right, parent), (left, parent)))
            if kind == 1:
                stack.append((child, path + "/"))
            else:
                if path in self._streams or child != FREE:
                    raise ValueError("CFB 流路径重复或流包含子目录")
                self._streams[path] = self.entries[index]

        mini_ids = self._chain(mini_start, self.fat, self.sector_count, "miniFAT", nmini)
        self._claim(mini_ids, regular_owned, "miniFAT")
        self.minifat = _uints(b"".join(self._sector(i) for i in mini_ids))
        root = self.entries[0]
        root_ids = self._stream_chain(root[5], root[6], "根 mini-stream", mini=False)
        self._claim(root_ids, regular_owned, "根 mini-stream")
        self._mini_stream = b"".join(self._sector(i) for i in root_ids)[:root[6]]
        mini_owned = set()
        self._stream_ids = {}
        for path, entry in self._streams.items():
            start, size = entry[5:7]
            mini = size < 4096
            ids = self._stream_chain(start, size, path, mini)
            # The root owns regular sectors; child mini-streams own separate 64-byte units.
            self._claim(ids, mini_owned if mini else regular_owned, path)
            self._stream_ids[path] = ids

    def _sector(self, index):
        if not 0 <= index < self.sector_count:
            raise ValueError("CFB 扇区越界：%s" % index)
        start = (index + 1) * self.sector_size
        return self.raw[start:start + self.sector_size]

    @staticmethod
    def _chain(start, table, limit, label, expected=None):
        result, seen = [], set()
        current = start
        while current != END:
            if current in seen:
                raise ValueError("CFB %s 链存在循环" % label)
            if not 0 <= current < min(len(table), limit):
                raise ValueError("CFB %s 链扇区越界或被截断" % label)
            seen.add(current)
            result.append(current)
            if expected is not None and len(result) > expected:
                raise ValueError("CFB %s 链长度超出声明大小（可能存在循环）" % label)
            current = table[current]
        if expected is not None and len(result) != expected:
            raise ValueError("CFB %s 链被截断，长度与声明大小不一致" % label)
        return result

    @staticmethod
    def _claim(ids, owned, label):
        for index in ids:
            if index in owned:
                raise ValueError("CFB %s 链存在扇区交叉链接，多个分配链占用同一扇区" % label)
            owned.add(index)

    def _stream_chain(self, start, size, label, mini):
        table, limit, unit = (self.minifat, len(self._mini_stream) // 64, 64) if mini else (
            self.fat, self.sector_count, self.sector_size)
        ids = self._chain(start, table, limit, label)
        if len(ids) * unit < size:
            raise ValueError("CFB %s 流被截断，链容量小于声明大小" % label)
        return ids

    def list_streams(self):
        return sorted(self._streams)

    def read_stream(self, path):
        entry = self._streams.get(path)
        if entry is None:
            raise ValueError("CFB 找不到数据流：%s" % path)
        size = entry[6]
        ids = self._stream_ids[path]
        if size >= 4096:
            return b"".join(self._sector(i) for i in ids)[:size]
        return b"".join(self._mini_stream[i * 64:(i + 1) * 64] for i in ids)[:size]
