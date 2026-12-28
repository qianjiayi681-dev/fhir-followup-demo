"""从 FHIR R4（在线 HAPI 接口或离线 Bundle 目录）提取 HUPA-UCM 资源并做往返对账。

用法：
    # 离线模式（直接从 out_bundles 提取并与 data/ 原表逐条对账）：
    python extract_hupa.py --from-bundles out_bundles --verify-against data

    # 在线模式（连本地 HAPI FHIR 分页提取并可选对账）：
    python extract_hupa.py --fhir-base http://localhost:8080/fhir --verify-against data
"""
import argparse
import csv
import glob
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

try:
    MADRID_TZ = ZoneInfo("Europe/Madrid")
except ZoneInfoNotFoundError as exc:
    raise RuntimeError("缺少 IANA 时区库，请先执行: pip install tzdata") from exc

ID_SYSTEM = "urn:hupa-ucm:fhir"
UCUM_SYSTEM = "http://unitsofmeasure.org"
LOINC_CGM = "99504-3"
LOINC_CARBS = "9059-7"
REQUIRED_COMBINED_COLS = {"time", "glucose", "basal_rate", "bolus_volume_delivered", "carb_input"}
REQUIRED_FREE_COLS = {"Tipo de registro", "Hora", "Histórico glucosa (mg/dL)"}
CSII_PATIENTS = {
    "HUPA0001P", "HUPA0003P", "HUPA0005P", "HUPA0006P",
    "HUPA0007P", "HUPA0009P", "HUPA0010P", "HUPA0016P",
}


def parse_finite_float(raw: str, label: str, allow_comma: bool = False) -> float:
    txt = raw.replace(",", ".") if allow_comma else raw
    val = float(txt)
    if not math.isfinite(val):
        raise ValueError(f"{label} 包含非法非有限数值: {raw!r}")
    return val


def detect_expected_therapy_mode(data_dir: str, patient_code: str, override: str = "auto") -> str:
    if override in ("csii", "mdi"):
        return override
    if glob.glob(os.path.join(data_dir, f"{patient_code}_*medtronic*.csv")) or patient_code in CSII_PATIENTS:
        return "csii"
    return "mdi"


def search_fhir(fhir_base: str, resource_type: str, **params):
    # 使用较大 _count 避开 hapiproject/hapi 在 _getpagesoffset=2000 时的翻页缺陷，仅首页带 no-cache
    params.setdefault("_count", 5000)
    url = f"{fhir_base}/{resource_type}"
    first_page = True
    while url:
        headers = {"Accept": "application/fhir+json"}
        if first_page:
            headers["Cache-Control"] = "no-cache"
        r = requests.get(url, headers=headers, params=params, timeout=60)
        r.raise_for_status()
        bundle = r.json()
        for entry in bundle.get("entry", []):
            yield entry["resource"]
        url = next(
            (link["url"] for link in bundle.get("link", []) if link.get("relation") == "next"),
            None,
        )
        params = {}
        first_page = False


def load_offline_resources(bundle_dir: str):
    by_type = {
        "Patient": [],
        "Observation": [],
        "MedicationAdministration": [],
        "MedicationStatement": [],
    }
    for path in sorted(glob.glob(os.path.join(bundle_dir, "*.json"))):
        with open(path, "r", encoding="utf-8") as f:
            b = json.load(f)
        for entry in b.get("entry", []):
            res = entry["resource"]
            rt = res.get("resourceType")
            if rt in by_type:
                res_copy = json.loads(json.dumps(res))
                # 若离线包内 Patient 无 server id，从 identifier 补一个模拟 id
                if rt == "Patient" and "id" not in res_copy:
                    ident_val = (res_copy.get("identifier") or [{}])[0].get("value", "")
                    res_copy["id"] = ident_val.replace("patient-", "") if ident_val.startswith("patient-") else ident_val
                by_type[rt].append(res_copy)
    return by_type


def extract_patient_code(patient: dict) -> str:
    for ident in patient.get("identifier", []):
        if ident.get("system") == ID_SYSTEM and ident.get("value", "").startswith("patient-"):
            return ident["value"][len("patient-") :]
    name = (patient.get("name") or [{}])[0]
    return name.get("family") or patient.get("id", "unknown")


def has_loinc(resource: dict, code: str) -> bool:
    for c in (resource.get("code") or {}).get("coding", []):
        if c.get("system") == "http://loinc.org" and c.get("code") == code:
            return True
    return False


def hupa_identifier_value(resource: dict):
    for ident in resource.get("identifier", []):
        if ident.get("system") == ID_SYSTEM:
            return ident.get("value", "")
    return None


def has_atc(resource: dict, code: str) -> bool:
    for c in (resource.get("medicationCodeableConcept") or {}).get("coding", []):
        if c.get("system") == "http://www.whocc.no/atc" and c.get("code") == code:
            return True
    return False


def note_text(resource: dict) -> str:
    return " | ".join(n.get("text", "") for n in resource.get("note", []) if n.get("text"))


def is_hupa_patient(patient: dict) -> bool:
    return any(
        i.get("system") == ID_SYSTEM and i.get("value", "").startswith("patient-")
        for i in patient.get("identifier", [])
    )


def extract_all(fhir_base: str = None, from_bundles: str = None):
    if from_bundles:
        store = load_offline_resources(from_bundles)
        patients = [p for p in store["Patient"] if is_hupa_patient(p)]
        get_by_subject = lambda rt, ref: [
            r for r in store[rt] if (r.get("subject") or {}).get("reference") == ref
        ]
    else:
        patients = [p for p in search_fhir(fhir_base, "Patient") if is_hupa_patient(p)]
        get_by_subject = lambda rt, ref: [
            r for r in search_fhir(fhir_base, rt, subject=ref)
            if (r.get("subject") or {}).get("reference") == ref  # 防串号校验
        ]

    cgm_rows, carb_rows, bolus_rows, basal_rows, stmt_rows = [], [], [], [], []
    patient_codes = {}
    code_to_pid = {}

    for p in patients:
        pid = p["id"]
        pcode = extract_patient_code(p)
        if pcode in code_to_pid and code_to_pid[pcode] != pid:
            raise RuntimeError(
                f"服务端存在重复受试者编号 {pcode}（对应多个 FHIR Patient: {code_to_pid[pcode]}, {pid}），中止提取与对账"
            )
        code_to_pid[pcode] = pid
        patient_codes[pid] = pcode
        ref = f"Patient/{pid}"

        for obs in get_by_subject("Observation", ref):
            id_val = hupa_identifier_value(obs)
            if not id_val:
                continue
            q = obs.get("valueQuantity") or {}
            base_row = {
                "patient_id": pid,
                "patient_code": pcode,
                "effective": obs.get("effectiveDateTime", ""),
                "value": q.get("value", ""),
                "unit": q.get("unit", ""),
                "unit_system": q.get("system", ""),
                "unit_code": q.get("code", ""),
                "note": note_text(obs),
            }
            if id_val.startswith("cgm-") and has_loinc(obs, LOINC_CGM):
                if obs.get("status") != "final":
                    raise ValueError(f"{pcode} CGM Observation({id_val}) 状态异常: {obs.get('status')!r}, expected='final'")
                cgm_rows.append(base_row)
            elif id_val.startswith("carb-") and has_loinc(obs, LOINC_CARBS):
                if obs.get("status") != "final":
                    raise ValueError(f"{pcode} Carb Observation({id_val}) 状态异常: {obs.get('status')!r}, expected='final'")
                carb_rows.append(
                    {
                        "patient_id": pid,
                        "patient_code": pcode,
                        "effective": obs.get("effectiveDateTime", ""),
                        "carbs_g": q.get("value", ""),
                        "unit": q.get("unit", ""),
                        "unit_system": q.get("system", ""),
                        "unit_code": q.get("code", ""),
                        "note": note_text(obs),
                    }
                )

        for ma in get_by_subject("MedicationAdministration", ref):
            id_val = hupa_identifier_value(ma)
            if not id_val:
                continue
            dosage = ma.get("dosage") or {}
            if id_val.startswith("basal-") and "effectivePeriod" in ma and "rateQuantity" in dosage and has_atc(ma, "A10A"):
                if ma.get("status") != "completed":
                    raise ValueError(f"{pcode} Basal MedicationAdministration({id_val}) 状态异常: {ma.get('status')!r}, expected='completed'")
                ep = ma["effectivePeriod"]
                rq = dosage["rateQuantity"]
                dq = dosage.get("dose") or {}
                basal_rows.append(
                    {
                        "patient_id": pid,
                        "patient_code": pcode,
                        "start": ep.get("start", ""),
                        "end": ep.get("end", ""),
                        "rate_u_per_h": rq.get("value", ""),
                        "rate_unit": rq.get("unit", ""),
                        "rate_system": rq.get("system", ""),
                        "rate_code": rq.get("code", ""),
                        "total_u": dq.get("value", ""),
                        "dose_unit": dq.get("unit", ""),
                        "dose_system": dq.get("system", ""),
                        "dose_code": dq.get("code", ""),
                        "note": note_text(ma),
                    }
                )
            elif id_val.startswith("bolus-") and "dose" in dosage and has_atc(ma, "A10AB"):
                if ma.get("status") != "completed":
                    raise ValueError(f"{pcode} Bolus MedicationAdministration({id_val}) 状态异常: {ma.get('status')!r}, expected='completed'")
                dq = dosage.get("dose") or {}
                bolus_rows.append(
                    {
                        "patient_id": pid,
                        "patient_code": pcode,
                        "effective": ma.get("effectiveDateTime", ""),
                        "dose_u": dq.get("value", ""),
                        "unit": dq.get("unit", ""),
                        "unit_system": dq.get("system", ""),
                        "unit_code": dq.get("code", ""),
                        "note": note_text(ma),
                    }
                )

        for ms in get_by_subject("MedicationStatement", ref):
            id_val = hupa_identifier_value(ms)
            if not id_val or not id_val.startswith("medstmt-") or not has_atc(ms, "A10A"):
                continue
            stmt_rows.append(
                {
                    "patient_id": pid,
                    "patient_code": pcode,
                    "status": ms.get("status", ""),
                    "effective": ms.get("effectiveDateTime", ""),
                    "text": (ms.get("medicationCodeableConcept") or {}).get("text", ""),
                    "note": note_text(ms),
                }
            )

    return {
        "patients": patient_codes,
        "cgm": cgm_rows,
        "carbs": carb_rows,
        "bolus": bolus_rows,
        "basal": basal_rows,
        "statements": stmt_rows,
    }


def write_csv(path: str, fieldnames: list, rows: list):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)


def parse_raw_dt_utc(s: str, prev_utc: datetime = None) -> datetime:
    s = s.strip()
    naive = None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            naive = datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    if naive is None:
        raise ValueError(f"无法解析原始时间格式: {s}")
    u0 = naive.replace(tzinfo=MADRID_TZ, fold=0).astimezone(timezone.utc)
    u1 = naive.replace(tzinfo=MADRID_TZ, fold=1).astimezone(timezone.utc)
    if u0.astimezone(MADRID_TZ).replace(tzinfo=None) != naive:
        raise ValueError(f"马德里夏令时不存在该本地时间: {s}")
    if u0 != u1:
        if prev_utc is not None:
            return u0 if u0 >= prev_utc else u1
        raise ValueError(f"马德里夏令时回拨重叠时间存在歧义: {s}")
    return u0


def parse_fhir_dt_utc(s: str) -> datetime:
    dt = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"FHIR 时间戳缺少时区偏移: {s}")
    utc_dt = dt.astimezone(timezone.utc)
    local_dt = utc_dt.astimezone(MADRID_TZ)
    if dt.utcoffset() != local_dt.utcoffset():
        raise ValueError(f"时区偏移与马德里日期规则不一致: {s} (got={dt.utcoffset()}, expected={local_dt.utcoffset()})")
    return utc_dt


def check_unit(pcode: str, label: str, row: dict, exp_unit: str, exp_code: str, unit_key="unit", sys_key="unit_system", code_key="unit_code"):
    u = row.get(unit_key, "")
    s = row.get(sys_key, "")
    c = row.get(code_key, "")
    if u != exp_unit or s != UCUM_SYSTEM or c != exp_code:
        raise ValueError(f"{pcode} {label} 单位不匹配: got=({u}, {s}, {c}), expected=({exp_unit}, {UCUM_SYSTEM}, {exp_code})")


def extract_cgm_meta(note: str):
    src, row_id = "", ""
    for chunk in (note or "").replace("|", ";").split(";"):
        part = chunk.strip()
        if part.startswith("source="):
            src = part[len("source=") :]
        elif part.startswith("row_id="):
            row_id = part[len("row_id=") :]
    return src, row_id


def discover_expected_patients(data_dir: str) -> list:
    found = []
    for p in sorted(glob.glob(os.path.join(data_dir, "HUPA*.csv"))):
        name = os.path.basename(p)
        if "_" not in name:
            found.append(os.path.splitext(name)[0])
    return found


def read_combined_csv(path: str) -> list:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        cols = set(reader.fieldnames or [])
        missing = sorted(REQUIRED_COMBINED_COLS - cols)
        if missing:
            raise ValueError(f"{path} 缺少必需列: {missing}")
        rows = []
        for row_num, row in enumerate(reader, 2):
            if None in row or any(row.get(c) is None for c in REQUIRED_COMBINED_COLS):
                raise ValueError(f"{path}:{row_num} 存在字段缺失或列数异常的截断行，中止对账")
            rows.append(row)
        return rows


def verify_against_raw(
    extracted: dict,
    data_dir: str,
    expected_patients: list = None,
    include_scans: bool = False,
    therapy_mode_override: str = "auto",
):
    targets = expected_patients if expected_patients else discover_expected_patients(data_dir)
    if not targets:
        raise ValueError(f"在 {data_dir} 未发现任何预期 HUPAxxxxP.csv 文件，无法对账")

    extracted_codes = set(extracted["patients"].values())
    if not extracted_codes:
        raise ValueError("未从 FHIR 提取到任何 HUPA-UCM 患者，对账失败")

    missing = sorted(set(targets) - extracted_codes)
    if missing:
        raise ValueError(f"以下预期患者在 FHIR 提取结果中缺失: {missing}")

    report = {}
    for pcode in sorted(targets):
        combined_rows = read_combined_csv(os.path.join(data_dir, f"{pcode}.csv"))
        if not combined_rows:
            raise ValueError(f"{pcode}.csv 为空")

        # 1. 原表期望血糖（*free_style_sensor* type=0 按时间戳/采样类型去重，空文件跳过，可选含 type=1 扫码，全空回退）
        free_files = sorted(glob.glob(os.path.join(data_dir, f"{pcode}_*free_style_sensor_*.csv")))
        exp_cgm_set = set()
        if free_files:
            for fp in free_files:
                with open(fp, "r", encoding="utf-8-sig", newline="") as f:
                    lines = f.readlines()
                if not any(l.strip() for l in lines):
                    continue
                hdr_idx = next((i for i, l in enumerate(lines[:10]) if "Tipo de registro" in l), None)
                if hdr_idx is None:
                    raise ValueError(f"未在 {fp} 找到表头")
                hdr = lines[hdr_idx]
                delim = "\t" if "\t" in hdr else (";" if ";" in hdr else ",")
                reader = csv.DictReader(lines[hdr_idx:], delimiter=delim)
                cols = set(reader.fieldnames or [])
                req_free = set(REQUIRED_FREE_COLS)
                if include_scans:
                    req_free.add("Glucosa leída (mg/dL)")
                missing_free = sorted(req_free - cols)
                if missing_free:
                    raise ValueError(f"{fp} 缺少 Libre 必需列: {missing_free}")
                prev_free_utc = None
                for row_num, row in enumerate(reader, hdr_idx + 2):
                    if None in row or any(row.get(c) is None for c in req_free):
                        raise ValueError(f"{fp}:{row_num} 存在截断或多余列的异常数据行")
                    reg_type = (row.get("Tipo de registro") or "").strip()
                    if reg_type == "0":
                        v = (row.get("Histórico glucosa (mg/dL)") or "").strip()
                        sample_kind = "free-historic-15m"
                    elif reg_type == "1" and include_scans:
                        v = (row.get("Glucosa leída (mg/dL)") or "").strip()
                        sample_kind = "free-scan"
                    else:
                        continue
                    if not v:
                        continue
                    t = (row.get("Hora") or "").strip()
                    if not t:
                        raise ValueError(f"{fp}:{row_num} 存在有效血糖值 {v!r} 但缺少时间 Hora")
                    dt_utc = parse_raw_dt_utc(t, prev_utc=prev_free_utc)
                    prev_free_utc = dt_utc
                    row_id = (row.get("ID") or "").strip()
                    g_val = parse_finite_float(v, f"{fp}:{row_num} CGM", allow_comma=True)
                    exp_cgm_set.add((dt_utc.isoformat(), round(g_val, 2), sample_kind, row_id))
        if not exp_cgm_set:
            prev_fb_utc = None
            for row_num, row in enumerate(combined_rows, 2):
                dt_utc = parse_raw_dt_utc(row["time"], prev_utc=prev_fb_utc)
                prev_fb_utc = dt_utc
                v = (row.get("glucose") or "").strip()
                if v:
                    g_val = parse_finite_float(v, f"{pcode}.csv:{row_num} glucose")
                    exp_cgm_set.add((dt_utc.isoformat(), round(g_val, 2), "combined-5m-fallback", ""))
        exp_cgm = sorted(exp_cgm_set)
        if not exp_cgm:
            raise ValueError(f"{pcode} 预期 CGM 为空，请检查原始文件解析")

        got_cgm = []
        for r in extracted["cgm"]:
            if r["patient_code"] != pcode:
                continue
            check_unit(pcode, "CGM", r, "mg/dL", "mg/dL")
            src, row_id = extract_cgm_meta(r.get("note", ""))
            got_cgm.append((parse_fhir_dt_utc(r["effective"]).isoformat(), round(parse_finite_float(str(r["value"]), f"{pcode} CGM value"), 2), src, row_id))
        if sorted(got_cgm) != exp_cgm:
            raise ValueError(f"{pcode} CGM 不一致: got={len(got_cgm)} exp={len(exp_cgm)}")

        # 2. 原表期望 Bolus, Basal(5m 展开), Carbs, 起始时间（按时间去重并与导入端一致拦截冲突值）
        exp_bolus_map, exp_carbs_map = {}, {}
        exp_basal_5m = {}
        exp_basal_raw_5m = {}
        first_row_utc = None
        prev_comb_utc = None
        for row_num, row in enumerate(combined_rows, 2):
            t_utc = parse_raw_dt_utc(row["time"], prev_utc=prev_comb_utc)
            prev_comb_utc = t_utc
            t_key = t_utc.isoformat()
            if first_row_utc is None:
                first_row_utc = t_key
            b_str = (row.get("bolus_volume_delivered") or "").strip()
            c_str = (row.get("carb_input") or "").strip()
            ba_str = (row.get("basal_rate") or "").strip()
            b = parse_finite_float(b_str, f"{pcode}.csv:{row_num} bolus") if b_str else 0.0
            c = parse_finite_float(c_str, f"{pcode}.csv:{row_num} carb_input") if c_str else 0.0
            ba = parse_finite_float(ba_str, f"{pcode}.csv:{row_num} basal_rate") if ba_str else 0.0
            if b > 0:
                b_val = round(b, 4)
                if t_key in exp_bolus_map and exp_bolus_map[t_key] != b_val:
                    raise ValueError(f"{pcode} 合并表在 {t_key} 存在冲突 Bolus 值: {exp_bolus_map[t_key]} vs {b_val}")
                exp_bolus_map[t_key] = b_val
            if c > 0:
                c_val = round(c * 10.0, 2)
                if t_key in exp_carbs_map and exp_carbs_map[t_key] != c_val:
                    raise ValueError(f"{pcode} 合并表在 {t_key} 存在冲突 Carbs 值: {exp_carbs_map[t_key]} vs {c_val}")
                exp_carbs_map[t_key] = c_val
            if ba > 0:
                if t_key in exp_basal_raw_5m and exp_basal_raw_5m[t_key] != ba:
                    raise ValueError(f"{pcode} 合并表在 {t_key} 存在冲突 Basal 值: {exp_basal_raw_5m[t_key]} vs {ba}")
                exp_basal_5m[t_key] = round(ba * 12.0, 4)
                exp_basal_raw_5m[t_key] = ba
        exp_bolus = sorted(exp_bolus_map.items())
        exp_carbs = sorted(exp_carbs_map.items())

        got_bolus = []
        for r in extracted["bolus"]:
            if r["patient_code"] != pcode:
                continue
            check_unit(pcode, "Bolus", r, "U", "[iU]")
            got_bolus.append((parse_fhir_dt_utc(r["effective"]).isoformat(), round(parse_finite_float(str(r["dose_u"]), f"{pcode} Bolus dose_u"), 4)))
        if sorted(got_bolus) != sorted(exp_bolus):
            raise ValueError(f"{pcode} Bolus 不一致: got={len(got_bolus)} exp={len(exp_bolus)}")

        got_carbs = []
        for r in extracted["carbs"]:
            if r["patient_code"] != pcode:
                continue
            check_unit(pcode, "Carbs", r, "g", "g")
            got_carbs.append((parse_fhir_dt_utc(r["effective"]).isoformat(), round(parse_finite_float(str(r["carbs_g"]), f"{pcode} Carbs carbs_g"), 2)))
        if sorted(got_carbs) != sorted(exp_carbs):
            raise ValueError(f"{pcode} Carbs 不一致: got={len(got_carbs)} exp={len(exp_carbs)}")

        # 3. 核对 MedicationStatement（每人应恰好 1 条 active 摘要、起始时间与治疗模式一致）
        exp_mode = detect_expected_therapy_mode(data_dir, pcode, override=therapy_mode_override)
        got_stmts = [s for s in extracted["statements"] if s["patient_code"] == pcode]
        if len(got_stmts) != 1:
            raise ValueError(f"{pcode} MedicationStatement 数量异常: got={len(got_stmts)}, expected=1")
        if got_stmts[0]["status"] != "active":
            raise ValueError(f"{pcode} MedicationStatement status 异常: {got_stmts[0]['status']}")
        if f"mode={exp_mode}" not in got_stmts[0].get("note", ""):
            raise ValueError(f"{pcode} MedicationStatement 治疗模式不匹配: got={got_stmts[0].get('note')}, expected=mode={exp_mode}")
        stmt_dt = parse_fhir_dt_utc(got_stmts[0]["effective"]).isoformat()
        if stmt_dt != first_row_utc:
            raise ValueError(f"{pcode} MedicationStatement 起始时间不一致: got={stmt_dt} exp={first_row_utc}")

        # 4. Basal 在 UTC 轴反展开成每 5 分钟速率，先排序核验物理时段互不重叠，再检时长/单位/模式/total_u
        exp_basal_type = "type=basal-segment" if exp_mode == "csii" else "type=derived-basal-prorated"
        got_basal_5m = {}
        basal_items = sorted(
            (r for r in extracted["basal"] if r["patient_code"] == pcode),
            key=lambda x: parse_fhir_dt_utc(x["start"]),
        )
        prev_basal_end = None
        for r in basal_items:
            bnote = r.get("note", "")
            if f"mode={exp_mode}" not in bnote or exp_basal_type not in bnote:
                raise ValueError(f"{pcode} Basal 治疗模式标记不匹配: got={bnote}, expected=({exp_basal_type}, mode={exp_mode})")
            check_unit(pcode, "Basal速率", r, "U/h", "[iU]/h", unit_key="rate_unit", sys_key="rate_system", code_key="rate_code")
            check_unit(pcode, "Basal总剂量", r, "U", "[iU]", unit_key="dose_unit", sys_key="dose_system", code_key="dose_code")
            cur_utc = parse_fhir_dt_utc(r["start"])
            end_utc = parse_fhir_dt_utc(r["end"])
            if prev_basal_end is not None and cur_utc < prev_basal_end:
                raise ValueError(f"{pcode} Basal 分段存在物理时段重叠: {cur_utc.isoformat()} < 上一段终点 {prev_basal_end.isoformat()}")
            prev_basal_end = end_utc
            total_sec = int((end_utc - cur_utc).total_seconds())
            if total_sec <= 0 or total_sec % 300 != 0:
                raise ValueError(f"{pcode} Basal 分段时长非 5 分钟整数倍或异常: {r['start']} -> {r['end']} ({total_sec}s)")
            rate = round(parse_finite_float(str(r["rate_u_per_h"]), f"{pcode} Basal rate_u_per_h"), 4)
            seg_raw_sum = 0.0
            while cur_utc < end_utc:
                ts = cur_utc.isoformat()
                if ts in got_basal_5m:
                    raise ValueError(f"{pcode} Basal 存在重叠或重复时间段: {ts}")
                got_basal_5m[ts] = rate
                seg_raw_sum += exp_basal_raw_5m.get(ts, 0.0)
                cur_utc += timedelta(minutes=5)
            if cur_utc != end_utc:
                raise ValueError(f"{pcode} Basal 展开终点不对齐: {cur_utc} != {end_utc}")
            got_total = parse_finite_float(str(r["total_u"]), f"{pcode} Basal total_u")
            if abs(got_total - round(seg_raw_sum, 4)) > 1e-3:
                raise ValueError(f"{pcode} Basal 段 {r['start']} 总剂量不一致: got={got_total} exp={round(seg_raw_sum, 4)}")

        if got_basal_5m != exp_basal_5m:
            raise ValueError(
                f"{pcode} Basal 展开后不一致: got={len(got_basal_5m)} exp={len(exp_basal_5m)}"
            )

        report[pcode] = {
            "cgm_matched": len(got_cgm),
            "bolus_matched": len(got_bolus),
            "basal_segments": sum(1 for r in extracted["basal"] if r["patient_code"] == pcode),
            "basal_5m_points_restored": len(got_basal_5m),
            "carbs_matched": len(got_carbs),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description="从 FHIR R4 提取 HUPA-UCM 资源并往返对账")
    parser.add_argument("--fhir-base", default="http://localhost:8080/fhir")
    parser.add_argument("--from-bundles", default=None, help="离线测试：从 Bundle 目录读取")
    parser.add_argument("--out-dir", default="extracted")
    parser.add_argument("--verify-against", default=None, help="原 CSV 目录，开启往返对账")
    parser.add_argument("--patients", nargs="+", default=None, help="可选：只核对指定受试者名单")
    parser.add_argument("--include-scans", action="store_true", help="对账时包含 Libre type=1 手动扫码点")
    parser.add_argument("--therapy-mode", choices=["auto", "csii", "mdi"], default="auto", help="预期治疗模式校验（默认 auto）")
    args = parser.parse_args()

    extracted = extract_all(fhir_base=args.fhir_base, from_bundles=args.from_bundles)
    if not extracted["patients"]:
        raise ValueError("未从 FHIR 提取到任何 HUPA-UCM 患者，已中止导出以避免覆盖现有 CSV")

    rep = None
    if args.verify_against:
        rep = verify_against_raw(
            extracted,
            args.verify_against,
            expected_patients=args.patients,
            include_scans=args.include_scans,
            therapy_mode_override=args.therapy_mode,
        )
        verified_codes = set(rep.keys())
        all_codes = set(extracted["patients"].values())
        skipped_codes = sorted(all_codes - verified_codes)
        if skipped_codes:
            print(
                f"[提示] 以下库内受试者未参与本次对账，已从导出 CSV 中排除: {skipped_codes}",
                file=sys.stderr,
            )
        for k in ("cgm", "bolus", "basal", "carbs", "statements"):
            extracted[k] = [r for r in extracted[k] if r.get("patient_code") in verified_codes]

    planned_exports = [
        (
            os.path.join(args.out_dir, "glucose_cgm.csv"),
            ["patient_id", "patient_code", "effective", "value", "unit", "unit_system", "unit_code", "note"],
            sorted(extracted["cgm"], key=lambda x: (x["patient_code"], parse_fhir_dt_utc(x["effective"]))),
        ),
        (
            os.path.join(args.out_dir, "insulin_bolus.csv"),
            ["patient_id", "patient_code", "effective", "dose_u", "unit", "unit_system", "unit_code", "note"],
            sorted(extracted["bolus"], key=lambda x: (x["patient_code"], parse_fhir_dt_utc(x["effective"]))),
        ),
        (
            os.path.join(args.out_dir, "insulin_basal.csv"),
            ["patient_id", "patient_code", "start", "end", "rate_u_per_h", "rate_unit", "rate_system", "rate_code", "total_u", "dose_unit", "dose_system", "dose_code", "note"],
            sorted(extracted["basal"], key=lambda x: (x["patient_code"], parse_fhir_dt_utc(x["start"]))),
        ),
        (
            os.path.join(args.out_dir, "nutrition_carbs.csv"),
            ["patient_id", "patient_code", "effective", "carbs_g", "unit", "unit_system", "unit_code", "note"],
            sorted(extracted["carbs"], key=lambda x: (x["patient_code"], parse_fhir_dt_utc(x["effective"]))),
        ),
        (
            os.path.join(args.out_dir, "medication_statements.csv"),
            ["patient_id", "patient_code", "status", "effective", "text", "note"],
            extracted["statements"],
        ),
    ]

    os.makedirs(args.out_dir, exist_ok=True)
    pid_tag = os.getpid()
    staged_files = []
    backups = {}
    replaced_dests = []
    try:
        for dest, fieldnames, rows in planned_exports:
            tmp_path = f"{dest}.tmp.{pid_tag}"
            write_csv(tmp_path, fieldnames, rows)
            staged_files.append((tmp_path, dest))

        for tmp_path, dest in staged_files:
            if os.path.exists(dest):
                bak_path = f"{dest}.bak.{pid_tag}"
                if os.path.exists(bak_path):
                    os.remove(bak_path)
                os.replace(dest, bak_path)
                backups[dest] = bak_path
            os.replace(tmp_path, dest)
            replaced_dests.append(dest)
    except Exception:
        for tmp_path, _ in staged_files:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        for dest in reversed(replaced_dests):
            if dest in backups:
                try:
                    os.replace(backups[dest], dest)
                except OSError:
                    pass
            elif os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
        for dest, bak_path in backups.items():
            if dest not in replaced_dests and os.path.exists(bak_path) and not os.path.exists(dest):
                try:
                    os.replace(bak_path, dest)
                except OSError:
                    pass
        raise
    else:
        for bak_path in backups.values():
            if os.path.exists(bak_path):
                try:
                    os.remove(bak_path)
                except OSError:
                    pass

    print(
        f"已导出至 {os.path.abspath(args.out_dir)}: "
        f"CGM={len(extracted['cgm'])}, Bolus={len(extracted['bolus'])}, "
        f"Basal段={len(extracted['basal'])}, Carbs={len(extracted['carbs'])}, "
        f"Statements={len(extracted['statements'])}"
    )

    if rep is not None:
        print("往返对账 100% 通过:", json.dumps(rep, ensure_ascii=False))


if __name__ == "__main__":
    main()
