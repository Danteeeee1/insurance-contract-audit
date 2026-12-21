# 判例样本采集小工具（tools/collect）

用于扩充 `data/samples/violation_cases_v2/` 的辅助脚本。**均需在项目根目录下运行**（`grab.py` 依赖 `core.loader`）。

| 脚本 | 作用 |
|---|---|
| `baidu.py` | 网页搜索（360 搜索，含 `so.com/link` 跳转解析；本机 Baidu 触发验证码、Bing 结果异常）。`baidu(q, n)` → `[{title,url,abstract,q}]` |
| `search_cases.py` | 批量搜索并落盘 JSON：`python tools/collect/search_cases.py cases.json "q1" "q2"`（精简打印标题/域名/URL） |
| `extract_articles.py` | 抓网页/判决页正文 → DeepSeek 抽取判例元数据（案号/法院/公司/产品/争点/裁判结果）：`python tools/collect/extract_articles.py urls.json out.json` |
| `find_pdf.py` | 搜产品条款 PDF：搜索结果 + 结果页内 `.pdf` 链接 → 候选列表；`--save DIR --name NAME` 下载首个可用的 |
| `grab.py` | 下载 PDF 并用 `core.loader.load_document` 校验（页数/字数/关键词命中/头部尾部预览）：`python tools/collect/grab.py OUT_DIR NAME URL --kw "关键词1,关键词2"` |

注意：
- 360 搜索有频率限制（连续几十次后「访问异常」），批量查询之间应有间隔；
- 第三方文库（book118 等）的 `try_down` PDF 为**试读半本**，不可作为完整条款；
- 判例→条款 PDF 的对应关系必须人工/LLM 核对后在 `manifest.json` 的 `version_note` 写明（判例年代版本 vs 官网现行版本）。
