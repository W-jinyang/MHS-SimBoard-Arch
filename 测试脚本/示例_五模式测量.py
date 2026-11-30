"""
示例：五模式测量（电压 / 电流 / 电阻 / 二极管压降 / 通断）

用法：py 示例_五模式测量.py [通道名 ...]
      不带参数 = 跑 CH1、CH2；带参数只跑指定通道，例如：py 示例_五模式测量.py CH1

输出格式：项号|通道|测得值|限值|判定|备注
退出码：0 = 全部合格，1 = 存在不合格项，2 = 参数错误

当前是演示版：没有硬件，数值是固定基准，用来验证「脚本 -> 结果 -> 判定」链路。
接上测量前端后，替换 measure() 里五个分支的返回值即可。
"""
import sys

# 通道 -> 该通道的期望范围（低, 高），单位随项号
SPEC = {
    "CH1": {"电压": (4.90, 5.10, "V"), "电流": (95.0, 105.0, "mA")},
    "CH2": {"电阻": (990.0, 1010.0, "Ω"), "二极管压降": (0.60, 0.75, "V"), "通断": (0.0, 0.05, "Ω")},
}

# 演示值：故意让 CH2 的"通断"超限，方便看到 NG 分支
DEMO = {
    ("CH1", "电压"): 5.02,
    ("CH1", "电流"): 101.3,
    ("CH2", "电阻"): 1004.0,
    ("CH2", "二极管压降"): 0.68,
    ("CH2", "通断"): 0.42,
}

def measure(ch, item):
    """真实部署时把这里换成 ADC / 矩阵开关的实际读取"""
    return DEMO[(ch, item)]


def main():
    targets = [a.upper() for a in sys.argv[1:]] or ["CH1", "CH2"]
    unknown = [t for t in targets if t not in SPEC]
    if unknown:
        print(f"# 未知通道：{unknown}，可用：{list(SPEC)}")
        sys.exit(2)

    ng = 0
    idx = 0
    print("# 数据来源：演示固定值（未连接硬件；真实部署时替换 measure() 的实现）")
    for ch in targets:
        for item, (lo, hi, unit) in SPEC[ch].items():
            idx += 1
            val = measure(ch, item)
            ok = lo <= val <= hi
            if not ok:
                ng += 1
            print(f"{idx:02d}|{ch}|{val:.3f} {unit}|{lo}~{hi} {unit}|{'OK' if ok else 'NG'}|{item}")

    print(f"# 合计 {idx} 项，不合格 {ng} 项")
    sys.exit(0 if ng == 0 else 1)


if __name__ == "__main__":
    main()
