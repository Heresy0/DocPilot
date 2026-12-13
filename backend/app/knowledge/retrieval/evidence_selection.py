from ...documents.policy_metadata import policy_label


def render_for_rerank(doc):
    label = policy_label(doc.metadata.get("policy", {}))
    return (label + "\n" if label else "") + doc.page_content
