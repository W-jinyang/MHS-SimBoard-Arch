# -*- coding: utf-8 -*-
"""
gen_desc.py —— manifest.json 是唯一真源，本脚本一次生成两样东西：

  1) Core/Inc/desc_blob.h   固件里的描述 blob + desc_crc32 + 硬限值常量
  2) catalog/<dev_id>_<hw_rev>_<fw_ver>.json   主机侧 catalog（内容与 blob 逐字节相同）

用法：
    py gen_desc.py

为什么 desc_crc 不写回 manifest.json：
    CRC 若写进被校验的字节里，就成了自引用（改 CRC 就改内容，改内容就改 CRC）。
    所以它只作为独立常量输出：固件放 PROBE_ACK，主机拿它校验拉下来的 blob。
"""
import json
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).parent
MANIFEST = HERE / "manifest.json"
HDR = HERE / "Core" / "Inc" / "desc_blob.h"
CATALOG_DIR = HERE / "catalog"


def norm_bytes(obj) -> bytes:
    """规范化序列化：key 排序 + 无空格 + UTF-8。主机侧必须用同一套参数。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True).encode("utf-8")


def digest_values(mf: dict) -> list:
    """digest_slots 里每个参数的 hard.max / scale，截断到 0..255（协议里只占 1 字节）"""
    by_name = {p["name"]: p for p in mf["params"]}
    out = []
    for slot in mf["digest_slots"]:
        p = by_name[slot]
        hard_max = p["hard"]["max"]
        val = int(round(hard_max / float(p.get("scale", 1))))
        if not (0 <= val <= 255):
            print(f"[警告] digest 值 {slot}={val} 超出 1 字节，已钳位（检查 manifest 的 scale）")
            val = max(0, min(255, val))
        out.append(val)
    while len(out) < 3:
        out.append(0)
    return out[:3]


def main() -> int:
    mf = json.loads(MANIFEST.read_text(encoding="utf-8"))
    blob = norm_bytes(mf)
    crc = zlib.crc32(blob) & 0xFFFFFFFF

    dev = mf["device"]
    dev_id = int(dev["dev_id"])
    hw_rev = int(dev["hw_rev"])
    fw_ver = dev["fw_ver"]
    major, minor, patch = (fw_ver.split(".") + ["0", "0"])[:3]
    fw_num = (int(major) << 16) | (int(minor) << 8) | int(patch)

    dg = digest_values(mf)

    # ---------- 1) desc_blob.h ----------
    lines = []
    lines.append("/* 本文件由 gen_desc.py 自动生成，请勿手改。改 manifest.json 后重新运行。 */")
    lines.append("#ifndef DESC_BLOB_H")
    lines.append("#define DESC_BLOB_H")
    lines.append("")
    lines.append("#include <stdint.h>")
    lines.append("")
    lines.append(f"#define DESC_TOTAL_LEN   {len(blob)}U")
    lines.append(f"#define DESC_CRC32       0x{crc:08X}UL")
    lines.append("")
    lines.append("/* 设备标识：直接取自 manifest.device，固件不再另行硬编码 */")
    lines.append(f"#define DEV_ID           {dev_id}U")
    lines.append(f"#define HW_REV           {hw_rev}U")
    lines.append(f"#define FW_VER           {fw_num}U      /* 0x{fw_num:06X} = {fw_ver} */")
    lines.append("")
    lines.append("/* PROBE_ACK 里的 3 字节 limit_digest，顺序 = manifest.digest_slots */")
    for i, slot in enumerate(mf["digest_slots"][:3]):
        lines.append(f"#define DIGEST{i}           {dg[i]}U      /* {slot} 的 hard.max */")
    lines.append("")
    lines.append("/* 硬限值：固件校验用，与 manifest.hard 同一次构建产出 */")
    for p in mf["params"]:
        if "hard" not in p:
            continue
        name = p["name"].upper()
        lines.append(f"#define HARD_{name}_MIN  ({int(p['hard']['min'])}L)")
        lines.append(f"#define HARD_{name}_MAX  ({int(p['hard']['max'])}L)")
    lines.append("")
    lines.append("static const uint8_t g_desc_blob[DESC_TOTAL_LEN] = {")
    for i in range(0, len(blob), 12):
        chunk = blob[i:i + 12]
        hexs = ", ".join(f"0x{b:02X}" for b in chunk)
        lines.append(f"    {hexs},   /* 0x{i:04X} */")
    lines.append("};")
    lines.append("")
    lines.append("#endif /* DESC_BLOB_H */")

    HDR.parent.mkdir(parents=True, exist_ok=True)
    HDR.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---------- 2) catalog ----------
    CATALOG_DIR.mkdir(parents=True, exist_ok=True)
    cat = CATALOG_DIR / f"{dev_id}_{hw_rev}_{fw_num:06X}.json"
    cat.write_bytes(blob)

    print(f"[OK] blob = {len(blob)} B, desc_crc32 = 0x{crc:08X}")
    print(f"[OK] digest = {dg}  (slots: {mf['digest_slots']})")
    print(f"[OK] 固件头文件 -> {HDR.relative_to(HERE)}")
    print(f"[OK] 主机 catalog -> {cat.relative_to(HERE)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())