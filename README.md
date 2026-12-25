# FHIR Patient Follow-up Demo

基于 FHIR R4 的患者随访工作台 Demo：单文件 HTML 连接本地 HAPI FHIR，Synthea 合成数据。

## 功能
患者搜索/分页、防串号、血糖趋势与统计、待关注异常清单、检验明细、诊断报告详情（result→Observation）、用药、诊断上下文、医生随访要点、影像检查（Coherent 合成 MR）、新增血糖写入闭环、导出随访摘要。

## 运行
1. Docker 启动 HAPI FHIR R4（localhost:8080）
2. `python scripts/import_synthea.py` 导入 Synthea 合成数据
3. 浏览器打开 `demo/index.html`
4. 可选：`python coherent/import_coherent.py` 导入 Coherent 影像数据

## 数据说明
全部为合成数据（Synthea / Synthea Coherent，CC BY 4.0），非真实患者。本地实验环境，无认证，勿暴露公网、勿录入真实数据。
