import os
import re
import warnings
from functools import lru_cache
from math import isfinite

import joblib
from sklearn.exceptions import InconsistentVersionWarning

RULES = {
    "Late delivery": r"\b(late delivery|late shipment|delayed|delivery delay|overdue|not arrived|never arrived)\b",
    "Missing order": r"\b(missing order|never received|not received|package missing|lost package)\b",
    "Damaged item": r"\b(damaged|broken|defective|cracked)\b",
    "Wrong item": r"\b(wrong item|wrong product|incorrect item)\b",
    "Billing or refund": r"\b(refund|overcharged|duplicate charge|charged twice|unauthorized charge)\b",
}
ACTIONS = {
    "Late delivery": "Check the carrier scan and promised delivery date.",
    "Missing order": "Verify delivery evidence and review replacement eligibility.",
    "Damaged item": "Confirm the affected items and review replacement eligibility.",
    "Wrong item": "Verify the ordered and received items and review exchange options.",
    "Billing or refund": "Review the payment and refund records before proposing a remedy.",
}
HIGH = r"\b(unauthorized charge|charged twice|duplicate charge|fraud|unsafe|injury|hazard)\b"
MODEL_ACTIONS = {
    "late delivery": ACTIONS["Late delivery"], "missing package": ACTIONS["Missing order"],
    "tracking / updates": "Verify the latest carrier scan before sharing a delivery update.",
    "damaged / wrong item": "Verify the item and review replacement or return eligibility.",
    "refund / return": "Verify the return and refund records before promising a remedy.",
    "billing / promotion": ACTIONS["Billing or refund"],
}


@lru_cache(maxsize=1)
def configured_model(*, isolated_test=False):
    from .db import PUBLIC_CSV_MODELS, PUBLIC_DEMO

    if PUBLIC_DEMO and not (isolated_test and PUBLIC_CSV_MODELS):
        return None, "Model not configured"
    path = os.getenv("NOVACART_MODEL_PATH")
    if not path:
        return None, "Model not configured"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", InconsistentVersionWarning)
            model = joblib.load(path)
        if not callable(getattr(model, "predict", None)):
            return None, "Artifact must expose predict(raw_texts)"
        model.predict([""])
        return model, "Configured classifier loaded"
    except InconsistentVersionWarning:
        return None, "Configured classifier requires its training version of scikit-learn"
    except Exception:
        return None, "Configured classifier could not process raw text"


def classify_batch(model, messages):
    if model is None:
        return [(None, "") for _ in messages]
    try:
        categories = [str(value).strip() for value in model.predict(messages)]
        if len(categories) != len(messages):
            raise ValueError("Unexpected prediction count")
    except Exception:
        return [(None, "Classifier could not score this message.") for _ in messages]
    if not callable(getattr(model, "predict_proba", None)):
        return [(value, "Classifier supplied no score for automatic review.") for value in categories]
    try:
        scores = model.predict_proba(messages)
        if len(scores) != len(messages):
            raise ValueError("Unexpected score count")
        return [(value, "Classifier did not return valid scores."
                 if not len(row) or any(not isfinite(score) or not 0 <= score <= 1 for score in row)
                 else "Classifier score falls below the workspace review threshold." if max(row) < 0.60 else "")
                for value, row in zip(categories, scores)]
    except Exception:
        return [(value, "Classifier could not score this message.") for value in categories]


def analyze(data, *, isolated_test=False, classification=None):
    message = data.get("text", "")
    content = message.casefold()
    matches = [name for name, rule in RULES.items() if re.search(rule, content)]
    signals = re.search(HIGH, content)
    supplied = data.get("category", "")
    category = supplied or (matches[0] if len(matches) == 1 else "Unclassified")
    source = "Imported" if supplied else "Rules"
    if classification is None:
        model, _ = configured_model(isolated_test=True) if isolated_test else configured_model()
        classification = classify_batch(model, [message])[0] if content.strip() else (None, "")
    predicted, review_reason = classification
    if predicted == "":
        review_reason = "Classifier returned no category."
    elif predicted and not supplied:
        category, source = predicted, "Classifier"
    elif predicted and predicted.casefold() != supplied.casefold():
        review_reason = f"Classifier category ({predicted}) differs from the imported category."
    declared = data.get("urgency", "").title()
    if signals:
        urgency, reason = "High", f'Text includes “{signals.group()}”. Verify the issue promptly.'
    elif declared in {"High", "Medium", "Low"}:
        urgency, reason = declared, "Priority was supplied in the imported record."
    elif matches:
        urgency, reason = "Medium", "Complaint text matches a recognized support issue."
    else:
        urgency, reason = "Low", "No high-priority signal was found. Review sparse or ambiguous reports."
    if not review_reason and category.casefold() in {"unclassified", "general feedback"}:
        review_reason = "The message has no specific complaint classification."
    if not review_reason and len(matches) > 1 and not supplied:
        review_reason = "The message mentions more than one support issue."
    return dict(category=category, source=source, urgency=urgency, reason=reason,
                suggestion=ACTIONS.get(category) or MODEL_ACTIONS.get(category.casefold()) or
                "Review the feedback and verify order details before responding.",
                review=bool(review_reason), review_reason=review_reason)
