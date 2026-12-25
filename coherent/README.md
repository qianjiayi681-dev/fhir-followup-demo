# Synthea Coherent Data Set 子集（9 名患者）

来源：https://registry.opendata.aws/synthea-coherent-data/（MITRE，CC BY 4.0）
引用：Walonoski et al. Electronics 2022;11(8):1199. DOI 10.3390/electronics11081199

## 解压到 D 盘（Leo 本机）
贝贝无法直接写你的 Windows D 盘，请下载 `coherent-data.zip` 后：
1. 把 zip 放到 D 盘根目录（或任意位置）。
2. 右键 → 全部解压缩，目标填 `D:\`，解压后得到 `D:\coherent-data\`。
3. 检查：`D:\coherent-data\dicom\` 应有 9 个 .dcm（每个约 33.6 MB），`fhir\` 有 9 个 .json。
4. 灌入本地 HAPI（可选）：先 `docker start hapi-fhir`，再在 PowerShell 运行
   `python D:\coherent-data\import_coherent.py`
   DICOM 本体不进 FHIR，只灌 Patient + ImagingStudy 索引。

## 模态查证（重要，纠正早期说法）
- 全量 zip 9,228,105,262 字节（约 9.2 GB）；unzipped 下 fhir/ 1280 个 Bundle、dicom/ 298 个 DICOM（每个约 33.6 MB）。
- `imaging_studies.csv` 共 6262 条影像检查记录，模态分布：CT 2141、US（超声）1678、DX 1255、CR 857、MR 331。
  即数据集**有超声等模态的 FHIR/CSV 记录**。
- 但 dicom/ 下 298 个像素文件对应的患者，在 CSV 中**全部有 MR 检查**；已下载的 9/9 DICOM 头
  Modality=OT、FHIR series modality=MR、256 帧 256×256，帧图目检为头颅 MR。
  结论：**DICOM 像素文件只有 MR 头颅**；US/CT/DX/CR 只有记录、没有像素文件。
  Demo 以 MR 实证 FHIR→DICOM 链路，超声场景仅 modality 不同。

## 本目录（子集，未全量下载）
- `fhir/`：9 名患者完整 FHIR Bundle（共约 4.6 MB）
- `dicom/`：9 个对应 DICOM（共约 289 MB，每个 256 帧 256×256 16-bit）
- `frames/<患者>/mr-frame-{096,128,160}.png`：DICOM 转 PNG（1%–99.5% 分位窗宽），Demo 内嵌 JPEG 版
- `imaging_studies.csv`：全集影像检查清单（模态统计来源）
- `coherent-fhir-subset.json`：精简 transaction Bundle（9 名 Patient + 12 条 ImagingStudy），供灌入 HAPI
- `coherent-meta.json`：9 名患者 Study/Series/SOP UID、模态统计与帧图数据
- `import_coherent.py`：灌入本地 HAPI 的脚本

## 9 名患者
Abe604 Frami345、Aleta47 Ortiz186、Bryce11 Bernhard322、Carter549 Feest103、
Florida645 Parisian75、Gary33 Hackett68、Kyle55 Rippin620、Lavina533 Strosin214、
Rodrigo242 Borrego496（均为合成个体，与 Demo 随访患者 Abby752 等不同，页面已标注勿混读）。
其中 Aleta47 另有 1 条 DX、Gary33 另有 2 条 DX 的 ImagingStudy 记录（无 DICOM 像素文件）。
