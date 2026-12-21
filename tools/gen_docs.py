# -*- coding: utf-8 -*-
"""由 regulations.yaml + checkpoints/*.yaml 生成《法规依据索引.md》与《要点包清单.md》。

保证文档与系统内的依据库始终一致（避免手写文档与代码脱节）。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.registry import DATA_DIR, list_packs, load_checkpoints, load_regulations

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs")

TYPE_ORDER = [
    "通用", "重疾险", "医疗险", "意外险", "寿险", "年金险", "分红险", "万能险",
    "投连险", "护理险", "失能险", "长期险", "财产险", "责任险", "车险",
    "互联网渠道", "销售环节", "人身险",
    "银行通用", "借款合同", "担保合同", "流动资金贷款", "固定资产贷款", "银团贷款", "信用卡",
]
TYPE_NOTE = {
    "通用": "所有险种都要对照的基础规则（条款效力、要素完整性、提示义务）",
    "重疾险": "重大疾病保险（含终身/定期重疾）",
    "医疗险": "百万医疗、住院医疗、门诊医疗等费用补偿型/定额给付型产品",
    "意外险": "意外伤害保险（含意外医疗、伤残给付）",
    "寿险": "定期寿险、终身寿险、两全保险",
    "年金险": "养老年金、教育年金等生存给付型产品",
    "分红险": "分红型产品（红利分配不确定）",
    "万能险": "万能型产品（最低保证利率 + 结算利率）",
    "投连险": "投资连结型产品（投资风险由投保人承担）",
    "护理险": "长期护理保险",
    "失能险": "失能收入损失保险",
    "长期险": "保险期间超过一年，或虽不超过一年但含保证续保条款",
    "财产险": "家财险、企财险、工程险等财产损失类",
    "责任险": "公众责任险、雇主责任险、产品责任险等",
    "车险": "交强险与商业车险",
    "互联网渠道": "线上销售页面的信息披露",
    "销售环节": "销售宣传、话术、双录等过程性要求（口径核查用）",
    "人身险": "人寿保险、年金保险、健康保险、意外伤害保险的统称",
    "银行通用": "银行格式合同通用的条款效力、消保、个人信息保护规则（所有银行合同适用）",
    "借款合同": "流动资金贷款、固定资产贷款等借款合同",
    "担保合同": "保证、抵押、质押、最高额担保及独立保函",
    "流动资金贷款": "流动资金贷款（2024 年办法）",
    "固定资产贷款": "固定资产贷款（2024 年办法）",
    "银团贷款": "银团贷款（2024 年办法）",
    "信用卡": "信用卡领用合同、章程及分期业务合同",
}


def main():
    regs = load_regulations()
    packs = list_packs()
    all_cps = load_checkpoints([p["path"] for p in packs], regs)

    L = []
    L.append("# 合同条款审查：分业务法规依据索引")
    L.append("")
    L.append(f"版本 v0.1.0 ｜ 生成时间：{__import__('datetime').date.today()} ｜ 依据条目 {len(regs)} 条 ｜ 审查要点 {len(all_cps)} 条")
    L.append("")
    L.append("> 本索引由 `data/regulations.yaml` 与 `data/checkpoints/*.yaml` 自动生成，与系统内审查依据同源。")
    L.append("")
    L.append("## 一、怎么读这份索引")
    L.append("")
    L.append("依据按效力层级分为三类，审查意见必须至少命中一条依据才可输出：")
    L.append("")
    L.append("1. **法律**：《保险法》《民法典》——定条款效力，是无效条款、提示说明义务的最终判断标准。")
    L.append("2. **部门规章与规范性文件**：《健康保险管理办法》《保险销售行为管理办法》《人身保险产品信息披露管理办法》等——定具体数值红线与销售行为边界。")
    L.append("3. **司法解释与行业规范**：最高法保险法司法解释（二）、民法典担保制度解释、独立保函规定等——定“提示是否充分”“担保是否有效”的裁判尺度；重疾定义、伤残评定等以行业规范为准。")
    L.append("4. **银行侧规则**：《商业银行法》《流动资金贷款管理办法》《固定资产贷款管理办法》《银团贷款业务管理办法》《商业银行信用卡业务监督管理办法》《关于进一步促进信用卡业务规范健康发展的通知》《银行保险机构消费者权益保护管理办法》《个人信息保护法》——定贷款、担保、信用卡合同的红线与要素。")
    L.append("")
    L.append("**核验状态**：`已核对原文` 表示条号与条文已与官网公布文本逐字核对；`条号待法务复核` 表示条文要求已按监管口径整理，但条号需在正式对外前核对发文原文。")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 二、分业务依据索引")
    L.append("")

    types = [t for t in TYPE_ORDER if any(t in (r.applies_to or []) for r in regs.values())]
    for t in types:
        hit = [r for r in regs.values() if t in (r.applies_to or [])]
        if not hit:
            continue
        cps = [c for c in all_cps if t in (c.get("applies_to") or [])]
        L.append(f"### {t}")
        L.append("")
        if TYPE_NOTE.get(t):
            L.append(f"*{TYPE_NOTE[t]}*")
            L.append("")
        L.append("| 依据 | 效力层级 | 文号 / 施行 | 核验 |")
        L.append("| --- | --- | --- | --- |")
        for r in sorted(hit, key=lambda x: (x.level, x.id)):
            eff = f"{r.doc_no}；{r.effective} 施行" if r.doc_no else (r.effective or "")
            L.append(
                f"| {r.citation} | {r.level} | {eff} | {'已核对原文' if r.verified else '条号待法务复核'} |"
            )
        if cps:
            L.append("")
            L.append(f"配套审查要点（{len(cps)} 条）：" + "、".join(f"{c['id']} {c['title']}" for c in cps[:12])
                     + ("……" if len(cps) > 12 else ""))
        L.append("")

    L.append("---")
    L.append("")
    L.append("## 三、依据原文（按层级排列）")
    L.append("")
    cur_level = None
    for r in sorted(regs.values(), key=lambda x: (x.level, x.id)):
        if r.level != cur_level:
            cur_level = r.level
            L.append(f"### {cur_level}")
            L.append("")
        flag = "已核对原文" if r.verified else "条号待法务复核"
        L.append(f"#### {r.citation}　`{r.id}`")
        L.append("")
        meta = " ｜ ".join(x for x in [r.issuer, r.doc_no, f"施行日期 {r.effective}" if r.effective else "",
                                       f"核验状态：{flag}"] if x)
        L.append(f"{meta}")
        if r.url:
            L.append("")
            L.append(f"原文链接：{r.url}")
        L.append("")
        L.append("```text")
        L.append(r.text)
        L.append("```")
        if r.key_points:
            L.append("")
            L.append("**审查关注点**")
            for k in r.key_points:
                L.append(f"- {k}")
        if not r.verified and r.verify_note:
            L.append("")
            L.append(f"> 待复核说明：{r.verify_note}")
        L.append("")

    L.append("---")
    L.append("")
    L.append("## 四、待法务复核清单")
    L.append("")
    pend = [r for r in regs.values() if not r.verified]
    L.append(f"共 {len(pend)} 条。建议在试点阶段由法务/合规逐条对照发文原文确认条号后再对外使用。")
    L.append("")
    L.append("| 编号 | 依据 | 待复核说明 |")
    L.append("| --- | --- | --- |")
    for r in pend:
        L.append(f"| {r.id} | {r.citation} | {r.verify_note or '条号未逐字核对'} |")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## 五、审查要点 → 依据 映射表")
    L.append("")
    L.append("| 要点编号 | 风险 | 适用 | 审查要点 | 依据 |")
    L.append("| --- | --- | --- | --- | --- |")
    for c in sorted(all_cps, key=lambda x: x["id"]):
        L.append(
            f"| {c['id']} | {c['level']} | {'/'.join(c.get('applies_to') or ['通用'])} | {c['title']} | "
            f"{'；'.join(b['citation'] for b in c['_basis'])} |"
        )
    L.append("")

    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, "法规依据索引.md")
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print("已生成", p, len("\n".join(L)), "字符")

    # ---------------- 要点包清单（schema v2） ----------------
    M = []
    M.append("# 审查要点包清单（schema v2）")
    M.append("")
    M.append(f"生成时间：{__import__('datetime').date.today()} ｜ 要点包 {len(packs)} 个 ｜ 审查要点 {len(all_cps)} 条 "
             f"（保险 {sum(p['count'] for p in packs if p['domain'] == '保险')} 条 / 银行 {sum(p['count'] for p in packs if p['domain'] == '银行')} 条）")
    M.append("")
    M.append("> 本清单由 `data/checkpoints/*.yaml` 自动生成，与系统内要点包同源；运行 `python tools/validate_packs.py` 可校验 id 唯一、basis 无断链、method/level 合法。")
    M.append("")
    M.append("## 一、要点包总览")
    M.append("")
    M.append("| pack_id | 名称 | 领域 | 类型 | 版本 | 状态 | 生效 | 要点数 | 适用范围 | schema |")
    M.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for p in packs:
        M.append(f"| {p['pack_id']} | {p['label']} | {p['domain']} | {p['pack_type']} | {p['version']} | {p['status']} | "
                 f"{p['effective'] or '—'} | {p['count']} | {'、'.join(p['applies_to']) or '—'} | {p['schema']} |")
    M.append("")
    M.append("## 二、字段规范")
    M.append("")
    M.append("- 包级字段：`pack_id / pack_name / pack_type(通用|业务) / version / status / effective / owner / updated / changelog / domain / applies_to`。")
    M.append("- 要点字段：`id / title / level(红线|高|中|提示) / category / method / params / basis[] / requirement / suggestion / applies_to / scope / source(人工|提炼) / reviewed_by`。")
    M.append("- 方法：`numeric`（数值比较）、`keyword_present`（必要内容存在，支持 `hit_status` 命中转人工确认/`missing_status` 未命中转通过或人工）、`keyword_absent`（违规表述缺失）、`highlight`（显著标识检测）、`pair_conflict`（互斥表述）、`pattern_flag`（邻近共现：等待期内出险→终止合同/仅退现金价值等）、`definition_scan`（重疾疾病定义附加限定条件扫描 + 加粗/底纹显著标识检查）、`statute_limitation`（诉讼时效规则化：人寿保险 5 年 / 其他保险 2 年，约定 2 年且属人寿保险才判不合规）、`llm`（语义判定）。")
    M.append("- 校验规则：要点 id 全局唯一；basis 必须命中 `data/regulations.yaml` 中已登记 id；`keyword_present` 须有 keywords，`keyword_absent` 须有 phrases，`pattern_flag` 须有 anchor/flag_patterns 且正则合法，`statute_limitation` 须有 two_year_patterns/five_year_patterns；v2 包须具备包级与要点级新增字段。")
    M.append("- 旧版（保险）8 个包保持 schema v1 原样，装载时自动补默认值（domain=保险，pack_type：通用包为通用、其余为业务，status=正式）。")
    M.append("")
    M.append("## 三、分业务要点索引")
    M.append("")
    for p in packs:
        M.append(f"### {p['label']}（{p['file']}，{p['count']} 条）")
        M.append("")
        M.append(f"版本 {p['version']} ｜ 状态 {p['status']} ｜ 类型 {p['pack_type']} ｜ 适用 {'、'.join(p['applies_to']) or '—'}")
        M.append("")
        M.append("| 编号 | 等级 | 类别 | 方法 | scope | 审查要点 | 依据 |")
        M.append("| --- | --- | --- | --- | --- | --- | --- |")
        for c in sorted([x for x in all_cps if x["_file"] == p["file"]], key=lambda x: x["id"]):
            M.append(f"| {c['id']} | {c['level']} | {c.get('category', '')} | {c['method']} | {c.get('scope', '')} | {c['title']} | "
                     f"{'；'.join(b['citation'] for b in c['_basis'])} |")
        M.append("")
    M.append("## 四、适用性矩阵（运行时 applies_to 过滤）")
    M.append("")
    M.append("运行时 `core.engine` 会先从名称区/正文识别文档类型标签，再按每条要点的 `applies_to` 过滤，"
             "不匹配的直接判「不适用」（不调用模型，也不计入问题项）：")
    M.append("")
    M.append("- 保险文档标签：重疾险、医疗险、意外险、寿险、车险、财产险、责任险；年金险细分 分红险 / 万能险 / 投连险"
             "（按名称区与正文特征词）。")
    M.append("- 银行文档标签：银行合同、借款合同、担保合同、信用卡合同，以及 银团贷款 / 固定资产贷款 / 流动资金贷款；"
             "借记卡章程、个人开户/综合服务/结算账户协议仅带 `bank_general`（通用类合同，不套业务包）。")
    M.append("- 匹配口径：`applies_to` 含「通用」且要点包域与文档域一致 → 适用；否则 `applies_to` 与文档标签有交集 → 适用；"
             "其余判「不适用」。无法可靠识别类型（未知/混合）时不过滤，避免误杀；逐条适用见《法规依据索引》映射表。")
    M.append("- 包内补充豁免（`skip_if` / `skip_if_regex`）：如驾乘人员意外险不查职业类别、含保证续保约定的医疗险不适用"
             "「短期健康险不得保证续保」互斥规则。")
    M.append("")
    M.append("| 要点包 | 适用标签（要点数，含「通用」） | 要点数 |")
    M.append("| --- | --- | --- |")
    for p in packs:
        pcs = [x for x in all_cps if x["_file"] == p["file"]]
        tc = {}
        for c in pcs:
            for t in (c.get("applies_to") or ["通用"]):
                tc[t] = tc.get(t, 0) + 1
        tags_txt = "、".join(f"{t}({n})" for t, n in sorted(tc.items(), key=lambda kv: (-kv[1], kv[0]))) or "—"
        M.append(f"| {p['file']} | {tags_txt} | {p['count']} |")
    M.append("")
    ch = [(p["file"], c) for p in packs for c in (p.get("changelog") or [])]
    if ch:
        M.append("## 五、变更记录")
        M.append("")
        M.append("| 要点包 | 版本 | 日期 | 变更 |")
        M.append("| --- | --- | --- | --- |")
        for fn, c in ch:
            M.append(f"| {fn} | {c.get('version', '')} | {c.get('date', '')} | {c.get('change', '')} |")
        M.append("")
    p2 = os.path.join(OUT_DIR, "要点包清单.md")
    with open(p2, "w", encoding="utf-8") as f:
        f.write("\n".join(M))
    print("已生成", p2, len("\n".join(M)), "字符")


if __name__ == "__main__":
    main()
