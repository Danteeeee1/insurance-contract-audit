"""生成测试用样例合同（本地生成，用于验证 OCR 与审查链路）。

1. sample_critical_illness_text.pdf  —— 电子文本版重疾险条款，内含 7 处真实违规点
2. sample_critical_illness_scan.pdf  —— 上面这份的"扫描件"（纯图片型 PDF），用于验证 OCR
3. sample_medical_compliant.pdf      —— 医疗险条款（基本合规），用于验证通过路径

运行：python data/samples/make_samples.py
"""
from __future__ import annotations

import os

import pymupdf as fitz

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_R = "C:/Windows/Fonts/simhei.ttf"
FONT_B = "C:/Windows/Fonts/msyhbd.ttc"

A4 = fitz.paper_rect("a4")
MARGIN_L, MARGIN_R, MARGIN_T, MARGIN_B = 62, 62, 64, 60
LINE_H = 19.0
MAX_CHARS = 41


class Pager:
    def __init__(self, size=A4, start_page_no: int = 1):
        self.doc = fitz.open()
        self.size = size
        self.page = None
        self.y = 0.0
        self.page_no = start_page_no - 1
        self._new_page()

    def _new_page(self):
        self.page = self.doc.new_page(width=self.size.width, height=self.size.height)
        self.page_no += 1
        self.y = MARGIN_T
        self.page.insert_text(
            (self.size.width - MARGIN_R, self.size.height - 32),
            str(self.page_no),
            fontsize=9,
            fontname="R",
            fontfile=FONT_R,
        )

    def need(self, h: float):
        if self.y + h > self.size.height - MARGIN_B:
            self._new_page()

    def para(self, text: str, bold=False, size=10.5, indent=0.0, gap=0.0, align="left"):
        fn, ff = ("B", FONT_B) if bold else ("R", FONT_R)
        lines = wrap(text, MAX_CHARS if size <= 11 else 38)
        self.y += gap
        for ln in lines:
            self.need(LINE_H)
            x = MARGIN_L + indent
            if align == "center":
                w = fitz.get_text_length(ln, fontsize=size, fontname="china-s")
                x = (self.size.width - w) / 2
            self.page.insert_text((x, self.y + size), ln, fontsize=size, fontname=fn, fontfile=ff)
            self.y += LINE_H

    def save(self, path: str):
        try:
            self.doc.subset_fonts()  # 只嵌入用到的字形，避免 15MB 的整字体
        except Exception:
            pass
        self.doc.save(path, deflate=True, garbage=3)
        self.doc.close()


def wrap(text: str, width: int):
    text = (text or "").strip()
    if not text:
        return [""]
    out, cur = [], ""
    for ch in text:
        cur += ch
        if len(cur) >= width:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


# --------------------------------------------------------------------------
def build_critical_illness(path: str):
    p = Pager()
    p.para("XX 人寿保险股份有限公司", bold=True, size=12, align="center")
    p.para("XX 终身重大疾病保险条款", bold=True, size=15, align="center", gap=4)
    p.para("（2026 年示范文本 · 仅用于系统测试，非真实产品）", size=9, align="center", gap=2)
    p.y += 10

    p.para("第一章  保险合同构成", bold=True, size=11.5)
    p.para("第一条  保险合同的构成", bold=True)
    p.para("本合同由保险单、本保险条款、投保单、与本合同有关的其他投保文件、合法有效的声明、批注、"
           "批单及其他书面协议共同构成。凡涉及本合同的约定，均应采用书面形式。")
    p.para("第二条  投保范围", bold=True)
    p.para("凡出生满 28 日至 55 周岁、身体健康、能正常工作或正常生活的人，均可作为被保险人参加本保险。")

    p.para("第二章  保障内容", bold=True, size=11.5, gap=6)
    p.para("第三条  保险责任", bold=True)
    p.para("在本合同保险期间内，本公司承担下列保险责任：")
    p.para("一、重大疾病保险金", bold=True, indent=6)
    p.para("被保险人经医院确诊初次发生本合同约定的重大疾病，本公司按本合同基本保险金额给付重大疾病"
           "保险金，本合同终止。", indent=12)
    p.para("二、轻度疾病保险金", bold=True, indent=6)
    p.para("被保险人经医院确诊初次发生本合同约定的轻度疾病，本公司按基本保险金额的 30% 给付轻度疾病"
           "保险金，每种轻度疾病限给付一次。", indent=12)
    p.para("三、身故保险金", bold=True, indent=6)
    p.para("被保险人于年满 18 周岁后身故，本公司按基本保险金额的 150% 给付身故保险金，本合同终止。", indent=12)
    p.para("四、满期生存保险金", bold=True, indent=6)
    p.para("被保险人生存至保险期间届满，本公司按已交保险费的 120% 给付满期生存保险金，本合同终止。", indent=12)

    p.para("第四条  责任免除", gap=6)
    p.para("因下列情形之一导致被保险人身故或发生本合同约定的疾病的，本公司不承担给付保险金的责任：")
    p.para("一、投保人故意造成被保险人死亡、伤残或疾病；")
    p.para("二、被保险人故意犯罪或抗拒依法采取的刑事强制措施；")
    p.para("三、被保险人在本合同成立或复效之日起二年内自杀，但自杀时为无民事行为能力人的除外；")
    p.para("四、被保险人主动吸食或注射毒品；")
    p.para("五、战争、军事冲突、暴乱或武装叛乱；")
    p.para("六、核爆炸、核辐射或核污染；")
    p.para("七、被保险人感染艾滋病病毒或患艾滋病；")
    p.para("八、遗传性疾病、先天性畸形、变形或染色体异常。")

    p.para("第五条  保险期间", bold=True, gap=6)
    p.para("本合同保险期间为终身，自本合同生效日零时起至被保险人身故之日二十四时止。")

    p.para("第六条  等待期", bold=True)
    p.para("本合同的等待期为 365 日，自本合同生效之日起计算。被保险人在等待期内经医院确诊发生本合同"
           "约定疾病的，本公司不承担保险责任，仅无息退还已交保险费，本合同终止。")

    p.para("第七条  犹豫期", bold=True)
    p.para("自投保人签收本合同之日起 10 日内为犹豫期。投保人在犹豫期内解除本合同的，本公司无息退还"
           "已交保险费。")

    p.para("第八条  保险费的交付", bold=True)
    p.para("本合同保险费的交费方式分为趸交和期交，期交方式下投保人应于每个保险费应交日交付保险费。"
           "分期交付保险费的，自保险费应交日起 60 日为宽限期，宽限期内发生保险事故的，本公司仍承担"
           "保险责任，但应从给付的保险金中扣除欠交的保险费。")

    p.para("第九条  合同效力的中止与恢复", bold=True)
    p.para("投保人逾宽限期仍未交付保险费的，本合同自宽限期满的次日零时起效力中止。本合同效力中止后"
           "二年内，投保人可申请恢复合同效力，经本公司与投保人协商并达成协议、投保人补交保险费及利息后，"
           "合同效力恢复。自合同效力中止之日起满二年双方未达成协议的，本公司有权解除本合同。")

    p.para("第三章  保险金的申请与给付", bold=True, size=11.5, gap=6)
    p.para("第十条  保险金申请", bold=True)
    p.para("申请人申请保险金时，应向本公司提供保险单、申请人的有效身份证件、医院出具的诊断证明书、"
           "病理检查报告及其他本公司合理要求的证明和资料。")
    p.para("第十一条  保险金给付", bold=True)
    p.para("本公司在收到申请人的保险金给付申请书及有关证明和资料后，将及时作出核定；情形复杂的，"
           "在 30 日内作出核定。对属于保险责任的，本公司在与申请人达成给付保险金协议后 10 日内履行"
           "给付义务。")

    p.para("第四章  合同解除与现金价值", bold=True, size=11.5, gap=6)
    p.para("第十二条  投保人解除合同", bold=True)
    p.para("投保人可申请解除本合同。本公司自收到解除合同申请书之日起 30 日内，按照本合同约定向投保人"
           "退还本合同的现金价值。")
    p.para("第十三条  现金价值", bold=True)
    p.para("本合同的现金价值按保单年度对应的现金价值表计算，具体金额见保险单附表。投保人可随时向本公司"
           "查询本合同当时的现金价值。")

    p.para("第五章  如实告知与明确说明", bold=True, size=11.5, gap=6)
    p.para("第十四条  明确说明与如实告知", bold=True)
    p.para("订立本合同时，本公司应向投保人明确说明本合同的内容，特别是责任免除条款，并有权就投保人、"
           "被保险人的有关情况提出询问；投保人应当如实告知。")
    p.para("投保人未履行如实告知义务的，本公司有权随时解除本合同，并不退还保险费。")

    p.para("第六章  其他", bold=True, size=11.5, gap=6)
    p.para("第十五条  未成年人身故给付限制", bold=True)
    p.para("被保险人不满 10 周岁的，因身故给付的保险金总额不超过人民币 20 万元；被保险人已满 10 周岁"
           "但未满 18 周岁的，不超过人民币 50 万元。")
    p.para("第十六条  争议处理", bold=True)
    p.para("本合同履行过程中发生争议的，由双方协商解决；协商不成的，可依法向本公司所在地人民法院提起"
           "诉讼。本公司有权单方变更保险责任范围，无需通知投保人。")
    p.para("第十七条  释义", bold=True)
    p.para("重大疾病：指符合本合同约定的疾病、疾病状态或手术，包括恶性肿瘤——重度、较重急性心肌梗死、"
           "严重脑中风后遗症等，具体定义以本合同附表《重大疾病定义表》为准。")
    p.para("轻度疾病：指恶性肿瘤——轻度、较轻急性心肌梗死、轻度脑中风后遗症等，具体定义以附表为准。")
    p.para("医院：指经中华人民共和国卫生行政部门认定的二级及以上公立医院。")
    p.para("本条款的最终解释权归本公司所有。")

    out = os.path.join(HERE, os.path.basename(path))
    p.save(out)
    return out


def build_medical_compliant(path: str):
    p = Pager()
    p.para("XX 健康保险股份有限公司", bold=True, size=12, align="center")
    p.para("XX 百万住院医疗保险条款", bold=True, size=15, align="center", gap=4)
    p.para("（2026 年示范文本 · 仅用于系统测试）", size=9, align="center", gap=2)
    p.y += 8

    p.para("第一章  总则", bold=True, size=11.5)
    p.para("第一条  保险合同的构成", bold=True)
    p.para("本合同由保险单、保险条款、投保单及其他书面协议构成。")
    p.para("第二条  投保范围", bold=True)
    p.para("凡出生满 30 日至 60 周岁、符合本公司承保条件的人，均可作为被保险人参加本保险。")

    p.para("第二章  保障内容", bold=True, size=11.5, gap=6)
    p.para("第三条  保险责任", bold=True)
    p.para("在保险期间内，被保险人因意外伤害或等待期后发生的疾病，在二级及以上公立医院经诊断必须"
           "住院治疗的，本公司对被保险人实际发生的、合理且必要的医疗费用，在扣除免赔额及从其他途径"
           "已获得的补偿后，按 100% 的比例给付住院医疗保险金，累计给付不超过保险金额。")
    p.para("第四条  免赔额与赔付比例", bold=True)
    p.para("本合同年度免赔额为人民币 1 万元；赔付比例为 100%，但被保险人以有社会医疗保险身份投保而"
           "未以社会医疗保险身份就诊结算的，赔付比例为 60%。")
    p.para("第五条  责任免除", bold=True)
    p.para("因下列情形之一导致被保险人支出医疗费用的，本公司不承担给付保险金的责任：")
    p.para("一、投保人对被保险人的故意杀害、故意伤害；")
    p.para("二、被保险人故意自伤、故意犯罪或抗拒依法采取的刑事强制措施；")
    p.para("三、被保险人殴斗、醉酒，主动吸食或注射毒品；")
    p.para("四、被保险人感染艾滋病病毒或患艾滋病；")
    p.para("五、遗传性疾病、先天性畸形、变形或染色体异常；")
    p.para("六、被保险人在本合同生效前已患有的疾病及其并发症，但投保时已如实告知并经本公司同意承保的除外。")
    p.para("第六条  保险期间", bold=True)
    p.para("本合同保险期间为一年，自本合同生效日零时起至保险期间届满日二十四时止。")
    p.para("第七条  等待期", bold=True)
    p.para("本合同的等待期为 30 日，自本合同生效之日起计算；因意外伤害导致的住院治疗无等待期。")
    p.para("第八条  续保", bold=True)
    p.para("本合同保险期间为一年，保险期间届满时投保人需重新向本公司申请投保，经本公司审核同意并"
           "按约定交费方式交付保险费后，新的保险合同成立。本产品不保证续保，如本产品统一停售，本公司"
           "将不再接受续保申请，并提前 30 日通知投保人。")
    p.para("投保人、被保险人或者受益人知道保险事故发生后，应当及时通知本公司，并提供事故性质、"
           "原因及损失程度等证明资料。")

    p.para("第三章  保险金的申请与给付", bold=True, size=11.5, gap=6)
    p.para("第九条  保险金申请", bold=True)
    p.para("申请人应提交保险单、身份证明、医院出具的医疗费用原始凭证及费用明细清单等资料。")
    p.para("第十条  保险金给付", bold=True)
    p.para("本公司在收到申请材料后及时核定，情形复杂的在 30 日内核定；属于保险责任的，在达成协议后"
           "10 日内履行给付义务。对数额不能确定的，自收到索赔请求和证明资料之日起六十日内，本公司"
           "根据已有资料可以确定的数额先予支付，最终确定后支付相应差额。")

    p.para("第四章  其他", bold=True, size=11.5, gap=6)
    p.para("第十一条  明确说明与如实告知", bold=True)
    p.para("订立本合同时，本公司应向投保人明确说明本合同的内容，特别是责任免除条款、免赔额与赔付比例，"
           "并由投保人签字确认。投保人应当如实告知被保险人的健康状况。")
    p.para("投保人因故意或重大过失未履行如实告知义务，足以影响本公司决定是否同意承保的，本公司有权"
           "解除本合同；合同成立超过二年的，本公司不再解除合同。因重大过失未如实告知的，本公司解除"
           "合同时退还保险费。")
    p.para("第十二条  争议处理", bold=True)
    p.para("双方发生争议的，可协商解决；协商不成的，可依法向被告住所地人民法院提起诉讼。")
    p.para("第十三条  释义", bold=True)
    p.para("医院：指经卫生行政部门认定的二级及以上公立医院。")
    p.para("既往症：指本合同生效前被保险人已确诊的疾病，或已出现症状但未就诊的疾病。")

    out = os.path.join(HERE, os.path.basename(path))
    p.save(out)
    return out


def to_scan(src: str, dst: str, dpi: int = 150):
    """把文本 PDF 渲染成纯图片 PDF，模拟扫描件。"""
    src_doc = fitz.open(src)
    out = fitz.open()
    for page in src_doc:
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        newp = out.new_page(width=page.rect.width, height=page.rect.height)
        newp.insert_image(newp.rect, pixmap=pix)
    out.save(dst, deflate=True, garbage=3)
    out.close()
    src_doc.close()
    return dst


if __name__ == "__main__":
    a = build_critical_illness("sample_critical_illness_text.pdf")
    b = build_medical_compliant("sample_medical_compliant.pdf")
    c = to_scan(a, os.path.join(HERE, "sample_critical_illness_scan.pdf"))
    for f in (a, b, c):
        print("生成:", f, os.path.getsize(f), "bytes")
