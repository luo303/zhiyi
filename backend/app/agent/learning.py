"""Output contracts for the fixed study views, shared by both tool protocols."""

from typing import Literal

LearningMode = Literal[
    "auto", "compare", "steps", "map", "glossary", "timeline",
    "pitfalls", "checklist", "chart", "cards", "quiz",
]

# Each example is a complete GFM table. Generate separators so widths stay aligned.
VIEWS = {
    "map": ("知识地图", "全课复习、章节框架或知识体系。按模块归类，同组重复模块名，重点写清概念间联系。",
            "模块|知识点|要点|来源", ["用例设计|等价类划分|把输入划分为若干类，每类选取代表值|[2]", "用例设计|边界值分析|在划分等价类的基础上关注边界附近的取值|[5]"]),
    "glossary": ("术语速查", "多个名词、缩写或定义。释义简明，辨识点给出适用条件或与近义词的区别。",
                 "术语|释义|辨识点|来源", ["回归测试|修改后重新测试以发现引入的问题|关注改动对原有功能的影响|[2]"]),
    "timeline": ("时间线", "发展历程或阶段演进。按资料顺序排列，保留原有时间粒度，不能补造年份或因果。",
                 "时间或阶段|事件|说明|来源", ["需求分析阶段|评审需求|检查需求是否明确且可测试|[2]"]),
    "pitfalls": ("易错辨析", "易混淆、纠错或反例。误区用可判断的错误说法，纠正直说正确规则，依据解释错因。不要声称是考试频率统计。",
                 "误区|纠正|依据|来源", ["通过测试就证明没有缺陷|通过仅说明已执行的用例未暴露缺陷|有限的测试无法穷尽所有输入|[2]"]),
    "checklist": ("自查清单", "复习计划、验收或检查。每行一个可执行动作，达标标准写成学习者能自己验证的结果。",
                  "检查项|达标标准|来源", ["划分等价类|能从给定输入范围列出有效类和无效类|[2]"]),
    "chart": ("数值对比", "比较同口径实测值或统计量。至少两项，标签不同，数值是非负十进制数，单位相同且单列。无量纲写 1。缺数值、单位不同或只有定性描述则改普通表，绝不自拟分数、权重或比例。",
              "项目|数值|单位|来源", ["项目甲|12.5|%|[2]", "项目乙|30|%|[5]"]),
    "cards": ("复习卡", "主动回忆，一卡一问，答案可独立理解。",
              "问题|答案|来源", ["回归测试关注什么？|改动是否影响原有功能|[2]"]),
    "quiz": ("小测", "三选一，三个选项互异且仅一个正确，正解只填大写 A/B/C，解析说明理由。",
             "题目|A|B|C|正解|解析|来源", ["哪种方法重点考察输入范围的端点？|语句覆盖|边界值分析|分支覆盖|B|边界值分析关注边界及其附近取值|[2]"]),
}
BASIC = {
    "compare": ("比较表格", "定性对比用普通 Markdown 表格，首列为维度，其余每列一个对象。各单元格就近引用，缺项写资料未说明。不要单设来源列。"),
    "steps": ("分步讲解", "操作、推导用从 1. 开始的连续有序列表，每步写动作、理由或结果并就近引用。"),
}


def view_example(key: str) -> str:
    title, usage, header, rows = VIEWS[key]
    divider = "|".join(["---"] * len(header.split("|")))
    table = "\n".join("| " + line.replace("|", " | ") + " |" for line in [header, divider, *rows])
    return f"{title}格式：{usage}\n\n{table}"


def learning_prompt(mode: str) -> str:
    rules = """【最终回答的学习界面】
先查证，再按学习目的选择展示。界面由客户端识别 Markdown，绝不调用同名工具、输出界面代码、HTML、JSON 或用代码围栏包表格。
证据不足时说明缺口，不为凑格式补写事实。例子只演示结构，示例中的软件测试知识和数字不是课程证据，必须按本轮资料重写内容与编号。"""
    parts = [rules]
    if mode in BASIC:
        title, hint = BASIC[mode]
        return f"{rules}\n用户本轮指定格式：{title}。{hint}\n核对每个结论的引用是否来自本轮。"
    parts.append("以下带来源列的专用表格前后留空行，逐字复制表头、列序和分隔行，每行一条、每表最多 12 条。"
                 "各格非空纯文本，禁止换行、竖线和内联标记。来源列只填一个能支撑整行的本轮真实 [n]，其他列不放编号。")
    if mode in ("auto", "cards", "quiz"):
        parts.append("仅在明确要求出题、制作复习卡或选择练习模式时生成复习卡或小测。"
                     "生成练习时全文只输出一张对应表，默认 3 题，最多 10 题，不加标题、前言、总结或其他组件。资料不足时只说明不足，不出题。")
    if mode == "auto":
        parts.append("单点提问先直答并就近引用，不必套组件。尊重明确的输出要求。复杂问题可用一句结论引出主视图，"
                     "必要时分节补充另一种视图，避免用相同内容重复铺表。")
        parts.append("选择示例：‘帮我串讲第三章’先给知识地图，‘这两个概念怎么区分’优先对比表，"
                     "‘有哪些误解’用易错辨析，‘我学会了吗，列个检查单’用自查清单。"
                     "多种需求包含正式练习时，优先满足用户的主要目标，练习表不可混排。")
        parts.extend(hint for _, hint in BASIC.values())
        parts.extend(view_example(key) for key in VIEWS)
    elif mode in VIEWS:
        parts.append(f"用户本轮指定格式：{VIEWS[mode][0]}。证据充分时严格遵守下面的格式。")
        parts.append(view_example(mode))
    parts.append("发送前核对：是否回答了原问题、引用来自本轮、表头列数与示例一致、练习无表外文字。")
    return "\n\n".join(parts)
