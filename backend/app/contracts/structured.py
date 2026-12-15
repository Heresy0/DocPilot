"""Build reviewable candidates from the original text of a version's chunks."""

import hashlib
import json
import re
import unicodedata
from datetime import date
from decimal import Decimal

from ..retrieval.search import _CLAUSE_MATCHERS, _quote_body, is_nonoperative

EXTRACTION_VERSION = "contract-structured-v4"
# Carry forward IDs for unchanged sources and values so earlier reviews still apply.
_CANDIDATE_NAMESPACE = "contract-structured-v2"

_FIELD_LABELS = {
    "合同编号": "number", "协议编号": "number", "合同类型": "kind", "合同类别": "kind",
    "contract number": "number", "contract type": "kind",
    "甲方": "party_a", "乙方": "party_b",
    "合同金额": "amount", "合同总额": "amount", "合同总价": "amount", "合同价款": "amount",
    "签署日期": "signed_on", "签订日期": "signed_on", "签署日": "signed_on", "签订日": "signed_on",
    "到期日期": "expires_on", "到期日": "expires_on", "有效期至": "expires_on",
    "币种": "currency", "货币": "currency", "结算币种": "currency",
    "party a": "party_a", "party b": "party_b", "contract amount": "amount", "total contract value": "amount",
    "signed on": "signed_on", "date of signature": "signed_on", "expiration date": "expires_on",
    "expiry date": "expires_on", "currency": "currency",
}
_ROLE_HINTS = ("采购方", "采购人", "供应方", "供货方", "供应商", "买方", "卖方", "委托方", "受托方", "出租方", "承租方")
_LABELS = "|".join(sorted([*_FIELD_LABELS, *_ROLE_HINTS], key=len, reverse=True))
_FIELD = re.compile(
    rf"(?:^|(?<=[|｜；;]))\s*(?P<label>{_LABELS})(?:\s*[（(][^()（）]{{1,20}}[）)])?"
    r"\s*(?:[:：]|[|｜])\s*(?P<value>[^|｜；;]{1,200})(?=[|｜；;]|$)",
    re.IGNORECASE,
)
_BLANK = re.compile(r"(?:[-_—\s＊*]+|待(?:定|填写|确认)|未(?:填写|填写完成)|不详|无|n/?a)", re.IGNORECASE)
_DATE = re.compile(
    r"(?P<year>\d{4})(?:(?P<chinese>年)|(?P<separator>-|/))(?P<month>\d{1,2})"
    r"(?(chinese)月|(?P=separator))(?P<day>\d{1,2})(?(chinese)日?)",
)
_CURRENCY_NAMES = {
    "人民币": "CNY", "美元": "USD", "欧元": "EUR", "英镑": "GBP", "日元": "JPY",
    "港币": "HKD", "港元": "HKD", "新加坡元": "SGD", "澳元": "AUD", "加元": "CAD",
}
_CURRENCY = "|".join(_CURRENCY_NAMES) + r"|[A-Z]{3}"
_AMOUNT = re.compile(
    rf"(?:(?P<prefix>{_CURRENCY})\s*)?"
    r"(?P<number>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,16})(?:\.[0-9]{1,2})?)"
    rf"\s*(?P<scale>[万亿])?\s*(?:元|(?P<suffix>{_CURRENCY}))?\s*(?:整)?",
)

_BREAK = re.compile(r"(?<=[。！？；;!?])|\n|(?<=\.)\s+(?=[A-Za-z])")
_NONOPERATIVE = re.compile(
    r"仅供参考|样张|范例|(?:预算|草案|模板|预填|建议稿)(?:显示|列示|拟定|建议|内容|中|约定|规定|[：:])|"
    r"(?:建议|示例|单方预填|未采纳)(?:付款|支付|违约|于|在|为|按)|"
    r"(?:尚待|另行)确认(?:付款|支付)安排|(?:付款|支付)[^，。；;]{0,10}的建议"
)
_PAY_VERB = r"付清|结清|支付|付款|预付|汇付|电汇|划拨|兑付|解付|汇款|转账|结算|拨付|付讫|划入|汇至|汇入|拨入"
_PAY_ACTION = re.compile(
    rf"(?:\b(?:pay|remit|settle)\b|{_PAY_VERB})"
    r"(?!\s*(?:违约金|赔偿金|罚款|罚息|迟延利息|滞纳金|逾期利息|违约赔偿|"
    r"通知|编号|记录|安排|方式|审批|条件|凭证|证明|计划|清单|管理|要求|期限|资料|条款|时间|"
    r"the\s+(?:late\s+)?(?:fee|penalty|damages)|damages?|penalt(?:y|ies)))",
    re.IGNORECASE,
)
_PAY_LABEL = re.compile(r"^(?:第?[一二三四五六七八九十\d]+[期阶段]\s*)?(?P<action>付款|支付|结算)(?:期限|时间|条件)?(?:\s*[:：]|为)")
_PAY_REFERENCE = re.compile(r"\b(?:without|no)\s*$|(?:未(?:按时|按期|能|及时)?|拖欠|逾期|迟延)\s*$", re.IGNORECASE)
_BREACH_ACTION = re.compile(
    r"(?:不(?:得|予|再)?|无[须需]|免于)?(?:支付|计付|给付|扣除|收取|免收|计收|计取)\s*"
    r"(?:[^,，。；;]{0,24}?)(?:违约金|罚款|罚息|滞纳金|赔偿金)|"
    r"(?:不(?:得|予|再)?|无[须需]|免于|免除)?承担[^,，。；;]{0,24}?责任|"
    r"(?:无[须需]|不(?:得|予|再)?|免于)?(?:赔偿|补偿|赔付)(?!\s*(?:的)?(?:责任|范围|上限|金额|数额|总额|限额))|"
    r"(?:不得超过|不超过|构成(?:重大|严重|根本)?违约|补救|整改|重新交付)|"
    r"\b(?:not\s+)?(?:pay\s+(?:(?:the|an?|any|all|late|agreed|contractual|daily)\s+){0,4}(?:damages?|fees?|penalt(?:y|ies))|"
    r"compensate|indemnify|remedy|repair|replace|be\s+liable)\b",
    re.IGNORECASE,
)
_IMPLICIT_BREACH_RULE = re.compile(
    r"(?:未|未能|没有)(?:按时|如约|按期|及时)?(?:交货|交付|履约|付款|支付|完成服务)"
    r"[^。；;]{0,28}(?<!不)(?:应当|应|须|必须)\s*(?:赔偿|承担违约责任|支付违约金)",
)
_ROLE = r"甲方|乙方|丙方|买方|卖方|采购方|供货方|供应方|供应商|发包方|承包方|委托方|受托方|违约方|守约方|任何一方|任一方|双方"
_SUBJECT = re.compile(
    rf"(?:^|\s)(?P<subject>{_ROLE}|\b(?:the\s+)?(?:buyer|seller|supplier|contractor|either party|each party)\b)"
    r"\s*(?:应当|应|必须|须|需|不得|无需|无须|可(?=以)|shall\b|must\b|will\b|may\b|is\s+required)",
    re.IGNORECASE,
)
_DIRECT_SUBJECT = re.compile(rf"^(?:由\s*)?(?P<subject>{_ROLE})(?:\s*(?:均|都|仍|将))*\s*$")
_CONDITION = re.compile(
    r"(?:自|在|于)?\s*(?:收到|签收|取得|接到|送达|验收|交付|交货|到货|签署|签订|签章|合同生效|开票|付款|结算|质保期届满|质保期满|完成调试)"
    r"[^,，。；;]{0,32}?(?:之日起|日起|之后|之前|后|前|时)",
)
_EN_CONDITION = re.compile(
    r"\b(?:after|upon|before)\s+(?:the\s+)?"
    r"(?:receipt|receiving|delivery|receipts|acceptance|signing|execution|issuance|written notice)"
    r"(?:\s+(?:of|the|an?|written|valid|invoice|invoices|goods|notice|agreement|contract)){0,7}\b",
    re.IGNORECASE,
)
_CONDITION_FRAGMENT = re.compile(r"^(?:如果|若|如|当|一旦|经).{1,70}$|^.{2,70}(?:的|之日起|后|前|时)$")
_CONDITION_EVENT = re.compile(r"验收|发票|签署|签订|生效|交付|交货|到货|收货|逾期|延期|违反|违约|迟延|付款|通知|结算")
_EN_CONDITION_FRAGMENT = re.compile(r"^(?:if|when|upon|after|before)\s+.{1,75}$", re.IGNORECASE)
_EN_CONDITION_EVENT = re.compile(r"\b(?:late|deliver\w*|receipt|invoice|acceptance|breach\w*|default\w*)\b", re.IGNORECASE)
_DELEGATION = re.compile(r"(?:要求|委托|通知|督促|由)(?:\s*)(?:" + _ROLE + r")|\b(?:ask|require|appoint)\s+(?:the\s+)?(?:buyer|seller|supplier)\b", re.IGNORECASE)
_CHINESE_DIGITS = {character: index for index, character in enumerate("零一二三四五六七八九")}
_CHINESE_DIGITS.update({"〇": 0, "两": 2})
_CHINESE_SCALES = {"十": 10, "百": 100, "千": 1000}
_TIME = re.compile(
    r"(?<![\d年月一二两三四五六七八九十百千零〇])"
    r"(?P<number>\d{1,4}|[一二两三四五六七八九十百千零〇]{1,8})"
    r"\s*(?:个)?\s*(?P<unit>自然日|工作日|日历日|小时|天|日|月|年)\s*(?:之)?内",
)
_EN_TIME = re.compile(
    r"\bwithin\s+(?P<number>\d{1,4})\s+"
    r"(?P<unit>business days?|working days?|calendar days?|days?|months?|years?|hours?)\b",
    re.IGNORECASE,
)
_TRIGGER_AFTER_PERIOD = re.compile(
    r"^\s*(?:仍)?(?:未|没有|未能|不)(?:及时|按时|按期|按约|完成|进行|予以)*"
    r"(?:交货|交付|履行|修复|维修|退款|付款|支付|补救|改正|结清)"
    r"|^\s*(?:发生|造成|产生|形成|被发现的)|^\s*(?:without|fails? to|has not)\b",
    re.IGNORECASE,
)
_PERIOD_UNITS = {
    "工作日": "business_day", "自然日": "calendar_day", "日历日": "calendar_day",
    "天": "day", "日": "day", "月": "month", "年": "year", "小时": "hour",
    "business day": "business_day", "working day": "business_day",
    "calendar day": "calendar_day", "day": "day", "month": "month", "year": "year", "hour": "hour",
}


def _normalize_value(field, value):
    value = unicodedata.normalize("NFKC", value).strip(" \t。")
    if not value or _BLANK.fullmatch(value):
        return {}
    if field == "number":
        return {field: value} if re.fullmatch(r"[\w()〔〕【】./-]{1,100}", value) else {}
    if field == "kind":
        category = category_of(value)
        return {field: category} if category else {}
    if field in {"signed_on", "expires_on"}:
        match = _DATE.fullmatch(value)
        if match:
            try:
                return {field: date(*(int(match[name]) for name in ("year", "month", "day"))).isoformat()}
            except ValueError:
                pass
        return {}
    if field == "currency":
        currency = _CURRENCY_NAMES.get(value, value.upper())
        return {field: currency} if re.fullmatch(r"[A-Z]{3}", currency) else {}
    if field != "amount":
        return {field: value}
    # Financial upper-case integers are accepted only with explicit yuan and whole-amount marks.
    upper = re.fullmatch(r"(人民币)?([零壹贰叁肆伍陆柒捌玖拾佰仟]{1,12})(万|亿)?[圆元]整", value)
    if upper:
        normalized = upper[2].translate(str.maketrans("壹贰叁肆伍陆柒捌玖拾佰仟", "一二三四五六七八九十百千"))
        if not re.fullmatch(r"(?:[一二三四五六七八九]千)?(?:零?[一二三四五六七八九]百)?"
                            r"(?:零?[一二三四五六七八九]?十)?(?:零?[一二三四五六七八九])?", normalized):
            return {}
        amount = _period_number(normalized)
        if not amount:
            return {}
        value = (upper[1] or "") + str(amount) + (upper[3] or "") + "元"
    match = _AMOUNT.fullmatch(value)
    if not match or (match["prefix"] and match["suffix"] and match["prefix"] != match["suffix"]):
        return {}
    result = Decimal(match["number"].replace(",", "")) * {None: 1, "万": 10_000, "亿": 100_000_000}[match["scale"]]
    if result > Decimal("9999999999999999.99"):
        return {}
    currency = match["prefix"] or match["suffix"]
    fields = {"amount": format(result.quantize(Decimal(".01")), "f")}
    if currency:
        fields["currency"] = _CURRENCY_NAMES.get(currency, currency)
    return fields


def _source(chunk, text):
    return {"chunk_id": str(chunk.id), "page": chunk.page, "source_kind": chunk.source_kind,
            "source_anchor": chunk.source_anchor, "text": text}


def _candidate_id(kind, value, source):
    token = json.dumps([_CANDIDATE_NAMESPACE, kind, value, source["chunk_id"], source["text"]], ensure_ascii=False)
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _period_number(raw):
    if raw.isdecimal():
        return int(raw)
    if not any(character in _CHINESE_SCALES for character in raw):
        return int("".join(str(_CHINESE_DIGITS[character]) for character in raw))
    total = 0
    pending = None
    previous_scale = 10_000
    for character in raw:
        if character in _CHINESE_DIGITS:
            if pending not in (None, 0):
                return None
            pending = _CHINESE_DIGITS[character]
            continue
        scale = _CHINESE_SCALES[character]
        if scale >= previous_scale or pending == 0 or (pending is None and scale != 10):
            return None
        total += scale * (pending if pending is not None else 1)
        pending = None
        previous_scale = scale
    # Colloquial abbreviations such as "一百二" have no unambiguous final place value.
    if pending and previous_scale > 10 and not re.search(r"[零〇][一二两三四五六七八九]$", raw):
        return None
    return total + (pending or 0)


def _period(part):
    values = set()
    for pattern in (_TIME, _EN_TIME):
        for match in pattern.finditer(part):
            if _TRIGGER_AFTER_PERIOD.search(part[match.end():]):
                continue
            number = _period_number(match["number"])
            if number is not None:
                values.add((number, _PERIOD_UNITS[match["unit"].casefold().removesuffix("s")]))
    return next(iter(values)) if len(values) == 1 else (None, None)


def _payment_action(part):
    liabilities = list(_BREACH_ACTION.finditer(part))
    for action in _PAY_ACTION.finditer(part):
        if (not _PAY_REFERENCE.search(part[:action.start()])
                and not any(item.start() <= action.start() < item.end() for item in liabilities)):
            return action
    return None


def _conditional_fragment(text):
    return ((_CONDITION_FRAGMENT.fullmatch(text) and _CONDITION_EVENT.search(text))
            or (_EN_CONDITION_FRAGMENT.fullmatch(text) and _EN_CONDITION_EVENT.search(text)))


def _clause_details(sentence, topic):
    parts = [part.strip() for part in re.split(r"[,，]", sentence)]
    action = None
    index = len(parts) - 1
    labeled = _PAY_LABEL.match(parts[0]) if topic == "payment" else None
    for index, part in enumerate(parts):
        action = _payment_action(part) if topic == "payment" else _BREACH_ACTION.search(part)
        if action:
            break
    if topic == "payment":
        # A late-payment trigger leading to a liability is not itself a payment deadline.
        if not action and not labeled:
            return None
        if not labeled and action and action.group() in {"付款", "支付"} and not _SUBJECT.search(parts[index]):
            has_time = _period(parts[index])[0] is not None
            if not has_time and (any(_BREACH_ACTION.search(part) for part in parts[index + 1:]) or parts[index].endswith("的")):
                return None

    if not action and labeled:
        index = 0
    part = parts[index]
    prefix = part[:action.start()] if action else part
    subject = _DIRECT_SUBJECT.fullmatch(prefix)
    if subject is None and not _DELEGATION.search(prefix):
        subject = _SUBJECT.search(prefix)
    condition = next((text for text in reversed(parts[:index])
                      if _conditional_fragment(text)), None)
    if not condition:
        local_condition = _CONDITION.search(part) or _EN_CONDITION.search(part)
        condition = local_condition.group().strip() if local_condition else None
    period, unit = _period(part) if action or labeled else (None, None)
    if topic == "payment" and action and index and not period and not _TIME.search(part):
        prior = parts[index - 1]
        trigger = _CONDITION.search(prior)
        if (trigger and _TIME.fullmatch(prior[trigger.end():].strip())
                and not _PAY_REFERENCE.search(prior) and not re.search("未|未能|不予|不得|迟延|违约|逾期|没有", prior)):
            period, unit = _period(prior)
            condition = prior[:trigger.end()].strip()
    action_text = labeled["action"] if labeled else None
    if action:
        action_text = action.group()
    return {"subject": subject["subject"] if subject else None, "action": action_text, "condition": condition,
            "period": period, "period_unit": unit}


_KINDS = {"采购": "procurement", "购销": "sales", "销售": "sales", "服务": "service", "租赁": "lease",
          "许可": "license", "授权": "license", "保密": "confidentiality"}
_NUMBER = r"[零〇一二两三四五六七八九十百千]{1,8}|\d{1,5}"
_NOTICE = re.compile(rf"提前\s*({_NUMBER})\s*个?(工作日|自然日|日|天|月|年)")
_RENEW = re.compile(r"(?:续约|续期|续签|续展|续订|续租|顺延|展期|延长)")
_AUTO = re.compile(r"自动\s*" + _RENEW.pattern + r"|\b(?:automatically renew|automatic renewal|renew automatically)", re.IGNORECASE)
_NEGATIVE = re.compile(r"(?:不(?:予|再|会|得|可)?|禁止|不能|无需|不得)(?:自动)?"+_RENEW.pattern+
                       r"|\b(?:not|never) (?:automatically )?renew|no automatic renewal", re.IGNORECASE)
_RATE = re.compile(rf"(?:(?<![-\d.])(\d{{1,3}}(?:\.\d{{1,5}})?)\s*[%％]|(百分|千分|万分)之({_NUMBER})|([一二三四五六七八九])成)")
_BASE = re.compile(r"(?:含税)?(?:合同总金额|合同(?:价款|总价|金额|额)|总价(?:款)?|该批货款|未付(?:金额|款项)|逾期(?:金额|款项)|应付未付款|总额)")
_STAGE = re.compile(r"(?:第[一二三四五六七八九十0-9]+期|首期款?|预付款?|进度款|尾款|余款|质保金|每批|每月)")
_DURATION = re.compile(rf"(?:续约|续签|延长|展期|顺延|续期|续展|续订|续租)(?:期限)?(?:为|期为|期)?\s*({_NUMBER})\s*个?(月|年|天|日)")


def category_of(title):
    matches = [value for key, value in _KINDS.items() if re.search(key + r"(?:合同|协议)?$", title)]
    return matches[0] if len(matches) == 1 else None


def ratio_percent(text):
    matches = list(_RATE.finditer(text))
    if len(matches) != 1:
        return None
    literal, scale, raw, tenths = matches[0].groups()
    if literal:
        percent = Decimal(literal)
    elif tenths:
        amount = _period_number(tenths)
        if amount is None:
            return None
        percent = Decimal(amount) * 10
    else:
        amount = _period_number(raw)
        if amount is None:
            return None
        percent = Decimal(amount) / {"百分": 1, "千分": 10, "万分": 100}[scale]
    return format(percent, "f") if 0 <= percent <= 100 else None


def rights(sentence, topic):
    notice = _NOTICE.search(sentence)
    subject = _SUBJECT.search(sentence)
    condition = _CONDITION.search(sentence)
    value = {"subject": subject["subject"] if subject else None,
             "condition": condition.group() if condition else None,
             "action": "续约" if topic == "renewal" else "解除",
             "period": None, "period_unit": None}
    if notice:
        value.update(notice_period=_period_number(notice[1]), notice_unit=_PERIOD_UNITS[notice[2]])
    if topic == "renewal":
        positive = _AUTO.search(_NEGATIVE.sub(" ", sentence))
        negative = _NEGATIVE.search(sentence)
        if positive and not re.search(r"(?:是否|协商|考虑).{0,4}自动续", sentence):
            value["renewal_mode"] = "automatic"
        elif negative and not positive and not re.search(r"(?:如|若|提前|通知|提出|要求|选择).{0,6}不(?:再)?续", sentence):
            value["renewal_mode"] = "nonautomatic"
        elif re.search(r"书面同意|协商|另行签|mutual consent", sentence, re.IGNORECASE):
            value["renewal_mode"] = "agreement"
        duration = _DURATION.search(sentence)
        if duration:
            value.update(period=_period_number(duration[1]), period_unit=_PERIOD_UNITS[duration[2]])
    else:
        value["action"] = "不得解除" if re.search("不得|无权|禁止|不可", sentence) else "解除或终止"
    return value


def enrich(details, sentence, topic):
    if topic not in {"payment", "breach"}:
        return
    percent = ratio_percent(sentence)
    if percent is not None:
        details["ratio_percent"] = percent
        if base := _BASE.search(sentence):
            details["calculation_base"] = base.group()
        if topic == "breach" and re.search(r"每日|每天|每逾期一日|按日", sentence):
            details["frequency"] = "day"
    if topic == "payment":
        if stage := _STAGE.search(sentence):
            details["stage"] = stage.group()
        if not details["period"] and "," in sentence and not re.search(r"或|每月|下月|次月|逾期|未付款", sentence):
            prefix = sentence.split(",")[0]
            if re.search(r"(?:后|起).{0,12}内$", prefix):
                details["period"], details["period_unit"] = _period(prefix)
                if details["period"] is not None:
                    details["condition"] = prefix


def extract_structured(chunks):
    """Return immutable, assessable suggestions for already scoped version chunks."""
    fields, clauses, seen, hints = {}, [], set(), []
    for chunk in chunks:
        body = _quote_body(chunk.text)
        for line in body.splitlines():
            if _NONOPERATIVE.search(line) or is_nonoperative(line):
                continue
            heading = line.strip()
            category = category_of(heading) if len(heading) <= 48 else None
            if category and not re.search(r"[:：|，。；;]", heading):
                source = _source(chunk, heading)
                identifier = _candidate_id("kind", category, source)
                if identifier not in seen:
                    fields.setdefault("kind", []).append({"id": identifier, "value": category, "source": source})
                    seen.add(identifier)
            for match in _FIELD.finditer(line):
                source = _source(chunk, match.group().strip())
                label = match["label"].casefold()
                role = label in _ROLE_HINTS
                values = _normalize_value("role" if role else _FIELD_LABELS[label], match["value"])
                if role and values or ("amount" in values and "currency" not in values and
                                       re.search(r"[元圆](?:整)?[。\s]*$", match["value"])):
                    hint = {"kind": "party" if role else "currency", "label": label,
                            "value": values["role"] if role else None, "source": source}
                    key = _candidate_id("hint", [label, hint["value"]], source)
                    if key not in seen:
                        hints.append({"id": key, **hint})
                        seen.add(key)
                if role:
                    continue
                for field, value in values.items():
                    identifier = _candidate_id(field, value, source)
                    if identifier not in seen:
                        fields.setdefault(field, []).append({"id": identifier, "value": value, "source": source})
                        seen.add(identifier)

        for quote in _BREAK.split(body):
            quote = quote.strip()
            sentence = unicodedata.normalize("NFKC", quote)
            if not sentence or _NONOPERATIVE.search(sentence) or is_nonoperative(sentence):
                continue
            for topic in ("payment", "breach", "renewal", "termination"):
                payment_period = topic == "payment" and _PAY_LABEL.match(sentence) and _period(sentence)[0] is not None
                explicit_remedy = topic == "breach" and _IMPLICIT_BREACH_RULE.search(sentence)
                if not (payment_period or explicit_remedy or _CLAUSE_MATCHERS[topic](sentence)):
                    continue
                details = _clause_details(sentence, topic) if topic in {"payment", "breach"} else rights(sentence, topic)
                if details:
                    enrich(details, sentence, topic)
                if details is None:
                    continue
                source = _source(chunk, quote)
                identifier = _candidate_id(topic, details, source)
                if identifier not in seen:
                    clauses.append({"id": identifier, "topic": topic, **details, "source": source})
                    seen.add(identifier)
    if "currency" in fields:
        hints = [hint for hint in hints if hint["kind"] != "currency"]
    return {"schema_version": EXTRACTION_VERSION, "fields": fields, "clauses": clauses, "review_hints": hints}
