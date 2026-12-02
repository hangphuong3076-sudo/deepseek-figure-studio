"""Synthetic truth fixtures; optional private-data parity without copying data."""
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "py"))
from instruments import registry
from instruments.cfb import CompoundFile, MAGIC, FREE, END, FAT, DIF
from instruments.readers import shimadzu_qgd
import ms
from ms import store

REAL_ROOT = Path("F:/2026-11/GCMS数据")


def build_cfb(streams, version=3):
    """Small test-only writer: normal/mini chains, balanced directory, real DIFAT."""
    sector_size = 512 if version == 3 else 4096
    sectors, fat = [], []

    def allocate(data):
        if not data:
            return END, 0
        start = len(sectors)
        for i in range(0, len(data), sector_size):
            sectors.append(data[i:i+sector_size].ljust(sector_size, b"\0"))
            fat.append(len(sectors))
        fat[-1] = END
        return start, len(sectors) - start

    entries = [{"name": "Root Entry", "kind": 5, "start": END, "size": 0}]
    by_path = {"": 0}
    children = {0: []}
    for path in sorted(streams):
        parts = path.split("/")
        for i, name in enumerate(parts):
            part = "/".join(parts[:i+1])
            if part in by_path:
                continue
            parent = by_path["/".join(parts[:i])]
            index = len(entries)
            by_path[part] = index
            kind = 2 if i == len(parts)-1 else 1
            entries.append({"name": name, "kind": kind, "start": END, "size": 0})
            children.setdefault(parent, []).append(index)
    mini, minifat = bytearray(), []
    for path, data in streams.items():
        entry = entries[by_path[path]]
        entry["size"] = len(data)
        if len(data) >= 4096:
            entry["start"], _ = allocate(data)
        elif data:
            entry["start"] = len(minifat)
            for pos in range(0, len(data), 64):
                mini.extend(data[pos:pos+64].ljust(64, b"\0"))
                minifat.append(len(minifat)+1)
            minifat[-1] = END
    entries[0]["start"], _ = allocate(mini)
    entries[0]["size"] = len(mini)
    mini_bytes = b"".join(struct.pack("<I", v) for v in minifat)
    if mini_bytes:
        mini_bytes += b"\xff" * (-len(mini_bytes) % sector_size)
    mini_start, nmini = allocate(mini_bytes)
    for entry in entries:
        entry.update(left=FREE, right=FREE, child=FREE, color=1)
    for parent, ids in children.items():
        ids.sort(key=lambda i: (len(entries[i]["name"]), entries[i]["name"].upper()))
        max_depth = len(ids).bit_length()-1

        def tree(group, depth=0):
            if not group:
                return FREE
            mid = len(group)//2
            index = group[mid]
            entry = entries[index]
            entry["left"], entry["right"] = tree(group[:mid], depth+1), tree(group[mid+1:], depth+1)
            entry["color"] = 0 if depth == max_depth and depth else 1
            return index
        entries[parent]["child"] = tree(ids)
    directory = bytearray()
    for e in entries:
        raw = bytearray(128)
        name = (e["name"] + "\0").encode("utf-16le")
        raw[:len(name)] = name
        struct.pack_into("<HBB3I", raw, 64, len(name), e["kind"], e["color"], e["left"], e["right"], e["child"])
        struct.pack_into("<IQ", raw, 116, e["start"], e["size"])
        directory.extend(raw)
    directory_id, ndir = allocate(directory)
    units = sector_size//4
    nfat, ndif = 1, 0
    while True:
        new_nfat = (len(sectors)+nfat+ndif+units-1)//units
        new_ndif = max(0, (new_nfat-109+units-2)//(units-1))
        if (nfat,ndif) == (new_nfat,new_ndif):
            break
        nfat,ndif = new_nfat,new_ndif
    fat_ids = list(range(len(sectors),len(sectors)+nfat))
    dif_ids = list(range(len(sectors)+nfat,len(sectors)+nfat+ndif))
    fat.extend([FAT]*nfat + [DIF]*ndif)
    fat.extend([FREE] * (nfat*units-len(fat)))
    fat_bytes = struct.pack("<%dI" % len(fat), *fat)
    sectors.extend(fat_bytes[i:i+sector_size] for i in range(0,len(fat_bytes),sector_size))
    for i, dif_id in enumerate(dif_ids):
        group = fat_ids[109+i*(units-1):109+(i+1)*(units-1)]
        group += [FREE]*(units-1-len(group))
        group.append(dif_ids[i+1] if i+1 < ndif else END)
        sectors.append(struct.pack("<%dI" % units,*group))
    header = bytearray(sector_size)
    header[:8] = MAGIC
    struct.pack_into("<5H", header, 24, 0x3E, version, 0xFFFE, 9 if version == 3 else 12, 6)
    struct.pack_into("<9I", header, 40, ndir if version == 4 else 0, nfat, directory_id, 0, 4096, mini_start, nmini, dif_ids[0] if ndif else END, ndif)
    struct.pack_into("<109I", header, 76, *(fat_ids[:109]+[FREE]*max(0,109-nfat)))
    return bytes(header)+b"".join(sectors)


def qgd_streams():
    # Three independent known spectra, including uint24 values beyond uint16.
    scans = [(30000,2,[(200,1),(400,513)]),
             (30200,3,[(200,65536),(401,0xABCDEF)]),
             (30400,2,[(201,0),(800,65535)])]
    records, offsets, times, tic = [], [], [], []
    position = 0
    for i, (rt,width,points) in enumerate(scans):
        header = bytearray(32)
        struct.pack_into("<II", header,0,i,rt)
        struct.pack_into("<HH", header,20,width,len(points))
        record = bytes(header) + b"".join(struct.pack("<H", m)+v.to_bytes(width,"little") for m,v in points)
        offsets.append(position)
        position += len(record)
        records.append(record)
        times.append(rt)
        tic.append(sum(v for _,v in points))
    return {"GCMS Raw Data/Retention Time":struct.pack("<3i",*times),
            "GCMS Raw Data/Spectrum Index":struct.pack("<3I",*offsets),
            "GCMS Raw Data/TIC Data":struct.pack("<3q",*tic),
            "GCMS Raw Data/MS Raw Data":b"".join(records)}


class CompoundFileTests(unittest.TestCase):
    def test_cross_linked_regular_and_mini_streams_rejected_before_listing(self):
        # Audit F05: changing only b's start must not silently return a's bytes.
        for version in (3, 4):
            sector_size = 512 if version == 3 else 4096
            for size in (100, 8192):
                for tail_only in (False, True):
                    with self.subTest(version=version, size=size, tail_only=tail_only):
                        raw = bytearray(build_cfb({"a": b"A" * size, "b": b"B" * size}, version))
                        c = CompoundFile(raw)
                        directory = struct.unpack_from("<I", raw, 48)[0]
                        offset = (directory + 1) * sector_size
                        start = c._streams["a"][5]
                        if tail_only:
                            # A shorter declared length does not release its chain's unused tail.
                            struct.pack_into("<Q", raw, offset + 128 + 120, 64 if size < 4096 else 4096)
                            struct.pack_into("<Q", raw, offset + 256 + 120, 64 if size < 4096 else 4096)
                            start += 1
                        struct.pack_into("<I", raw, offset + 256 + 116, start)
                        with self.assertRaisesRegex(ValueError, "CFB.*交叉链接"):
                            CompoundFile(raw)

    def test_root_mini_stream_and_metadata_own_regular_sectors(self):
        original = build_cfb({"a": b"A" * 8192, "tiny": b"t" * 100})
        c = CompoundFile(original)
        directory = struct.unpack_from("<I", original, 48)[0]
        for start in (c._streams["a"][5], directory):
            raw = bytearray(original)
            struct.pack_into("<I", raw, (directory + 1) * 512 + 116, start)
            with self.subTest(start=start), self.assertRaisesRegex(ValueError, "交叉链接"):
                CompoundFile(raw)
        raw = bytearray(original)
        struct.pack_into("<I", raw, 60, directory)  # miniFAT now shares the directory chain.
        with self.assertRaisesRegex(ValueError, "交叉链接"):
            CompoundFile(raw)

    def test_mini_stream_extra_chain_capacity_is_accepted_and_rereadable(self):
        raw = bytearray(build_cfb({"a": b"A" * 200, "b": b"B" * 100}))
        directory = struct.unpack_from("<I", raw, 48)[0]
        struct.pack_into("<Q", raw, (directory + 1) * 512 + 128 + 120, 64)
        c = CompoundFile(raw)
        for name in ("b", "a", "b", "a"):
            self.assertEqual(c.read_stream(name), b"A" * 64 if name == "a" else b"B" * 100)

    def test_v3_v4_mini_normal_and_directory_paths(self):
        streams = {"A/tiny":b"mini"*20,"A/B/large":bytes(range(256))*37,"empty":b""}
        for version in (3,4):
            with self.subTest(version=version):
                c = CompoundFile(build_cfb(streams,version))
                self.assertEqual(c.version,version)
                self.assertEqual(c.list_streams(),sorted(streams))
                for path, expected in streams.items():
                    self.assertEqual(c.read_stream(path),expected)
                with self.assertRaisesRegex(ValueError,"找不到"):
                    c.read_stream("absent")

    def test_external_difat(self):
        streams = {"large":b"D" * (8*1024*1024)}
        raw = build_cfb(streams)
        self.assertGreater(struct.unpack_from("<I",raw,72)[0],0)
        self.assertEqual(CompoundFile(raw).read_stream("large"), streams["large"])
        damaged = bytearray(raw)
        dif_id = struct.unpack_from("<I",raw,68)[0]
        struct.pack_into("<I",damaged,(dif_id+1)*512+508,dif_id)
        with self.assertRaisesRegex(ValueError,"DIFAT 链"):
            CompoundFile(damaged)

    def test_stream_chain_may_have_extra_capacity(self):
        raw = bytearray(build_cfb({"large":b"x"*9000}))
        directory_id = struct.unpack_from("<I",raw,48)[0]
        struct.pack_into("<Q",raw,(directory_id+1)*512+128+120,4096)
        self.assertEqual(CompoundFile(raw).read_stream("large"),b"x"*4096)

    def test_corrupt_header_fat_directory_minifat_and_truncation(self):
        original = build_cfb({"large":b"x"*9000,"tiny":b"y"*100})
        for raw, message in ((b"x"*len(original),"魔数"),(original[:-1],"截断"),(original[:60],"截断")):
            with self.assertRaisesRegex(ValueError,message):
                CompoundFile(raw)
        for offset,value in ((26,5),(28,0),(30,12),(32,5)):
            raw = bytearray(original)
            struct.pack_into("<H",raw,offset,value)
            with self.assertRaisesRegex(ValueError,"版本、字节序或扇区大小"):
                CompoundFile(raw)
        c = CompoundFile(original)
        start = c._streams["large"][5]
        fat_id = struct.unpack_from("<I",original,76)[0]
        for next_sector, message in ((start,"循环"),(100000,"越界"),(END,"截断")):
            raw = bytearray(original)
            struct.pack_into("<I",raw,(fat_id+1)*512+start*4,next_sector)
            with self.assertRaisesRegex(ValueError,message):
                CompoundFile(raw).read_stream("large")
        raw = bytearray(original)
        mini_id = struct.unpack_from("<I",raw,60)[0]
        struct.pack_into("<I",raw,(mini_id+1)*512,0)
        with self.assertRaisesRegex(ValueError,"循环"):
            CompoundFile(raw).read_stream("tiny")
        raw = bytearray(original)
        directory_id = struct.unpack_from("<I",raw,48)[0]
        struct.pack_into("<I",raw,(directory_id+1)*512+76,0)
        with self.assertRaisesRegex(ValueError,"目录树.*循环"):
            CompoundFile(raw)


class QgdReaderTests(unittest.TestCase):
    def test_self_registration_and_known_scans(self):
        for version in (3,4):
            with self.subTest(version=version):
                raw = build_cfb(qgd_streams(),version)
                self.assertEqual(registry.detect("SAMPLE.QGD",raw[:65536],len(raw))[0]["format_id"],"shimadzu_qgd")
                d = registry.read(raw,"sample.qgd")
                s = d["ms_scans"]
                np.testing.assert_array_equal(s["rt_min"],[.5,30200/60000,30400/60000])
                np.testing.assert_array_equal(s["offsets"],[0,2,4,6])
                np.testing.assert_array_equal(s["mz"],[10,20,10,20.05,10.05,40])
                np.testing.assert_array_equal(s["intensity"],[1,513,65536,0xABCDEF,0,65535])
                for key, value in (("ms_level",1),("polarity",1),("centroided",True)):
                    np.testing.assert_array_equal(s[key],[value]*3)
                self.assertEqual(d["blocks"][0]["rows"][1][1],65536+0xABCDEF)
                self.assertEqual(d["blocks"][1]["rows"][1][1],0xABCDEF)
                self.assertTrue(d["acquisition"]["tic_agreement"]["exact"])
        self.assertIsNone(shimadzu_qgd.detect_candidate("other.xls",MAGIC,".xls",""))
        self.assertIsNone(shimadzu_qgd.detect_candidate("fake.qgd",b"fake",".qgd",""))

    def test_record_corruption_and_gc_only(self):
        with self.assertRaisesRegex(ValueError,"仅 GC 数据"):
            shimadzu_qgd.read(build_cfb({"GC Data/trace":b"data"}),"gc.qgd")
        for offset, fmt, value, message in ((0,"<I",9,"扫描编号"),(4,"<I",31000,"RT"),
                                             (22,"<H",3,"记录长度"),(20,"<H",4,"字节宽度")):
            with self.subTest(offset=offset):
                streams = qgd_streams()
                b = bytearray(streams["GCMS Raw Data/MS Raw Data"])
                struct.pack_into(fmt,b,offset,value)
                streams["GCMS Raw Data/MS Raw Data"] = b
                with self.assertRaisesRegex(ValueError,message):
                    shimadzu_qgd.read(build_cfb(streams),"bad.qgd")
        streams = qgd_streams()
        streams["GCMS Raw Data/MS Raw Data"] = streams["GCMS Raw Data/MS Raw Data"][:-1]
        with self.assertRaisesRegex(ValueError,"截断"):
            shimadzu_qgd.read(build_cfb(streams),"bad.qgd")
        streams = qgd_streams()
        streams["GCMS Raw Data/Spectrum Index"] = struct.pack("<3I",0,10,20)
        with self.assertRaisesRegex(ValueError,"记录头被截断"):
            shimadzu_qgd.read(build_cfb(streams),"bad.qgd")

    def test_tic_mismatch_is_reported_and_unverified_parameters_not_exposed(self):
        streams = qgd_streams()
        streams["GCMS Raw Data/TIC Data"] = struct.pack("<3q",1,2,3)
        streams["QP5K Instrument Parameters/MS Parameter"] = bytes(600)
        d = shimadzu_qgd.read(build_cfb(streams),"sample.qgd")
        self.assertFalse(d["acquisition"]["tic_agreement"]["exact"])
        self.assertNotIn("method_time_verified",d["acquisition"])
        self.assertNotIn("nominal_scan_range_mz",d["acquisition"])
        self.assertTrue(any("TIC 不一致" in w for w in d["warnings"]))

    def test_http_open_cache_and_chromatogram(self):
        raw = build_cfb(qgd_streams())
        previous = os.environ.get("FIGURE_DATA_DIR")
        electron = os.environ.pop("ELECTRON_RUN_AS_NODE",None)
        with tempfile.TemporaryDirectory(prefix="qgd-http-") as data_dir:
            os.environ["FIGURE_DATA_DIR"] = data_dir
            try:
                import viewer
                httpd = ThreadingHTTPServer(("127.0.0.1",0),viewer.ViewerHandler)
                thread = threading.Thread(target=httpd.serve_forever,daemon=True)
                thread.start()
                try:
                    base = "http://127.0.0.1:%d" % httpd.server_address[1]
                    request = urllib.request.Request(base+"/api/instrument/open?file_name=known.qgd",data=raw,
                                                     headers={"Content-Type":"application/octet-stream"})
                    with urllib.request.urlopen(request,timeout=30) as response:
                        opened = json.load(response)
                    dataset = opened["dataset"]
                    self.assertEqual(dataset["ms_store"]["scan_count"],3)
                    sha = dataset["ms_store"]["sha256"]
                    self.assertTrue((Path(data_dir)/"ms_cache"/(sha+".npz")).is_file())
                    self.assertEqual(store.load(data_dir,sha)["intensity"][3],0xABCDEF)
                    body = {"sha256":sha,"confirmed":True,
                            "parameters":{"smooth_window":0,"baseline_method":"none"}}
                    request = urllib.request.Request(base+"/api/ms/gcms/chromatogram",data=json.dumps(body).encode(),
                                                     headers={"Content-Type":"application/json"})
                    with urllib.request.urlopen(request,timeout=30) as response:
                        result = json.load(response)
                    self.assertTrue(result["ok"])
                    self.assertEqual([r[1] for r in result["result"]["chart"]["rows"]],[514,65536+0xABCDEF,65535])
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    thread.join(timeout=5)
            finally:
                if previous is None:
                    os.environ.pop("FIGURE_DATA_DIR",None)
                else:
                    os.environ["FIGURE_DATA_DIR"] = previous
                if electron is not None:
                    os.environ["ELECTRON_RUN_AS_NODE"] = electron


@unittest.skipUnless((REAL_ROOT/"分析/_ms_data/index.json").is_file(),"私有 GC-MS 数据/缓存不可用")
class RealQgdTests(unittest.TestCase):
    def test_all_ten_files_equal_every_cache_array(self):
        index = json.loads((REAL_ROOT/"分析/_ms_data/index.json").read_text(encoding="utf8"))
        self.assertEqual(len(index),10)
        for name, entry in index.items():
            with self.subTest(file=name):
                path = REAL_ROOT/name
                cache = REAL_ROOT/"分析/_ms_data/ms_cache"/(entry["sha256"]+".npz")
                if not path.is_file() or not cache.is_file():
                    self.skipTest("私有原文件或缓存不存在：%s" % name)
                d = shimadzu_qgd.read(path.read_bytes(),name)
                self.assertEqual(d["source"]["sha256"],entry["sha256"])
                with np.load(cache,allow_pickle=False) as expected:
                    self.assertEqual(set(d["ms_scans"]),set(expected.files)-{"schema"})
                    for key, value in d["ms_scans"].items():
                        self.assertTrue(np.array_equal(value,expected[key]),key)
                        self.assertEqual(value.dtype,expected[key].dtype)
                self.assertTrue(d["acquisition"]["tic_agreement"]["exact"])
                self.assertEqual(d["acquisition"]["tic_agreement"]["matching_scans"],8100)
                self.assertEqual(d["acquisition"]["method_time_verified"]["interval_s"],.2)
                self.assertEqual(d["acquisition"]["nominal_scan_range_mz"],[10.,400.])


if __name__ == "__main__":
    unittest.main()
