# HUPA-UCM T1D 多模态（CGM + 胰岛素 + 碳水）FHIR R4 接入与提取指南

本指南用于把公开的 **HUPA-UCM Diabetes Dataset**（25 名 T1D 患者自由生活多模态数据，CC BY 4.0，DOI: `10.17632/3hbcscwz44.1`）规范化导入本地 HAPI FHIR R4，并通过标准 FHIR 分页接口无损提取为对齐 CSV。

> **与现有工作台的边界说明**：当前增量仅覆盖 `scripts/` 数据导入与提取闭环，`demo/index.html` 暂未改动（旧页面查询 `2345-7/15074-8` 血清血糖与 `MedicationStatement/MedicationRequest`，不主动混读 HUPA-UCM 的 `99504-3` CGM 与 `MedicationAdministration`）。

---

## 1. FHIR R4 资源映射规范

| 原始来源 | FHIR R4 资源 | 关键字段与编码 | 说明 |
|---|---|---|---|
| 受试者 `HUPAxxxxP` | `Patient` | `identifier`: `urn:hupa-ucm:fhir\|patient-{id}` | 与 Synthea 患者标识隔离，建档使用 `If-None-Exist` 原子判重 |
| `*_free_style_sensor_*.csv`（`Tipo=0`） | `Observation` | LOINC `99504-3`（组织间液血糖），单位 `mg/dL` | 原生 15 分钟无插值；兼容 `;` 与 `\t` 分隔符及 `*_absys_free_style_sensor_*` 命名；缺文件时自动回退 `HUPAxxxxP.csv` |
| `HUPAxxxxP.csv`（`bolus_volume_delivered > 0`） | `MedicationAdministration` | ATC `A10AB`，`effectiveDateTime` + `dosage.dose`（`U`） | 单次餐前/校正大剂量给药事件 |
| `HUPAxxxxP.csv`（`basal_rate > 0`） | `MedicationAdministration` | ATC `A10A`，`effectivePeriod` + `dosage.rateQuantity`（`U/h`）+ `dose`（`U`） | 连续 5 分钟同速率段在 UTC 轴合并；自动区分泵患者（CSII 真实连续输注）与 MDI 患者（标注 `derived-basal-prorated`，由日长效胰岛素均摊，非泵输注）；按 `Europe/Madrid` 保留 `+02:00`/`+01:00` |
| 长期胰岛素方案摘要 | `MedicationStatement` | ATC `A10A`，`status=active` | 便于兼容按方案汇总查询的客户端 |
| `HUPAxxxxP.csv`（`carb_input > 0`） | `Observation` | LOINC `9059-7`（碳水摄入估计），单位 `g` | `carb_input × 10` 换算为克，`note` 保留原始份数（`exchanges`） |

*注：FHIR R4 规范尚未引入 `NutritionIntake`（R5 新增），故饮食碳水采用标准 R4 `Observation`（LOINC `9059-7`）表达。*

---

## 2. 最短复现步骤

前提：本地 HAPI FHIR R4（`http://localhost:8080/fhir`）已启动，Python 3.9+ 已安装 `requests`（Windows 环境另需 `pip install tzdata` 以提供 `Europe/Madrid` 时区库）。

### 步骤 1：下载公开样本 CSV（不提交大文件入库）

```bash
python scripts/download_hupa_sample.py --patients HUPA0001P HUPA0002P HUPA0007P HUPA0014P --out-dir data_hupa
```

### 步骤 2：导入到本地 HAPI FHIR R4（支持幂等重跑）

先做离线生成校验（可选，不请求服务端）：

```bash
python scripts/import_hupa.py --data-dir data_hupa --patients HUPA0001P --dry-run --out-dir out_bundles
```

正式导入至本地 HAPI：

```bash
python scripts/import_hupa.py --data-dir data_hupa --patients HUPA0001P HUPA0002P HUPA0007P HUPA0014P --fhir-base http://localhost:8080/fhir
```

### 步骤 3：从 FHIR 接口提取并做往返对账

```bash
python scripts/extract_hupa.py --fhir-base http://localhost:8080/fhir --out-dir extracted_hupa --verify-against data_hupa
```

输出文件（位于 `extracted_hupa/`）：
- `glucose_cgm.csv`（CGM 血糖）
- `insulin_bolus.csv`（大剂量胰岛素事件）
- `insulin_basal.csv`（基础率分段，含 `start`/`end`/`rate_u_per_h`/`total_u`）
- `nutrition_carbs.csv`（饮食碳水摄入，克）
- `medication_statements.csv`（在用胰岛素方案汇总）

---

## 3. 验证清单与已测证据

- [ ] 连续两次执行 `import_hupa.py` 后，`Patient`、`Observation`、`MedicationAdministration`、`MedicationStatement` 总数不再增加（幂等防重生效）。
- [ ] `extract_hupa.py --verify-against data_hupa` 通过，输出 `往返对账 100% 通过`（含把 `insulin_basal.csv` 按每 5 分钟反展开后逐点比对）。

已实测的 4 名代表性受试者（含泵+分号、MDI+分号、`absys`+制表符、MDI+制表符）在本地 HAPI FHIR R4 的在线对账结果：

| 受试者 | 模式特征 | CGM 血糖 | Bolus 大剂量 | Basal 分段（反展开 5m 点） | 碳水记录 |
|---|---|---:|---:|---:|---:|
| `HUPA0001P` | 胰岛素泵 + `;` Libre | 1,331 | 76 | 120（3,811 点） | 40 |
| `HUPA0002P` | MDI + `;` Libre | 1,326 | 51 | 243（3,169 点） | 12 |
| `HUPA0007P` | 胰岛素泵 + `absys` + `\t` Libre | 1,335 | 89 | 137（3,602 点） | 82 |
| `HUPA0014P` | MDI + `\t` Libre | 1,132 | 41 | 0（0 点） | 40 |

*(注：其余 21 名受试者未逐一全跑；代码已针对多文件重叠场景如 `HUPA0027P` 加入 identifier 去重，批量全跑前建议按同样命令抽验。)*

---

## 4. 数据来源与许可

- 数据集：HUPA-UCM Diabetes Dataset（Hospital Universitario Príncipe de Asturias & Universidad Complutense de Madrid），公开托管于 Mendeley Data（DOI: `10.17632/3hbcscwz44.1`，Data in Brief 2024），采用 **CC BY 4.0** 许可。
- 本脚本仅用于本地学习与技术互操作实验，不用于临床诊疗决策。
