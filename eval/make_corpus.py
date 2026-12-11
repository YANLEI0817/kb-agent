"""生成评测语料到 ``eval/corpus/``（内容为确定性常量，可复跑逐字节一致）。

产物（DESIGN_INCREMENT §7.1 / PRD D4-01）：
    * ``policy.txt``    —— 多段落企业行政制度，供 ``normal`` 题
    * ``table.pdf``     —— 3 张 3 行 × 3 列中文表格（CID 字体 ``STSong-Light``），供 ``table`` 题
    * ``cross_a.pdf``   —— 《IT 运维管理规范》，跨文档依据之一
    * ``cross_b.pdf``   —— 《安全生产管理规定》，跨文档依据之二

设计约束：
    * 固定 ``docId``（``doc_eval_*``）⇒ ``chunkId`` 稳定 ⇒ D4-05 确定性可复跑（IU9）；
    * 每个段落控制在 512 字符以内，使「段落 ↔ chunk」近似 1:1，标注可精确落到 ``chunkId``；
    * ``cross_a`` / ``cross_b`` 按「同一主题、各含部分依据」成对撰写（8 个共享主题），
      使跨文档题能在 Top-3 内同时命中两篇文档；
    * reportlab 不可用时走 ``--ascii-fallback``：手搓最小 PDF（Helvetica + ASCII 占位文本），
      并在日志显著标注（IU8）。

用法::

    python eval/make_corpus.py                 # 正常生成
    python eval/make_corpus.py --ascii-fallback  # 强制走手搓 PDF 兜底
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402  - 同目录模块，需先注入 sys.path

# ---------------------------------------------------------------------------
# 语料正文：policy.txt（20 段，每段 <= 512 字符 ⇒ 一段 ≈ 一个 chunk）
# ---------------------------------------------------------------------------
POLICY_TITLE = "企业行政管理制度汇编（2026 版）"

POLICY_PARAGRAPHS: Tuple[str, ...] = (
    "第一章 总则。本制度适用于公司全体在职员工及劳务派遣人员，自二零二六年一月一日起施行，"
    "由行政人事部负责解释与修订。凡与公司签订劳动合同或劳务协议的人员，均须遵守本制度各项规定。"
    "各部门可依据本制度制定实施细则，但不得与本制度相冲突；如有冲突，以本制度为准。",

    "差旅住宿标准规定。员工出差住宿按城市等级分档控制：北京、上海、深圳、广州四个一线城市，"
    "每晚上限六百元；杭州、南京、成都、武汉等新一线城市，每晚上限五百元；其余城市每晚上限四百元。"
    "超标部分由员工自理，特殊情况须事先取得分管副总书面批准，并在报销单附批准邮件。",

    "差旅交通规定。出差交通优先选择高铁二等座或经济舱，单程四小时以内原则上不乘坐飞机。"
    "市内交通凭票据实报实销，单日上限一百元；使用网约车须在报销单注明起止地点与事由。"
    "自驾出差按每公里一点二元补贴油费与折旧，过路过桥费凭票报销，不再另行发放交通补助。",

    "差旅餐补规定。出差期间伙食补助按自然日计算，一线城市每日一百二十元，其他城市每日一百元，"
    "出发当日与返回当日各按半日计发。已由客户或主办方安排用餐的，当餐不再计发补助。"
    "餐补随差旅报销一次性发放，不单独预支，也不得与业务招待费重复报销。",

    "差旅报销时限与凭证规定。员工须在出差结束后十五个工作日内提交报销申请，逾期超过三十日的，"
    "须由部门负责人书面说明原因。报销凭证必须包含发票原件、行程单、住宿水单三项，"
    "发票抬头须为公司全称，缺一不可；电子发票须同时提供查验结果截图。",

    "差旅审批流程规定。出差前须在系统中提交出差申请，注明目的地、起止日期、事由与预算。"
    "预算在五千元以内的由部门经理审批，五千元至两万元由分管副总审批，超过两万元须报总经理审批。"
    "未经审批擅自出差的，差旅费用不予报销，并按考勤制度记为旷工处理。",

    "年假天数规定。员工累计工作满一年不满十年的，年休假五天；满十年不满二十年的，年休假十天；"
    "满二十年的，年休假十五天。国家法定休假日与休息日不计入年休假假期。"
    "新入职员工当年度年休假按在本单位剩余日历天数折算，折算后不足一整天的部分不享受年休假。",

    "年假申请与审批规定。年休假须提前三个工作日通过考勤系统提交申请，由直属主管审批；"
    "连续休假超过五个工作日的，须再经部门负责人审批。因项目需要无法按期休假的，"
    "主管应在系统中标注原因并安排补休计划，不得口头取消员工已批准的年假。",

    "年假跨年结转规定。当年未休完的年休假最多可结转五个工作日到下一年度，"
    "结转部分须在下一年度六月三十日前休完，逾期作废。因公司原因导致员工无法休假的，"
    "经行政人事部核定后不受五个工作日限制，可延长至下一年度十二月三十一日。",

    "未休年假补偿规定。员工离职时当年应休未休的年休假，按日工资收入的百分之三百支付补偿，"
    "其中包含正常工作期间的工资收入。日工资收入按员工本人月工资除以二十一点七五天计算。"
    "员工主动书面放弃年休假的，公司只支付正常工作期间工资，不再支付额外补偿。",

    "考勤打卡规定。公司实行每日两次打卡制度，上班打卡不得晚于九点整，下班打卡不得早于十八点整。"
    "忘记打卡的，须在三个工作日内提交补卡申请并附主管确认，每月补卡次数不得超过三次。"
    "外勤、出差人员可通过移动端定位打卡，定位异常时以出差申请单作为考勤依据。",

    "迟到早退规定。每月迟到累计不超过三次且每次不超过十五分钟的，不予扣款但记入考勤记录；"
    "单次迟到超过三十分钟的，按事假半天处理。当月迟到早退累计超过五次的，"
    "取消当季度全勤奖，并由直属主管进行绩效面谈。",

    "旷工认定规定。未履行请假手续擅自不到岗，或请假未获批准仍不到岗的，按旷工处理。"
    "旷工半天扣发当日工资，旷工一天扣发三日工资；连续旷工三日或一年内累计旷工五日的，"
    "公司可依据劳动合同法第三十九条解除劳动合同，且不支付经济补偿。",

    "加班申请规定。加班须事先在系统中提交加班申请并注明工作内容，由直属主管审批；"
    "未经审批的自愿滞留不认定为加班。工作日加班以小时为单位计算，最小计量单位为半小时；"
    "法定节假日加班须提前三个工作日申请，并由部门负责人复核。",

    "加班调休规定。工作日加班可按一比一折算调休，休息日加班可按一比一点五折算调休，"
    "法定节假日加班一律支付三倍工资不安排调休。调休须在加班发生后六个月内使用，"
    "逾期未使用的调休额度自动作废，不折算为工资。",

    "培训费用与协议规定。公司为员工支付单次培训费用超过一万元的，须签订培训服务期协议，"
    "服务期一般为两年；员工在服务期内主动离职的，按未履行服务期比例赔偿培训费用。"
    "培训期间的差旅费按差旅制度报销，不计入培训费用总额。",

    "采购流程规定。单笔采购金额在三千元以下的，由需求部门自行采购并凭票报销；"
    "三千元至三万元的，须走比价流程并至少取得三家供应商报价；超过三万元的，"
    "须通过招标或竞争性谈判确定供应商，并签订书面合同。",

    "保密与文件分级规定。公司文件分为公开、内部、秘密、机密四级，秘密级及以上文件"
    "不得通过个人邮箱或即时通讯工具外发。涉密文件须存放于带锁文件柜，借阅须登记并限期归还；"
    "离职人员须在最后工作日前完成涉密资料清退并签署保密承诺书。",

    "信息安全与账号管理规定。员工账号实行实名制，一人一号，严禁共用或转借。"
    "密码长度不得少于十二位并包含大小写字母、数字与符号，每九十天强制更换一次。"
    "发现账号异常登录须在一小时内报告信息安全组，并配合完成应急处置。",

    "附则。本制度未尽事宜，按国家法律法规与公司其他专项制度执行。"
    "本制度每两年评审一次，由行政人事部牵头组织修订；修订稿经总经理办公会审议通过后发布施行。"
    "员工入职时应签收本制度，签收记录由行政人事部归档保存不少于三年。",
)

# ---------------------------------------------------------------------------
# 跨文档语料：8 个共享主题，两篇文档各含部分依据（cross_doc 题的基础）
# 每项为 (主题, A 篇依据段落, B 篇依据段落)
# ---------------------------------------------------------------------------
CROSS_A_TITLE = "IT 运维管理规范（2026 版）"
CROSS_B_TITLE = "安全生产管理规定（2026 版）"

CROSS_TOPICS: Tuple[Tuple[str, str, str], ...] = (
    (
        "数据备份",
        "数据备份要求。核心业务系统实行每日增量备份与每周全量备份相结合的策略，"
        "增量备份保留三十天，全量备份保留九十天。备份数据须加密存储，密钥由信息安全组单独保管，"
        "每季度核验一次备份可恢复性，核验记录留存备查。",
        "数据备份要求。安全生产相关的监控数据与隐患排查记录须每周全量备份一次，"
        "并在异地容灾机房保留一份副本。备份介质的存放环境须满足防火防潮要求，"
        "介质的领用与销毁须双人签字登记。",
    ),
    (
        "应急预案",
        "应急预案要求。运维团队须维护三级应急响应预案，按影响范围分为一般、较大、重大三级；"
        "重大故障要求十五分钟内到场、一小时内给出初步结论。预案每半年评审一次，"
        "评审后须组织一次桌面推演并形成记录。",
        "应急预案要求。安全生产应急预案由安全管理部门牵头编制，每年修订一次，"
        "修订后报总经理审批并向全体员工作出宣贯。预案须明确疏散路线、集合点与外部救援联系方式，"
        "并在厂区显著位置张贴。",
    ),
    (
        "变更窗口",
        "变更窗口要求。生产环境变更统一安排在每周四凌晨零点至四点的时间窗口内执行，"
        "窗口外变更须走紧急变更审批。变更前须提交回滚方案，变更后须观察至少两小时方可关闭工单。",
        "变更窗口要求。涉及生产设备的重大变更须先完成安全评估，评估通过后方可排入变更窗口；"
        "变更期间须安排安全监护人在场，作业许可与监护记录随变更工单归档保存。",
    ),
    (
        "巡检",
        "巡检要求。机房实行每日两次巡检，上午与下午各一次，巡检内容包括温湿度、"
        "UPS 电量、网络链路状态与消防设施外观。巡检结果录入运维平台，异常项须在半小时内派单处理。",
        "巡检要求。生产区域实行每班巡检制度，交接班时须共同巡查设备运行状态与安全防护设施，"
        "并在交接班记录本上签字确认。发现隐患应当场处理，无法处理的须立即上报并挂设警示标识。",
    ),
    (
        "演练",
        "演练要求。每季度组织一次灾备切换演练，演练范围覆盖数据库主备切换与核心应用接管，"
        "演练结果须形成报告并跟踪整改项闭环。演练不得影响生产，须在演练窗口内完成。",
        "演练要求。每半年组织一次消防疏散演练与一次危化品泄漏处置演练，"
        "全体员工须参加，新入职员工须在入职一个月内完成首次演练。演练记录与影像资料保存三年。",
    ),
    (
        "责任人",
        "责任人要求。每个业务系统须指定一名系统责任人，负责容量规划、变更评审与故障复盘；"
        "责任人变更须在三个工作日内更新系统台账并完成交接。",
        "责任人要求。公司实行安全生产第一责任人制度，总经理为第一责任人，"
        "各部门负责人为本部门第一责任人，车间班组设专职安全员，形成三级责任体系。",
    ),
    (
        "监控告警",
        "监控告警要求。核心链路须配置可用性与延迟双指标告警，告警触发后五分钟内须有人响应，"
        "十五分钟内完成初判。告警规则每季度复核一次，避免误报与漏报。",
        "监控告警要求。安全监测设备须保持二十四小时在线，出现告警须立即核查并按隐患等级上报；"
        "重大隐患须在一小时内报告属地监管部门，不得瞒报、迟报或漏报。",
    ),
    (
        "权限管理",
        "权限管理要求。系统权限遵循最小权限原则，按岗位角色授权，每半年复核一次；"
        "高权限账号操作须全程录屏审计，审计日志保存不少于一百八十天。",
        "权限管理要求。高危作业实行作业许可制度，动火、受限空间、高处作业须办理专项作业票，"
        "作业票由安全管理部门审批，作业现场须设专人监护并配备应急器材。",
    ),
)

# ---------------------------------------------------------------------------
# 表格语料：3 张 3 行 × 3 列中文表格
# ---------------------------------------------------------------------------
TABLE_BLOCKS: Tuple[Tuple[str, Tuple[str, ...], Tuple[Tuple[str, ...], ...]], ...] = (
    (
        "表一 差旅住宿标准表",
        ("城市", "住宿标准", "报销上限"),
        (
            ("北京", "六百元每晚", "三千元"),
            ("上海", "五百元每晚", "两千五百元"),
            ("广州", "四百五十元每晚", "两千元"),
        ),
    ),
    (
        "表二 出差审批权限表",
        ("职级", "审批人", "预支额度"),
        (
            ("部门经理", "分管副总", "五千元"),
            ("分管副总", "总经理", "两万元"),
            ("总经理", "董事长", "五万元"),
        ),
    ),
    (
        "表三 报销凭证与时限表",
        ("费用类型", "提交时限", "必备凭证"),
        (
            ("交通费", "十个工作日", "行程单与发票"),
            ("住宿费", "十五个工作日", "住宿水单与发票"),
            ("业务招待费", "五个工作日", "招待申请单与发票"),
        ),
    ),
)


# ---------------------------------------------------------------------------
# reportlab 可用性探测
# ---------------------------------------------------------------------------
def reportlab_available() -> bool:
    """reportlab 是否可用。"""
    try:
        import reportlab  # noqa: F401,PLC0415 - 仅探测
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont  # noqa: F401,PLC0415
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 手搓最小 PDF（ASCII 兜底，IU8）
# ---------------------------------------------------------------------------
def minimal_pdf(lines: Sequence[str]) -> bytes:
    """构造单页 PDF（Helvetica，ASCII 文本，非 ASCII 字符以 ``?`` 替换）。

    仅在 reportlab 不可用或显式 ``--ascii-fallback`` 时使用，保证语料目录始终有 PDF，
    且分块/入库链路可跑通（内容为占位文本，会在日志中标注）。
    """
    content = []
    y = 780
    for line in lines:
        safe = (
            line.replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
            .encode("ascii", "replace")
            .decode("ascii")
        )
        content.append(f"BT /F1 11 Tf 60 {y} Td ({safe}) Tj ET")
        y -= 18
    stream = "\n".join(content).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: List[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(index).encode("ascii") + b" 0 obj\n" + body + b"\nendobj\n"
    xref_position = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode("ascii") + b"\n"
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += b"trailer\n<< /Size " + str(len(objects) + 1).encode("ascii") + b" /Root 1 0 R >>\n"
    out += b"startxref\n" + str(xref_position).encode("ascii") + b"\n%%EOF\n"
    return bytes(out)


# ---------------------------------------------------------------------------
# reportlab 正式生成
# ---------------------------------------------------------------------------
def _reportlab_modules():
    """惰性导入 reportlab 组件，返回 (pdfmetrics, colors, SimpleDocTemplate, ...)。"""
    from reportlab.lib import colors  # noqa: PLC0415
    from reportlab.lib.pagesizes import A4  # noqa: PLC0415
    from reportlab.lib.styles import ParagraphStyle  # noqa: PLC0415
    from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont  # noqa: PLC0415
    from reportlab.platypus import (  # noqa: PLC0415
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    return {
        "colors": colors,
        "A4": A4,
        "ParagraphStyle": ParagraphStyle,
        "pdfmetrics": pdfmetrics,
        "UnicodeCIDFont": UnicodeCIDFont,
        "PageBreak": PageBreak,
        "Paragraph": Paragraph,
        "SimpleDocTemplate": SimpleDocTemplate,
        "Spacer": Spacer,
        "Table": Table,
        "TableStyle": TableStyle,
    }


def _register_cid_font(pdfmetrics, UnicodeCIDFont) -> str:
    """注册并返回中文字体名（幂等）。"""
    name = "STSong-Light"
    try:
        pdfmetrics.getFont(name)
    except Exception:
        pdfmetrics.registerFont(UnicodeCIDFont(name))
    return name


def write_table_pdf(path: Path) -> None:
    """用 reportlab 生成 3 张 3×3 中文表格的 PDF（带网格线，供 pdfplumber 提取）。"""
    mods = _reportlab_modules()
    font = _register_cid_font(mods["pdfmetrics"], mods["UnicodeCIDFont"])
    style = mods["ParagraphStyle"]("cn", fontName=font, fontSize=11, leading=17)

    document = mods["SimpleDocTemplate"](
        str(path), pagesize=mods["A4"],
        leftMargin=50, rightMargin=50, topMargin=50, bottomMargin=50,
        title="table", author="eval/make_corpus.py",
    )
    story = []
    for index, (caption, header, rows) in enumerate(TABLE_BLOCKS):
        if index:
            story.append(mods["PageBreak"]())
        story.append(mods["Paragraph"](caption, style))
        story.append(mods["Spacer"](1, 12))
        data = [list(header)] + [list(row) for row in rows]
        table = mods["Table"](data, colWidths=[110, 140, 160])
        table.setStyle(
            mods["TableStyle"](
                [
                    ("GRID", (0, 0), (-1, -1), 0.8, mods["colors"].black),
                    ("FONTNAME", (0, 0), (-1, -1), font),
                    ("FONTSIZE", (0, 0), (-1, -1), 10),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            )
        )
        story.append(table)
        story.append(mods["Spacer"](1, 18))
    document.build(story)


def write_text_pdf(path: Path, title: str, paragraphs: Sequence[str]) -> None:
    """用 reportlab 生成多段落中文 PDF。

    **每个段落单独一页**：PDF 解析以「页」为单位产出 ``ParsedBlock``（见
    ``Parser._parse_pdf``），一段一页才能让「段落 ↔ chunk」保持 1:1，
    使跨文档题的 ``expected_chunk_ids`` 能精确落到某一段而不是几百字的合并块。
    """
    mods = _reportlab_modules()
    font = _register_cid_font(mods["pdfmetrics"], mods["UnicodeCIDFont"])
    style = mods["ParagraphStyle"]("cn", fontName=font, fontSize=11, leading=19)
    heading = mods["ParagraphStyle"]("h", fontName=font, fontSize=15, leading=22)

    document = mods["SimpleDocTemplate"](
        str(path), pagesize=mods["A4"],
        leftMargin=56, rightMargin=56, topMargin=56, bottomMargin=56,
        title=title, author="eval/make_corpus.py",
    )
    story = [mods["Paragraph"](title, heading), mods["Spacer"](1, 16)]
    for index, paragraph in enumerate(paragraphs):
        if index:
            story.append(mods["PageBreak"]())
        story.append(mods["Paragraph"](paragraph, style))
    document.build(story)


# ---------------------------------------------------------------------------
# 兜底：ASCII 占位 PDF
# ---------------------------------------------------------------------------
def _fallback_pdf_lines(kind: str) -> List[str]:
    """为兜底 PDF 生成 ASCII 占位行（保证 PDF 可解析、可分块）。"""
    if kind == "table":
        lines = ["Table Policy (ASCII fallback)"]
        for caption, header, rows in TABLE_BLOCKS:
            lines.append(caption.encode("ascii", "replace").decode("ascii"))
            lines.append(" | ".join(header))
            for row in rows:
                lines.append(" | ".join(row))
        return lines
    if kind == "cross_a":
        lines = ["IT Ops Standard (ASCII fallback)"]
        for topic, text_a, _text_b in CROSS_TOPICS:
            lines.append(f"{topic}: {text_a}")
        return lines
    if kind == "cross_b":
        lines = ["Safety Rules (ASCII fallback)"]
        for topic, _text_a, text_b in CROSS_TOPICS:
            lines.append(f"{topic}: {text_b}")
        return lines
    lines = ["HR Policy (ASCII fallback)"]
    lines.extend(POLICY_PARAGRAPHS)
    return lines


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    """生成全部语料文件；返回进程退出码。"""
    parser = argparse.ArgumentParser(description="生成评测语料到 eval/corpus/")
    parser.add_argument("--corpus-dir", default=str(common.CORPUS_DIR), help="输出目录")
    parser.add_argument("--ascii-fallback", action="store_true",
                        help="强制使用手搓 ASCII PDF 兜底（不依赖 reportlab）")
    args = parser.parse_args(argv)

    corpus_dir = Path(args.corpus_dir)
    corpus_dir.mkdir(parents=True, exist_ok=True)

    available = reportlab_available()
    use_fallback = bool(args.ascii_fallback) or not available
    if args.ascii_fallback:
        common.warn("已显式指定 --ascii-fallback：PDF 内容为 ASCII 占位文本，仅用于链路验证")
    elif not available:
        common.warn("reportlab 不可用（或 CID 字体缺失）⇒ 自动降级为手搓 ASCII PDF（IU8）")

    # 1) policy.txt —— 纯文本，始终直接写盘（UTF-8）
    policy_path = corpus_dir / "policy.txt"
    body = POLICY_TITLE + "\n\n" + "\n\n".join(POLICY_PARAGRAPHS) + "\n"
    policy_path.write_text(body, encoding="utf-8")
    common.info(f"写出 {policy_path.name}: {len(body)} 字符 / {len(POLICY_PARAGRAPHS)} 段")

    # 2) table.pdf
    table_path = corpus_dir / "table.pdf"
    if use_fallback:
        table_path.write_bytes(minimal_pdf(_fallback_pdf_lines("table")))
        common.warn(f"{table_path.name}: ASCII 兜底 PDF（{table_path.stat().st_size} 字节）")
    else:
        write_table_pdf(table_path)
        common.info(f"写出 {table_path.name}: 3 张 3×3 表格 / {table_path.stat().st_size} 字节")

    # 3) cross_a.pdf / cross_b.pdf
    cross_specs = (
        ("cross_a.pdf", CROSS_A_TITLE, tuple(item[1] for item in CROSS_TOPICS), "cross_a"),
        ("cross_b.pdf", CROSS_B_TITLE, tuple(item[2] for item in CROSS_TOPICS), "cross_b"),
    )
    for filename, title, paragraphs, kind in cross_specs:
        target = corpus_dir / filename
        if use_fallback:
            target.write_bytes(minimal_pdf(_fallback_pdf_lines(kind)))
            common.warn(f"{target.name}: ASCII 兜底 PDF（{target.stat().st_size} 字节）")
        else:
            write_text_pdf(target, title, paragraphs)
            common.info(
                f"写出 {target.name}: {len(paragraphs)} 段 / {target.stat().st_size} 字节"
            )

    common.info(f"语料目录: {corpus_dir}")
    common.info("下一步: python eval/make_dataset.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
