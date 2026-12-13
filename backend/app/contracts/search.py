"""Version-scoped retrieval for the contract workspace."""

import re
import unicodedata
from collections.abc import Callable
from math import isfinite

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from ..knowledge.keyword_tokenizer import tokenize_chinese
from ..knowledge.retrieval.hybrid_retriever import create_hybrid_retriever
from ..knowledge.retrieval.milvus_store import VectorStoreUnavailable
from ..knowledge.retrieval.rerank_retriever import RerankRetriever
from ..security.retrieval_scope import RetrievalScope
from .models import select_version_chunks


FETCH_LIMIT = 12
EVIDENCE_LIMIT = 4
_PAYMENT = re.compile(
    r"付款|付钱|付清|付讫|结清|打款|支付|结算|价款|货款|款项|汇款|汇付|转账|预付|尾款|首款|分期|月结|划拨|兑付|解付|拨付|付讫|(?:对价|费用|款项).{0,20}(?:汇至|汇入|划入|拨入)|"
    r"\b(?:payment|payable|pay|remit|prepayment|installments?)\b",
    re.IGNORECASE,
)
_PAYMENT_DETAIL = re.compile(
    r"应|须|必须|需要|于|按照|之前|之后|届满|验收|发票|收到|预付|"
    r"分期|月结|银行|转账|汇款|电汇|一次性|工作日|营业日|自然日|当日|次日|日内|天内|月底|月末|自然月|次月|每月|[0-9]|"
    r"\b(?:within|after|before|due|shall|will|invoice|bank|transfer)\b",
    re.IGNORECASE,
)
_ABSENCE = re.compile(
    r"(?:无|没有|未(?:明确|另行)?(?:约定|列明|规定|列出|包含|涉及)?|不(?:包含|涉及|设))"
    r"\s*(?:任何|单独|相关|具体|明确的?)?\s*(?:付款|支付|结算)"
    r"(?:的)?(?:期限|时间|日期|安排|条件|方式|条款|约定)|"
    r"\bno\s+payment\s+(?:terms?|schedule|arrangement)\b",
    re.IGNORECASE,
)
_NON_COMMITMENT = re.compile(
    r"(?:不(?:代表|表示|意味着|构成)|(?:不能|不得)(?:据此|因此)?(?:视为|推定|认定))"
    r"[^。！？；;,，\n]{0,48}(?:付款|支付|结算|付清)"
)
_RENEWAL_TERM = r"(?:续约|续签|续订|续展|续期|续租(?!金|费|价|款))"
_RENEWAL_EN = r"\b(?:renew(?:s|ed|al|als|ing|able)?|non[- ]renewal)\b"
_RENEWAL_TOPIC = re.compile(fr"{_RENEWAL_TERM}|{_RENEWAL_EN}", re.IGNORECASE)
_ANCILLARY_TERM = r"(?:保险(?:单|期)?|保单|质保(?:期)?|保修(?:期)?|证书|执照|许可证)(?:的?有效期)?"
_ANCILLARY_EN = r"(?:insurance(?: polic(?:y|ies))?|warrant(?:y|ies)|certificates?|licen[cs]es?)"
_ANCILLARY_RENEWAL = re.compile(
    fr"{_ANCILLARY_TERM}(?:(?:到期|届满|期满)(?:后)?)?\s*(?:(?:应|须|需|可以|可|允许|不得|不|自动|将|申请|办理)\s*){{0,4}}{_RENEWAL_TERM}|"
    fr"{_RENEWAL_TERM}\s*{_ANCILLARY_TERM}|"
    fr"\b{_ANCILLARY_EN}\b(?:\s+(?:period|will|may|must|shall|can|be|not|automatically|is|to)){{0,5}}\s+{_RENEWAL_EN}|"
    fr"{_RENEWAL_EN}\s+(?:(?:the|an?|our|of)\s+){{0,2}}{_ANCILLARY_EN}\b",
    re.IGNORECASE,
)
_CONTRACT_TERM = (
    r"(?:(?:合同|协议)(?:的)?(?:期限|有效期|服务期|履行期)|(?:合同|协议)[，,\s]*(?:期满|(?:期限|期)?届满|到期)(?:后)?)"
)
# A bare "延长" can modify delivery, warranty or payment dates. For an implicit
# term, require the contract/lease itself as subject and a complete time phrase.
_EXTENSION_SUBJECT = r"(?:(?:本|该|原|此)(?:合同|协议)|(?:^|[,，:：\s])(?:合同|协议|租期|租赁期限))"
_EXTENSION_DECISION = r"(?:(?:将|可|应)\s*)?(?:不再|不得|不)?自动(?:延长|顺延|展期)"
_EXTENSION_END = r"(?:\s*[零〇一二两三四五六七八九十百千半\d]+\s*个?(?:月|年|天|日))?(?=\s*(?:$|[。；;,.，、！？?!]|并|且))"
_EXTENSION_QUESTION = re.compile(
    rf"{_EXTENSION_SUBJECT}\s*(?:是否|会不会|能否|会)?\s*(?:会|可)?{_EXTENSION_DECISION}(?:多久|多长时间|吗)?{_EXTENSION_END}"
)
_CONTRACT_EXTENSION = re.compile(
    rf"{_EXTENSION_SUBJECT}\s*{_EXTENSION_DECISION}{_EXTENSION_END}|"
    r"(?:^|[，,:：])\s*(?:(?:本|该)?(?:合同|协议)(?:的)?)?有效期(?:限)?(?:届满|期满|到期)(?:后)?"
    r"\s*(?:自动|不自动|不再自动)(?:延长|顺延|展期)(?=\s*[零〇一二两三四五六七八九十百千半\d])|"
    fr"{_CONTRACT_TERM}[，,\s]*(?:(?:可|可以|能|能否|是否|会|不|不得|自动|仍|将|须|应|再|获准|"
    r"(?:如|若)(?:双方)?(?:欲|拟|有意|需要)|双方书面同意后|经双方(?:书面)?(?:同意|协商)(?:一致)?后|双方协商(?:一致)?后)\s*){0,4}"
    r"(?:顺延|展期|延长|延期|延续|继续履行|继续有效|继续合作)(?!\s*(?:交付|交货|付款|发票|质保|保密|结算|争议))|"
    r"(?:顺延|展期|延长|延期|延续)(?:本|该|原)?(?:合同|协议)(?:的)?(?:期限|有效期|服务期|履行期)|"
    r"(?:合同|协议)\s*(?:(?:是否|能否|可|可以|自动|不得|办理)\s*){0,3}展期|"
    r"\b(?:extend (?:this |the )?(?:agreement|contract)(?: term)?|"
    r"(?:the )?(?:contract|agreement)(?: term)? (?:may |shall |will |automatically |not |be ){0,4}"
    r"extend(?:s|ed)?(?!\s+(?:(?:the |any |an? )?(?:delivery|payment|confidentiality|warranty))))\b",
    re.IGNORECASE,
)
_RENEWAL_ABSENCE = re.compile(
    rf"未(?:明确|约定|规定|同意|确认)(?:是否)?(?:本|该|原|此)?(?:合同|协议|租期|租赁期限)(?:是否)?{_EXTENSION_DECISION}|"
    fr"(?:无|没有|未(?:明确|另行|具体)?(?:约定|明确|规定|注明|列明|列出|说明|包含)|不(?:包含|涉及|设))"
    fr"\s*(?:(?:任何|单独|相关|具体|明确)的?|是否|可以|自动|可)*\s*{_RENEWAL_TERM}|"
    fr"{_RENEWAL_TERM}(?:事项|事宜|规则|方式|条件|期限|条款|安排)?(?:未|尚未)(?:约定|明确|规定|列明|说明)|"
    fr"未(?:就|对)(?:是否)?(?:自动)?{_RENEWAL_TERM}[^。！？；;,，\n]{{0,12}}(?:达成一致|达成协议|取得同意)|"
    fr"(?:不(?:代表|表示|意味着|构成)|(?:不能|不得)(?:据此)?(?:视为|推定|认定))"
    fr"[^。！？；;,，\n]{{0,36}}{_RENEWAL_TERM}|"
    r"\bno\s+(?:automatic\s+)?renewal\s+(?:terms?|clauses?|provisions?|arrangement)\b",
    re.IGNORECASE,
)
_RENEWAL_SUBJECT = fr"{_RENEWAL_TERM}(?!\s*(?:费(?:用|率)?|价(?:格|款)|金额|报价|发票|账单|付款|款项|记录|清单))"
_RENEWAL_RULE = re.compile(
    fr"(?:双方|各方|任一方)(?:均)?(?:应|可|可以|需|须|有权)(?:在|于)?[^。；;\n]{{0,24}}"
    fr"(?:共同|另行|书面)?协商(?:一致后)?{_RENEWAL_SUBJECT}(?:本|该)?(?:合同|协议|合约)|"
    fr"(?:双方|各方)(?:应当|必须|须|应|需)?(?:另行|书面)?(?:协商|约定){_RENEWAL_SUBJECT}|"
    fr"(?:自动|不再|不得|不予|不|禁止|允许|可以|可|能|有权|无权|方可|予以|将|同意|有意|拟|欲|申请)"
    fr"\s*(?:(?:另行|书面|自动|办理|选择|申请|要求)\s*){{0,2}}{_RENEWAL_SUBJECT}|"
    fr"{_RENEWAL_SUBJECT}\s*(?:期(?:限|间)?|事宜|事项|申请|意向|条件|通知|安排)?\s*(?:(?:以|需|须|应|仅|必须|不得)"
    r"|(?:由)?双方(?:另行)?(?:协商|书面同意|签订)|(?:为|至|计|不得超过|不超过)?\s*[零〇一二两三四五六七八九十百千半\d]+\s*(?:个?月|年|个?工作日|天|日))|"
    fr"{_RENEWAL_SUBJECT}[^。！？；;\n]{{0,42}}(?:书面(?:通知|同意|确认)|通知(?:对方|另一方|甲方|乙方)|另行(?:协商|签订)|提前\s*[零〇一二两三四五六七八九十百千\d]+)|"
    r"\b(?:may|shall|will|must|cannot|automatically|can)\s+(?:(?:not|be|automatically)\s+){0,3}renew(?:s|ed)?\b"
    r"(?!\s+(?:(?:the |any |an? )?(?:certificate|licen[sc]e|warranty|insurance)))|"
    r"\b(?:automatic(?:ally)? renewal|renewal (?:requires|is subject to|is not permitted|for|period)|"
    r"(?:non[- ]renewal|renewal)[^.?!;]{0,45}\b(?:written notice|mutual consent))\b",
    re.IGNORECASE,
)
_CLAUSE_BREAK = re.compile(r"[。！？!?；;\n]|(?<=\.)\s+(?=[A-Za-z])")
_CLAUSE_EXCEPTION_BREAK = re.compile(r"[,，]\s*(?=但|然而|不过)")
_NONBINDING_CLAUSE = re.compile(
    r"(?:仅(?:为|属|系)|仍为|属于)(?:内部|讨论|磋商|征求意见|未定)?(?:草案|草稿|讨论稿|意向稿|参考意见)|"
    r"(?:不构成|并非)(?:任何|有效|正式|双方)?(?:违约责任|付款|续约|解除|终止)(?:的)?(?:约定|条款|承诺)|"
    r"仅(?:供|用[于作])|(?:系|是|属于|为)(?:排版|格式|参考|编制|填写|印刷)?(?:示例|样张|模板|范例)|"
    r"不(?:作为本(?:合同|协议)(?:的)?依据|作(?:为)?承诺|具有合同约束力)|并非(?:双方|合同)(?:的)?约定|"
    r"\b(?:for (?:reference|illustration|display) only|(?:sample|template) text|non[- ]binding)\b",
    re.IGNORECASE,
)
_CONTRACT_OBJECT = r"(?:(?:本|该|原|主|补充|采购|服务|框架)\s*){0,3}(?:合同|协议|合约)"
_TERMINATION_ACTION = r"(?:解除|解约|终止)"
_TERMINATION_TOPIC = re.compile(
    fr"解除|解约|提前终止|{_CONTRACT_OBJECT}[^,，。；;\n]{{0,24}}终止|终止\s*{_CONTRACT_OBJECT}|"
    r"终止(?:的)?(?:权利|权|条件|条款|通知|效力|后果|程序|安排)|"
    r"\bterminat(?:e[sd]?|ing|ion)\b",
    re.IGNORECASE,
)
_ANCILLARY_TERMINATION = re.compile(
    r"(?:解除|终止)\s*(?:该|本|旧|临时)?(?:通行证|门禁|账号|帐户|账户|权限|保险|保单|质保|保修|许可|"
    r"授权|抵押|担保|质押|工单|供货(?!合同)|巡检|付款|结算|争议|冻结|查封|扣押|风险预警)|"
    r"(?:通行证|保单|质保|保修|许可|授权|保险)(?:期)?\s*(?:(?:应|须|需|可|将|会|自动|提前)\s*){0,4}终止|"
    r"\bterminat(?:e[sd]?|ing|ion of)\s+(?:(?:the|any|an?)\s+)?(?:access|credentials|account|warranty|insurance|license)\b",
    re.IGNORECASE,
)
_TERMINATION_ABSENCE = re.compile(
    r"(?:没有|无(?=\s*(?:任何|单独|提前|合同|解除|终止|解约))|未(?:单独|另行|明确)?(?:约定|规定|载明|列明|明确))"
    fr"[^。；;\n]{{0,24}}{_TERMINATION_ACTION}(?:的)?(?:条件|条款|方式|通知|程序|约定|安排)?|"
    fr"{_TERMINATION_ACTION}(?:条件|事项|条款|程序|安排)\s*(?:未|尚未)(?:约定|明确|规定|列明)|"
    r"\bno\s+(?:early\s+)?termination\s+(?:clause|terms?|provisions?)\b",
    re.IGNORECASE,
)
_TERMINATION_RULE = re.compile(
    r"(?:有权|可以|可|应当|应|须|必须)(?:提前\s*[零〇一二两三四五六七八九十百千\d]{1,6}\s*个?(?:日|天|工作日|自然日|月))?"
    r"(?:以|通过|发出|送达|寄发|提交|向对方发出)?书面通知(?:对方|甲方|乙方)?(?:的方式|后)?"
    fr"(?:单方|提前|立即)?{_TERMINATION_ACTION}{_CONTRACT_OBJECT}|"
    r"(?:有权|无权|方可|可以|可|不得|不可|禁止|必须|应当|应|须|会|将|拟|欲|自动|即行?|予以)"
    fr"\s*(?:(?:单方|提前|自行|立即|书面|要求|自动|依法|不)\s*){{0,4}}{_TERMINATION_ACTION}|"
    fr"{_TERMINATION_ACTION}\s*(?:{_CONTRACT_OBJECT})?(?:的)?\s*(?:权(?:利)?|条件|程序|通知|生效)"
    r"[^。；;\n]{0,40}(?:需|须|应|必须|不得|仅|为|以|经|书面|送达|提前)|"
    fr"{_TERMINATION_ACTION}\s*(?:{_CONTRACT_OBJECT})?\s*(?:须|必须|应当|需要|以双方|需经)|"
    fr"(?:可以|可|应|须|必须)\s*(?:签署|签订|达成)\s*(?:书面)?协议\s*{_TERMINATION_ACTION}|"
    fr"{_TERMINATION_ACTION}(?:合同|协议|合约)?(?:的)?(?:后|时|发生时)"
    r"[^。；;\n]{0,55}(?:应|须|不得|仍|返还|归还|移交|结算|生效)|"
    fr"(?:自[^。；;\n]{{0,30}}(?:之日|日起|届满时)|经双方[^。；;\n]{{0,25}}(?:一致|同意|签字))"
    fr"[^。；;\n]{{0,14}}{_TERMINATION_ACTION}|"
    r"\b(?:may|shall|must|will|cannot|can)\s+(?:(?:not|be|automatically|immediately)\s+){0,3}terminat(?:e|ed)\b|"
    r"\b(?:shall|must|will|may)\b[^.!?;]{0,85}\b(?:notice (?:of|before) termination|before terminating)\b|"
    r"\b(?:on|upon|after) termination\b[^.!?;]{0,70}\b(?:shall|must|will|remain|survive)\b|"
    r"\btermination\s+(?:requires|takes effect|is (?:permitted|prohibited|effective|subject to))\b",
    re.IGNORECASE,
)
_BREACH_LIABILITY = re.compile(
    r"违约(?:责任|金|赔偿|处理|认定|后果|处罚|条款)|损害赔偿|损失赔偿|赔偿(?:的)?(?:责任|范围|上限)|"
    r"责任上限|责任限制|免责|滞纳金|逾期(?:利息|罚款|罚息)|赔偿多少|如何赔偿|怎么赔偿|"
    r"\b(?:damages|penalt(?:y|ies)|liabilit(?:y|ies)|remedies|late fees?|default interest)\b",
    re.IGNORECASE,
)
_BREACH_EVENT = re.compile(
    fr"{_BREACH_LIABILITY.pattern}|违约|违反[^。；;\n]{{0,25}}(?:义务|约定|条款|保证|限制|承诺)|"
    r"逾期|拖欠|迟延|超过(?:双方)?约定(?:的)?(?:交付|交货|到货|付款|履行)(?:期限|日期)|"
    r"未按(?:时|期|约定)(?:交货|交付|履行|付款)|\b(?:breach(?:es|ed|ing)?|non[- ]performance|default(?:s|ed)?|late deliver(?:y|ies))\b",
    re.IGNORECASE,
)
_BREACH_ABSENCE = re.compile(
    r"(?:没有|无(?=\s*(?:任何|单独|违约|赔偿|责任))|未(?:单独|另行|明确)?(?:约定|规定|载明|列明|明确))"
    r"[^。；;\n]{0,20}(?:违约责任|违约金|赔偿(?:方式|责任|数额)|责任上限)|"
    r"(?:违约责任|违约金|赔偿(?:方式|责任|数额))(?:\s*(?:未|尚未)(?:约定|明确|规定|列明)|"
    r"\s*(?:有待|须|需|由双方)?\s*另行(?:协商|约定))|"
    r"\bno\s+(?:breach|damages|liability|penalty)\s+(?:clause|terms?|provisions?)\b",
    re.IGNORECASE,
)
_BREACH_RULE = re.compile(
    r"(?:视为|构成|属于|认定为)\s*(?:严重|重大|根本|实质性)?违约|"
    r"(?:承担|免除|免于|不负)\s*(?:相应|相应的|全部|任何|连带|该项|本项|实际|赔偿)?\s*(?:违约责任|赔偿责任)|"
    r"(?:违约金|滞纳金|罚息|逾期罚款)(?!\s*(?:栏|备注|表|编号|索引))[^。；;\n]{0,38}"
    r"(?:应|须|必须|为|按|以|计算|支付|不超过|计收|不计|每日|每周|不予|免收)|"
    r"(?:支付|付给|承担|计付|给付|扣除|收取|赔付|补偿|赔偿|免收|免付|不计|不予计收)"
    r"[^。；;\n]{0,42}(?:违约金|罚款|罚息|滞纳金|赔偿金|损失|费用)|"
    r"(?:应|须|必须|应当|可|不得|不再|无需|无须|不必)\s*(?:另行|及时|全额|足额|另)?\s*(?:赔偿|补偿|赔付)|"
    r"(?:赔偿(?:的)?(?:责任|金额|范围|上限|总额)|责任(?:限额|上限|限制))"
    r"[^。；;\n]{0,38}(?:不超过|以|为|限于|不得超过|仅|除外)|"
    r"(?:应|须|必须)[^。；;\n]{0,36}(?:补救|改正|纠正|整改|返修|维修|重作|更换|重新交付)|"
    r"\b(?:shall|must|will|may|cannot|does not|is not required to)\b[^.!?;]{0,76}"
    r"\b(?:pay|owe|compensate|repair|cure|remedy|replace|indemnify|liable|exceed|constitute)\b|"
    r"\b(?:damages|liability|penalty)\s+(?:is|are)\s+(?:capped|limited|waived|excluded|calculated)\b",
    re.IGNORECASE,
)
_BREACH_DEFINITION = re.compile(r"违约(?:情形|情节|行为|的?认定)|(?:何种|何时|哪种|什么).*违约|违约.*(?:怎么办|后果|如何处理)")


def is_payment_question(question: str) -> bool:
    return bool(_PAYMENT.search(unicodedata.normalize("NFKC", question)))


def is_renewal_question(question: str) -> bool:
    normalized = _ANCILLARY_RENEWAL.sub(" ", unicodedata.normalize("NFKC", question))
    return bool(_RENEWAL_TOPIC.search(normalized) or _CONTRACT_EXTENSION.search(normalized)
                or _EXTENSION_QUESTION.search(normalized))


def is_termination_question(question: str) -> bool:
    normalized = unicodedata.normalize("NFKC", question)
    return bool(_TERMINATION_TOPIC.search(_ANCILLARY_TERMINATION.sub(" ", normalized)))


def is_breach_question(question: str) -> bool:
    normalized = unicodedata.normalize("NFKC", question)
    if _BREACH_LIABILITY.search(normalized) or _BREACH_DEFINITION.search(normalized):
        return True
    return bool(_BREACH_EVENT.search(normalized) and not is_termination_question(normalized)
                and re.search(r"违约|\b(?:breach|non[- ]performance|default)\b", normalized, re.IGNORECASE))


def _quote_body(text: str) -> str:
    lines = text.split("\n", maxsplit=3)
    if len(lines) == 4 and all(
        line.startswith(prefix)
        for line, prefix in zip(lines[:3], ("文档：", "章节：", "页码："), strict=True)
    ):
        return lines[3].strip()
    return text.strip()


_ILLUSTRATION = re.compile(
    r"(?:仅供|仅用于|仅作|不具(?:有)?约束力|没有合同约束力|不作承诺|单方预填|系统默认生成|"
    r"并非双方(?:的)?(?:书面)?约定|未(?:被|经)?(?:双方)?(?:正式)?采纳|未写入本(?:合同|协议)|"
    r"不产生.{0,8}付款|(?:预算|测算|草案|预测表|示范|样张|范例|模板|参考格式)(?:中|条款|内容|文本|建议|列示|约定|[：:]))"
)
_TRANSFER = re.compile(r"(?:划拨|兑付|解付|拨付|划入|汇至|汇入|拨入)")
_CONSIDERATION = re.compile(r"(?:对价|款项|价款|费用|首款|款额|货款|预付|尾款|应收|应付|款|酬金|报酬)")
_PENALTY_ONLY = re.compile(
    r"(?:支付|付款|缴纳|给付|计付)(?:相应的?|约定的?|一笔|双方约定的)?"
    r"(?:\s*[零〇一二两三四五六七八九十百千万亿\d.]+\s*(?:元|美元|%)的?)?(?:违约金|赔偿|罚息|滞纳金|罚款)"
)
_PAYMENT_BREACH = re.compile(
    r"(?:迟延|逾期|拖欠|未按(?:时|期|约)|未及时)(?:履行)?(?:付款|支付|结算)(?:义务)?|"
    r"(?:payment|pay)\s+(?:of\s+)?(?:a\s+|the\s+)?(?:penalt(?:y|ies)|liquidated damages|damages|late fees?)\b",
    re.I,
)
_LIABILITY_ONLY = re.compile(r"违约金|滞纳金|罚息|迟延利息|赔偿金|违约责任|罚款")
_PRINCIPAL_DUE = re.compile(r"(?:付清|结清|补付|汇付|支付|付款)[^,，。；;\n]{0,14}(?:余款|尾款|本金|货款|欠款|应付款|价款|服务费)")



def is_nonoperative(text: str) -> bool:
    return bool(_ILLUSTRATION.search(text) or _NONBINDING_CLAUSE.search(text))


def _has_payment_clause(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    for sentence in _CLAUSE_BREAK.split(normalized):
        if is_nonoperative(sentence):
            continue
        for part in _CLAUSE_EXCEPTION_BREAK.split(sentence):
            if _TRANSFER.search(part) and not _CONSIDERATION.search(part):
                continue
            part = _PAYMENT_BREACH.sub(" ", part)
            if _LIABILITY_ONLY.search(part) and not _PRINCIPAL_DUE.search(part):
                # A deadline that triggers a default is not a promise to pay principal.
                if not any(_PAYMENT.search(piece) and _PAYMENT_DETAIL.search(piece)
                           and not _LIABILITY_ONLY.search(piece) and not _PAYMENT_BREACH.search(piece)
                           for piece in re.split("[,，]", part)):
                    continue
            part = _PENALTY_ONLY.sub(" ", part)
            if (_PAYMENT.search(part) and _PAYMENT_DETAIL.search(part)
                    and not _ABSENCE.search(part) and not _NON_COMMITMENT.search(part)):
                return True
    return False


def _has_renewal_clause(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    for sentence in re.split(r"[。！？；;\n]|[,，]\s*(?=但|然而|不过)|(?<=[.!?])\s+(?=[A-Za-z])", normalized):
        if is_nonoperative(sentence):
            continue
        sentence = _ANCILLARY_RENEWAL.sub(" ", sentence)
        if not _RENEWAL_ABSENCE.search(sentence) and (
            _CONTRACT_EXTENSION.search(sentence) or _RENEWAL_RULE.search(sentence)
        ):
            return True
    return False


def _has_termination_clause(text: str) -> bool:
    for sentence in _CLAUSE_BREAK.split(unicodedata.normalize("NFKC", text)):
        if is_nonoperative(sentence):
            continue
        sentence = _ANCILLARY_TERMINATION.sub(" ", sentence)
        if not is_nonoperative(sentence):
            for part in _CLAUSE_EXCEPTION_BREAK.split(sentence) if _TERMINATION_ABSENCE.search(sentence) else (sentence,):
                if (not _TERMINATION_ABSENCE.search(part) and _TERMINATION_TOPIC.search(part)
                        and _TERMINATION_RULE.search(part)):
                    return True
    return False


def _has_breach_clause(text: str) -> bool:
    for sentence in _CLAUSE_BREAK.split(unicodedata.normalize("NFKC", text)):
        if not is_nonoperative(sentence):
            for part in _CLAUSE_EXCEPTION_BREAK.split(sentence) if _BREACH_ABSENCE.search(sentence) else (sentence,):
                if not _BREACH_ABSENCE.search(part) and _BREACH_EVENT.search(part) and _BREACH_RULE.search(part):
                    return True
    return False


_CLAUSE_MATCHERS = {
    "payment": _has_payment_clause,
    "renewal": _has_renewal_clause,
    "termination": _has_termination_clause,
    "breach": _has_breach_clause,
}
# Retrieval-only additions. Do not reinterpret reviewed fields or persisted extraction IDs.
_CONTRACT_FEE = r"(?:费用|价款|款项|租金|报酬|[\u4e00-\u9fa5]{1,8}费(?!用?发票))"
_ANCILLARY_TERM_PATTERN = re.compile(_ANCILLARY_TERM)
_CANDIDATE_RULES = {
    "payment": re.compile(
        r"(?:须|应|应当|于|分期|分.{1,4}期|届满|前|后|每月|每年|日内).{0,30}"
        fr"(?:缴清|缴纳|交纳|交清|付至|划付).{{0,20}}{_CONTRACT_FEE}|"
        fr"{_CONTRACT_FEE}.{{0,20}}"
        r"(?:须|应|分期|分.{1,4}期|日内|按月|按年|每月|每年).{0,16}(?:缴清|缴纳|交纳|交清|划付)"
    ),
    "breach": re.compile(
        r"(?:擅自|未能|未按|未依|未妥善|违反|过失|疏忽|不当|不善|泄露|丢失|灭失|损毁|损坏|延误)"
        r".{0,60}(?:应当|必须|应|须|负责|承担|有权要求)(?:予以|依法|全额|负责|承担)?"
        r"(?:赔偿|赔付|补偿).{0,36}(?:损失|费用|责任|元)"
    ),
    "renewal": re.compile(
        fr"(?:须|应当|应|需|必须|可以|可|有权).{{0,38}}(?:发出|提交|寄送|提出|送达)"
        fr"(?:书面)?{_RENEWAL_TERM}(?:的)?(?:邀请|通知|申请|要约|意向)"
    ),
    "termination": re.compile(
        fr"(?:有权|可以|可|应当|须|不得|无权|应)(?:无理由|单方|自行)?(?:提前|在|于|自)"
        fr"[^。！？;；\n]{{0,30}}(?:日|天|周|月)(?:内|前|后|之内|以前)?"
        fr"(?:(?:以)?书面)?(?:通知(?:另一方|对方|甲方|乙方)?(?:后)?)?"
        fr"(?:提前|单方|自行|书面|依法)?{_TERMINATION_ACTION}(?:租赁|运输|承揽|许可)?{_CONTRACT_OBJECT}"
    ),
}
_ABSENT_TOPIC = {"payment": _ABSENCE, "breach": _BREACH_ABSENCE,
                 "renewal": _RENEWAL_ABSENCE, "termination": _TERMINATION_ABSENCE}


def additional_candidates(topic, text):
    """Return verbatim spans only. Keep non-operative text and ancillary rights out."""
    for raw in re.split(r"(?<=[。！？;；])|\n", text):
        raw = raw.strip()
        line = unicodedata.normalize("NFKC", raw)
        if (not raw or len(raw) > 350 or is_nonoperative(line) or _ABSENT_TOPIC[topic].search(line)
                or _NON_COMMITMENT.search(line) or re.search(r"未约定|并非约定|示例|草稿|样例|非约束性", line)):
            continue
        if topic == "payment" and (_PAYMENT_BREACH.search(line) or _LIABILITY_ONLY.search(line)
                                   or re.search(r"保险费|税费|诉讼费|仲裁费|罚金|缴纳税", line)):
            continue
        if topic == "renewal" and (_ANCILLARY_RENEWAL.search(line) or _ANCILLARY_TERM_PATTERN.search(line)):
            continue
        if topic == "termination" and _ANCILLARY_TERMINATION.search(line):
            continue
        if _CANDIDATE_RULES[topic].search(line):
            yield raw


def candidate_matches(topic, text):
    return _CLAUSE_MATCHERS[topic](text) or any(additional_candidates(topic, text))


_CLAUSE_QUERIES = {
    "payment": "付款 支付 结算 价款",
    "renewal": "续约 续签 展期 书面通知",
    "termination": "解除 终止 解约 终止通知 终止权 termination terminate",
    "breach": "违约 违约金 赔偿 滞纳金 逾期 责任 breach damages liability",
}


class _VectorCandidates(BaseRetriever):
    documents: list[Document]

    def _get_relevant_documents(self, query, *, run_manager):
        return self.documents


def _vector_candidates(vector_store, vector, version, documents, generation):
    scope = RetrievalScope(tenant_id=version.tenant_id, knowledge_base_id=version.knowledge_base_id)
    expected = {
        "tenant_id": str(version.tenant_id),
        "knowledge_base_id": str(version.knowledge_base_id),
        "document_id": str(version.id),
        "generation": generation,
    }
    try:
        matches = vector_store.search(scope=scope, generations=[generation], vector=vector, limit=FETCH_LIMIT)
    except VectorStoreUnavailable:
        return []

    ranked = []
    seen = set()
    for match in matches:
        if not isinstance(match, dict) or any(match.get(key) != value for key, value in expected.items()):
            continue
        chunk_id = match.get("chunk_id")
        score = match.get("distance")
        if (not isinstance(chunk_id, str) or chunk_id in seen or chunk_id not in documents
                or type(score) not in (int, float) or not isfinite(score)):
            continue
        ranked.append(documents[chunk_id])
        seen.add(chunk_id)
    return ranked


def find_evidence(session, version, question, *, topic="payment", query_vector=None, vector_store=None,
                  vector_generation=None, reranker=None, vector_observer: Callable[[int], None] | None = None,
                  source_quotes=None):
    """Rank quotes from one already-authorized, published version."""
    if version.state != "ready":
        return []
    chunks = session.scalars(select_version_chunks(version)).all()
    documents = {}
    sources = {}
    for chunk in chunks:
        if source_quotes is None:
            quote = _quote_body(chunk.text)
            if not candidate_matches(topic, quote):
                continue
        else:
            snippets = [snippet for snippet in source_quotes.get(chunk.id, ()) if snippet and snippet in chunk.text]
            snippets.extend(additional_candidates(topic, _quote_body(chunk.text)))
            if not snippets:
                continue
            quote = "\n…\n".join(dict.fromkeys(snippets))
        documents[chunk.id] = Document(
            id=chunk.id,
            page_content=quote,
            metadata={"source_id": str(version.id), "chunk_content_hash": chunk.id},
        )
        source = {"chunk_id": chunk.id, "text": quote, "page": chunk.page}
        if chunk.source_kind == "docx":
            source.update(source_kind=chunk.source_kind, source_anchor=chunk.source_anchor)
        elif chunk.source_anchor:
            source.update(source_kind=chunk.source_kind, source_anchor=chunk.source_anchor)
        elif chunk.source_kind == "pdf_ocr":
            source.update(source_kind=chunk.source_kind)
        sources[chunk.id] = source
    if not documents:
        return []

    vectors = []
    if vector_store is not None and query_vector is not None and vector_generation is not None:
        vectors = _vector_candidates(vector_store, query_vector, version, documents, vector_generation)
        if vector_observer is not None:
            vector_observer(len(vectors))
    retriever = create_hybrid_retriever(
        vector_retriever=_VectorCandidates(documents=vectors),
        keyword_documents=list(documents.values()),
        k=FETCH_LIMIT if reranker is not None else EVIDENCE_LIMIT,
        fetch_k=FETCH_LIMIT,
    )
    if reranker is not None:
        retriever = RerankRetriever(base_retriever=retriever, reranker=reranker, top_n=EVIDENCE_LIMIT)
    query = question if tokenize_chinese(question) else _CLAUSE_QUERIES[topic]
    return [sources[match.id] for match in retriever.invoke(query)]
