# 第四步 · 工程 MVP 细化方案 v1.0

编制：2026-12-16 ｜ 执行窗口：12/17（预备）–12/22（演示）｜ 目标：**上传 DOCX 借款合同 → 选「通用 + 借款」要点包 → 出分级风险清单 → 导出意见书 + 批注 DOCX**
对应五步计划的第 4 步（DOCX 读取 / DOCX 批注输出 / 长文本合同级分批 / 行内模型适配层 / 界面接入），本文件把它拆到**文件、接口、验收、负责人、日期**一级。

---

## 0. 起点（现有能力）与差距

| 环节 | 现有实现 | 差距（本步要做的） |
|---|---|---|
| 文件读取 | `core/loader.py::load_document`（PyMuPDF 字层 + RapidOCR 扫描件），产物 `Document(lines[Line])`，`Line` 以页 `pno` + 词框 `bbox` 定位 | 只认 PDF/图片；**DOCX 无入口**，锚点模型只有页 + bbox |
| 条款切分 | `core/clause.py::parse_clauses`：`第X条` 与 `一、/（一）/1.1` 两套编号器，`Clause(pno, label, text, title, bbox)` | 依赖 `Line.pno/bbox`；DOCX 没有"页"，需换成段落/字符偏移锚点 |
| 判定 | `core/engine.py::run_audit(doc, clauses, cps, llm, use_llm)`：6 种方法，`Finding` 带 `anchor_kind`、`evidence` | 判定逻辑与文件格式弱相关（读 `ctx.full/clauses`），**基本可复用**；锚点字段需兼容 |
| 批注输出 | `core/annotate.py::annotate_bytes`：批注版 PDF（摘要置顶 + 框选 + 便签） | 只支持 PDF；**DOCX 无批注输出** |
| 模型 | `core/llm.py::LLMClient`：单端点（OpenAI 兼容 `/chat/completions`）、DeepSeek 默认、`judge/find_anchor/recheck/compare_claims` | 单模型、无重试/无缓存/无路由、默认云端点；**无降级包装** |
| 长文本 | `_retrieve_clauses` 取相关条款 + 长条款窗口节选；逐要点 1 次判定 + 复核 | 无合同级分批；每要点都送全文上下文会超上下文/变慢 |
| 界面 | `app.py`：多文件上传（pdf/图片）、要点包多选、批量循环、进度条、结果页、导出 Markdown 意见书 + CSV 台账 + 批注 PDF | 不收 docx、不导出批注 DOCX；无"导出意见书 DOCX"；无超时/降级状态展示 |

> 结论：**不动判定内核**，新增两个适配层（读入 `loader_docx`、输出 `annotate_docx`）和一个锚点抽象；其余是包装。

---

## 1. 目标（Definition of Done）

12/22 晚必须能当面演示并留证据：
1. 上传一份 ≥20 页的 **DOCX 借款合同**（真实/公开模板），勾选「银行合同通用 + 借款合同」两个包，点击开始审查；
2. 页面出现**分级风险清单**（红线/高/中/提示），每条含要点编号、结论、原文摘录、依据、建议；未命中的显示"通过/不适用"统计；
3. 一键导出三件套：**意见书（DOCX，含摘要表 + 逐条意见）**、**台账（CSV）**、**批注版 DOCX（Word 侧边栏批注，锚定到被命中的条款句子）**；
4. 打开批注 DOCX 能看到 ≥ 命中数 的批注（每命中条 1 条），批注文字含等级/结论/依据/建议；
5. 关闭模型（离线）仍能出规则类结论；模型不可用时不崩溃，语义类转"需人工确认"；
6. `python tools/selftest.py --no-ocr` 全绿（新增用例 7–12，见 §5）。

**明确不做**（本步边界）：doc/xls 旧格式、加密文档、纯图片 DOCX（当扫描件不支持，提示改用 PDF）、修订痕迹的精确合并、回写行内系统（二阶段）、批量目录并发。

---

## 2. 关键设计（先定接口，再分工）

### 2.1 统一锚点 `Anchor`

PDF 的 bbox 与 DOCX 的段落偏移是两种东西，但上层（报告/界面/评测）只需要"**能回到原文某一段的某句话**"。新增 `core/anchor.py`：

```python
@dataclass
class Anchor:
    kind: str                 # "pdf" | "docx"
    page: Optional[int] = None          # pdf 用
    bbox: Optional[tuple] = None        # pdf 用 (x0,y0,x1,y1)
    para_idx: Optional[int] = None      # docx 用：body 顺序中的段落序号（含表格内段落请在块序号里编码，见 2.2）
    char_start: Optional[int] = None    # docx：段落内字符偏移（含）
    char_end: Optional[int] = None
    clause_label: Optional[str] = None  # "第十五条"
```

- `Line` 增加 `char_start/char_end`（PDF 侧可为空）；`Clause` 增加 `anchors: List[Anchor]`（默认由 `(pno,bbox)` 生成 1 个 pdf Anchor，旧代码字段 `pno/bbox` 保留，标注代码不改也可跑）；
- `Finding.evidence` 兼容：新增 `para_idx/char_start/char_end/clause_label`，`bbox` 允许为 None；**凡 `bbox is None and para_idx is None` 的 Finding 视为未锚定**，摘要里计入 `anchored_missing`（现有统计字段直接复用）。

### 2.2 DOCX 文档模型与块地址

`python-docx 1.2.0` 已装、自带批注 API（已实测：`Document().add_comment(runs, text=..., author=..., initials=...)` 写出 `word/comments.xml`，可回读）。读取时按 `document.element.body` 子元素顺序遍历，保证**段落与表格的顺序与 Word 里一致**：

- 普通段落：`para_idx` 自增；文本 = `p.text`；记录 style 名（`Heading 1`…）、是否加粗/底纹（取首个非空 run 的 `bold`、run 的 `w:shd`）、是否编号列表（`p._p.pPr.numPr`）；
- 表格：`Table(idx, row, col, para_idx)` → 以"虚拟段落"入索引，块地址记 `tbl:idx:r:c`，**char 偏移仍按段内**；
- 文本框/页眉页脚暂不入（大纲层面说明、不进条款）。
- 每个段落生成 `Line(text=..., pno=块序号, char_start=0, char_end=len, bold=..., style=...)`，这样 `parse_clauses` 的编号器（`第X条`、`一、/（一）/1.1`）**原样复用**，只需 `Clause` 内把 `Line` 串成文本并记录每行的 char 偏移区间，锚点=条款句所在段落的 `(para_idx, start, end)`。

### 2.3 输出模板（批注与意见书）

- 批注文字（每命中条）固定四行，单条 ≤ ~260 字：
  ```
  【高风险·BLOAN-001】借款合同是否具备法定必备要素
  结论：疑似缺失——未见"借款种类/币种/用途/数额/利率/期限/还款方式"中"币种"。
  依据：《民法典》第668条（CIVIL-668）
  建议：在第三条补充币种（人民币）并明确还款方式。
  ```
  其中 `source(人工|提炼)`、`reviewed_by` 不写入批注（放进台账列）。
- 批注锚点：把 `char_start..char_end` 映射为对应段落里的 `Run` 片段——若边界落在 run 中间，对 run 做 `runs` 拆分（clone run 保留 rPr）后再 `add_comment`；段落级命中就锚整段。
- 意见书 DOCX：标题 + 元信息表（合同名、要点包及版本、模型开关、日期）+ 统计（红线/高/中/提示/需人工确认/不适用）+ 风险清单表（等级/要点/条款号/原文摘录/结论与理由/依据/修改建议）+ 说明与免责 + 附录（要点覆盖率、未锚定项）。

### 2.4 长文本合同级分批（T3）

现状：每个要点独立评估，`_retrieve_clauses` 只给该要点挑相关条款。合同页数一多，逐要点反复扫全文会慢，且 LLM 上下文爆。
做法（在 `core/engine.py` 外层加 `core/batch.py`，不改单要点语义）：

1. **建索引（一次）**：条款号 + 标题 + 首句 + 关键词集合（jieba 可不用：2–4 字 n-gram 去停用词）；`clause_len` 与 token 估算（中文 `len/1.6`）。
2. **路由**：每个要点用其 title + params 里的 keywords/phrases 走词面召回（n-gram 重叠 + `clause_label` 同义词），取 Top-K（默认 8）条款；**再并上"上下文邻居"**（前后各 1 条）。
3. **分批**：按 token 预算（默认 6k/批）把"要点 × 候选条款"打成批；同一条款被多要点引用只送一次（批内去重），跨批共享缓存。
4. **合并**：`Finding` 以 checkpoint id 为键合并（同要点多条只保留最高等级 + 原文摘录列表），并去重相同条款的重复判定。
5. **不适用/通过**的判定仍由单要点逻辑产出——**规则类**要点不经过分批（直接全量，便宜）；只有 `llm` 方法与超长合同才走分批。
6. 开关：`config.yaml` → `batch.enabled: true, batch.top_k: 8, batch.token_budget: 6000, batch.threshold_pages: 15`；**15 页以下合同行为完全不变**（保证与现有 110 条保险测评可比）。

### 2.5 行内模型适配层（T4）

`core/llm.py` 升级为 `LLMClient`（兼容旧构造与 `judge/find_anchor/recheck/compare_claims` 签名）+ 新增 `core/llm_router.py`：

```yaml
# config.yaml 新增（保留旧 llm: 段，旧字段映射为 providers[0]）
llm:
  active: "qwen"            # 主判定
  providers:
    - {name: "qwen",  base_url: "http://内网/v1", model: "qwen-max",  api_key: "${QWEN_KEY}",  max_ctx: 32768, concurrency: 4, timeout: 60, tasks: ["judge","anchor"]}
    - {name: "glm",   base_url: "http://内网/v1", model: "glm-4",     api_key: "${GLM_KEY}",   max_ctx: 8192,  concurrency: 4, timeout: 60, tasks: ["anchor","recheck"]}
  fallback: "glm"
  retry: {max: 2, backoff: 1.5}
  cache: {enabled: true, dir: "out/llm_cache", max_entries: 50000}
  allow_cloud_default: false
```

- **任务路由**：`judge→active`，`find_anchor/recheck→tasks 匹配的第一个可用 provider`；不可用（无 key/5xx/超时）→ `fallback` → 仍失败：`judge` 返回 None，引擎把该条标 `需人工确认`，`find_anchor` 退化为关键词定位（`ctx.related_anchor` 已有）。
- **JSON 校验 + 引文回验**：沿用 `_parse_json`；raw 里带 `quote` 的必须 `quote in ctx.full`（`normalize` 后），否则重试 1 次、再失败丢弃或降级为人工确认。
- **缓存**：`sha1(model.name + model.version + prompt_hash + context_snippet)`，存 `{resp}`；命中直接返回。改动要点或换模型自然换 key；`out/llm_cache` 进 `.gitignore`。
- **限流**：按 provider 的 `concurrency` 用独立信号量（现有 `ThreadPoolExecutor(6)` 变成每 provider 一个池 + 全局上限）。
- **不默认连云端**：`allow_cloud_default: false` 时不再回落到 `api.deepseek.com`；保留现有 DeepSeek 配置兼容（本机演示仍可走）。
- **Mock 模式**：`core/llm.py` 支持 `LLM_MOCK=1`（或 `providers: [{name: mock}]`）：返回确定性 JSON，用于 T5/自测在无行内网时跑通全链路。

### 2.6 界面与导出（T5）

- 上传：`type` 增 `docx`（`doc`/`xls` 不接受并在界面说明）；`load_document` 按扩展名分派 `loader_pdf`/`loader_docx`，`Document.kind` 标明；
- 选包：保持侧栏多选（通用包全选 + 业务包单选/复选），增加"当前已选 N 包 / M 条要点"提示；
- 结果页：每条状态块增加"原文定位"——PDF 沿用页码/框选，DOCX 显示"第 X 段 + 条款号 + 摘录"（`st.expander` 内高亮）；导出四按钮：意见书 DOCX / 意见书 Markdown / 台账 CSV / 批注版 DOCX（PDF 输入时为批注版 PDF）；
- 批量：保留逐文件循环；单文件失败不中断，结果里显示错误行；"重试"按钮不必做（时间不够，记录为已知限制）。

---

## 3. WBS（责任人 → 文件 → 验收）

日期均为 2026 年；**接口冻结时间：12/18 09:00**（先定 2.1 的 `Anchor` 与 `Finding` 字段，之后各写各的）。

| # | 任务 | 负责人 | 新增/改动文件 | 完成时间 | 验收（可自动断言） |
|---|---|---|---|---|---|
| T0 | 接口冻结 + 样例准备：`Anchor`/`Document.kind`/`Finding` 新字段；准备 1 份 20+ 页 DOCX 借款合同（公开模板改写）与 3 份小样例（含表格、编号列表、缺条款版） | 刘宗佑 | `core/anchor.py`（新）、`core/loader.py`（`Document.kind`，加 `char` 字段）、`data/samples/docx/` | 12/18 09:00 | `python -c "from core.anchor import Anchor"`；样例可由 Word/WPS 打开且段落数>100 |
| T1 | **DOCX 读取 + 切分**：`loader_docx.py`（body 顺序遍历，段落+表格，bold/样式/底纹，编号器复用 `parse_clauses`，写 `Anchor`）；`clause.py` 兼容无 pno 行 | 曹敬雨 | `core/loader_docx.py`（新）、`core/loader.py`（分派）、`core/clause.py`（小改） | 12/19 18:00 | 对样例 DOCX：条款数≥5、条款文本非空、每条 1 个以上 `Anchor(para_idx)`；对同一合同导出的 PDF 与 DOCX，条款标题集合一致（差分用例）。 |
| T2 | **DOCX 批注输出**：`annotate_docx(src, findings, out_path)`：拆 run → `add_comment`；未锚定项不写批注但在统计里计 `anchored_missing`；返回 `(bytes, stat)`（与 `annotate_bytes` 同形） | 曹敬雨 | `core/annotate_docx.py`（新） | 12/20 18:00 | 回读批注 DOCX：`len(Document(out).comments) == 可锚定命中数`；批注文本含"【高风险·BLOAN-001】"样式；随机抽 3 条批注 `comment` 覆盖的范围文本 == 期望摘录。 |
| T3 | **合同级分批与检索**：条款索引 + 路由 + token 预算分批 + 合并去重；15 页以下走原路径 | 刘宗佑 | `core/batch.py`（新）、`core/engine.py`（入口按配置走 batch；`_retrieve_clauses` 共用索引） | 12/21 12:00 | 构造 40 条×20 页的合成文本：`batch.enabled=true` 与关闭相比，规则类结果一致；mock LLM 下调用次数下降 ≥40%；耗时报告写入日志；长条款窗口边界用例（超 8k 字条款）不截断锚点。 |
| T4 | **模型适配层**：多 provider、任务路由、重试/JSON 校验/引文回验、缓存、并发池、降级、`LLM_MOCK=1` | 刘宗佑 | `core/llm.py`（改）、`core/llm_router.py`（新）、`config.yaml` 示例段（不放 key）、`core/annotate.py` 无关 | 12/20 18:00 | 单测：① 无 key→`enabled=False`，`judge` 返回 None 且引擎落"需人工确认"；② 主 provider 500 → 走 fallback（mock server 计数=2）；③ 同一输入二次调用缓存命中（HTTP 计数不增）；④ 返回非法 JSON 重试 1 次；⑤ 引用 quote 不在 context → 视为失败。 |
| T5 | **界面接入与导出**：docx 上传、`kind` 分派、结果页 DOCX 定位、四导出、错误不中断、样例行 | 曹敬雨 | `app.py`（改）、`core/report.py`（`to_docx` 意见书） | 12/22 12:00 | 用 `streamlit` 手动走一遍 + 用无头断言 `report.to_docx` 产物可被 python-docx 打开且含 4 个表头列；导出文件名带 `_批注.docx/_意见书.docx/_台账.csv`。 |
| T6 | **端到端联调 + 演示脚本 + 回归** | 全员 | `tools/selftest.py`（用例 7–12）、`docs/第四步演示脚本.md` | 12/22 18:00 | `python tools/selftest.py --no-ocr` 全绿；`python tools/validate_packs.py` 0 问题；演示录屏（≤3 分钟）留存。 |

**并行关系**：T1→T2→T5 为一条链（曹敬雨）；T0→T3、T0→T4 为另一条（刘宗佑），12/21 晚合流做 T6。

---

## 4. 测试与验收（可量化的部分）

1. **自测新增**（`tools/selftest.py` 用例 7–12）：
   - 7：DOCX 读取与条款切分（段落、编号列表、表格内段落）；
   - 8：DOCX 批注写回、数量与锚点一致（`docx` 回读断言）；
   - 9：PDF/DOCX 差分（同一内容两种格式，条款标题与"命中要点集合"一致，允许锚点类型不同）；
   - 10：模型降级（mock server 500 → fallback / 无 key → 需人工确认）；
   - 11：缓存命中（二次调用 HTTP 计数不增）与缓存 key 随要点版本变化；
   - 12：长合同分批（40 条款合成文本：结果一致、调用量下降、不报错）。
2. **性能目标（演示口径）**：20 页/1.2 万字 DOCX，规则类要点 ≤ 8s，开启模型（mock）全流程 ≤ 30s；真实行内模型目标 ≤ 90s（与计划 §07 的单份 ≤60s 留余量，见风险）。
3. **稳定性**：单文件异常不得让批量中断；批注失败不阻断意见书导出（沿用现有 `annot=True` 失败不阻断逻辑）。
4. **兼容**：原保险 PDF 全链路不回归——跑 `selftest --no-ocr` 全部旧用例；`annotate_bytes` 签名不变。

---

## 5. 依赖、假设与风险

| 风险/依赖 | 影响 | 应对（默认动作） |
|---|---|---|
| 行内模型接口不是 OpenAI 兼容 / 拿不到内网地址 | T4 真实联调无法闭环（不阻塞 T1–T3、T5） | 以 OpenAI 兼容 + Mock 交付；request/response 差异做 adapter，等王双钰给接口规范后填 `providers`；演示可切本机 DeepSeek |
| 千问/kimi/glm 的 JSON 遵循率参差 | 语义判定不稳定、需人工确认增多 | `max_tokens` 固定、`response_format=json_object` 可开则开、解析失败重试 1 次；quote 回验 |
| DOCX 自动编号（numPr）不在 `p.text` 中 | "第X条" 编号可能读不到 → 切分失败 | T1 读 `p._p.pPr.numPr`：若启用自动编号且样式是标题级，则按段落边界切条（fallback 编号器：按样式 + 加粗短句） |
| 表格跨页/合并单元格 | 单元格段落定位错位 | 用 `tbl:r:c` 寻址不依赖渲染；合并单元格只归并到左上格，锚点仍按段落偏移 |
| 用户给的是 `.doc`、加密 docx、图片型 docx | 不能读 | 上传时校验扩展名与 `docx` 可打开；失败给明确提示"请另存为 .docx / 改走 PDF"；不静默失败 |
| 批注 API 在 WPS/Word 兼容 | 用户打开看不到批注 | 批注走 OOXML 标准（`comments.xml` + range/reference），实测 python-docx 回读；WPS 需现场用 WPS 打开一份验证（T2 验收加一步） |
| 15 页阈值内外的结果不一致（分批引入的召回损失） | 影响评测口径 | 阈值默认 15 页，阈值以下完全老路径；评测对比"分批开/关"召回差，>2pt 则调 Top-K 或预算 |
| 时间紧（5 个工作日、3 人还要写方案/PPT） | T5 挤压 | T3 降级方案：先做"每要点 Top-K=8 路由"（无跨批合并）即可演示；T5 若卡住，先保"意见书 + 台账 + 批注 DOCX"三个最小集 |

---

## 6. 日程（按天可检查的产出）

| 日期 | 产出（18:00 检查） |
|---|---|
| 12/17 | 需求确认单发出（另见第 1 步）；样例 DOCX 收集；T0 接口草案评审（20 分钟） |
| 12/18 | 09:00 接口冻结；T1 一半（段落/表格读取）；T4 provider 配置结构 + mock server 起 |
| 12/19 | T1 完成（切分 + Anchor 断言过）；T3 索引/路由完成；T4 重试/缓存/降级单测过 |
| 12/20 | T2 完成（批注 DOCX 回读断言过）；T4 完成；T3 分批合并跑通 |
| 12/21 | T5 界面完成（上传→结果→四导出）；T3/T5 合流联调；晚：全链路走 3 份样例 |
| 12/22 | 上午：补漏 + 自测用例 7–12 + `--no-ocr` 全绿；下午：录演示、写第 5 步评测计划、更新 README 与记忆 |

---

## 7. 与第 5 步（评测）的衔接

- `docs/银行合同经典问题案例_10例.md` 已整理 10 个真实案例并映射到要点编号：**直接作为评测集"对抗样例"的 10 个种子**——每例改写为 1 段合同条款（原样 + 修复版），期望命中项写在 `tools/eval_datasets/` 的标注 JSON（字段：`case_id, clause_text, expected_ids[], expected_level`）；
- `eval.py` 的锚定准确率按 `Anchor` 计算：PDF 用 bbox 与人工框 IoU / 条款号一致；DOCX 用 `para_idx` + `(char_start,char_end)` 与人工标注区间重合率——**同一套 `Anchor` 抽象喂两个格式**；
- 评测矩阵新增两行：`DOCX 链路`、`开/关模型消融`；输出指标与第 5 步的 4 个验收指标同口径。

---

## 8. 待澄清（不阻塞，但越早越好）

1. 行内验收给的"历史审查真值"是 PDF 还是 Word、带不带批注？（影响 T5 是否要读入既有批注做对比，当前不做）；
2. 千问/kimi/glm 的接口版本与上下文长度、是否有网关（共用 base_url + 路由头）；
3. DOCX 批注为"Word 批注（comments）"是否就是行内期待的"一键写入原文"，还是要"修订模式（w:ins/w:del）"（二阶段再谈回写）。
