#!/usr/bin/env python3
"""生成内置**合成**样本图像（明确标注为 synthetic，非真实产线采集）。

用法：
    python examples/generate_sample_images.py [--out examples/sample-images] [--ok 20] [--ng 10]

输出目录名与配方中 Windows 源路径的末段一致，便于 ``UIAGENT_PATH_MAP`` 未配置时
按“末段目录名挂到图片根目录”回退命中。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from uiagent.assets import synthetic  # noqa: E402

# 配方 source_path 末段目录名 -> 样本类型
SOURCE_DIRS = {
    "weld": "weld_surface_soft_data_input",
    "crown": "crown_surface_soft_data_input",
    "outer": "outer_cylindrical_surface_A_test",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="生成合成样本图像")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent / "sample-images"))
    parser.add_argument("--ok", type=int, default=20)
    parser.add_argument("--ng", type=int, default=10)
    args = parser.parse_args()

    out_root = Path(args.out)
    total = 0
    for kind, subdir in SOURCE_DIRS.items():
        written = synthetic.write_sample_set(
            out_root, kind, ok_count=args.ok, ng_count=args.ng, subdir=subdir
        )
        total += len(written)
        print(f"{kind}: {len(written)} 张 -> {out_root / subdir}  (origin=synthetic)")
    print(f"合计 {total} 张合成样本，来源类型：synthetic（非真实产线图像）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
