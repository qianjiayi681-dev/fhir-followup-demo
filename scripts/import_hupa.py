"""将 HUPA-UCM 真实 T1D 数据转换为 FHIR R4 Bundle 并导入本地 HAPI FHIR。

已锁定规则（Step 1）：
1. 血糖（CGM）：优先读取原生 *_free_style_sensor_*.csv（15 分钟历史值 type=0，可选包含扫码 type=1），
   若受试者缺少 free 文件（如 HUPA0007P）则自动回退读取 HUPAxxxxP.csv；使用 LOINC 99504-3（mg/dL）。
2. 胰岛素（Basal + Bolus）：读取 HUPAxxxxP.csv：
   - bolus_volume_delivered > 0 -> 单次 MedicationAdministration（effectiveDateTime + dosage.dose U）
   - basal_rate > 0 -> 将连续 5 分钟且速率相同的记录合并为 effectivePeriod（start~end）
     与 dosage.rateQuantity（basal_rate * 12 还原为 U/h），同时记录该段总剂量 dosage.dose（U）。
   - 另生成 1 条 MedicationStatement（status=active）汇总胰岛素治疗方案，兼容现有前端用药列表。
3. 饮食碳水：读取 HUPAxxxxP.csv 中 carb_input > 0 -> Observation（LOINC 9059-7），
   换算为克（carb_input * 10 g），note 保留原始份数（exchanges）。
4. 幂等防重：为每条资源生成确定性 identifier；Patient 使用 ifNoneExist，其余资源使用条件更新 PUT（Patient 之外按 identifier 更新防重）。
"""
import argparse
import csv
import glob
import hashlib
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

try:
    MADRID_TZ = ZoneInfo("Europe/Madrid")
except ZoneInfoNotFoundError as exc:
    raise RuntimeError("缺少 IANA 时区库，请先执行: pip install tzdata") from exc

ID_SYSTEM = "urn:hupa-ucm:fhir"
MAX_BUNDLE_SIZE = 500
PATIENT_CODE_RE = re.compile(r"^HUPA\d{4}P$")
MANAGED_PREFIXES = ("cgm-", "bolus-", "basal-", "carb-", "medstmt-")
REQUIRED_COMBINED_COLS = {"time", "glucose", "basal_rate", "bolus_volume_delivered", "carb_input"}
REQUIRED_FREE_COLS = {"Tipo de registro", "Hora", "Histórico glucosa (mg/dL)"}


def is_managed_hupa_ident(ident_val: str) -> bool:
    return bool(ident_val) and ident_val.startswith(MANAGED_PREFIXES)


def validate_patient_code(patient_code: str):
    if not PATIENT_CODE_RE.fullmatch(patient_code):
        raise ValueError(f"非法患者编号（应为 HUPAxxxxP 格式）: {patient_code!r}")


def parse_finite_float(raw: str, label: str, allow_comma: bool = False) -> float:
    txt = raw.replace(",", ".") if allow_comma else raw
    val = float(txt)
    if not math.isfinite(val):
        raise ValueError(f"{label} 包含非法非有限数值: {raw!r}")
    return val
# HUPA-UCM 数据集中使用美敦力胰岛素泵（CSII）的 8 名受试者；其余为 MDI 多点注射（由长效日剂量按 5 分钟均摊）
CSII_PATIENTS = {
    "HUPA0001P", "HUPA0003P", "HUPA0005P", "HUPA0006P",
    "HUPA0007P", "HUPA0009P", "HUPA0010P", "HUPA0016P",
}


def make_id(parts):
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def parse_iso_dt(s: str, prev_utc: datetime = None) -> datetime:
    """将原始本地时间字符串解析为带马德里时区校验的 UTC datetime（支持秋季回拨歧义消解）。"""
    s = s.strip()
    naive = None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            naive = datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    if naive is None:
        raise ValueError(f"无法解析时间格式: {s}")
    u0 = naive.replace(tzinfo=MADRID_TZ, fold=0).astimezone(timezone.utc)
    u1 = naive.replace(tzinfo=MADRID_TZ, fold=1).astimezone(timezone.utc)
    if u0.astimezone(MADRID_TZ).replace(tzinfo=None) != naive:
        raise ValueError(f"马德里夏令时不存在该本地时间: {s}")
    if u0 != u1:
        if prev_utc is not None:
            if u0 >= prev_utc:
                return u0
            return u1
        raise ValueError(f"马德里夏令时回拨重叠时间存在歧义（需按序列上下文消解）: {s}")
    return u0


def fmt_fhir_dt(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MADRID_TZ)
    return dt.astimezone(MADRID_TZ).isoformat()


def build_patient(patient_code: str) -> dict:
    return {
        "resourceType": "Patient",
        "identifier": [
            {"system": ID_SYSTEM, "value": f"patient-{patient_code}"}
        ],
        "name": [
            {
                "use": "official",
                "text": f"HUPA-UCM {patient_code} (T1D)",
                "family": patient_code,
                "given": ["HUPA-UCM"],
            }
        ],
    }


def detect_therapy_mode(data_dir: str, patient_code: str, override: str = "auto") -> str:
    if override in ("csii", "mdi"):
        return override
    if glob.glob(os.path.join(data_dir, f"{patient_code}_*medtronic*.csv")) or patient_code in CSII_PATIENTS:
        return "csii"
    return "mdi"


def build_medication_statement(patient_code: str, patient_ref: str, start_iso: str, therapy_mode: str) -> dict:
    uid = f"medstmt-{patient_code}"
    if therapy_mode == "csii":
        text = "Insulin regimen (CSII pump: basal infusion + bolus, HUPA-UCM T1D)"
    else:
        text = "Insulin regimen (MDI: bolus + prorated daily basal, HUPA-UCM T1D)"
    return {
        "resourceType": "MedicationStatement",
        "identifier": [{"system": ID_SYSTEM, "value": uid}],
        "status": "active",
        "medicationCodeableConcept": {
            "coding": [
                {
                    "system": "http://www.whocc.no/atc",
                    "code": "A10A",
                    "display": "Insulins and analogues",
                }
            ],
            "text": text,
        },
        "subject": {"reference": patient_ref},
        "effectiveDateTime": start_iso,
        "note": [{"text": f"HUPA-UCM T1D insulin regimen summary (mode={therapy_mode}, source=HUPAxxxxP.csv)"}],
    }


def open_free_reader(lines: list, free_path: str = "", include_scans: bool = False):
    # 自动定位含“Tipo de registro”的表头行，并自适应 \t / ; / , 分隔符与必需列检查
    header_idx = None
    for idx, line in enumerate(lines[:10]):
        if "Tipo de registro" in line:
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError(f"未在 FreeStyle Libre 文件前 10 行找到 'Tipo de registro' 表头: {free_path}")
    hdr = lines[header_idx]
    delim = "\t" if "\t" in hdr else (";" if ";" in hdr else ",")
    reader = csv.DictReader(lines[header_idx:], delimiter=delim)
    cols = set(reader.fieldnames or [])
    req = set(REQUIRED_FREE_COLS)
    if include_scans:
        req.add("Glucosa leída (mg/dL)")
    missing = sorted(req - cols)
    if missing:
        raise ValueError(f"{free_path} 缺少 Libre 必需列: {missing}")
    return reader, header_idx


def read_free_glucose(free_path: str, patient_code: str, patient_ref: str, include_scans: bool) -> list:
    observations = []
    with open(free_path, "r", encoding="utf-8-sig", newline="") as f:
        lines = f.readlines()
    if not any(l.strip() for l in lines):
        return observations

    reader, header_idx = open_free_reader(lines, free_path=free_path, include_scans=include_scans)
    req_free = set(REQUIRED_FREE_COLS)
    if include_scans:
        req_free.add("Glucosa leída (mg/dL)")
    prev_utc = None
    for row_num, row in enumerate(reader, header_idx + 2):
        if None in row or any(row.get(c) is None for c in req_free):
            raise ValueError(f"{free_path}:{row_num} 存在截断或多余列的异常数据行")
        reg_type = (row.get("Tipo de registro") or "").strip()
        if reg_type == "0":
            val_str = (row.get("Histórico glucosa (mg/dL)") or "").strip()
            sample_kind = "free-historic-15m"
        elif reg_type == "1" and include_scans:
            val_str = (row.get("Glucosa leída (mg/dL)") or "").strip()
            sample_kind = "free-scan"
        else:
            continue

        if not val_str:
            continue
        ts_raw = (row.get("Hora") or "").strip()
        if not ts_raw:
            raise ValueError(f"{free_path}:{row_num} 存在有效血糖值 {val_str!r} 但缺少时间 Hora")
        val = parse_finite_float(val_str, f"{free_path}:{row_num} CGM", allow_comma=True)
        dt = parse_iso_dt(ts_raw, prev_utc=prev_utc)
        prev_utc = dt
        iso_dt = fmt_fhir_dt(dt)
        row_id = (row.get("ID") or "").strip()
        uid = "cgm-" + make_id([patient_code, iso_dt, sample_kind, row_id])
        note_val = f"source={sample_kind}; row_id={row_id}" if row_id else f"source={sample_kind}"
        observations.append(
            {
                "resourceType": "Observation",
                "identifier": [{"system": ID_SYSTEM, "value": uid}],
                "status": "final",
                "category": [
                    {
                        "coding": [
                            {
                                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                "code": "laboratory",
                                "display": "Laboratory",
                            }
                        ]
                    }
                ],
                "code": {
                    "coding": [
                        {
                            "system": "http://loinc.org",
                            "code": "99504-3",
                            "display": "Glucose [Mass/volume] in Interstitial fluid",
                        }
                    ],
                    "text": "CGM Interstitial Glucose (FreeStyle Libre)",
                },
                "subject": {"reference": patient_ref},
                "effectiveDateTime": iso_dt,
                "valueQuantity": {
                    "value": round(val, 2),
                    "unit": "mg/dL",
                    "system": "http://unitsofmeasure.org",
                    "code": "mg/dL",
                },
                "note": [{"text": note_val}],
            }
        )
    return observations


def read_combined_rows(combined_path: str) -> list:
    with open(combined_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        cols = set(reader.fieldnames or [])
        missing = sorted(REQUIRED_COMBINED_COLS - cols)
        if missing:
            raise ValueError(f"{combined_path} 缺少必需列: {missing}")
        rows = []
        for row_num, row in enumerate(reader, 2):
            if None in row or any(row.get(c) is None for c in REQUIRED_COMBINED_COLS):
                raise ValueError(f"{combined_path}:{row_num} 存在字段缺失或列数异常的截断行，中止导入")
            rows.append(row)
        return rows


def build_fallback_glucose(rows: list, patient_code: str, patient_ref: str) -> list:
    observations = []
    prev_utc = None
    for row_num, row in enumerate(rows, 2):
        dt = parse_iso_dt(row["time"], prev_utc=prev_utc)
        prev_utc = dt
        g_str = (row.get("glucose") or "").strip()
        if not g_str:
            continue
        iso_dt = fmt_fhir_dt(dt)
        val = parse_finite_float(g_str, f"{patient_code}.csv:{row_num} glucose")
        uid = "cgm-" + make_id([patient_code, iso_dt, "combined-fallback"])
        observations.append(
            {
                "resourceType": "Observation",
                "identifier": [{"system": ID_SYSTEM, "value": uid}],
                "status": "final",
                "category": [
                    {
                        "coding": [
                            {
                                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                "code": "laboratory",
                                "display": "Laboratory",
                            }
                        ]
                    }
                ],
                "code": {
                    "coding": [
                        {
                            "system": "http://loinc.org",
                            "code": "99504-3",
                            "display": "Glucose [Mass/volume] in Interstitial fluid",
                        }
                    ],
                    "text": "CGM Interstitial Glucose (combined fallback)",
                },
                "subject": {"reference": patient_ref},
                "effectiveDateTime": iso_dt,
                "valueQuantity": {
                    "value": round(val, 2),
                    "unit": "mg/dL",
                    "system": "http://unitsofmeasure.org",
                    "code": "mg/dL",
                },
                "note": [{"text": "source=combined-5m-fallback"}],
            }
        )
    return observations


def build_insulin_and_carbs(rows: list, patient_code: str, patient_ref: str, therapy_mode: str = "csii"):
    bolus_list = []
    carb_list = []

    # 先按时间去重收集非零 basal_rate 点，随后按时间顺序合并连续 5 分钟同速率段
    basal_by_dt = {}
    prev_utc = None
    for row_num, row in enumerate(rows, 2):
        dt = parse_iso_dt(row["time"], prev_utc=prev_utc)
        prev_utc = dt
        iso_dt = fmt_fhir_dt(dt)

        b_str = (row.get("bolus_volume_delivered") or "").strip()
        bolus = parse_finite_float(b_str, f"{patient_code}.csv:{row_num} bolus_volume_delivered") if b_str else 0.0
        if bolus > 0:
            uid = "bolus-" + make_id([patient_code, iso_dt])
            bolus_list.append(
                {
                    "resourceType": "MedicationAdministration",
                    "identifier": [{"system": ID_SYSTEM, "value": uid}],
                    "status": "completed",
                    "medicationCodeableConcept": {
                        "coding": [
                            {
                                "system": "http://www.whocc.no/atc",
                                "code": "A10AB",
                                "display": "Insulins and analogues for injection, fast-acting",
                            }
                        ],
                        "text": "Bolus Insulin (Rapid-acting)",
                    },
                    "subject": {"reference": patient_ref},
                    "effectiveDateTime": iso_dt,
                    "dosage": {
                        "dose": {
                            "value": round(bolus, 4),
                            "unit": "U",
                            "system": "http://unitsofmeasure.org",
                            "code": "[iU]",
                        }
                    },
                    "note": [{"text": "type=bolus"}],
                }
            )

        c_str = (row.get("carb_input") or "").strip()
        carbs_exchanges = parse_finite_float(c_str, f"{patient_code}.csv:{row_num} carb_input") if c_str else 0.0
        if carbs_exchanges > 0:
            carbs_grams = round(carbs_exchanges * 10.0, 2)
            uid = "carb-" + make_id([patient_code, iso_dt])
            carb_list.append(
                {
                    "resourceType": "Observation",
                    "identifier": [{"system": ID_SYSTEM, "value": uid}],
                    "status": "final",
                    "category": [
                        {
                            "coding": [
                                {
                                    "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                    "code": "activity",
                                    "display": "Activity",
                                }
                            ]
                        }
                    ],
                    "code": {
                        "coding": [
                            {
                                "system": "http://loinc.org",
                                "code": "9059-7",
                                "display": "Carbohydrate intake Estimated",
                            }
                        ],
                        "text": "Meal Carbohydrate Intake",
                    },
                    "subject": {"reference": patient_ref},
                    "effectiveDateTime": iso_dt,
                    "valueQuantity": {
                        "value": carbs_grams,
                        "unit": "g",
                        "system": "http://unitsofmeasure.org",
                        "code": "g",
                    },
                    "note": [{"text": f"raw_exchanges={carbs_exchanges} (1 exchange = 10 g)"}],
                }
            )

        b5_str = (row.get("basal_rate") or "").strip()
        basal_5m = parse_finite_float(b5_str, f"{patient_code}.csv:{row_num} basal_rate") if b5_str else 0.0
        if basal_5m > 0:
            rate_per_h = round(basal_5m * 12.0, 4)
            if dt in basal_by_dt:
                prev_rate, prev_step = basal_by_dt[dt]
                if prev_rate != rate_per_h or prev_step != basal_5m:
                    raise ValueError(
                        f"{patient_code} 合并表在 {iso_dt} 存在冲突基础率: {prev_step} vs {basal_5m}"
                    )
                continue
            basal_by_dt[dt] = (rate_per_h, basal_5m)

    basal_points = [(dt, rate, step_u) for dt, (rate, step_u) in sorted(basal_by_dt.items())]

    # 合并连续 5 分钟且速率相同的 basal 段
    basal_segments = []
    if basal_points:
        seg_start, seg_rate, seg_sum = basal_points[0]
        seg_prev = seg_start
        for dt, rate, step_u in basal_points[1:]:
            delta = dt - seg_prev
            if delta < timedelta(minutes=5):
                raise ValueError(
                    f"{patient_code} 基础率相邻采样间隔不足 5 分钟，会导致分段重叠: {fmt_fhir_dt(seg_prev)} -> {fmt_fhir_dt(dt)}"
                )
            if delta == timedelta(minutes=5) and abs(rate - seg_rate) < 1e-6:
                seg_prev = dt
                seg_sum += step_u
            else:
                basal_segments.append((seg_start, seg_prev + timedelta(minutes=5), seg_rate, seg_sum))
                seg_start, seg_rate, seg_sum = dt, rate, step_u
                seg_prev = dt
        basal_segments.append((seg_start, seg_prev + timedelta(minutes=5), seg_rate, seg_sum))

    basal_list = []
    is_csii = therapy_mode == "csii"
    basal_text = (
        "Basal Insulin (CSII continuous infusion)"
        if is_csii
        else "Derived Basal Insulin (MDI daily dose prorated over 5-min grid)"
    )
    basal_note = (
        "type=basal-segment; mode=csii"
        if is_csii
        else "type=derived-basal-prorated; mode=mdi; note=preprocessed from daily long-acting dose, not pump infusion"
    )
    for st, ed, rate_h, total_u in basal_segments:
        st_iso = fmt_fhir_dt(st)
        ed_iso = fmt_fhir_dt(ed)
        uid = "basal-" + make_id([patient_code, therapy_mode, st_iso])
        basal_list.append(
            {
                "resourceType": "MedicationAdministration",
                "identifier": [{"system": ID_SYSTEM, "value": uid}],
                "status": "completed",
                "medicationCodeableConcept": {
                    "coding": [
                        {
                            "system": "http://www.whocc.no/atc",
                            "code": "A10A",
                            "display": "Insulins and analogues",
                        }
                    ],
                    "text": basal_text,
                },
                "subject": {"reference": patient_ref},
                "effectivePeriod": {"start": st_iso, "end": ed_iso},
                "dosage": {
                    "rateQuantity": {
                        "value": rate_h,
                        "unit": "U/h",
                        "system": "http://unitsofmeasure.org",
                        "code": "[iU]/h",
                    },
                    "dose": {
                        "value": round(total_u, 4),
                        "unit": "U",
                        "system": "http://unitsofmeasure.org",
                        "code": "[iU]",
                    },
                },
                "note": [{"text": basal_note}],
            }
        )

    return bolus_list, basal_list, carb_list


def build_pre_by_key(pre_snap: dict) -> dict:
    """构建 (resourceType, ident_val) -> (rid, pre_res) 映射，并拦截服务端已有的重复 identifier。"""
    pre_by_key = {}
    if not pre_snap:
        return pre_by_key
    for rt, id_map in pre_snap.items():
        for rid, pre_res in id_map.items():
            ident_val = get_hupa_ident(pre_res)
            if not ident_val:
                continue
            key = (rt, ident_val)
            if key in pre_by_key:
                prev_rid = pre_by_key[key][0]
                if prev_rid != rid:
                    raise RuntimeError(
                        f"服务端存在重复 HUPA 标识 {rt}/{ident_val}（资源 ID: {prev_rid} 与 {rid}），中止导入"
                    )
            pre_by_key[key] = (rid, pre_res)
    return pre_by_key


MANAGED_FHIR_FIELDS = (
    "status",
    "category",
    "code",
    "subject",
    "effectiveDateTime",
    "effectivePeriod",
    "valueQuantity",
    "medicationCodeableConcept",
    "dosage",
)
MANAGED_NOTE_PREFIXES = ("source=", "type=", "raw_exchanges=", "HUPA-UCM ")


def _merge_managed_fields(pre_res: dict, desired_res: dict) -> dict:
    """基于库内既有资源仅更新脚本托管字段，保留外部 extension、其他 identifier 与人工备注。"""
    merged = json.loads(json.dumps(pre_res))
    for field in MANAGED_FHIR_FIELDS:
        if field in desired_res:
            merged[field] = json.loads(json.dumps(desired_res[field]))
        else:
            merged.pop(field, None)

    extra_idents = [
        ident for ident in pre_res.get("identifier", []) if ident.get("system") != ID_SYSTEM
    ]
    merged["identifier"] = json.loads(json.dumps(desired_res.get("identifier", []))) + extra_idents

    extra_notes = [
        n for n in pre_res.get("note", []) if not (n.get("text") or "").startswith(MANAGED_NOTE_PREFIXES)
    ]
    combined_notes = json.loads(json.dumps(desired_res.get("note", []))) + extra_notes
    if combined_notes:
        merged["note"] = combined_notes
    else:
        merged.pop("note", None)
    return merged


def make_transaction_bundles(resources: list, patient_id_on_server: str, pre_snap: dict = None):
    """按 MAX_BUNDLE_SIZE 拆包：既有资源合并更新并跳过完全一致条目、带 ifMatch；新增资源使用 POST ifNoneExist。"""
    if not patient_id_on_server:
        raise ValueError("patient_id_on_server 不能为空（请先通过 ensure_patient_on_server 获取）")

    pre_by_key = build_pre_by_key(pre_snap)

    ref_str = f"Patient/{patient_id_on_server}"
    entries = []
    for res in resources:
        res_copy = json.loads(json.dumps(res))
        res_copy["subject"]["reference"] = ref_str
        rt = res_copy["resourceType"]
        ident = res_copy["identifier"][0]
        key = (rt, ident["value"])
        if key in pre_by_key:
            rid, pre_res = pre_by_key[key]
            pre_vid = (pre_res.get("meta") or {}).get("versionId")
            if not pre_vid:
                raise RuntimeError(f"服务端资源 {rt}/{rid} 缺少 meta.versionId，拒绝无并发保护更新")
            merged_res = _merge_managed_fields(pre_res, res_copy)
            if _strip_meta(merged_res) == _strip_meta(pre_res):
                continue
            merged_res["id"] = rid
            merged_res.pop("meta", None)
            req = {"method": "PUT", "url": f"{rt}/{rid}", "ifMatch": _normalize_etag(pre_vid)}
            entries.append({"resource": merged_res, "request": req})
        else:
            req = {
                "method": "POST",
                "url": rt,
                "ifNoneExist": f"identifier={ident['system']}|{ident['value']}",
            }
            entries.append({"resource": res_copy, "request": req})

    return [
        {"resourceType": "Bundle", "type": "transaction", "entry": entries[i : i + MAX_BUNDLE_SIZE]}
        for i in range(0, len(entries), MAX_BUNDLE_SIZE)
    ]


def fetch_existing_patient_info(fhir_base: str, patient_res: dict):
    ident = patient_res["identifier"][0]
    q = f"{ident['system']}|{ident['value']}"
    r = requests.get(
        f"{fhir_base}/Patient",
        params={"identifier": q, "_count": 2},
        headers={"Accept": "application/fhir+json", "Cache-Control": "no-cache"},
        timeout=30,
    )
    r.raise_for_status()
    bundle = r.json()
    entries = bundle.get("entry") or []
    total = bundle.get("total")
    if len(entries) > 1 or (isinstance(total, int) and total > 1):
        raise RuntimeError(f"Patient 标识 {q} 在服务端存在重复记录（total={total}, entries={len(entries)}），中止导入")
    if not entries:
        return None, ""
    pat = entries[0]["resource"]
    vid = (pat.get("meta") or {}).get("versionId")
    return pat["id"], _normalize_etag(vid)


def get_hupa_ident(res: dict):
    for ident in res.get("identifier", []):
        if ident.get("system") == ID_SYSTEM:
            return ident.get("value", "")
    return None


def _strip_meta(res: dict) -> dict:
    copy = json.loads(json.dumps(res))
    copy.pop("meta", None)
    return copy


def _strip_server_fields(res: dict) -> dict:
    copy = _strip_meta(res)
    copy.pop("id", None)
    return copy


def snapshot_patient_resources(fhir_base: str, server_pid: str):
    """抓取导入前该患者名下已存在的 HUPA 资源（保存完整内容以支持更新恢复与精准清理）。"""
    expected_ref = f"Patient/{server_pid}"
    snap = {"Observation": {}, "MedicationAdministration": {}, "MedicationStatement": {}}
    for rt in snap:
        url = f"{fhir_base}/{rt}"
        # hapiproject/hapi 默认在 _getpagesoffset=2000 时可能触发 JPA 翻页缺陷，故优先单页 _count=5000 且仅首页带 no-cache
        params = {"subject": expected_ref, "_count": 5000}
        first_page = True
        while url:
            hdrs = {"Accept": "application/fhir+json"}
            if first_page:
                hdrs["Cache-Control"] = "no-cache"
            r = requests.get(url, headers=hdrs, params=params, timeout=60)
            r.raise_for_status()
            bundle = r.json()
            for entry in bundle.get("entry", []):
                res = entry["resource"]
                subj_ref = (res.get("subject") or {}).get("reference")
                if subj_ref != expected_ref:
                    raise ValueError(f"查询异常：{rt}/{res.get('id')} 归属 {subj_ref} 与目标 {expected_ref} 不一致")
                if get_hupa_ident(res) is not None:
                    if not (res.get("meta") or {}).get("versionId"):
                        gr = requests.get(
                            f"{fhir_base}/{rt}/{res['id']}",
                            headers={"Accept": "application/fhir+json", "Cache-Control": "no-cache"},
                            timeout=30,
                        )
                        gr.raise_for_status()
                        res = gr.json()
                    if not (res.get("meta") or {}).get("versionId"):
                        raise RuntimeError(f"服务端资源 {rt}/{res['id']} 缺少 meta.versionId，无法提供并发版本保护")
                    snap[rt][res["id"]] = res
            url = next((l["url"] for l in bundle.get("link", []) if l.get("relation") == "next"), None)
            params = {}
            first_page = False
    return snap


def _normalize_etag(raw_etag: str) -> str:
    raw = str(raw_etag or "").strip()
    if not raw:
        return ""
    if raw.startswith("W/") or (raw.startswith('"') and raw.endswith('"')):
        return raw
    return f'W/"{raw}"'


def batch_execute_entries(fhir_base: str, entries: list) -> list:
    """按 MAX_BUNDLE_SIZE 批量提交 transaction Bundle（用于回滚或过期资源清理），返回响应列表。"""
    responses = []
    for i in range(0, len(entries), MAX_BUNDLE_SIZE):
        chunk = entries[i : i + MAX_BUNDLE_SIZE]
        bundle = {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": chunk,
        }
        r = requests.post(
            fhir_base,
            headers={"Content-Type": "application/fhir+json; charset=UTF-8"},
            json=bundle,
            timeout=120,
        )
        r.raise_for_status()
        responses.append(r.json() if (r.text and r.text.strip()) else {})
    return responses


def _extract_ref_and_etag(resp_entry: dict, rt: str):
    resp = resp_entry.get("response") or {}
    loc = resp.get("location") or ""
    ref = None
    etag = _normalize_etag(resp.get("etag") or "")
    marker = f"{rt}/"
    if marker in loc:
        tail = loc.split(marker, 1)[1]
        parts = tail.split("/")
        if parts[0]:
            ref = f"{rt}/{parts[0]}"
        if not etag and len(parts) >= 3 and parts[1] == "_history" and parts[2]:
            etag = _normalize_etag(parts[2])
    return ref, etag, str(resp.get("status") or "")


def execute_rollback_entries(fhir_base: str, entries: list, errors: list):
    """优先按 MAX_BUNDLE_SIZE 批量提交回滚；若整批出现冲突则拆分为逐条提交并隔离报告失败项，避免阻断其余资源恢复。"""
    for i in range(0, len(entries), MAX_BUNDLE_SIZE):
        chunk = entries[i : i + MAX_BUNDLE_SIZE]
        try:
            batch_execute_entries(fhir_base, chunk)
        except Exception:
            for single in chunk:
                try:
                    batch_execute_entries(fhir_base, [single])
                except Exception as single_exc:
                    req = single.get("request") or {}
                    errors.append(f"{req.get('method', '?')} {req.get('url', '?')} 失败: {single_exc}")


def rollback_import(
    fhir_base: str,
    server_pid: str,
    pre_snap: dict,
    succeeded_bundles: list,
    failed_bundle: dict,
    failed_outcome_unknown: bool,
    pruned_deleted: list,
    ambiguous_pruned: list,
    patient_created: bool,
    patient_etag: str = "",
):
    """导入或清理失败后：快照失败不阻断已确认版本资源回滚；超时未知结果保守跳过自动覆盖并统一报告冲突。"""
    pre_by_key = build_pre_by_key(pre_snap)

    restore_targets = {}  # (rt, rid) -> (pre_res, etag_or_none, req_res_or_none)
    pruned_restore_candidates = {}  # (rt, rid) -> (pre_res, del_etag)
    delete_targets = {}   # ref -> (etag_or_none, req_res)
    ambiguous_timeout_keys = []
    errors = []

    for sent_bundle, resp_json in succeeded_bundles:
        req_entries = sent_bundle.get("entry", [])
        resp_entries = resp_json.get("entry", []) if isinstance(resp_json, dict) else []
        for idx, req_entry in enumerate(req_entries):
            res = req_entry["resource"]
            rt = res["resourceType"]
            ident_val = get_hupa_ident(res)
            key = (rt, ident_val)
            resp_entry = resp_entries[idx] if idx < len(resp_entries) else {}
            ref, etag, status_str = _extract_ref_and_etag(resp_entry, rt)
            if not ref and isinstance(resp_entry.get("resource"), dict) and resp_entry["resource"].get("id"):
                ref = f"{rt}/{resp_entry['resource']['id']}"
            if not etag and isinstance(resp_entry.get("resource"), dict):
                etag = _normalize_etag((resp_entry["resource"].get("meta") or {}).get("versionId") or "")
            if key in pre_by_key:
                rid, pre_res = pre_by_key[key]
                restore_targets[(rt, rid)] = (pre_res, etag, res)
            elif status_str.startswith("201"):
                if ref:
                    delete_targets[ref] = (etag, res)
                elif ident_val:
                    ambiguous_timeout_keys.append(f"{rt}/{ident_val}")
            elif not status_str.startswith("200"):
                if ident_val:
                    ambiguous_timeout_keys.append(f"{rt}/{ident_val}")

    for rt, rid, pre_res, del_etag in pruned_deleted:
        pruned_restore_candidates[(rt, rid)] = (pre_res, del_etag)

    missing_etag = any(not etag for _, etag, _ in restore_targets.values()) or any(
        not etag for etag, _ in delete_targets.values()
    )
    need_current = bool(
        (failed_bundle is not None and failed_outcome_unknown)
        or missing_etag
        or pruned_restore_candidates
        or ambiguous_pruned
    )
    current = None
    if need_current:
        try:
            current = snapshot_patient_resources(fhir_base, server_pid)
        except Exception as snap_exc:
            errors.append(f"回滚核验快照获取失败（仍将继续尝试回滚已具备版本信息的资源）: {snap_exc}")

    for (rt, rid), (pre_res, del_etag) in sorted(pruned_restore_candidates.items()):
        if current is not None:
            cur_res = (current.get(rt) or {}).get(rid)
            if cur_res is not None:
                if _strip_meta(cur_res) != _strip_meta(pre_res):
                    errors.append(f"回滚冲突：{rt}/{rid} 在清理后已被并发重建或修改，拒绝覆盖")
                continue
        if not del_etag:
            errors.append(f"回滚冲突：已删资源 {rt}/{rid} 缺少删除响应版本 ETag，拒绝无保护恢复")
            continue
        restore_targets[(rt, rid)] = (pre_res, del_etag, None)

    if ambiguous_pruned:
        if current is None:
            errors.append(f"清理超时且核验快照不可用，以下资源去向未知: {[f'{rt}/{rid}' for rt, rid, _ in ambiguous_pruned]}")
        else:
            for rt, rid, _ in ambiguous_pruned:
                if (current.get(rt) or {}).get(rid) is None:
                    errors.append(f"清理超时后 {rt}/{rid} 在服务端已不存在，无法确认是否由本任务删除，已跳过自动恢复")

    if failed_bundle is not None and failed_outcome_unknown:
        if current is None:
            errors.append("导入包超时且回滚核验快照获取失败，无法确认该批次资源变更状态")
        else:
            current_by_key = build_pre_by_key(current)
            for req_entry in failed_bundle.get("entry", []):
                res = req_entry["resource"]
                rt = res["resourceType"]
                ident_val = get_hupa_ident(res)
                key = (rt, ident_val)
                if key in pre_by_key:
                    rid, pre_res = pre_by_key[key]
                    if (rt, rid) in restore_targets:
                        continue
                    cur_res = (current.get(rt) or {}).get(rid)
                    if cur_res is not None and _strip_meta(cur_res) != _strip_meta(pre_res):
                        ambiguous_timeout_keys.append(f"{rt}/{rid}")
                elif ident_val and key in current_by_key:
                    ambiguous_timeout_keys.append(f"{rt}/{ident_val}")

    rollback_entries = []
    for ref, (etag, req_res) in sorted(delete_targets.items()):
        if not etag:
            if current is None:
                errors.append(f"回滚跳过 {ref}：缺少响应版本且核验快照获取失败")
                continue
            rt, rid = ref.split("/", 1)
            cur_res = (current.get(rt) or {}).get(rid)
            if cur_res is None:
                continue
            if _strip_server_fields(cur_res) != _strip_server_fields(req_res):
                errors.append(f"回滚冲突：新建资源 {ref} 缺少响应版本且内容已被并发修改，拒绝删除")
                continue
            cur_vid = (cur_res.get("meta") or {}).get("versionId")
            if not cur_vid:
                errors.append(f"回滚冲突：新建资源 {ref} 缺少版本标识，无法安全条件删除")
                continue
            etag = _normalize_etag(cur_vid)
        rollback_entries.append({"request": {"method": "DELETE", "url": ref, "ifMatch": etag}})

    for (rt, rid), (pre_res, etag, req_res) in sorted(restore_targets.items()):
        cur_res = (current.get(rt) or {}).get(rid) if current is not None else None
        if cur_res is not None and _strip_meta(cur_res) == _strip_meta(pre_res):
            continue
        if not etag:
            if current is None or req_res is None:
                errors.append(f"回滚跳过 {rt}/{rid}：缺少响应版本且无法完成核验")
                continue
            if cur_res is None:
                errors.append(f"回滚冲突：{rt}/{rid} 缺少响应版本且当前已不存在，拒绝覆盖恢复")
                continue
            if _strip_server_fields(cur_res) != _strip_server_fields(req_res):
                errors.append(f"回滚冲突：{rt}/{rid} 缺少响应版本且内容非本次写入，拒绝覆盖")
                continue
            cur_vid = (cur_res.get("meta") or {}).get("versionId")
            if not cur_vid:
                errors.append(f"回滚冲突：{rt}/{rid} 缺少版本标识，拒绝无保护覆盖")
                continue
            etag = _normalize_etag(cur_vid)
        restored = _strip_meta(pre_res)
        restored["id"] = rid
        req = {"method": "PUT", "url": f"{rt}/{rid}", "ifMatch": etag}
        rollback_entries.append({"resource": restored, "request": req})

    try:
        if rollback_entries:
            execute_rollback_entries(fhir_base, rollback_entries, errors)
        if ambiguous_timeout_keys:
            errors.append(
                f"超时/未知状态包内以下资源无法确认写入归属，已跳过自动恢复或删除: {ambiguous_timeout_keys}"
            )
        elif patient_created:
            try:
                post_check = snapshot_patient_resources(fhir_base, server_pid)
            except Exception as chk_exc:
                errors.append(f"回滚清理 Patient/{server_pid} 前核验子资源失败: {chk_exc}")
            else:
                if not any(post_check.values()):
                    if not patient_etag:
                        errors.append(f"回滚冲突：新建 Patient/{server_pid} 缺少版本 ETag，拒绝无保护删除")
                    else:
                        dr = requests.delete(
                            f"{fhir_base}/Patient/{server_pid}",
                            headers={"If-Match": patient_etag},
                            timeout=30,
                        )
                        dr.raise_for_status()
    except Exception as exc:
        errors.append(str(exc))
    if errors:
        raise RuntimeError(f"回滚部分失败: {errors}")


def ensure_patient_on_server(fhir_base: str, patient_res: dict):
    """返回 (server_pid, created_by_run, patient_etag)。"""
    existing_id, existing_etag = fetch_existing_patient_info(fhir_base, patient_res)
    if existing_id:
        return existing_id, False, existing_etag

    ident = patient_res["identifier"][0]
    q = f"{ident['system']}|{ident['value']}"
    cr = requests.post(
        f"{fhir_base}/Patient",
        headers={
            "Content-Type": "application/fhir+json; charset=UTF-8",
            "Accept": "application/fhir+json",
            "If-None-Exist": f"identifier={q}",
            "Prefer": "return=representation",
        },
        json=patient_res,
        timeout=30,
    )
    cr.raise_for_status()
    created = cr.status_code == 201
    etag = _normalize_etag(cr.headers.get("ETag") or "")
    if cr.text and cr.text.strip():
        body = cr.json()
        if body.get("id"):
            if not etag:
                etag = _normalize_etag((body.get("meta") or {}).get("versionId") or "")
            return body["id"], created, etag

    loc = cr.headers.get("Location") or cr.headers.get("Content-Location") or ""
    if "/Patient/" in loc:
        tail = loc.split("/Patient/", 1)[1]
        parts = tail.split("/")
        if not etag and len(parts) >= 3 and parts[1] == "_history" and parts[2]:
            etag = _normalize_etag(parts[2])
        if parts[0]:
            if not etag and created:
                _, etag = fetch_existing_patient_info(fhir_base, patient_res)
            return parts[0], created, etag

    pid, pid_etag = fetch_existing_patient_info(fhir_base, patient_res)
    if not pid:
        raise RuntimeError("创建 Patient 后无法定位服务端 ID")
    return pid, created, (etag or pid_etag)


def ids_by_prefix(id_values) -> dict:
    groups = {"cgm": set(), "bolus": set(), "basal": set(), "carb": set(), "medstmt": set()}
    for val in id_values:
        prefix = val.split("-", 1)[0]
        if prefix in groups:
            groups[prefix].add(val)
    return groups


def validate_prune_counts(desired_ids: set, pre_snap: dict, force_prune: bool = False):
    """在写入任何新资源之前检查 --prune 是否会删去或替换超过 20% 的既有记录。"""
    if force_prune:
        return
    pre_groups = ids_by_prefix(
        val
        for rt_map in pre_snap.values()
        for res in rt_map.values()
        for val in [get_hupa_ident(res)]
        if val
    )
    new_groups = ids_by_prefix(desired_ids)
    for cat, old_set in pre_groups.items():
        old_n = len(old_set)
        new_set = new_groups[cat]
        new_n = len(new_set)
        deleted_n = len(old_set - new_set)
        if old_n > 0 and (new_n == 0 or new_n < old_n * 0.8 or deleted_n > old_n * 0.2):
            raise ValueError(
                f"--prune 中止：类别 {cat} 待删除/替换比例过高（原有 {old_n}，新 {new_n}，将删 {deleted_n}，超过 20%），"
                "疑似输入不完整或跨集合替换；如确需全量替换请追加 --force-prune"
            )


def cleanup_stale_patient_resources(
    fhir_base: str,
    server_pid: str,
    desired_resources: list,
    succeeded_bundles: list,
    pre_snap: dict,
    pruned_deleted: list,
    ambiguous_pruned: list,
) -> int:
    """确认所有本次目标资源已落库且托管内容/版本未被并发篡改后，仅删除快照中已存在且未并发修改的旧 HUPA 资源。"""
    current = snapshot_patient_resources(fhir_base, server_pid)
    current_by_key = build_pre_by_key(current)
    pre_by_key = build_pre_by_key(pre_snap)

    expected_etags = {}
    for key, (_, pre_res) in pre_by_key.items():
        vid = (pre_res.get("meta") or {}).get("versionId")
        if vid:
            expected_etags[key] = _normalize_etag(vid)
    for sent_bundle, resp_json in succeeded_bundles:
        req_entries = sent_bundle.get("entry", [])
        resp_entries = resp_json.get("entry") or []
        for idx, req_entry in enumerate(req_entries):
            req_res = req_entry["resource"]
            rt = req_res["resourceType"]
            ident_val = get_hupa_ident(req_res)
            resp_entry = resp_entries[idx] if idx < len(resp_entries) else {}
            _, etag, _ = _extract_ref_and_etag(resp_entry, rt)
            if not etag and isinstance(resp_entry.get("resource"), dict):
                etag = _normalize_etag((resp_entry["resource"].get("meta") or {}).get("versionId") or "")
            if ident_val and etag:
                expected_etags[(rt, ident_val)] = etag

    expected_ref = f"Patient/{server_pid}"
    desired_ids = set()
    for res in desired_resources:
        rt = res["resourceType"]
        ident_val = get_hupa_ident(res)
        desired_ids.add(ident_val)
        key = (rt, ident_val)
        if key not in current_by_key:
            raise RuntimeError(f"--prune 中止：服务端缺少目标资源 {rt}/{ident_val}，拒绝清理旧数据")
        rid, cur_res = current_by_key[key]
        res_copy = json.loads(json.dumps(res))
        res_copy["subject"]["reference"] = expected_ref
        if _strip_meta(_merge_managed_fields(cur_res, res_copy)) != _strip_meta(cur_res):
            raise RuntimeError(f"--prune 中止：目标资源 {rt}/{rid}（{ident_val}）在清理前内容已被并发修改")
        exp_etag = expected_etags.get(key)
        cur_etag = _normalize_etag((cur_res.get("meta") or {}).get("versionId") or "")
        if exp_etag and cur_etag and exp_etag != cur_etag:
            raise RuntimeError(
                f"--prune 中止：目标资源 {rt}/{rid}（{ident_val}）版本由 {exp_etag} 变为 {cur_etag}，存在并发修改"
            )

    delete_candidates = []
    version_conflicts = []
    expected_stale_refs = set()
    for rt in ("Observation", "MedicationAdministration", "MedicationStatement"):
        for rid, pre_res in pre_snap[rt].items():
            id_val = get_hupa_ident(pre_res)
            if not is_managed_hupa_ident(id_val) or id_val in desired_ids:
                continue
            cur_res = current[rt].get(rid)
            if cur_res is None:
                continue
            pre_vid = (pre_res.get("meta") or {}).get("versionId")
            cur_vid = (cur_res.get("meta") or {}).get("versionId")
            if not pre_vid or not cur_vid:
                raise RuntimeError(f"--prune 清理中止，待清理资源 {rt}/{rid} 缺少 meta.versionId")
            if pre_vid != cur_vid:
                version_conflicts.append(f"{rt}/{rid} (v{pre_vid}->v{cur_vid})")
                continue
            expected_stale_refs.add((rt, rid))
            req = {"method": "DELETE", "url": f"{rt}/{rid}", "ifMatch": _normalize_etag(pre_vid)}
            delete_candidates.append((rt, rid, pre_res, {"request": req}))

    if version_conflicts:
        raise RuntimeError(f"--prune 清理中止，以下过期资源在导入期间被并发修改: {version_conflicts}")

    deleted_total = 0
    for i in range(0, len(delete_candidates), MAX_BUNDLE_SIZE):
        chunk = delete_candidates[i : i + MAX_BUNDLE_SIZE]
        ambiguous_pruned[:] = [(rt, rid, pre_res) for rt, rid, pre_res, _ in chunk]
        resp_list = batch_execute_entries(fhir_base, [item[3] for item in chunk])
        resp_json = resp_list[0] if resp_list else {}
        resp_entries = resp_json.get("entry") or []
        for idx, (rt, rid, pre_res, _) in enumerate(chunk):
            resp_entry = resp_entries[idx] if idx < len(resp_entries) else {}
            _, del_etag, _ = _extract_ref_and_etag(resp_entry, rt)
            pruned_deleted.append((rt, rid, pre_res, del_etag))
        ambiguous_pruned.clear()
        deleted_total += len(chunk)

    if expected_stale_refs:
        post_snap = snapshot_patient_resources(fhir_base, server_pid)
        residual = [
            f"{rt}/{rid}"
            for (rt, rid) in sorted(expected_stale_refs)
            if rid in post_snap.get(rt, {})
        ]
        if residual:
            raise RuntimeError(f"--prune 清理后仍残留预期删除资源: {residual}")

    return deleted_total


def dedupe_resources(items: list, patient_code: str) -> list:
    deduped = []
    seen = {}
    for res in items:
        key = (res["resourceType"], get_hupa_ident(res))
        if key in seen:
            if seen[key] != res:
                raise ValueError(f"{patient_code} 生成了冲突的重复资源 {key[0]}/{key[1]}")
            continue
        seen[key] = res
        deduped.append(res)
    return deduped


def build_for_patient(data_dir: str, patient_code: str, include_scans: bool = False, therapy_mode_override: str = "auto"):
    validate_patient_code(patient_code)
    combined_path = os.path.join(data_dir, f"{patient_code}.csv")
    if not os.path.exists(combined_path):
        raise FileNotFoundError(f"未找到合并表: {combined_path}")

    rows = read_combined_rows(combined_path)
    if not rows:
        raise ValueError(f"空文件: {combined_path}")

    free_matches = sorted(glob.glob(os.path.join(data_dir, f"{patient_code}_*free_style_sensor_*.csv")))
    patient_ref = f"Patient/{patient_code}"

    if free_matches:
        glucose_obs = []
        for fp in free_matches:
            glucose_obs.extend(read_free_glucose(fp, patient_code, patient_ref, include_scans=include_scans))
        glucose_obs = dedupe_resources(glucose_obs, patient_code)
        if glucose_obs:
            glucose_mode = f"native-free ({len(free_matches)} file)"
        else:
            print(f"[警告] {patient_code} 的 Libre 文件未解析到有效血糖，回退合并表", file=sys.stderr)
            glucose_obs = dedupe_resources(build_fallback_glucose(rows, patient_code, patient_ref), patient_code)
            glucose_mode = "combined-5m-fallback (empty-free)"
    else:
        glucose_obs = dedupe_resources(build_fallback_glucose(rows, patient_code, patient_ref), patient_code)
        glucose_mode = "combined-5m-fallback"

    if not glucose_obs:
        raise ValueError(f"{patient_code} 无可用血糖记录（Libre 与合并表均为空）")

    therapy_mode = detect_therapy_mode(data_dir, patient_code, override=therapy_mode_override)
    bolus_list, basal_list, carb_list = build_insulin_and_carbs(rows, patient_code, patient_ref, therapy_mode=therapy_mode)
    bolus_list = dedupe_resources(bolus_list, patient_code)
    basal_list = dedupe_resources(basal_list, patient_code)
    carb_list = dedupe_resources(carb_list, patient_code)
    start_iso = fmt_fhir_dt(parse_iso_dt(rows[0]["time"]))
    med_stmt = build_medication_statement(patient_code, patient_ref, start_iso, therapy_mode=therapy_mode)

    patient_res = build_patient(patient_code)
    all_resources = dedupe_resources([med_stmt] + glucose_obs + bolus_list + basal_list + carb_list, patient_code)
    stats = {
        "patient": patient_code,
        "therapy_mode": therapy_mode,
        "glucose_mode": glucose_mode,
        "glucose_obs": len(glucose_obs),
        "med_statement": 1,
        "bolus_admin": len(bolus_list),
        "basal_segments": len(basal_list),
        "carb_obs": len(carb_list),
        "total_resources": 1 + len(all_resources),
    }
    return patient_res, all_resources, stats


def validate_transaction_response(fhir_base: str, server_pid: str, sent_bundle: dict, resp_json: dict):
    """校验事务响应结构与逐条状态，拦截条件创建命中跨患者或内容冲突资源。"""
    if (
        not isinstance(resp_json, dict)
        or resp_json.get("resourceType") != "Bundle"
        or resp_json.get("type") != "transaction-response"
    ):
        raise RuntimeError("事务响应异常：服务端未返回有效 transaction-response Bundle")
    req_entries = sent_bundle.get("entry", [])
    resp_entries = resp_json.get("entry") or []
    if len(resp_entries) != len(req_entries):
        raise RuntimeError(f"事务响应条目数不匹配：请求 {len(req_entries)}，返回 {len(resp_entries)}")
    expected_ref = f"Patient/{server_pid}"
    for idx, (req_entry, resp_entry) in enumerate(zip(req_entries, resp_entries)):
        status_str = str((resp_entry.get("response") or {}).get("status") or "")
        if not (status_str.startswith("200") or status_str.startswith("201")):
            raise RuntimeError(f"事务条目 {idx} 状态异常: {status_str!r}")
        req_res = req_entry["resource"]
        rt = req_res["resourceType"]
        ref, _, _ = _extract_ref_and_etag(resp_entry, rt)
        if not ref and isinstance(resp_entry.get("resource"), dict) and resp_entry["resource"].get("id"):
            ref = f"{rt}/{resp_entry['resource']['id']}"
        if status_str.startswith("201") and not ref:
            raise RuntimeError(f"事务条目 {idx} 返回 201 但缺少资源 location 或 id，无法保证可回滚追踪")
        method = (req_entry.get("request") or {}).get("method")
        if method == "POST" and status_str.startswith("200"):
            existing_res = resp_entry.get("resource")
            if existing_res is None and ref:
                gr = requests.get(
                    f"{fhir_base}/{ref}",
                    headers={"Accept": "application/fhir+json", "Cache-Control": "no-cache"},
                    timeout=30,
                )
                gr.raise_for_status()
                existing_res = gr.json()
            if not existing_res:
                raise RuntimeError(f"条件创建命中既有资源但无法核验: {ref or rt}")
            subj = (existing_res.get("subject") or {}).get("reference")
            if subj != expected_ref or _strip_server_fields(existing_res) != _strip_server_fields(req_res):
                raise RuntimeError(
                    f"条件创建冲突：服务端已有同标识资源 {ref or rt} 归属 {subj} 或内容不一致，中止导入"
                )


def main():
    parser = argparse.ArgumentParser(description="导入 HUPA-UCM 受试者到 FHIR R4")
    parser.add_argument("--data-dir", default="data")
    parser.add_argument("--patients", nargs="+", default=["HUPA0001P"])
    parser.add_argument("--include-scans", action="store_true", help="是否也导入 Libre type=1 手动扫码点")
    parser.add_argument("--therapy-mode", choices=["auto", "csii", "mdi"], default="auto", help="指定给药模式（默认 auto 区分泵与 MDI）")
    parser.add_argument("--fhir-base", default="http://localhost:8080/fhir")
    parser.add_argument("--dry-run", action="store_true", help="只生成并校验本地 Bundle JSON，不请求 HAPI")
    parser.add_argument("--prune", action="store_true", help="新 Bundle 全部写入成功且完整性校验通过后清理旧 HUPA 资源")
    parser.add_argument("--force-prune", action="store_true", help="允许在记录数显著减少时仍执行 --prune")
    parser.add_argument("--out-dir", default="out_bundles")
    args = parser.parse_args()

    for pid in args.patients:
        validate_patient_code(pid)
        patient_res, resources, stats = build_for_patient(
            args.data_dir, pid, include_scans=args.include_scans, therapy_mode_override=args.therapy_mode
        )
        print("统计:", json.dumps(stats, ensure_ascii=False))

        if args.dry_run:
            out_root = os.path.abspath(args.out_dir)
            os.makedirs(out_root, exist_ok=True)

            dry_pid = f"hupa-{pid}"
            pat_copy = json.loads(json.dumps(patient_res))
            pat_copy["id"] = dry_pid
            pat_entry = {
                "resource": pat_copy,
                "request": {
                    "method": "PUT",
                    "url": f"Patient/{dry_pid}",
                },
            }
            all_entries = [pat_entry]
            for res in resources:
                res_copy = json.loads(json.dumps(res))
                rid = res_copy["identifier"][0]["value"]
                res_copy["id"] = rid
                res_copy["subject"]["reference"] = f"Patient/{dry_pid}"
                all_entries.append(
                    {
                        "resource": res_copy,
                        "request": {
                            "method": "PUT",
                            "url": f"{res_copy['resourceType']}/{rid}",
                        },
                    }
                )
            bundles = [
                {
                    "resourceType": "Bundle",
                    "type": "transaction",
                    "entry": all_entries[i : i + MAX_BUNDLE_SIZE],
                }
                for i in range(0, len(all_entries), MAX_BUNDLE_SIZE)
            ]
            for idx, b in enumerate(bundles, 1):
                out_path = os.path.join(out_root, f"{pid}_bundle_{idx}.json")
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(b, f, ensure_ascii=False, indent=2)
                print(f"  已写出校验 Bundle: {out_path} ({len(b['entry'])} entries)")

            bundle_name_re = re.compile(rf"^{re.escape(pid)}_bundle_(\d+)\.json$")
            for fname in os.listdir(out_root):
                m = bundle_name_re.fullmatch(fname)
                if m and int(m.group(1)) > len(bundles):
                    old_bundle = os.path.abspath(os.path.join(out_root, fname))
                    if os.path.commonpath([out_root, old_bundle]) != out_root:
                        raise ValueError(f"越界路径拒绝删除: {old_bundle}")
                    os.remove(old_bundle)
        else:
            desired_ids = {get_hupa_ident(r) for r in resources}
            server_pid, patient_created, patient_etag = ensure_patient_on_server(args.fhir_base, patient_res)
            pre_snap = (
                {"Observation": {}, "MedicationAdministration": {}, "MedicationStatement": {}}
                if patient_created
                else snapshot_patient_resources(args.fhir_base, server_pid)
            )
            build_pre_by_key(pre_snap)
            if args.prune and stats["glucose_mode"].startswith("combined-5m-fallback"):
                has_native_cgm_in_db = any(
                    (get_hupa_ident(res) or "").startswith("cgm-")
                    and "source=free-" in " ".join(n.get("text", "") for n in res.get("note", []))
                    for res in pre_snap["Observation"].values()
                )
                if has_native_cgm_in_db:
                    raise ValueError(
                        f"{pid} 库内已存在原生 FreeStyle CGM 记录，禁止在回退模式（{stats['glucose_mode']}）下使用 --prune 误删"
                    )
            pre_ids = {
                val
                for rt_map in pre_snap.values()
                for res in rt_map.values()
                for val in [get_hupa_ident(res)]
                if is_managed_hupa_ident(val)
            }
            stale_ids = pre_ids - desired_ids
            if not args.prune and stale_ids:
                raise ValueError(
                    f"{pid} 库内已有 {len(stale_ids)} 条旧版/冲突 HUPA 资源不再包含于本次导入"
                    "（可能因数据源切换、基础胰岛素分段变化或参数变更）；"
                    "默认导入已中止以防数据重复或时段重叠，请确认后追加 --prune 重新导入"
                )
            if args.prune:
                validate_prune_counts(desired_ids, pre_snap, force_prune=args.force_prune)

            bundles = make_transaction_bundles(resources, patient_id_on_server=server_pid, pre_snap=pre_snap)
            succeeded_bundles = []
            current_bundle = None
            pruned_deleted = []
            ambiguous_pruned = []
            try:
                for idx, b in enumerate(bundles, 1):
                    current_bundle = b
                    r = requests.post(
                        args.fhir_base,
                        headers={"Content-Type": "application/fhir+json; charset=UTF-8"},
                        json=b,
                        timeout=120,
                    )
                    r.raise_for_status()
                    resp_json = r.json() if (r.text and r.text.strip()) else {}
                    resp_entries = (resp_json.get("entry") or []) if isinstance(resp_json, dict) else []
                    if (
                        not isinstance(resp_json, dict)
                        or resp_json.get("resourceType") != "Bundle"
                        or resp_json.get("type") != "transaction-response"
                        or len(resp_entries) != len(b["entry"])
                    ):
                        if resp_entries and len(resp_entries) < len(b["entry"]):
                            partial_b = {**b, "entry": b["entry"][: len(resp_entries)]}
                            succeeded_bundles.append((partial_b, {**resp_json, "entry": resp_entries}))
                            current_bundle = {**b, "entry": b["entry"][len(resp_entries) :]}
                        raise RuntimeError(
                            f"事务响应异常或不完整：请求 {len(b['entry'])} 条，返回 {len(resp_entries)} 条"
                        )
                    valid_req, valid_resp, bad_req = [], [], []
                    for req_entry, resp_entry in zip(b["entry"], resp_entries):
                        st_str = str((resp_entry.get("response") or {}).get("status") or "")
                        if st_str.startswith("200") or st_str.startswith("201"):
                            valid_req.append(req_entry)
                            valid_resp.append(resp_entry)
                        else:
                            bad_req.append(req_entry)
                    if bad_req:
                        if valid_req:
                            succeeded_bundles.append(({**b, "entry": valid_req}, {**resp_json, "entry": valid_resp}))
                        current_bundle = {**b, "entry": bad_req}
                        raise RuntimeError(f"事务响应存在 {len(bad_req)} 条异常状态条目，无法确认提交结果")
                    succeeded_bundles.append((b, resp_json))
                    current_bundle = None
                    validate_transaction_response(args.fhir_base, server_pid, b, resp_json)
                    print(f"  Bundle {idx}/{len(bundles)} -> HTTP {r.status_code} ({len(b['entry'])} entries)")
                if not bundles:
                    print("  库内资源已全部最新（跳过无变动提交）")
                if args.prune:
                    stale_deleted = cleanup_stale_patient_resources(
                        args.fhir_base,
                        server_pid,
                        resources,
                        succeeded_bundles,
                        pre_snap,
                        pruned_deleted,
                        ambiguous_pruned,
                    )
                    if stale_deleted:
                        print(f"  已清理该患者过期旧资源: {stale_deleted} 条")
            except Exception as orig_exc:
                definite_4xx = (
                    isinstance(orig_exc, requests.HTTPError)
                    and orig_exc.response is not None
                    and orig_exc.response.status_code in (400, 404, 409, 412, 415, 422)
                )
                failed_outcome_unknown = not definite_4xx
                if definite_4xx:
                    ambiguous_pruned.clear()
                try:
                    rollback_import(
                        args.fhir_base,
                        server_pid,
                        pre_snap,
                        succeeded_bundles,
                        current_bundle,
                        failed_outcome_unknown,
                        pruned_deleted,
                        ambiguous_pruned,
                        patient_created,
                        patient_etag=patient_etag,
                    )
                except Exception as rb_exc:
                    raise RuntimeError(f"导入失败({orig_exc})，且回滚失败({rb_exc})") from orig_exc
                raise


if __name__ == "__main__":
    main()
