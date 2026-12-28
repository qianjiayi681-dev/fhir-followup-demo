# FHIR Patient Follow-up Demo

基于 FHIR R4 的患者随访演示：单文件 HTML 前端连接本地 HAPI FHIR 服务，数据全部为 Synthea 合成数据。本文档按复现顺序编写，照着做即可在本机跑通。

## 两个使用场景

**场景一：患者随访工作台**——基层医生打开页面，先看待关注异常清单，点进某位患者，看血糖趋势、医生随访要点和在用药物，再决定复诊或转诊。

![场景一：患者随访工作台真实运行截图（Synthea 合成数据）](docs/demo-preview-real.png)

*真实运行截图（本地 HAPI FHIR + Synthea 合成数据）：① 患者列表选人 → ② 待关注异常清单 → ③ 血糖趋势与统计。非真实患者，非临床验证。*

**场景二：诊断报告与影像联查**——点开一份诊断报告，展开它引用的检验结果；影像区按 ImagingStudy 的 Study/Series/SOP UID 定位到 DICOM 帧，演示 FHIR 索引与 PACS 像素分离的链路。

![场景二：影像检查真实运行截图（Coherent 合成 MR）](docs/imaging-preview-real.png)

*真实运行截图：① ImagingStudy 索引与结论 → ② MR DICOM 帧图 → ③ 切换帧（96/128/160）。Synthea Coherent 合成 MR（MITRE，CC BY 4.0），与场景一随访患者为不同合成个体，勿混读。*

[▶ 观看演示视频](docs/demo.mp4)

更多真实运行截图（均为合成数据）：[医生随访要点](docs/screenshots/follow-up-points.png) · [检验明细](docs/screenshots/lab-results.png) · [诊断报告](docs/screenshots/diagnostic-reports.png) · [用药](docs/screenshots/medication.png) · [诊断上下文](docs/screenshots/diagnosis-context.png)

## 环境要求

- Docker Desktop（或任意 Docker Engine），能拉取 `hapiproject/hapi` 镜像
- Python 3.9+，并安装 requests：`pip install requests`
- 现代浏览器（Chrome / Edge 均可）
- Synthea FHIR R4 合成病历数据（见步骤 2，仓库不含数据文件）

## 复现步骤

### 1. 启动 HAPI FHIR 服务

```bash
docker run -d --name hapi-fhir -p 8080:8080 hapiproject/hapi:latest
```

容器已存在时不要重复 `docker run`，改用：

```bash
docker start hapi-fhir
```

等约 1 分钟后验证：浏览器打开 <http://localhost:8080/fhir/metadata>，返回 200 且是 CapabilityStatement JSON，即服务就绪。

### 2. 准备并导入 Synthea 合成数据

1. 从 Synthea 官方下载 FHIR R4 合成病历（100 Sample Synthetic Patient Records, FHIR R4），解压到本地任意目录，里面是每名患者一个 transaction Bundle JSON，另有医院/医生基础信息文件（文件名含 `Information`）。
2. 打开 `scripts/import_synthea.py`，把顶部的 `DATA_DIR` 改成你的解压目录（脚本默认写的是原作者本机路径，必须改）：

   ```python
   DATA_DIR = r"D:\synthea_fhir"   # ← 改成你的 Synthea 数据目录
   ```

3. 运行导入（先导基础信息，再导前 10 名患者）：

   ```bash
   python scripts/import_synthea.py
   ```

   终端最后显示「完成！成功导入 10/10 个患者」即成功。再打开 <http://localhost:8080/fhir/Patient?_summary=count>，`total` 应为 10。

### 3. 打开 Demo

浏览器直接打开 `demo/index.html`（双击文件即可，无需起前端服务）。顶部应显示已连接，左侧出现患者列表。服务器地址默认 `http://localhost:8080/fhir`，如需换服务器，在浏览器控制台执行 `localStorage.setItem('fhirBase', '你的地址')` 后刷新。

### 4. 验证清单

逐项确认，全部通过即复现成功：

- [ ] 待关注异常清单有患者，点击能定位到对应患者
- [ ] 选一名患者，血糖趋势图、检验明细、统计（均值/极值/异常次数）正常显示，单位为 mg/dL
- [ ] 快速切换患者，姓名与 `Patient/{id}` 始终一致，不串号
- [ ] 诊断报告列表分页（每页 10 份），点开一份能展开 result 引用的检验结果
- [ ] 新增一条血糖（如 126 mg/dL、餐后 2 小时），提示新 Observation id，明细与趋势随即更新（写的是合成患者，验证后可在 Postman 里 DELETE 该 Observation 还原）
- [ ] 导出随访摘要，复制/下载内容完整
- [ ] 影像检查区能切换 9 名 Coherent 患者与 96/128/160 帧

可选：跑 Python 客户端验证接口层查询——

```bash
python scripts/fhir_client.py          # 查血糖，明细写 glucose.csv
python scripts/fhir_client.py --all    # 查全部检验项目，明细写 observations.csv
```

### 5.（可选）导入 Coherent 影像索引

Demo 影像区的帧图已内嵌页面，不导入也能看。若要把 9 名 Coherent 患者的 Patient + ImagingStudy 索引也灌进 HAPI：

1. 按 `coherent/README.md` 说明准备 Coherent 子集数据包（仓库只含说明和脚本，不含数据包与 DICOM 原文件；全量数据集约 9.2 GB，见 <https://registry.opendata.aws/synthea-coherent-data/>）。
2. 数据包解压后，在包内运行 `python import_coherent.py`（脚本需要同目录的 `coherent-fhir-subset.json` 和 `coherent-meta.json`）。
3. 验证：`GET http://localhost:8080/fhir/ImagingStudy?subject=Patient/{id}` 能查到该患者的影像检查记录。

注意：Coherent 数据集的 DICOM 像素文件只有头颅 MR；超声（US）等模态只有 FHIR/CSV 记录、没有像素文件。Demo 以 MR 实证 FHIR → DICOM 链路，超声场景仅 modality 不同。

### 6.（可选）HUPA-UCM T1D（CGM + 胰岛素 + 饮食碳水）导入与提取

除 Synthea 合成病历外，仓库在 `scripts/` 新增了公开数据集 **HUPA-UCM**（CC BY 4.0，DOI: `10.17632/3hbcscwz44.1`）的 FHIR R4 导入与提取脚本（支持原生 15 分钟 Libre CGM、Bolus/Basal 胰岛素分段、饮食碳水与往返对账），详见 [HUPA-UCM 接入与提取指南](docs/hupa-ucm-guide.md)。

### 7. 常见问题

- **患者列表为空**：多半是容器被重建、数据没了。先查 `Patient?_summary=count`，`total` 为 0 就重跑步骤 2。
- **页面显示连接失败**：确认 Docker Desktop 已启动、`docker start hapi-fhir` 已执行、metadata 地址能打开；用本机浏览器打开 `demo/index.html`，不要用在线预览。
- **导入脚本找不到文件**：`DATA_DIR` 没改或目录层级不对，脚本会递归找 `*.json`，确认解压目录下确实有患者 Bundle。
- **8080 端口被占用**：换端口启动容器（如 `-p 8081:8080`），并同步改脚本里的 `FHIR_BASE` 和页面 `fhirBase`。
- **血糖数值看着偏大**：原始单位是 mg/dL，未换算 mmol/L，不同单位不混算，这是刻意的。

## 目录结构

```text
fhir-followup-demo/
├── README.md                  # 本文档（复现手册）
├── demo/
│   └── index.html             # 单文件随访工作台前端
├── scripts/
│   ├── import_synthea.py      # 导入 Synthea 合成病历（改 DATA_DIR 后运行）
│   ├── fhir_client.py         # Python 客户端：Patient + Observation 联动查询
│   ├── import_coherent.py     # 导入 Coherent 影像索引（需数据包）
│   ├── download_hupa_sample.py # 下载 HUPA-UCM 公开样本 CSV
│   ├── import_hupa.py         # 导入 HUPA-UCM（CGM/胰岛素/碳水）到 FHIR R4
│   └── extract_hupa.py        # 从 FHIR R4 提取 HUPA-UCM 数据并往返对账
├── coherent/
│   ├── README.md              # Coherent 子集说明与模态查证
│   └── import_coherent.py     # 同上脚本副本
└── docs/
    ├── hupa-ucm-guide.md      # HUPA-UCM 映射规范、复现与对账说明
    ├── report.md              # 实验报告
    ├── competitor-analysis.md # 竞品对标与不足
    ├── flowchart.png          # 实验全流程图
    ├── demo-preview-real.png       # 场景一真实运行截图（编号标注）
    ├── imaging-preview-real.png    # 场景二真实运行截图（编号标注）
    └── screenshots/           # 其余真实运行截图（随访要点/检验/报告/用药/诊断上下文）
    ├── demo.mp4                 # 演示视频
```

## 数据说明

全部为合成数据（Synthea / Synthea Coherent，CC BY 4.0），非真实患者，不含个人信息。本地实验环境无认证，勿暴露公网、勿录入真实数据。随访患者与 Coherent 影像患者是两批不同的合成个体，页面已标注，勿混读。
