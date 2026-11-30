"""
自检：每日开机自检（标准校验块 零点 / 满度 核查）

输出格式：项号|通道|测得值|限值|判定|备注
全部 OK 时退出码 0，任一项超限退出码 2。

当前是演示版：没有连接硬件，数值来自固定基准，用它验证「脚本 -> 结果 -> 判定」链路。
接上测量前端后，把 read_channel() 换成真实的 ADC 读取即可。
"""
import sys

# 通道 -> (零点实测, 满度实测)，单位 mV；限值 ±0.1% FS = ±0.5 mV（满量程按 500 mV 算）
CHANNELS = {
    "CH1": (0.12, 499.53),
    "CH2": (-0.08, 500.41),
    "CH3": (0.31, 499.66),
}
LIMIT = 0.5
FS = 500.0


def rows():
    print("# 数据来源：演示固定值（未连接硬件；接上测量前端后把 CHANNELS 换成实测读取）")
    for ch, (zero, full) in CHANNELS.items():
        ok = abs(zero) <= LIMIT and abs(full - FS) <= LIMIT
        print(f"零点|{ch}|{zero:.2f} mV|±{LIMIT} mV|{'OK' if abs(zero) <= LIMIT else 'NG'}|自检")
        print(f"满度|{ch}|{full:.2f} mV|{FS:.0f}±{LIMIT} mV|{'OK' if ok else 'NG'}|自检")


def main():
    rows()
    ng = 0
    for _, (zero, full) in CHANNELS.items():
        if abs(zero) > LIMIT or abs(full - FS) > LIMIT:
            ng += 1
    print(f"# 自检完成：{len(CHANNELS)} 通道，超限 {ng} 个")
    sys.exit(0 if ng == 0 else 2)


if __name__ == "__main__":
    main()
