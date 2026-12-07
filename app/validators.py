"""统一社会信用代码（GB 32100-2015）、大陆手机号、企业名归一。"""
from __future__ import annotations

import re
import unicodedata

USCC_CHARS = "0123456789ABCDEFGHJKLMNPQRTUWXY"  # 31 个字符，不含 I O Z S V
USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
USCC_RE = re.compile(r"^[0-9A-HJ-NPQRTUWXY]{2}[0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}$")
MOBILE_RE = re.compile(r"^1[3-9][0-9]{9}$")

_NAME_STRIP_RE = re.compile(r"[\s()\[\]{}<>（）【】《》·.,，。、\-_/\\'\"“”‘’]+")
_COMPANY_FORMS = ("股份有限公司", "有限责任公司", "有限公司", "公司")  # 长的在前
_GROUP = "集团"


def uscc_check_char(first17: str) -> str:
    total = sum(USCC_CHARS.index(c) * w for c, w in zip(first17, USCC_WEIGHTS))
    code = 31 - total % 31
    return USCC_CHARS[0 if code == 31 else code]


def validate_uscc(value: str) -> str:
    """返回规范化（去空白、转大写）后的 18 位代码；格式或校验位不对抛 ValueError（中文提示）。"""
    v = value.strip().upper()
    if len(v) != 18:
        raise ValueError("统一社会信用代码必须为 18 位")
    if not USCC_RE.match(v):
        raise ValueError("统一社会信用代码格式不正确（含非法字符 I/O/Z/S/V 或第 3–8 位不是数字）")
    if uscc_check_char(v[:17]) != v[17]:
        raise ValueError("统一社会信用代码校验位不正确")
    return v


def normalize_mobile(value: str) -> str:
    v = re.sub(r"[\s-]", "", value)
    if v.startswith("+86"):
        v = v[3:]
    elif v.startswith("0086"):
        v = v[4:]
    if not MOBILE_RE.match(v):
        raise ValueError("手机号格式不正确，需为 11 位中国大陆手机号")
    return v


def mask_mobile(mobile: str) -> str:
    return f"{mobile[:3]}****{mobile[-4:]}"


def normalize_company_name(name: str) -> str:
    v = unicodedata.normalize("NFKC", name).lower()
    return _NAME_STRIP_RE.sub("", v)


def company_name_core(norm: str) -> str:
    """去掉一个组织形式后缀（取最长匹配），再去掉一个「集团」。名称本身就是后缀时原样返回。"""
    core = norm
    for suffix in _COMPANY_FORMS:
        if core.endswith(suffix):
            if len(core) > len(suffix):
                core = core[: -len(suffix)]
            break
    if core.endswith(_GROUP) and len(core) > len(_GROUP):
        core = core[: -len(_GROUP)]
    return core
