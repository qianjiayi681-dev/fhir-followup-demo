"""把 Coherent 子集（9 名患者 Patient + ImagingStudy）灌入本地 HAPI FHIR。

用法（本机，容器已启动）：
  docker start hapi-fhir
  python scripts/import_coherent.py
  # 或解压数据包后：python D:\\coherent-data\\import_coherent.py
可选参数：python import_coherent.py http://localhost:8080/fhir
可选参数：python import_coherent.py http://localhost:8080/fhir D:\\coherent-data

说明：DICOM 本体不进 FHIR——影像存 PACS/DICOMweb，FHIR 只存 ImagingStudy 索引
（StudyInstanceUID / Series / SOP UID）。完整数据包 coherent-data.zip 单独下载，
解压到 D:\\coherent-data（内含 dicom/ 9 个 .dcm、fhir/ 9 个 Bundle、frames/ 帧图）。
数据来源：Synthea Coherent Data Set（MITRE，CC BY 4.0），合成数据。
"""
import json
import os
import sys

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080/fhir"
HERE = os.path.dirname(os.path.abspath(__file__))


def find_file(name):
    """依次在脚本目录、../coherent、D:\\coherent-data 中查找数据文件。"""
    candidates = [
        os.path.join(HERE, name),
        os.path.join(HERE, "..", "coherent", name),
        os.path.join(r"D:\coherent-data", name),
    ]
    if len(sys.argv) > 2:
        candidates.insert(0, os.path.join(sys.argv[2], name))
    for path in candidates:
        if os.path.exists(path):
            return path
    raise FileNotFoundError(
        f"找不到 {name}，请确认 coherent/ 目录完整，或把 coherent-data.zip 解压到 D:\\coherent-data"
    )


def main():
    with open(find_file("coherent-fhir-subset.json"), encoding="utf-8") as f:
        bundle = json.load(f)
    r = requests.post(
        BASE,
        headers={"Content-Type": "application/fhir+json; charset=UTF-8"},
        json=bundle,
        timeout=60,
    )
    print(r.status_code)
    print(r.text[:1000])
    r.raise_for_status()
    with open(find_file("coherent-meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    print(f"导入完成：{meta['patientCount']} 名患者。验证示例：")
    for p in meta["patients"][:3]:
        print(" GET", BASE + "/ImagingStudy?subject=Patient/" + p["patientId"], " #", p["patient"])


if __name__ == "__main__":
    main()
