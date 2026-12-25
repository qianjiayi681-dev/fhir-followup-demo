import os, glob, json, requests

FHIR_BASE = "http://localhost:8080/fhir"
DATA_DIR = r"D:\synthea_fhir"
HEADERS = {"Content-Type": "application/fhir+json; charset=UTF-8"}

def post_bundle(path):
    name = os.path.basename(path)
    with open(path, "r", encoding="utf-8") as f:
        bundle = json.load(f)
    if bundle.get("resourceType") != "Bundle":
        print(f"跳过非 Bundle 文件: {name}")
        return False
    r = requests.post(FHIR_BASE, headers=HEADERS, json=bundle, timeout=120)
    if r.status_code in (200, 201):
        print(f"{name} -> 成功")
        return True
    print(f"{name} -> 失败({r.status_code}): {r.text[:250]}")
    return False

all_files = sorted(glob.glob(os.path.join(DATA_DIR, "**", "*.json"), recursive=True))
meta_files = [p for p in all_files if "Information" in os.path.basename(p)]
patient_files = [p for p in all_files if "Information" not in os.path.basename(p)][:10]

print(f"第 1 步：导入 {len(meta_files)} 个医院/医生基础文件...")
for p in meta_files:
    post_bundle(p)

print(f"\n第 2 步：导入 {len(patient_files)} 个患者 Bundle...")
ok = sum(post_bundle(p) for p in patient_files)
print(f"\n完成！成功导入 {ok}/{len(patient_files)} 个患者。")
