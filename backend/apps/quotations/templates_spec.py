"""R10 三家公司报价模板共用规范与条款组装器（PDF 与 Excel 单一权威来源）。

严禁在本模块写入任何原始业务样本中的客户、项目、联系人、报价编号、日期、数量或价格。
仅包含脱敏的固定公司版式条款结构与动态商务字段组装规则。
"""
import re

DEFAULT_TERMS_A = (
    "1. General\n"
    "This offer is subject to the conditions indicated in the Bolenteck General Terms and conditions.\n\n"
    "2. Exchange rate\n"
    "The price will be adjusted to reflect the rate of exchange on the first working day after receiving formal purchase order.The website of rate of exchange is as below,\n"
    "http://www.boc.cn/sourcedb/whpj/\n\n"
    "3. Metal Price\n"
    "The price may be adjusted to reflect SHFE metal rate on the first working day after receiving formal purchase order.\n"
    "Formula to apply : P1=P0+(C1-C0) x copper weight+(A1-A0) x aluminium weight "
    "(P1: final adjusted unit price, P0: quoted unit price, C1: actual copper rate, C0: quoted copper rate, "
    "A1: actual aluminium rate, A0: quoted aluminium rate)"
)

DEFAULT_TERMS_B_LINES = (
    "报价产品为英国孚尔德（FIELD）进口品牌。",
    "以上报价为含增值税专用发票，用户指定地点交货价。",
    "付款：签订合同后一周内预付30%, 余款北京发货前付清。",
    "交货期：3个月。",
    "报价有效期：90天。",
    "此报价仅对本项目有效。",
    "质保期：交货后18个月或者投入使用后12个月，先到为准。",
)

DEFAULT_TERMS_C_LINES = (
    "以上整套润滑装置是意大利B-systems品牌。",
    "以上报价含增值税13%专用发票。",
    "运输方式：根据客户要求，暂定陆运。",
    "交货期：3 个月。",
    "付款方式：预付30%，余款发货前付清。",
    "报价有效期：一个月内。",
    "质保期：交货后18个月或者投入使用后12个月，先到为准。",
)

DEFAULT_TERMS_BY_KEY = {
    "A": DEFAULT_TERMS_A,
    "B": "\n".join(f"{i}. {line}" for i, line in enumerate(DEFAULT_TERMS_B_LINES, 1)),
    "C": "\n".join(f"{i}. {line}" for i, line in enumerate(DEFAULT_TERMS_C_LINES, 1)),
}

DEFAULT_INTRO_B = "感谢您对我公司孚尔德产品的关注，有关报价如下："

_NUM_PREFIX_RE = re.compile(r"^\s*\d+\s*[\.、\)]\s*")
_UAT_NOISE_RE = re.compile(r"(UAT|测试|演示|demo)", re.IGNORECASE)


def sanitize_footer_note(note: str) -> str:
    """清理页脚说明中的 UAT / 测试 / 演示等非正式字符串。"""
    txt = (note or "").strip()
    if not txt or _UAT_NOISE_RE.search(txt):
        return ""
    return txt


def _ensure_period(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    return s if s.endswith(("。", ".", "；", ";")) else (s + "。")


def _strip_num_prefix(line: str) -> str:
    return _NUM_PREFIX_RE.sub("", line.strip()).strip()


def assemble_terms_a(snap: dict) -> list[str]:
    """A（Bolenteck）：完整英文自由条款（General / Exchange rate / Metal Price）。"""
    raw = (snap.get("terms") or "").strip()
    if not raw:
        raw = DEFAULT_TERMS_A
    return [line.strip() for line in raw.splitlines() if line.strip()]


def assemble_terms_bc(snap: dict, template_key: str) -> list[str]:
    """B（Field）/ C（Kelad）专用条款组装器：
    将固定公司条款与本次报价可编辑的交货、付款、有效期、质保字段动态组合，
    避免出现动态字段已修改但条款仍保留旧值的情况，同时兼容旧草稿与历史快照。"""
    is_b = template_key == "B"
    default_lines = list(DEFAULT_TERMS_B_LINES if is_b else DEFAULT_TERMS_C_LINES)
    raw = (snap.get("terms") or "").strip()
    if raw:
        base_lines = [_strip_num_prefix(x) for x in raw.splitlines() if x.strip()]
    else:
        base_lines = list(default_lines)

    payment = (snap.get("payment_terms") or "").strip()
    delivery = (snap.get("delivery_terms") or "").strip()
    warranty = (snap.get("warranty") or "").strip()
    valid_days = snap.get("valid_days")

    pay_prefix = "付款：" if is_b else "付款方式："
    out = []
    seen = {"payment": False, "delivery": False, "valid": False, "warranty": False}

    for line in base_lines:
        if line.startswith(("付款：", "付款方式：")):
            seen["payment"] = True
            out.append(f"{pay_prefix}{_ensure_period(payment)}" if payment else line)
        elif line.startswith(("交货期：", "交货：", "交期：")):
            seen["delivery"] = True
            out.append(f"交货期：{_ensure_period(delivery)}" if delivery else line)
        elif line.startswith(("报价有效期：", "有效期：")):
            seen["valid"] = True
            if valid_days is not None and str(valid_days).strip() != "":
                vd = int(valid_days)
                if not is_b and vd == 30 and "一个月" in line:
                    out.append("报价有效期：一个月内。")
                else:
                    out.append(f"报价有效期：{vd}天。")
            else:
                out.append(line)
        elif line.startswith(("质保期：", "质保：")):
            seen["warranty"] = True
            out.append(f"质保期：{_ensure_period(warranty)}" if warranty else line)
        else:
            out.append(line)

    # 兼容旧草稿：若自定义条款中未包含动态字段，补齐已填写的动态字段
    extra = []
    if delivery and not seen["delivery"]:
        extra.append(f"交货期：{_ensure_period(delivery)}")
    if payment and not seen["payment"]:
        extra.append(f"{pay_prefix}{_ensure_period(payment)}")
    if valid_days is not None and str(valid_days).strip() != "" and not seen["valid"]:
        extra.append(f"报价有效期：{int(valid_days)}天。")
    if warranty and not seen["warranty"]:
        extra.append(f"质保期：{_ensure_period(warranty)}")
    return out + extra


def assemble_terms_for_template(snap: dict, template_key: str) -> list[str]:
    if template_key == "A":
        return assemble_terms_a(snap)
    return assemble_terms_bc(snap, template_key)


def c_part_location(ln: dict) -> str:
    """C（Kelad）润滑部位取值：正式输出使用独立 part_location 字段；仅历史快照缺少该键时兼容回退 model。"""
    if "part_location" in ln:
        loc = (ln.get("part_location") or "").strip()
        if loc:
            return loc
        # 历史数据/试用快照中 part_location 为空时才温和回退 model
        return (ln.get("model") or "—").strip()
    return (ln.get("model") or "—").strip()
