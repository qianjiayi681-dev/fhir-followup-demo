"""从 Mendeley Data 公开接口按受试者 ID 下载 HUPA-UCM 最小样本文件。

用法：
    python download_hupa_sample.py --patients HUPA0001P
"""
import argparse
import json
import os
import re
import urllib.request

DATASET_API = "https://data.mendeley.com/public-api/datasets/3hbcscwz44"
PATIENT_CODE_RE = re.compile(r"^HUPA\d{4}P$")
SAFE_FILENAME_RE = re.compile(r"^HUPA\d{4}P(?:_[A-Za-z0-9_.-]+)?\.csv$")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://data.mendeley.com/datasets/3hbcscwz44/1",
}


def fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def main():
    parser = argparse.ArgumentParser(description="下载指定受试者的 HUPA-UCM CSV")
    parser.add_argument("--patients", nargs="+", default=["HUPA0001P"])
    parser.add_argument("--out-dir", default="data")
    args = parser.parse_args()

    for pid in args.patients:
        if not PATIENT_CODE_RE.fullmatch(pid):
            raise ValueError(f"非法患者编号（应为 HUPAxxxxP 格式）: {pid!r}")

    out_root = os.path.abspath(args.out_dir)
    os.makedirs(out_root, exist_ok=True)
    ds = json.loads(fetch_bytes(DATASET_API).decode("utf-8"))
    files = ds.get("files", [])
    if not files:
        raise RuntimeError("Mendeley 数据集文件列表为空，无法下载")

    wanted = set(args.patients)
    ready_combined = set()
    downloaded = 0
    for f in files:
        name = f["filename"]
        if "/" in name or "\\" in name or ".." in name or os.path.basename(name) != name:
            raise ValueError(f"远端文件名包含非法路径片段: {name!r}")
        if not SAFE_FILENAME_RE.fullmatch(name):
            continue
        pid = name.split(".")[0].split("_")[0]
        if pid not in wanted:
            continue
        is_combined = name == f"{pid}.csv"
        is_free = "_free_style_sensor_" in name
        if not (is_combined or is_free):
            continue

        expected_size = f.get("size")
        dest = os.path.abspath(os.path.join(out_root, name))
        if os.path.commonpath([out_root, dest]) != out_root:
            raise ValueError(f"目标路径越界拒绝写入: {dest}")
        if os.path.exists(dest) and expected_size is not None and os.path.getsize(dest) == expected_size:
            print(f"已存在跳过: {name} ({expected_size} B)")
            if is_combined:
                ready_combined.add(pid)
            continue
        url = f["content_details"]["download_url"]
        data = fetch_bytes(url)
        if expected_size is not None and len(data) != expected_size:
            raise RuntimeError(
                f"下载长度校验失败: {name} 期望 {expected_size} B，实际 {len(data)} B"
            )
        with open(dest, "wb") as out:
            out.write(data)
        print(f"已下载: {name} ({len(data)} B)")
        downloaded += 1
        if is_combined:
            ready_combined.add(pid)

    missing = sorted(wanted - ready_combined)
    if missing:
        raise RuntimeError(f"以下受试者未找到或未成功获取合并表: {missing}")

    print(f"完成，共新下载 {downloaded} 个文件至 {out_root}")


if __name__ == "__main__":
    main()
