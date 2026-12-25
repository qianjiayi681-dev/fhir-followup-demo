"""Python 小客户端：用 requests 联动查询 Patient 与 Observation（报告第 3 部分）。

用法：
    python fhir_client.py           # 查血糖（LOINC 2345-7 / 15074-8），明细写 glucose.csv
    python fhir_client.py --all     # 查全部检验项目，明细写 observations.csv

逻辑与实验报告一致：
- 先 GET /Patient 获取患者列表，再以 Patient/{id} 作为 Observation 的 subject 参数；
- search() 每页请求 200 条，沿 Bundle.link 中 relation=next 的链接分页读取；
- 逐条核对 subject.reference，防止不同患者的检验结果混在一起；
- 终端显示每名患者的姓名、记录数和最近两次结果。
数据为 Synthea 合成数据；血糖保留服务器原始单位（mg/dL），不与 mmol/L 混算。
"""
import argparse
import csv

import requests

FHIR_BASE = "http://localhost:8080/fhir"
HEADERS = {"Accept": "application/fhir+json"}
GLUCOSE_CODES = "http://loinc.org|2345-7,http://loinc.org|15074-8"


def search(resource_type, **params):
    """分页搜索：每页 200 条，沿 Bundle.link[next] 读取全部结果。"""
    params.setdefault("_count", 200)
    url = f"{FHIR_BASE}/{resource_type}"
    while url:
        r = requests.get(url, headers=HEADERS, params=params, timeout=60)
        r.raise_for_status()
        bundle = r.json()
        for entry in bundle.get("entry", []):
            yield entry["resource"]
        url = next(
            (link["url"] for link in bundle.get("link", [])
             if link.get("relation") == "next"),
            None,
        )
        params = {}  # next 链接已包含全部查询参数


def patient_name(patient):
    name = (patient.get("name") or [{}])[0]
    parts = (name.get("given") or []) + [name.get("family", "")]
    return " ".join(p for p in parts if p) or "(无姓名)"


def main():
    parser = argparse.ArgumentParser(description="查询 Patient 与 Observation")
    parser.add_argument("--all", action="store_true", help="查询全部检验项目（默认只查血糖）")
    args = parser.parse_args()

    rows = []
    total = 0
    for p in search("Patient"):
        ref = "Patient/" + p["id"]
        query = {"subject": ref}
        if not args.all:
            query["code"] = GLUCOSE_CODES
        records = []
        for obs in search("Observation", **query):
            # 防串号：逐条核对 subject.reference 属于当前患者
            if obs.get("subject", {}).get("reference") != ref:
                continue
            q = obs.get("valueQuantity", {})
            row = {
                "patient_id": p["id"],
                "patient_name": patient_name(p),
                "code_text": obs.get("code", {}).get("text", ""),
                "value": q.get("value", ""),
                "unit": q.get("unit", ""),
                "effective": obs.get("effectiveDateTime", ""),
            }
            records.append(row)
            rows.append(row)
        records.sort(key=lambda r: r["effective"], reverse=True)
        total += len(records)
        print(f"{ref} {patient_name(p)}：{len(records)} 条记录")
        for row in records[:2]:
            print(f"  最近：{row['effective']} {row['code_text']} "
                  f"{row['value']} {row['unit']}")

    out = "observations.csv" if args.all else "glucose.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=["patient_id", "patient_name", "code_text",
                           "value", "unit", "effective"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n共查询到 {total} 条记录，明细已写入 {out}")


if __name__ == "__main__":
    main()
