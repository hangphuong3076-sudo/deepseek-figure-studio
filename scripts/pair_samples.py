"""Offline synthetic fixtures. Deliberately different from the review's ground truth."""

from math import exp
from pathlib import Path
import csv


def sample(folder, *, second_batch=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def table(name, labels, rows):
        with (folder / name).open("x", newline="", encoding="utf8") as f:
            w = csv.writer(f)
            w.writerow(labels)
            w.writerows(rows)

    table(
        "her_polarization.csv",
        ["Potential (V vs. RHE)", "Pt/C", "Ru-NC", "CoP-NF", "Bare NF"],
        [
            [round(-j * 0.02, 2)]
            + [round(-120 * (1 - exp(-((j / k) ** 2.1))), 4) for k in (5, 6.8, 13, 32)]
            for j in range(16)
        ],
    )
    d, g, height = (1366, 1606, 705) if second_batch else (1352, 1594, 780)
    with (folder / "raman_ru_nc.txt").open("x", encoding="utf8") as f:
        f.write("# Synthetic spectrum\n# Laser: 633 nm\n# Exposure: 8 s\n# Accumulations: 4\n")
        for x in range(1000, 1901, 2):
            y = (
                120
                + 0.04 * x
                + height * exp(-(((x - d) / 55) ** 2))
                + 1000 * exp(-(((x - g) / 43) ** 2))
            )
            f.write(f"{x}\t{y:.6f}\n")
    table(
        "kinetics.csv",
        ["Substrate (mM)"] + [f"{g}_{r}" for g in ["WT", "K142A"] for r in range(1, 4)],
        [
            [x]
            + [
                round(v * x / (k + x) + e * (0.3 + x / (1 + x)), 5)
                for v, k in [(92, 1.5), (60, 2.1)]
                for e in (-3, 0, 3)
            ]
            for x in (0.1, 0.25, 0.5, 1, 2, 3, 5, 7, 10)
        ],
    )
    groups = [("K142A", 53.5), ("WT", 60)] if second_batch else [("WT", 59), ("K142A", 52.5)]
    table(
        "dsf.csv",
        ["Temperature (°C)", *(name for name, _ in groups)],
        [
            [t / 2] + [round(80 + 700 / (1 + exp((mid - t / 2) / 1.9)), 6) for _, mid in groups]
            for t in range(60, 161)
        ],
    )


def demo(folder):
    """Two matched trials and a separate negative control, all simulated."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    sample(folder / "batch-01")
    sample(folder / "batch-02", second_batch=True)
    wrong = folder / "check-units"
    wrong.mkdir()
    data = (folder / "batch-01/dsf.csv").read_text(encoding="utf8")
    (wrong / "fahrenheit.csv").write_text(data.replace("°C", "°F"), encoding="utf8")
    (folder / "使用说明.txt").write_text(
        """双图换表练习　全部为模拟数据，不能作为实验或评测原始数据。

打开本地工作台，点“数据双图”，选一个任务。两份表请从同一批次选择。
第一步用 batch-01 新建，点“生成预览”，再点“在新画布打开”。
第二步可先调整线条颜色，再点“双图换表”，换用 batch-02 的同名文件。
核对数据变化，确认后在新画布打开。点击“返回原稿”可回到原来的画布。

HER 与拉曼
左选 her_polarization.csv，右选 raman_ru_nc.txt。
模拟电流密度单位为 mA/cm²，位移单位为 cm⁻¹，强度为原始任意单位。
D、G 峰应从 1352、1594 移到 1366、1606 cm⁻¹。核对扣基线后的峰高比也随数据变化。

酶动力学与 DSF
左选 kinetics.csv，右选 dsf.csv。模拟参照组为 WT，速率为任意单位，DSF 为原始荧光。
可在左图纵轴填写 Initial rate (a.u.)。每组每点有 3 列重复值。
第二批交换两组顺序，WT 从 59 升至 60 °C，K142A 从 52.5 升至 53.5 °C。
两批温差均为 K142A 减 WT，结果应为 −6.50 °C。

异常练习
新建酶动力学与 DSF，左选 batch-01/kinetics.csv，右选 check-units/fahrenheit.csv。
右表刻意标错温标，应该停止并提示核对单位。重新选择 batch-01/dsf.csv，选择 WT，重新预览。
在真实工作中应核对仪器输出，不能只重命名单位。
""",
        encoding="utf-8-sig",
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist/figure-demo"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("输出目录已存在，请用 --output 另选新目录")
    demo(args.output)
    print(args.output.resolve())
