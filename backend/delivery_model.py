"""Dispatch-morning Logistic Regression adapted from the reference 06_model.py."""

import argparse
import json
import os
import warnings
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from pickle import UnpicklingError
from uuid import uuid4

import joblib
import numpy as np
import pandas as pd
from sklearn.exceptions import InconsistentVersionWarning
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

TEST_FROM_MONTH = "2025-10"
DEFAULT_THRESHOLD = 0.10
MODEL_DIR = Path(__file__).resolve().parents[1] / "models" / "delivery-risk"
NUMBERS = ("order_amount", "discount_amount", "items", "is_first_order", "account_age_days", "lane_load_ratio")
REFERENCES = {"main_category": "Bedding & Bath", "carrier": "Atlas Parcel",
              "service_level": "Standard", "shipping_region": "Midwest"}
RAW_FEATURES = ("order_date", "dispatch_date", *NUMBERS, *REFERENCES)


def calendar_days(values):
    # Keep the source calendar date even when a timestamp contains an offset.
    days = values.astype("string").str.strip().str.extract(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})(?:$|[T\s])")[0]
    return pd.to_datetime(days, format="mixed", errors="coerce").dt.normalize()


def prepare_features(frame):
    missing = set(RAW_FEATURES).difference(frame.columns)
    if missing:
        raise ValueError("Missing dispatch columns: " + ", ".join(sorted(missing)))
    data = frame.loc[:, list(RAW_FEATURES)].copy()
    for column in NUMBERS:
        data[column] = pd.to_numeric(data[column], errors="coerce")
    for column in REFERENCES:
        data[column] = data[column].astype("string").str.strip().replace("", pd.NA)
    data["dispatch_date"] = calendar_days(data["dispatch_date"])
    data["dispatch_whole_days"] = (data["dispatch_date"] - calendar_days(data.pop("order_date"))).dt.days
    numeric = data[list(NUMBERS)].to_numpy(dtype=float, na_value=np.nan)
    valid = np.isfinite(numeric).all(axis=1) & data[list(REFERENCES)].notna().all(axis=1)
    valid &= data["dispatch_whole_days"].ge(0) & data["is_first_order"].isin([0, 1])
    valid &= data["lane_load_ratio"].gt(0)
    return data.loc[valid]


def model_facts(data, categories, amount_cutoff):
    facts = {}
    for column, values in categories.items():
        for value in values:
            if value != REFERENCES[column]:
                facts[f"{column}={value}"] = data[column].eq(value)
    load = data["lane_load_ratio"]
    facts.update({"lane=0.8-0.9": load.gt(0.8) & load.le(0.9), "lane=0.9-1.0": load.gt(0.9) & load.le(1),
                  "lane=over 1.0": load.gt(1), "warehouse=2+ days": data["dispatch_whole_days"].ge(2),
                  "amount=top 25%": data["order_amount"].gt(amount_cutoff), "items=3+": data["items"].ge(3),
                  "first order": data["is_first_order"].eq(1), "has discount": data["discount_amount"].gt(0),
                  "new account (under 30 days)": data["account_age_days"].lt(30)})
    return pd.DataFrame(facts, index=data.index).astype("int8")


def train(frame, test_from=TEST_FROM_MONTH):
    if not isinstance(test_from, str) or len(test_from) != 7:
        raise ValueError("Use a test cutoff in YYYY-MM format.")
    cutoff = pd.Timestamp(test_from + "-01")
    required = {"order_id", "outcome_known", "was_late"}
    if required.difference(frame.columns):
        raise ValueError("Training needs order_id, outcome_known and was_late.")
    frame = frame.reset_index(drop=True)
    ids = frame["order_id"].astype("string").str.strip()
    if ids.isna().any() or ids.eq("").any() or ids.duplicated().any():
        raise ValueError("Training requires one nonblank row per order_id.")
    data = prepare_features(frame)
    outcome = pd.to_numeric(frame["was_late"], errors="coerce")
    known = pd.to_numeric(frame["outcome_known"], errors="coerce").eq(1) & outcome.isin([0, 1])
    labeled = data.loc[known.loc[data.index]]
    training = labeled[labeled["dispatch_date"].lt(cutoff)]
    testing = labeled[labeled["dispatch_date"].ge(cutoff)]
    y_train = outcome.loc[training.index]
    if y_train.nunique() < 2:
        raise ValueError("Training before the cutoff requires valid late and on-time outcomes.")
    categories = {column: sorted(training[column].unique()) for column in REFERENCES}
    amount = float(training["order_amount"].quantile(.75))
    estimator = LogisticRegression(max_iter=2000)
    estimator.fit(model_facts(training, categories, amount), y_train)
    historical = {}
    if not testing.empty:
        scores = estimator.predict_proba(model_facts(testing, categories, amount))[:, 1]
        historical = {str(ids[i]): (testing.at[i, "dispatch_date"].date().isoformat(), float(score), int(outcome[i]))
                      for i, score in zip(testing.index, scores)}
    return {
        "schema": 1, "estimator": estimator, "categories": categories, "amount_cutoff": amount,
        "seen_ids": set(ids), "source_last_day": calendar_days(frame["dispatch_date"]).max().date().isoformat(),
        "test_from": test_from, "training_count": len(training), "source_count": len(frame),
        "invalid_features": len(frame) - len(data), "historical": historical,
    }


def evaluate(artifact, threshold):
    historical = artifact["historical"].values()
    scores = [score for _, score, _ in historical]
    actual = [label for _, _, label in historical]
    return {"test_from": artifact["test_from"], "training": artifact["training_count"], "tested": len(actual),
            "auc": float(roc_auc_score(actual, scores)) if len(set(actual)) == 2 else None,
            "false_alarms": sum(score >= threshold and label == 0 for score, label in zip(scores, actual)) if actual else None,
            "missed_late": sum(score < threshold and label == 1 for score, label in zip(scores, actual)) if actual else None,
            "actual_late": sum(actual), "source_orders": artifact["source_count"],
            "invalid_features": artifact["invalid_features"]}


def predict_new(artifact, inputs):
    if not inputs:
        return {}
    frame = pd.DataFrame.from_dict(inputs, orient="index").reindex(columns=list(RAW_FEATURES))
    data = prepare_features(frame)
    data = data.loc[data["dispatch_date"].gt(pd.Timestamp(artifact["source_last_day"])) &
                    ~data.index.isin(artifact["seen_ids"])]
    return score_dispatch(artifact, data)


def score_dispatch(artifact, data):
    """Score prepared feature rows without reading outcome or ID history."""
    if data.empty:
        return {}
    scores = artifact["estimator"].predict_proba(model_facts(data, artifact["categories"], artifact["amount_cutoff"]))[:, 1]
    return dict(zip(data.index, map(float, scores)))


def model_directory():
    return Path(os.getenv("NOVACART_DELIVERY_MODEL_DIR", str(MODEL_DIR)))


@lru_cache(maxsize=2)
def load_artifact(path, modified):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", InconsistentVersionWarning)
            artifact = joblib.load(path)
        if artifact["schema"] == 1 and isinstance(artifact["estimator"], LogisticRegression):
            return artifact
    except (OSError, ValueError, TypeError, KeyError, EOFError, ImportError, UnpicklingError, InconsistentVersionWarning):
        pass
    return None


def configured_delivery_model(*, isolated_test=False):
    # Only read versioned artifacts from the trusted delivery-specific directory.
    from .db import PUBLIC_CSV_MODELS, PUBLIC_DEMO

    if PUBLIC_DEMO and not (isolated_test and PUBLIC_CSV_MODELS):
        return None
    try:
        paths = sorted(model_directory().glob("dispatch-lr-*.joblib"))
        latest = paths[-1] if paths else None
        return load_artifact(latest, latest.stat().st_mtime_ns) if latest else None
    except OSError:
        return None


def save_model(artifact, directory):
    now = datetime.now(timezone.utc)
    version = f"dispatch-lr-{now:%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (version + ".joblib")
    staging = path.with_suffix(".tmp")
    try:
        joblib.dump({**artifact, "version": version, "trained_at": now.isoformat()}, staging, compress=3)
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--test-from", default=TEST_FROM_MONTH)
    parser.add_argument("--output-dir", type=Path, default=model_directory())
    args = parser.parse_args()
    try:
        frame = pd.read_csv(args.csv, dtype={"order_id": "string"}, encoding="utf-8-sig")
        artifact = train(frame, args.test_from)
        path = save_model(artifact, args.output_dir)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps({"artifact": str(path), **evaluate(artifact, DEFAULT_THRESHOLD)}, indent=2))


if __name__ == "__main__":
    main()
