"""把 Coherent 子集（9 名患者 Patient + ImagingStudy）灌入本地 HAPI FHIR。

用法（Leo 本机，容器已启动）：
  docker start hapi-fhir
  python import_coherent.py
可选：python import_coherent.py http://localhost:8080/fhir
DICOM 本体不进 FHIR：影像存 PACS/DICOMweb，FHIR 只存 ImagingStudy 索引。
完整 FHIR Bundle 在 fhir/，DICOM 原文件在 dicom/（解压到 D:\\coherent-data 后同理）。
"""
import json
import os
import sys

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080/fhir"
HERE = os.path.dirname(os.path.abspath(__file__))
bundle = json.load(open(os.path.join(HERE, "coherent-fhir-subset.json"), encoding="utf-8"))
r = requests.post(
    BASE,
    headers={"Content-Type": "application/fhir+json; charset=UTF-8"},
    json=bundle,
    timeout=60,
)
print(r.status_code)
print(r.text[:1000])
r.raise_for_status()
meta = json.load(open(os.path.join(HERE, "coherent-meta.json"), encoding="utf-8"))
print(f"导入完成：{meta['patientCount']} 名患者。验证示例：")
for p in meta["patients"][:3]:
    print(" GET", BASE + "/ImagingStudy?subject=Patient/" + p["patientId"], " #", p["patient"])
