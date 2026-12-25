# FHIR 的编码与传输实验报告（修订版）

##  作者

> 修订说明：本版保留原报告第 1–3 部分（HAPI FHIR 部署、Postman CRUD、Synthea 批量导入、Python 客户端联动查询）的实测内容；第 4 部分 UI Demo 按 Medplum 工作台范式重做，视觉风格参考 Dribbble 上的 Patient Health Dashboard（Curelo）设计稿（https://dribbble.com/shots/27533807-Patient-Health-Dashboard，仅借鉴排版与配色，未使用其图片素材）；第 5 部分岗位胜任力（面试技术题）为新增；Demo 另加「影像检查」区，把第 5 部分超声 Observation + DICOM 一体化方案做成可点演示，并接入 Synthea Coherent Data Set 最小子集（CC BY 4.0；该数据集影像为 MR 头颅、无超声 US，以真实合成 DICOM 帧实证同一链路）。文中标注「6. 验证对标补齐的六项：待关注清单人数与点击定位正确；趋势统计均值/极值/异常次数与明细手算一致且注明不能算 TIR；新增一条血糖（如 126 mg/dL、餐后2小时）后提示新 Observation id、明细首行与趋势末点更新；诊断上下文显示 Condition/Encounter；导出摘要复制/下载内容完整；权限边界卡可见。写入的是合成患者记录，验证后可在 Postman 中 DELETE 该 Observation 还原。

【待补截图】」处为需本人运行后截图验证的位置，未编造运行结果。

## 案例场景

以"糖尿病患者门诊复诊与随访数据管理"为场景：一名 2 型糖尿病患者因近期口渴、血糖波动到医院复查。医生登记患者基本信息后，开具血液葡萄糖（Glucose）检验项目并记录检查结果，同时制定降糖药物（二甲双胍，Metformin）的用药方案与用法说明。本实验基于开源 HAPI FHIR R4 服务器模拟该诊疗数据的标准化编码、RESTful 接口增删改查（CRUD）及 Synthea 合成病历批量导入，并编写 Python 客户端完成患者与检验结果的联动查询。

**分析该案例：** 依据 HL7 FHIR R4 标准，上述临床场景可拆解为以下核心资源（Resource），各资源通过 reference 引用字段建立关联：

1. **Patient（患者）**：存储患者的唯一资源 ID、姓名、性别、出生日期等人口学基本信息，是整个临床数据链路的索引主体。
2. **Observation（观察/检验结果）**：记录患者的血糖等体征与实验室检验结果，使用国际通用的 LOINC 编码（如血液葡萄糖 15074-8），数值与单位遵循 UCUM 规范（如 mmol/L），并通过 subject.reference 指向对应的 Patient/{id}。
3. **MedicationStatement（用药声明）**：记录患者正在使用或医生开具的药物信息、剂量及用法说明，采用 NLM RxNav 提供的 RxNorm 编码（system: http://www.nlm.nih.gov/research/umls/rxnorm）或 SNOMED CT 编码（如二甲双胍），并通过 subject.reference 关联至同一患者。
4. **Bundle（资源捆绑包，用于批量导入）**：在导入 Synthea 生成的开源脱敏合成病历时，单个患者文件以 type="transaction" 的 Bundle 封装多项关联资源，向服务器根路径 /fhir 发送一次 POST 请求即可原子性写入全部数据。

**实验要求说明：**

1. 跑 FHIR，配置开源 HAPI FHIR（Docker 一行起）→ 用 Postman 调通增删改查；
2. 灌测试数据：POST 传输虚拟患者 Observation 数据，或者找 Synthea 生成的合成病历（开源、脱敏），直接 bulk import；
3. 写个小客户端：用 Python requests 查 Patient 和 Observation；【3、4 为进阶实验】
4. 尝试开发带 UI 的 Demo（如 Medplum），或 Blaze 做大数据量压测；
5. 岗位胜任力（面试技术题）：请说明"FHIR 资源模型 + REST API + 和 HL7 v2 的区别"，搭建一个将超声检查报告 Observation 与异常影像 DICOM 一体化存储的方案。

---

## 1. 搭建 HAPI FHIR R4 服务端，并用 Postman 调通 CRUD

### 1.1 部署服务端

启动本地 Docker Desktop，在终端执行命令一键部署开源 HAPI FHIR R4 服务：

```bash
docker run -d --name hapi-fhir -p 8080:8080 hapiproject/hapi:latest
```

等待服务启动完成后，通过浏览器或 Postman 访问 http://localhost:8080/fhir/metadata，确认返回包含服务器能力描述的 JSON 格式 CapabilityStatement（状态码 200 OK）。容器已存在时改用 `docker start hapi-fhir` 启动，不要重复 `docker run`。

### 1.2 Postman 调通增删改查

1. **通用请求头配置**：在 Postman 中将 Authorization 设为 No Auth，在 Headers 中添加 `Content-Type: application/fhir+json; charset=UTF-8`。
2. **POST（新增）**：向 /Patient 发送 POST 请求（Body 选择 raw → JSON），创建糖尿病患者资源并记录响应中服务器分配的 id（返回状态码 201 Created）。
3. **POST（关联新增）**：参考 LOINC 编码（血糖 15074-8）及 NLM RxNav 的 RxNorm 编码，分别向 /Observation 和 /MedicationStatement 发送 POST 请求，并将两者的 subject.reference 字段设为 Patient/{患者 id}，建立资源关联。
4. **GET（查询）**：分别发送 GET /Patient、GET /Patient/{id} 与 GET /Observation?subject=Patient/{id}，核验患者列表、详情及关联检验结果是否正确返回。
5. **PUT（修改）**：向 /Observation/{obs_id} 发送 PUT 请求，Body 中保留顶层 "id" 字段并将血糖 valueQuantity.value 修改为新数值（如从 6.3 改为 7.1），确认返回 200 OK 且 meta.versionId 递增。
6. **DELETE（删除）**：向 /Observation/{obs_id} 发送 DELETE 请求（返回 200 OK 或 204 No Content），再次发送 GET 请求确认返回 410 Gone。

【待补截图：Postman CRUD 六步的请求与响应状态码】

## 2. 导入测试数据（批量灌入合成病历）

1. 从 Synthea 官方下载开源脱敏的 FHIR R4 合成病历数据集（100 Sample Synthetic Patient Records, FHIR R4），解压获取包含 type="transaction" 的患者 Bundle JSON 文件。
2. 编写 Python 导入脚本，遍历 JSON 文件并逐一通过 POST http://localhost:8080/fhir（服务器根路径）批量写入数据；或手动构造多条不同时间点的虚拟患者 Observation 记录进行 POST 导入。核心脚本如下（先导医院/医生基础信息，再导 10 个患者 Bundle）：

```python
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
# 1. 先导入医院、医生等基础信息（名字里含 hospitalInformation 或 practitionerInformation）
meta_files = [p for p in all_files if "Information" in os.path.basename(p)]
patient_files = [p for p in all_files if "Information" not in os.path.basename(p)][:10]
print(f"第 1 步：导入 {len(meta_files)} 个医院/医生基础文件...")
for p in meta_files:
    post_bundle(p)
print(f"\n第 2 步：导入 {len(patient_files)} 个患者 Bundle...")
ok = sum(post_bundle(p) for p in patient_files)
print(f"\n完成！成功导入 {ok}/{len(patient_files)} 个患者。")
```

3. 在 Postman 中发送 GET /Patient，检查返回的 total 字段是否随导入数量同步增加。

> 注：Synthea 为合成（模拟）数据，报告中涉及的患者均为脱敏合成患者，不含真实个人信息。

## 3. 编写 Python 客户端联动查询（进阶）

### 3.1 查询患者和检验结果

在 fhir_client.py 中使用 requests 连接 http://localhost:8080/fhir。先请求 GET /Patient 获取患者列表，再将每名患者的 id 拼成 Patient/{id}，作为查询 Observation 的 subject 参数。逐条核对返回的 subject.reference，防止将不同患者的检验结果混在一起。

### 3.2 筛选血糖记录并解析字段

按 LOINC 编码筛选血糖项目。本次数据中，2345-7（血清或血浆葡萄糖质量浓度）有 472 条，15074-8（血液葡萄糖物质的量浓度）有 0 条。因此保留原始单位 mg/dL，不直接套用案例中的 mmol/L。核心查询逻辑如下：

```python
for p in search("Patient"):
    ref = "Patient/" + p["id"]
    codes = "http://loinc.org|2345-7,http://loinc.org|15074-8"
    for obs in search("Observation", subject=ref, code=codes):
        q = obs.get("valueQuantity", {})
        print(ref, obs["code"].get("text"), q.get("value"), q.get("unit"),
              obs.get("effectiveDateTime"))
```

search() 每页请求 200 条，沿 Bundle.link 中 relation 为 next 的链接继续读取，直到没有下一页。患者 10708 有 243 条记录，若只读第一页就会漏掉。

### 3.3 运行结果与核对

执行 `python fhir_client.py`，终端显示各患者的姓名、记录数和最近两次检验结果，完整明细写入 glucose.csv。查询所有检验项目时可加 --all 参数。

**表 1 血清或血浆葡萄糖检验结果节选（LOINC 2345-7）**

| 患者 ID | 患者姓名 | 检查日期 | 结果（mg/dL） |
|---|---|---|---|
| 2133 | Abby752 Weber641 | 2026-10-25 | 85.79 |
| 2133 | Abby752 Weber641 | 2026-11-29 | 77.36 |
| 36025 | Marilee479 Friesen796 | 2025-11-12 | 79.19 |
| 36025 | Marilee479 Friesen796 | 2025-12-31 | 84.91 |

共查询到 472 条血糖记录，其余 6 人没有匹配记录。逐人汇总得到 10 名合成患者。患者 2133、10708、36025、37949 分别有 134、243、2、93 条记录，与服务器按编码直接统计的结果一致。

---

## 4. 开发带 UI 的 Demo（进阶，重做）

### 4.1 选型：Medplum 路线 vs Blaze 压测

实验要求给出两条路线，二选一完成即可。本次选择 **Medplum 风格 UI Demo**，理由如下：

| 维度 | Medplum 路线（UI Demo） | Blaze 路线（大数据量压测） |
|---|---|---|
| 定位 | 开源 FHIR 平台（服务端 + React 组件库 + 托管云），自带患者列表、资源浏览器等临床 UI 组件 | 开源 FHIR 服务器（Clojure 实现），主打高性能与大数据量查询 |
| 与本实验衔接 | 前 3 部分已在 HAPI 上调通 CRUD 与查询，UI 直接复用同一套 REST 接口，把"接口通"变成"人能用"，验证链条完整 | 需另起 Blaze 服务、灌入大批量数据再压测，与已导入的 HAPI 数据不互通，等于重做第 1、2 部分 |
| 交付物可验证性 | 界面可截图、可现场演示搜索/切换患者/看趋势，答辩直观 | 交付的是吞吐/延迟数字，依赖本机性能，结果可复现性差 |
| 成本 | 本地单文件 HTML 即可运行，零安装；正式项目可平滑迁移到 Medplum 官方组件库 | 需 Docker 拉镜像 + 压测工具（k6/JMeter）+ 大数据集，准备时间长 |
| 岗位相关性 | 医疗信息化岗位日常做的是"接口 + 界面"的交付，UI Demo 直接对应岗位胜任力 | 偏基础设施/性能工程，本科实验阶段性价比低 |

结论：选 Medplum 路线。需要说明的是，Medplum 官方方案是自带 FHIR 服务端的完整平台（medplum.com 提供云托管，也可 Docker 自部署，含 React 组件库 @medplum/react）。本实验已用 HAPI 作为服务端，为避免重复部署、保证与第 1–3 部分数据一致，本 Demo 采用 **Medplum 的界面设计范式**（左侧资源列表 + 右侧详情/趋势的工作台布局、卡片化指标、资源类型标注），前端直接调用本地 HAPI FHIR 的标准 REST 接口。这一做法同时验证了 FHIR 的核心卖点：**同一套 UI 代码不改接口即可对接任何符合 FHIR R4 的服务器**（HAPI、Medplum、Blaze 均可），只需改 base URL。

### 4.2 界面设计

Demo 为单文件 `demo/index.html`，双击即可在浏览器打开（需先启动 hapi-fhir 容器）。界面布局采用 Medplum 的工作台范式（左侧资源列表 + 右侧详情/趋势），视觉风格参考 Dribbble 设计稿 Patient Health Dashboard（Curelo，https://dribbble.com/shots/27533807-Patient-Health-Dashboard）：近白灰背景（#FAFAFA）、深青绿主色（#358B78）、深绿黑正文（#182A27）、浅蓝辅色（#B2D0F3），白色大圆角卡片（20px）配弱阴影，按钮与导航选中态为胶囊形（选中态浅薄荷绿底）。仅借鉴排版与配色方法，未搬运该设计稿的图片素材；原稿为患者端概览、无患者列表，本 Demo 保留左侧患者列表以适应随访工作台场景，并补齐临床所需的异常状态色与图表刻度。

- **顶部导航**：产品标识、胶囊导航（当前项浅薄荷绿高亮）、服务器连接状态指示（已连接/连接失败，失败时提示 `docker start hapi-fhir`）；
- **问候与操作区**：当前患者随访标题、数据源说明，右侧"刷新数据"（白底描边）与"查找患者"（深青绿主按钮）；
- **左侧患者面板**：胶囊形姓名搜索框 + 患者列表（头像圆标、姓名、ID、性别、出生日期，选中项浅薄荷绿底），点击切换患者；患者列表服务端分页（每页 10 人，显示总数与当前页）；
- **右侧指标卡**：当前患者、血糖记录条数（附最近 40 条小趋势图）、最近一次血糖（含测量日期）、诊断报告份数；每卡含浅色图标底座、指标名与大号数值；
- **血糖趋势图**：Canvas 折线图，青绿主线 + 浅蓝面积填充、淡横向网格，横轴为实际检查日期、纵轴为血糖浓度（带刻度与 mg/dL 单位标注），悬停显示日期与数值；单位保留原始 mg/dL，不与 mmol/L 混算；
- **患者详情表**：资源引用、姓名、性别、出生日期、地址、联系方式、婚姻状态；
- **检验明细表**：血糖记录前端分页（每页 15 条，显示总数与当前页，按测量时间倒序），mg/dL 下 >140 标红色"↑ 偏高"、<70 标橙色"↓ 偏低"、其余标"正常范围"（颜色与箭头文字同时给出，不只靠颜色区分；仅作界面提示，非临床诊断标准）；
- **诊断报告表**：DiagnosticReport 的名称、状态（胶囊标签）、日期与结论；服务端分页每页 10 份（患者 2133 共 795 份也不一次加载），点击行查看关联 Observation 明细与 presentedForm 正文；
- **影像检查区**（对应第 5 部分方案落地演示）：顶部导航「影像检查」，按患者查询 ImagingStudy 与超声 DiagnosticReport/Observation；无超声数据时展示已接入的 Synthea Coherent Data Set 子集（MITRE，CC BY 4.0，https://registry.opendata.aws/synthea-coherent-data/）：全量约 9.2 GB，下载 9 名患者 FHIR Bundle（共约 4.6 MB）与对应 DICOM（9 个、共约 289 MB，每个 256 帧 256×256），每人转 3 帧图嵌入页面、左侧列表可切换患者。模态查证：全集 imaging_studies.csv 共 6262 条记录（CT 2141、US 1678、DX 1255、CR 857、MR 331），即超声等模态有 FHIR/CSV 记录；但 dicom/ 下 298 个像素文件对应患者全部有 MR 检查，已下载 9/9 DICOM 为头颅 MR（DICOM 头 Modality=OT、FHIR series modality=MR），即像素文件只有 MR。故以真实合成 MR 帧实证 ImagingStudy→Series/SOP UID→DICOMweb WADO-RS 链路，超声场景仅 modality 换成 US、引用关系不变；页面标注 Coherent 患者与随访患者为不同合成个体。子集打包为 coherent-data.zip（解压到 D:\coherent-data），灌入 HAPI 的脚本 import_coherent.py 在包内；同样受防串号校验；
- **用药表**：MedicationStatement 与 MedicationRequest 合并按日期倒序，前端分页每页 15 条；
- **待关注异常清单**：右侧顶部汇总卡，自动筛查左侧当前页每位患者最近 5 条血糖（mg/dL 下 >140 标「↑ 偏高」、<70 标「↓ 偏低」，低血糖优先排序），显示待关注人数，点击条目定位到该患者；阈值仅为界面提示，非临床诊断标准，筛查范围在卡片上注明；
- **趋势统计口径**：趋势图下方给出按单位分组的均值、最高/最低、异常次数与最近两次变化，并注明实验室离散血糖≠CGM 连续监测、不能算 TIR（达标时间占比）与 AGP，不同单位不混算；
- **医生随访要点（决策链视图）**：趋势图下方按基层医生决策链组织——① 主要诊断与病程（active disorder 去重，病程按同名诊断最早起始时间至数据截至日估算）；② 血糖分布环形图（正常/偏高/偏低记录占比，保留此图因其直接改变随访重点，如患者 2133 偏低占 12.7%、偏高为 0，提示风险在低血糖而非高血糖）与近期变化（最近一次与总体均值、近期 5 次均值、近 12 个月急诊/住院次数与此前对比）；③ 社会因素风险提示（社会因素/状态记录占比高首先是 Synthea 每次就诊重复生成 finding/situation 的记录密度，不等于社会风险高；只列当前 active 去重条目并按环境安全/压力心理/就业经济/居住食物交通/复查提醒分类，给出对慢病管理的影响提示）；④ 在用药物清单（active 按药名去重一屏列出，已完成疗程不列）；⑤ 本次随访待关注合并提示（低血糖/偏高、近期均值明显变化、急诊频次、社会风险条目、多重用药、共病，每条附「下一步确认」事项，标注界面提示、非诊疗指令）。就诊类型构成与用药状态构成饼图因不改变临床决策已删除，急诊信息降级为近期变化中的次数趋势、用药信息改为 active 清单；
- **新增血糖记录（写入闭环）**：表单填数值、单位（mg/dL 对应 LOINC 2345-7，mmol/L 对应 15074-8）、测量时间与餐时，POST /Observation 写入当前患者（餐时写入 note），成功显示新资源 id 并自动刷新趋势/明细/统计，失败保留输入并提示原因；页面标注合成数据环境、不要录入真实患者数据，证明 CRUD 不只停留在 Postman；
- **诊断上下文**：Condition 诊断与 Encounter 就诊各显示最近 10 条（名称、状态、起始/就诊时间，总数注明），字段缺失明确标注「未填写」，同样受防串号校验；
- **导出随访摘要**：一键复制或下载当前患者 Markdown 摘要（基本信息、血糖统计口径、最近 10 条血糖、主要诊断与病程、社会因素 active 条目、在用药物、本次随访待关注、报告份数，标注合成数据来源），剪贴板不可用时自动选中预览文本；
- **权限边界说明**：页面底部明示当前 Demo 无鉴权、仅限本地实验与合成数据、不能上公网；生产需 SMART on FHIR（OAuth2/OIDC + 启动上下文）最小权限 scope（只读 patient/Patient.rs、patient/Observation.rs 等，写入 patient/Observation.crus）并补 HTTPS、会话超时与 AuditEvent 审计。
- **防串号与缺失提示**：切换患者时立即清空旧数据并显示带姓名+ID 的加载状态，标题始终显示当前患者姓名与 Patient/{id}；每次切换递增请求序号，旧请求结果回来时序号或患者 ID 不匹配直接丢弃不渲染，并按 subject.reference 核对资源归属。conclusion、单位、测量时间、参考范围等字段缺失时明确标注「未填写结论/单位未填写/测量时间未填写/无参考范围」，不用空白或「—」糊弄；数值始终显示服务器原始单位不混算，时间统一为 YYYY-MM-DD HH:mm 格式。

### 4.3 功能与接口映射

| 界面功能 | FHIR 接口 |
|---|---|
| 患者列表/搜索 | GET /Patient?name={姓名}&_count=10&_total=accurate，服务端分页，沿 Bundle.link[next] 翻页（页 URL 栈支持上一页），显示总数与当前页 |
| 血糖趋势与明细 | GET /Observation?subject=Patient/{id}&code=http://loinc.org\|2345-7,http://loinc.org\|15074-8，沿 link[next] 取全量画趋势，明细表前端分页每页 15 条 |
| 诊断报告 | GET /DiagnosticReport?subject=Patient/{id}&_count=10&_sort=-date&_total=accurate，服务端分页，795 份不一次加载；点行后按 result 引用逐项 GET /Observation/{id} |
| 超声影像 | GET /ImagingStudy?subject=Patient/{id} + GET /DiagnosticReport?subject=Patient/{id}&_count=50&_sort=-date（前端按超声关键词过滤）+ GET /Observation?subject=Patient/{id}&category=imaging；无超声数据时展示 Coherent MR 子集真实帧（CC BY 4.0）并标注无 US 模态，链路展示 WADO-RS URL |
| 用药 | GET /MedicationStatement?subject=Patient/{id} 与 /MedicationRequest?subject=Patient/{id}，合并倒序后前端分页每页 15 条 |
| 待关注异常清单 | 对当前页每位患者 GET /Observation?subject=Patient/{id}&code=LOINC 血糖&_count=5&_sort=-date，前端按界面阈值筛查排序，点击定位患者 |
| 新增血糖（写入） | POST /Observation（LOINC 2345-7 或 15074-8、UCUM 单位、subject 指向当前患者、餐时入 note），成功后重新查询刷新 |
| 诊断上下文 | GET /Condition?subject=Patient/{id} 与 /Encounter?subject=Patient/{id}，各显示最近 10 条 |
| 导出摘要 | 前端由已加载资源生成 Markdown，复制到剪贴板或下载 .md，不新增接口 |
| 权限边界 | 当前无鉴权（本地实验）；生产设计为 SMART on FHIR scope + AuditEvent，页面明示未接入 |
| 防串号 | 请求序号校验 + 患者 ID 校验 + subject.reference 归属核对，旧结果丢弃；加载中明确显示当前患者姓名与 ID |
| 连接状态 | 上述任一请求成功即判定已连接；失败显示启动提示 |

前端用原生 fetch 调用接口，所有动态文本经转义后渲染；服务器地址默认 http://localhost:8080/fhir，可通过 localStorage 的 fhirBase 覆盖（换服务器只改一处）。

### 4.4 运行与验证

运行步骤：

1. 启动服务端：`docker start hapi-fhir`（首次部署用第 1 部分的 docker run 命令）；
2. 浏览器访问 http://localhost:8080/fhir/metadata 确认返回 CapabilityStatement；
3. 双击打开 `demo/index.html`，顶部显示"已连接"后，左侧应列出已导入的合成患者；
4. 搜索/点击患者，核对指标卡、趋势图点数、明细表与第 3 部分 Python 客户端结果一致（预期核对点：患者 2133 共 134 条、最近两次 85.79 与 77.36 mg/dL；患者 10708 共 243 条；患者 36025 共 2 条；无血糖记录的患者显示"暂无血糖记录"且曲线与明细清空，不把缺失当零值）；
5. 验证分页与防串号：患者列表/诊断报告翻到下一页再返回，页码与总数显示正确（报告共 795 份、每页 10 份）；快速连续切换两名患者，最终界面只显示最后一名患者的姓名、ID 与数据，不出现上一名患者的数据残留；缺失字段显示「未填写/无参考范围」等明确标注。

6. 验证医生随访要点：主要诊断带病程年数、血糖环形图占比与明细手算一致、社会因素区只列 active 条目并注明占比为记录密度、在用药只列 active、待关注合并提示含下一步确认事项；快速切换患者时五区同步更新不串号。

7. 验证影像检查区：点顶部导航「影像检查」，应显示「Coherent 真实合成影像」标注与 9 名患者头颅 MR 列表，点任意患者切换、96/128/160 帧可切换，下方链路显示该患者 Study/Series/SOP UID 与 WADO-RS URL；可选解压 coherent-data.zip 到 D:\coherent-data 后运行 import_coherent.py 把 9 名 Patient+ImagingStudy 灌入本地 HAPI，再 GET /ImagingStudy 验证。

【待补截图（Curelo 风格最终版 demo/index.html）：① 工作台全貌（患者 Abby752，ID 2133：134 条、最近一次 77.36 mg/dL、诊断报告 795 份，含顶部导航/指标卡/趋势图）② 搜索患者（如搜 Abby，左侧列表过滤）③ 无血糖记录患者空状态（趋势图与明细显示"暂无血糖记录"）④ 医生随访要点区（主要诊断病程/血糖分布/社会因素/在用药/待关注）⑤ 连接失败提示（可选，停容器后刷新）⑥ 影像检查区（Coherent MR 真实帧、来源标注、链路四步）】

> 截图说明：界面视觉风格参考 Dribbble 设计稿 Patient Health Dashboard（Curelo，https://dribbble.com/shots/27533807-Patient-Health-Dashboard），报告中注明风格来源即可；截图须为本机实际运行画面（数据为 Synthea 合成数据），不要使用设计稿原图充当运行结果。

> 说明：以上核对点来自第 3 部分已实测的服务器数据；UI 本身的截图与点数核对需本人运行后补入，本报告不预填未验证的界面结果。

### 4.5 与原 dashboard.html 的区别

原版为 Python 生成的静态快照页（数据更新需重跑脚本），且只有血糖单视图。重做版为实时调用 FHIR 接口的工作台：数据随服务器实时变化，新增患者搜索、详情、诊断报告与连接状态，布局采用 Medplum 工作台范式、视觉参考 Curelo 设计稿的青绿配色与大圆角卡片分区（见 4.2），可直接演示"接口—界面"完整链路。另按竞品对标（Medplum、Blaze、国内慢病随访产品等，见《竞品对标与不足.md》）补齐必须补的六项：写入闭环、待关注异常清单、趋势统计口径、诊断上下文、权限边界说明与导出摘要，从只读数据查看器升级为随访工作台。数据构成区进一步按医生决策链（什么病→控制如何→风险在哪→下一步做什么）改造为「医生随访要点」：保留能改变随访重点的血糖分布环形图，删除不改变决策的就诊类型与用药状态构成饼图，新增主要诊断病程、社会因素 active 风险提示（占比高为重复记录密度、不等于风险高）、近期变化、在用药清单与待关注合并提示。

---

## 5. 岗位胜任力（面试技术题）

### 5.1 FHIR 资源模型

FHIR（Fast Healthcare Interoperability Resources）由 HL7 组织制定，核心思想是把医疗数据拆成一组标准化"资源"（Resource），每个资源是一个有明确字段定义的数据对象，用 JSON 或 XML 表示。常用资源包括 Patient（患者）、Observation（观察/检验）、Condition（诊断）、MedicationRequest（用药医嘱）、Encounter（就诊）、DiagnosticReport（诊断报告）、ImagingStudy（影像检查）等，R4 版共 140 余种。

资源模型四个关键概念：

1. **Resource（资源）**：最小数据单元，有 resourceType、id、meta（版本、更新时间）等公共字段，其余字段按资源类型定义。例如 Observation 含 code（测了什么，用 LOINC 编码）、valueQuantity（测得多少，含 UCUM 单位）、effectiveDateTime（何时测）、subject（属于谁）。
2. **Reference（引用）**：资源之间不嵌套复制，而是用引用关联，如 Observation.subject.reference = "Patient/2133"。这样患者信息只存一份，检验、用药、报告都指向它，更新一处、全链路生效，也避免数据不一致。
3. **Profile（配置/约束）**：在基础资源上加约束形成"方言"，如 US Core（美国核心数据集）规定 Patient 必须有姓名、性别等字段；中国的互联互通测评、院内接口规范本质都是 Profile。StructureDefinition 资源用来描述 Profile 本身。
4. **Bundle（捆绑包）**：一组资源的容器，type 决定用途：searchset（查询结果）、transaction（多资源原子写入，要么全成要么全败）、batch（批量但不要求原子）、collection（简单打包）、document（临床文档）。本实验 Synthea 导入用的就是 transaction Bundle。

编码体系是资源模型的另一半：字段值尽量用标准术语编码而非自由文本——检验项目用 LOINC、诊断用 ICD-10/SNOMED CT、药品用 RxNorm（国内常用医保药品编码）、单位用 UCUM。编码带 system（编码体系 URI）+ code（代码）+ display（显示名），机器可读、跨系统不歧义。

### 5.2 FHIR REST API

FHIR 的接口是标准 RESTful API，资源即 URL：

| 操作 | 方法与路径 | 说明 |
|---|---|---|
| 读单个 | GET /Patient/{id} | 返回该资源；已删除返回 410 Gone |
| 查询 | GET /Patient?name=Abby&birthdate=ge1980-01-01 | 条件以查询参数表达，结果为 searchset Bundle，支持分页（_count + link[next]）、排序（_sort）、包含关联资源（_include） |
| 新建 | POST /Patient | 服务器分配 id，返回 201 Created |
| 更新 | PUT /Patient/{id} | 全量替换，meta.versionId 递增；PATCH 做局部更新 |
| 删除 | DELETE /Patient/{id} | 返回 200/204，之后 GET 返回 410 |
| 事务 | POST /（服务器根路径）+ transaction Bundle | 多资源原子写入 |
| 能力声明 | GET /metadata | 返回 CapabilityStatement，声明服务器支持哪些资源、查询参数与操作 |
| 自定义操作 | POST /Patient/{id}/$everything 等 | 以 $ 开头的 Operation，如 $everything 拉患者全部数据、$validate 校验资源 |

要点：① 统一用 HTTP 状态码表达结果，错误返回 OperationOutcome 资源说明原因；② 查询参数分通用（_id、_lastUpdated）、资源专属（name、code、subject）和链式查询（Observation?subject:Patient.name=Abby）；③ 安全层通常用 SMART on FHIR（基于 OAuth 2.0）做授权，应用启动时读 CapabilityStatement 发现接口能力——本实验本地无鉴权（No Auth），生产环境必须启用。

### 5.3 与 HL7 v2 的区别

HL7 v2 是 1980 年代起的医疗消息标准，至今仍是医院内部系统（HIS、LIS、PACS）之间最常见的接口方式；FHIR 是 HL7 的下一代标准。两者不是简单的"新旧替代"，而是定位不同：

| 维度 | HL7 v2 | FHIR |
|---|---|---|
| 数据模型 | **消息**（Message）：一次事件一条消息，如 ADT^A01（入院登记）、ORM（医嘱）、ORU^R01（检验报告），字段靠位置分隔（MSH、PID、OBR、OBX 段） | **资源**（Resource）：Patient、Observation 等标准化对象，字段有名字、自描述 |
| 编码格式 | 竖线分隔的文本（ER7），如 PID\|1\|\|12345^^^MRN\|\|张三 | JSON / XML，现代开发者熟悉，可读性好 |
| 传输方式 | 多为 MLLP 长连接点对点推送，或文件交换；无状态查询能力弱 | HTTP REST，天然支持查询、分页、移动端与云端接入 |
| 互操作方式 | 标准只定框架，字段用法各医院自定义（Z 段），对接靠逐家谈接口文档 | 资源与查询参数标准化 + Profile 约束，同一套代码可对接多家服务器（本实验 UI 换 base URL 即可） |
| 适用场景 | 院内系统间实时事件通知（入院、医嘱、报告回传），存量系统多、短期不会消失 | 跨机构数据共享、患者 App、互联网医疗、区域平台、AI 数据底座 |
| 学习与工具 | 需专用解析库与消息引擎（如 Mirth Connect） | 通用 HTTP 工具（Postman、requests）即可调试，本实验全程如此 |

一句话总结：**v2 是"事件驱动的消息管道"，FHIR 是"资源驱动的数据 API"**。实际项目中常见组合是：院内 v2 消息经集成引擎（如 Mirth、HAPI 的 v2 转 FHIR 通道）转换落库为 FHIR 资源，再由 FHIR API 对外提供查询与共享——既保住存量系统，又获得现代互操作能力。

### 5.4 超声检查报告 Observation 与异常影像 DICOM 一体化存储方案

**需求拆解**：超声检查产生两类数据——结构化测量与结论（病灶大小、血流参数、报告文本）和影像本身（DICOM 图像/动态回放）。要求：报告与影像一体化存储、能互相跳转、异常影像被标记并可快速调阅、权限与审计可控。

**总体原则**：**FHIR 管"索引与语义"，DICOM/PACS 管"像素"**。DICOM 文件体积大（单次超声数十至数百 MB）、有专属标准（DICOMweb），不塞进 FHIR 资源里存 Base64；FHIR 侧存元数据、测量值、结论和指向影像的链接，影像本体存 PACS/对象存储，通过 DICOMweb 接口调阅。

**架构（文字图）**：

```
超声设备 ──DICOM C-STORE──▶ PACS / DICOMweb 服务（影像本体：对象存储+索引）
    │                              ▲ QIDO-RS 查询 / WADO-RS 调阅 / STOW-RS 上传
    └──检查事件(HL7 v2 ORM/ORU 或设备接口)──▶ 集成引擎 ──▶ FHIR 服务器
                                                              │ Patient / Encounter
                                                              │ ServiceRequest（申请单）
                                                              │ ImagingStudy（影像检查索引）
                                                              │ Observation（测量值/异常标记）
                                                              │ DiagnosticReport（超声报告）
                                                              │ DocumentReference（报告PDF）
                                                              │ Endpoint（DICOMweb 服务地址）
医生工作站 / 患者App ──FHIR REST 查询报告──▶ 点开影像 ──WADO-RS──▶ 内嵌 DICOM 阅片器
```

**资源映射**：

| 数据 | FHIR 资源 | 关键字段 |
|---|---|---|
| 患者/就诊 | Patient / Encounter | subject、encounter 引用贯穿全链 |
| 检查申请 | ServiceRequest | code=超声项目编码，reasonCode=临床指征 |
| 影像检查索引 | ImagingStudy | identifier=DICOM StudyInstanceUID，series/instance 层级对应 DICOM Series/SOP Instance，endpoint 指向 DICOMweb 服务，started=检查时间，modality=US |
| 测量值 | Observation（组） | code=LOINC（如病灶最大径、血流速度），valueQuantity 带 UCUM 单位，derivedFrom 引用 ImagingStudy；hasMember 组织一组测量 |
| 异常标记 | Observation（单独一条） | code=异常发现编码（SNOMED CT），valueCodeableConcept=异常类型，interpretation=H/A（异常），note=描述，focus/derivedFrom 指向对应 ImagingStudy 甚至具体 series |
| 超声报告 | DiagnosticReport | code=超声报告，result[] 引用全部测量与异常 Observation，conclusion=结论，imagingStudy[] 引用影像，presentedForm=报告 PDF |
| 报告文件 | DocumentReference | 报告 PDF/图文报告的存储链接与哈希 |
| 影像服务地址 | Endpoint | DICOMweb base URL（WADO-RS/QIDO-RS/STOW-RS 入口） |
| 关键帧图片（可选） | Media | 异常关键帧的缩略图/截图引用，便于报告页快速预览（原图仍以 DICOM 为准） |

**一体化与回链机制**：

1. 检查完成时，设备把 DICOM 推到 PACS（C-STORE），集成引擎收到检查完成事件后，在 FHIR 侧创建 ImagingStudy，identifier 写入 StudyInstanceUID——这是报告与影像之间的"主键"；
2. 医生在报告系统录入测量与结论，生成 Observation 组 + DiagnosticReport，result 与 imagingStudy 双向引用；
3. 发现异常时额外生成异常 Observation，interpretation 标记异常，并记录异常所在的 SeriesInstanceUID/SOPInstanceUID（写入 derivedFrom 的引用或 extension），实现"点异常条目 → 直接打开对应影像帧"；
4. 前端查报告走 FHIR REST（GET /DiagnosticReport?subject=Patient/{id}），点开影像时用 ImagingStudy 的 UID 拼 WADO-RS 请求调阅，内嵌阅片器（如 OHIF Viewer）渲染；反向从 PACS 侧查 QIDO-RS 也能凭 UID 回到 FHIR 报告。

**DICOMweb 三件套**：QIDO-RS（按患者/日期/UID 查询影像）、WADO-RS（调阅影像/帧/缩略图）、STOW-RS（上传影像）。三者都是 HTTP REST，与 FHIR API 风格一致，前端可统一用 fetch 调用；老 PACS 只支持 C-STORE/C-FIND 时，由 DICOMweb 网关（如 dcm4chee、Orthanc 的 DICOMweb 插件）做协议转换。

**权限、审计与合规**：

- 授权：SMART on FHIR / OAuth 2.0，医生、患者、第三方应用分角色授权；影像调阅链接用短期签名 URL，防链接外泄；
- 审计：FHIR AuditEvent 记录谁在何时看了哪份报告/影像；DICOM 侧开启访问日志；
- 脱敏与最小必要：对外共享/科研导出时去除 DICOM 头中的姓名、ID 等标识（DICOM PS3.15 去标识化配置），FHIR 侧同步匿名化；
- 数据分级：异常影像与报告属敏感健康数据，传输全程 HTTPS，存储加密，备份与容灾按医疗数据规范执行。

**落地步骤**：① PACS 侧开通 DICOMweb（或部署 Orthanc/dcm4chee 网关）；② 集成引擎建 v2/设备事件 → FHIR 资源的转换通道，先通 ImagingStudy + DiagnosticReport；③ 报告系统改造：测量值结构化为 Observation、异常标记规范化；④ 前端工作台整合报告列表 + OHIF 阅片；⑤ 权限审计与脱敏上线；⑥ 用历史数据回填 UID 索引，验证回链完整率。

**与 Demo 的对应演示**：第 4 部分工作台的「影像检查」区即本方案的界面落地，并已接入 Synthea Coherent Data Set（CC BY 4.0）9 名患者子集的真实合成 DICOM 帧。须如实说明：Coherent 全集记录含 US/CT/DX/CR/MR 多模态，但 DICOM 像素文件只有 MR 头颅（US 等仅有 FHIR/CSV 记录），Demo 以 MR 实证 ImagingStudy→DICOM 帧→WADO-RS 链路，超声落地时仅 modality 与测量 Observation 不同；生产环境帧图由内嵌 DICOM 阅片器（如 OHIF）经 WADO-RS 调阅 PACS 原图，FHIR 侧资源与引用关系不变。

**风险与对策**：UID 不一致导致报告找不到影像（对策：以 StudyInstanceUID 为唯一主键，入库时校验、定期对账）；影像量大导致调阅慢（对策：WADO-RS 分帧加载、关键帧预生成缩略图、CDN/缓存）；设备厂商私有标签（对策：异常标记只依赖标准字段，私有信息存 extension 并文档化）；标准版本差异（FHIR R4/R5、DICOMweb 实现差异，上线前做互操作测试）。

### 5.5 面试口述版（约 3 分钟）

"FHIR 是 HL7 的下一代互操作标准，核心是把医疗数据拆成标准化资源，比如 Patient、Observation、DiagnosticReport，资源之间用 Reference 引用关联，字段值用 LOINC、SNOMED 这类标准编码，约束靠 Profile，批量和查询结果用 Bundle 封装。接口是标准 REST API，GET 查询、POST 新建、PUT 更新、DELETE 删除，GET /metadata 能拿到服务器的能力声明，授权走 SMART on FHIR。

它和 HL7 v2 的区别是：v2 是事件驱动的消息管道，一次入院、一次报告就是一条竖线分隔的消息，院内系统之间点对点推送，字段用法各家自定义；FHIR 是资源驱动的数据 API，JSON 格式、HTTP 查询，同一套代码能对接不同厂商的服务器。实际项目里两者常配合：院内 v2 消息经集成引擎转成 FHIR 资源落库，再用 FHIR API 对外共享。

以超声报告和异常影像一体化为例，我的方案是 FHIR 管索引和语义、PACS 管像素：影像本体存 PACS，通过 DICOMweb 的 QIDO-RS 查询、WADO-RS 调阅；FHIR 侧用 ImagingStudy 存 StudyInstanceUID 做主键，测量值和异常标记做成 Observation，报告是 DiagnosticReport，result 引用测量、imagingStudy 引用影像，异常条目记录所在的 Series 和帧 UID，实现点异常直接打开对应影像。权限用 SMART on FHIR 加短期签名链接，全程 AuditEvent 审计。这样报告和影像既一体化调阅，又不把大体积 DICOM 塞进 FHIR，保证性能和标准合规。"

---

## 6. 实验总结

本实验完成了一条完整的 FHIR 数据链路：Docker 部署 HAPI FHIR R4 → Postman 调通 CRUD → Synthea 合成病历 transaction Bundle 批量导入 → Python 客户端按 LOINC 编码联动查询并核对 472 条血糖记录 → Medplum 风格 UI 工作台实时对接同一接口。过程中验证了三个关键认识：① 资源 + 引用的模型让患者、检验、用药、报告天然成链；② REST 查询必须处理分页与编码/单位细节（如 2345-7 与 15074-8、mg/dL 与 mmol/L 不可混算）；③ 同一套前端代码换 base URL 即可对接不同 FHIR 服务器，这是 FHIR 互操作价值的直接体现。第 5 部分进一步把实验经验上升为岗位能力：能讲清资源模型与 REST API、能对比 HL7 v2、能设计报告与 DICOM 影像一体化的落地方案。
