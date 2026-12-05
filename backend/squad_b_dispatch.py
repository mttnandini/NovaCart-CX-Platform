"""Inference for the verified Squad B dispatch model using portable coefficients."""

import numpy as np
import pandas as pd

from .delivery_model import calendar_days
from .squad_b_parameters import ALLOWED_VALUES, COEFFICIENTS, FACTS, INTERCEPT

VERSION = "squad-b-dispatch-2026-12-05"
FEATURES = ("order_date", "lane_load_ratio", "is_first_order", *ALLOWED_VALUES)


def score_batch(records, assumed_dispatch_date):
    frame = pd.DataFrame.from_dict(records, orient="index")
    order = calendar_days(frame["order_date"])
    dispatch = calendar_days(frame["dispatch_date"]) if "dispatch_date" in frame else pd.Series(pd.NaT, index=frame.index)
    if "dispatch_date" in frame:
        dispatch = dispatch.mask(frame["dispatch_date"].isna(), assumed_dispatch_date)
    else:
        dispatch[:] = assumed_dispatch_date
    days = (dispatch - order).dt.days
    load = pd.to_numeric(frame["lane_load_ratio"], errors="coerce")
    first = pd.to_numeric(frame["is_first_order"], errors="coerce")
    problems = pd.Series("", index=frame.index)
    for field, allowed in ALLOWED_VALUES.items():
        problems.loc[problems.eq("") & ~frame[field].isin(allowed)] = "unknown " + field.replace("_", " ")
    problems.loc[problems.eq("") & ~days.ge(0)] = "invalid order or dispatch date"
    problems.loc[problems.eq("") & ~load.gt(0).where(load.le(100), False)] = "invalid lane load ratio"
    problems.loc[problems.eq("") & ~first.isin([0, 1])] = "first-order flag must be 0 or 1"
    valid = problems.eq("")
    signals = {"lane=0.8-0.9": load.gt(.8) & load.le(.9), "lane=0.9-1.0": load.gt(.9) & load.le(1),
               "lane=over 1.0": load.gt(1), "warehouse=2+ days": days.ge(2), "first order": first.eq(1)}
    for fact in FACTS:
        if fact not in signals:
            name, value = fact.split("=", 1)
            signals[fact] = frame[name].eq(value)
    matrix = pd.DataFrame(signals, index=frame.index).loc[valid, FACTS]
    log_odds = matrix.to_numpy(dtype=float) @ np.asarray(COEFFICIENTS) + INTERCEPT
    scores = 1 / (1 + np.exp(-log_odds))
    return dict(zip(matrix.index, map(float, scores))), problems.loc[~valid].to_dict()
