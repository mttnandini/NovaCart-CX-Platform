# 06_model.py
# Data Scientist part: predict which orders will be late, on the morning they ship.
# Uses gold/orders_at_dispatch.csv, which only has what we know that morning.
# The rules for which columns we can use are in docs/gold_tables.md
# ("Prediction setup").
#
# Built one step at a time.
#
# Run from the project folder:
#     python src/06_model.py

import pandas as pd
import config


#### step 1: load orders_at_dispatch, keep orders with a known outcome ####
# we can only learn from orders where we know if they were late or not.

orders = pd.read_csv(config.GOLD_ORDERS_AT_DISPATCH_FILE)
known = orders[orders["outcome_known"] == 1].copy()
known["was_late"] = known["was_late"].astype(int)

print("shipped orders:      ", len(orders))
print("outcome known:       ", len(known))
print("late rate:           ", round(known["was_late"].mean() * 100, 1), "%")


#### step 2: training months only ####
# Oct-Dec 2025 is kept aside as the test months ("a month it never saw").
# we only look at the training months here, so the test months stay unseen.
# dispatch_month is YYYY-MM, so a text comparison sorts by date.

TEST_FROM_MONTH = "2025-10"

train = known[known["dispatch_month"] < TEST_FROM_MONTH].copy()

print("\ntraining months:     ", train["dispatch_month"].min(), "to", train["dispatch_month"].max())
print("training orders:     ", len(train))
print("training late rate:  ", round(train["was_late"].mean() * 100, 1), "%")


#### step 3: dispatch_days as whole days ####
# that morning we know the order date and that it ships today, but not the hour.
# so: days between the order's calendar day and the dispatch calendar day.

order_day = pd.to_datetime(train["order_date"], format=config.OUTPUT_DATE_FORMAT).dt.normalize()
dispatch_day = pd.to_datetime(train["dispatch_date"], format=config.OUTPUT_DATE_FORMAT).dt.normalize()
train["dispatch_whole_days"] = (dispatch_day - order_day).dt.days

print("\ndispatch_whole_days: ")
print(train["dispatch_whole_days"].value_counts().sort_index().to_string())


#### step 4: text columns -> 0/1 columns ####
# correlation needs numbers. a text column like carrier becomes one column per value:
#   carrier_Pinnacle Courier = 1 if the order went with Pinnacle, else 0

number_cols = ["order_amount", "discount_amount", "items", "is_first_order",
               "account_age_days", "lane_load_ratio", "dispatch_whole_days"]
text_cols = ["main_category", "customer_region", "carrier", "service_level", "shipping_region"]

inputs = pd.get_dummies(train[number_cols + text_cols], columns=text_cols, dtype=int)
inputs["was_late"] = train["was_late"]

print("\ninput columns after 0/1 step:", inputs.shape[1] - 1)


#### step 5: correlation of every input with was_late ####
# correlation runs from -1 to 1.
#   above 0: higher value (or 1 in a 0/1 column) goes with more late orders
#   below 0: goes with fewer late orders
#   near 0:  no straight-line link
# with only 1 in 10 orders late, values stay small. 0.1 is already worth a look.

corr_with_late = inputs.corr()["was_late"].drop("was_late")
corr_table = pd.DataFrame({"correlation": corr_with_late.round(3)})
corr_table["size"] = corr_table["correlation"].abs()
corr_table = corr_table.sort_values("size", ascending=False).drop(columns="size")

print("\n---- correlation with was_late (training months) ----")
print(corr_table.to_string())

config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
corr_table.to_csv(config.REPORTS_DIR / "correlation_with_was_late.csv")


#### step 6: inputs that repeat each other ####
# two inputs with a correlation above 0.7 (or below -0.7) carry almost the same
# information. a model only needs one of them.

input_corr = inputs.drop(columns="was_late").corr()

pairs = []
cols = list(input_corr.columns)
for i in range(len(cols)):
    for j in range(i + 1, len(cols)):
        value = input_corr.iloc[i, j]
        if abs(value) > 0.7:
            pairs.append({"input_1": cols[i], "input_2": cols[j], "correlation": round(value, 3)})

pairs = pd.DataFrame(pairs, columns=["input_1", "input_2", "correlation"])

print("\n---- inputs that repeat each other (above 0.7 or below -0.7) ----")
if len(pairs) == 0:
    print("none")
else:
    print(pairs.to_string(index=False))

pairs.to_csv(config.REPORTS_DIR / "correlated_inputs.csv", index=False)


#### step 7: drop customer_region ####
# it repeats shipping_region (correlation about 0.94, see step 6).
# we keep shipping_region: it's where the package goes, and part of the lane.

text_cols = ["main_category", "carrier", "service_level", "shipping_region"]

print("\ninputs kept for the model:")
print("  numbers:", number_cols)
print("  text:   ", text_cols)


#### step 8: late rate in bands ####
# correlation only sees straight-line links. for lane load and dispatch days the
# effect may only start above some value, so we look at plain late rates instead.

def late_rate_by(df, col):
    table = df.groupby(col, observed=True)["was_late"].agg(orders="size", late="sum")
    table["late_rate_%"] = (table["late"] / table["orders"] * 100).round(1)
    return table

# lane load in bands. 1.0 = normal capacity
train["lane_band"] = pd.cut(train["lane_load_ratio"],
                            bins=[0, 0.8, 0.9, 1.0, 100],
                            labels=["under 0.8", "0.8-0.9", "0.9-1.0", "over 1.0"])

print("\n---- late rate by lane load (training months) ----")
print(late_rate_by(train, "lane_band").to_string())

# dispatch days. 4 or more are grouped, because there are only a few hundred
train["dispatch_band"] = train["dispatch_whole_days"].clip(upper=4)

print("\n---- late rate by dispatch_whole_days (training months, 4 = 4 or more) ----")
print(late_rate_by(train, "dispatch_band").to_string())


#### step 9: each order as a basket of yes/no facts ####
# apriori works on yes/no facts, like "carrier=Pinnacle Courier" or "lane=over 1.0".
# text columns: one fact per value. number columns: cut into simple yes/no facts.

basket = pd.DataFrame(index=train.index)

for col in text_cols:
    for value in sorted(train[col].unique()):
        basket[f"{col}={value}"] = (train[col] == value).astype(int)

for band in ["under 0.8", "0.8-0.9", "0.9-1.0", "over 1.0"]:
    basket[f"lane={band}"] = (train["lane_band"] == band).astype(int)

top_amount = train["order_amount"].quantile(0.75)    # top 25% of order amounts

basket["warehouse=2+ days"] = (train["dispatch_whole_days"] >= 2).astype(int)
basket["amount=top 25%"] = (train["order_amount"] > top_amount).astype(int)
basket["items=3+"] = (train["items"] >= 3).astype(int)
basket["first order"] = train["is_first_order"]
basket["has discount"] = (train["discount_amount"] > 0).astype(int)
basket["new account (under 30 days)"] = (train["account_age_days"] < 30).astype(int)

print("\nbasket:", basket.shape[0], "orders,", basket.shape[1], "possible facts")
print("top 25% order amount starts at: $", round(top_amount, 2))
print("\nhow many orders have each fact:")
print(basket.sum().sort_values(ascending=False).to_string())


#### step 10: apriori - find the common combinations of facts ####
# support = how many orders have ALL the facts in a combination.
# we keep combinations found in at least 1% of training orders.
# the apriori trick: a combination can only be common if every smaller part of it
# is common too. so pairs are built only from common single facts, and trios only
# from common pairs. rare ones are dropped early, which keeps the search fast.

from itertools import combinations

MIN_ORDERS = round(0.01 * len(basket))     # 1% of training orders
MAX_FACTS = 3                              # up to 3 facts in one combination

def column_of(fact):
    # "carrier=Pinnacle Courier" -> "carrier"
    return fact.split("=")[0]

common = {}                                # combination -> (orders, late orders)
level = [(fact,) for fact in sorted(basket.columns)]

for size in range(1, MAX_FACTS + 1):

    # count each candidate and keep the common ones
    kept = []
    for combo in level:
        has_all = basket[list(combo)].all(axis=1)
        n_orders = has_all.sum()
        if n_orders >= MIN_ORDERS:
            common[combo] = (n_orders, train.loc[has_all, "was_late"].sum())
            kept.append(combo)

    print(f"\ncombinations of {size} fact(s): {len(level)} checked, {len(kept)} common")

    if size == MAX_FACTS:
        break

    # next size: add one more fact to each kept combination
    next_level = []
    for combo in kept:
        for fact in sorted(basket.columns):
            if fact <= combo[-1]:
                continue    # facts stay in alphabetical order, so each combination is built once
            if column_of(fact) in [column_of(f) for f in combo]:
                continue    # two values of the same column can't both be true
            new_combo = combo + (fact,)
            # apriori check: every smaller part must already be common
            if all(part in common for part in combinations(new_combo, size)):
                next_level.append(new_combo)
    level = next_level

print("\ncommon combinations found:", len(common), " (at least", MIN_ORDERS, "orders each)")


#### step 11: rank combinations by how late they run ####
# late_rate_% = late rate inside the combination (apriori calls this "confidence")
# lift        = that late rate / the normal training late rate (9.8%)
#               1.0 = normal, 2.0 = twice as likely to be late

base_rate = train["was_late"].mean()

rows = []
for combo, (n_orders, n_late) in common.items():
    rows.append({
        "combination": " AND ".join(combo),
        "facts": len(combo),
        "orders": n_orders,
        "late": n_late,
        "late_rate_%": round(n_late / n_orders * 100, 1),
        "lift": round(n_late / n_orders / base_rate, 2),
    })

rules = pd.DataFrame(rows).sort_values("lift", ascending=False)

print("\n---- top 20 combinations by lift (training months) ----")
print(rules.head(20).to_string(index=False))

print("\ncombinations with lift 2.0 or more:", (rules["lift"] >= 2).sum())

rules.to_csv(config.REPORTS_DIR / "apriori_rules_train.csv", index=False)


#### step 12: do the strong combinations hold up in the test months? ####
# a combination can look strong by luck: we checked 1,614 of them, and some small
# groups will look late just by chance. the honest check is Oct-Dec, which the
# search never saw. we build the same yes/no facts for the test orders and
# measure each strong combination again.

test = known[known["dispatch_month"] >= TEST_FROM_MONTH].copy()

# same columns as for training (steps 3 and 8)
order_day = pd.to_datetime(test["order_date"], format=config.OUTPUT_DATE_FORMAT).dt.normalize()
dispatch_day = pd.to_datetime(test["dispatch_date"], format=config.OUTPUT_DATE_FORMAT).dt.normalize()
test["dispatch_whole_days"] = (dispatch_day - order_day).dt.days
test["lane_band"] = pd.cut(test["lane_load_ratio"],
                           bins=[0, 0.8, 0.9, 1.0, 100],
                           labels=["under 0.8", "0.8-0.9", "0.9-1.0", "over 1.0"])

# same facts as step 9. top_amount stays the training value, so the test months
# don't set any cut-off themselves
test_basket = pd.DataFrame(index=test.index)
for col in text_cols:
    for value in sorted(train[col].unique()):
        test_basket[f"{col}={value}"] = (test[col] == value).astype(int)
for band in ["under 0.8", "0.8-0.9", "0.9-1.0", "over 1.0"]:
    test_basket[f"lane={band}"] = (test["lane_band"] == band).astype(int)
test_basket["warehouse=2+ days"] = (test["dispatch_whole_days"] >= 2).astype(int)
test_basket["amount=top 25%"] = (test["order_amount"] > top_amount).astype(int)
test_basket["items=3+"] = (test["items"] >= 3).astype(int)
test_basket["first order"] = test["is_first_order"]
test_basket["has discount"] = (test["discount_amount"] > 0).astype(int)
test_basket["new account (under 30 days)"] = (test["account_age_days"] < 30).astype(int)

test_base_rate = test["was_late"].mean()
print("\ntest months:         ", test["dispatch_month"].min(), "to", test["dispatch_month"].max())
print("test orders:         ", len(test))
print("test late rate:      ", round(test_base_rate * 100, 1), "%")

# measure every combination with lift 2.0+ in training again, on the test months
strong = rules[rules["lift"] >= 2].copy()

test_orders, test_late = [], []
for combination in strong["combination"]:
    facts = combination.split(" AND ")
    has_all = test_basket[facts].all(axis=1)
    test_orders.append(has_all.sum())
    test_late.append(test.loc[has_all, "was_late"].sum())

strong["test_orders"] = test_orders
strong["test_late"] = test_late
strong["test_late_rate_%"] = (strong["test_late"] / strong["test_orders"] * 100).round(1)
strong["test_lift"] = (strong["test_late"] / strong["test_orders"] / test_base_rate).round(2)

show = ["combination", "orders", "late_rate_%", "lift", "test_orders", "test_late_rate_%", "test_lift"]
print("\n---- top 20 from training, measured again on Oct-Dec ----")
print(strong[show].head(20).to_string(index=False))

print("\nstrong combinations (lift 2.0+ in training):", len(strong))
print("  still lift 2.0+ in test months:  ", (strong["test_lift"] >= 2).sum())
print("  still lift 1.5+ in test months:  ", (strong["test_lift"] >= 1.5).sum())
print("  dropped below 1.5:               ", (strong["test_lift"] < 1.5).sum())

strong.to_csv(config.REPORTS_DIR / "apriori_rules_test_check.csv", index=False)


#### step 13: logistic regression on the yes/no facts ####
# the model gives every fact a weight. the weights are added up for each order
# and turned into a chance of being late.
#
# one fact in each group is left out as the "normal" starting point, and every
# other fact in that group is measured against it:
#   category: Bedding & Bath   carrier: Atlas Parcel   service: Standard
#   region:   Midwest          lane:    under 0.8
#
# odds_x is the easiest way to read a weight:
#   1.8 = this fact makes the odds of being late 1.8 times higher
#   1.0 = no effect,   0.75 = odds a quarter lower

import numpy as np
from sklearn.linear_model import LogisticRegression

reference_facts = ["main_category=Bedding & Bath", "carrier=Atlas Parcel",
                   "service_level=Standard", "shipping_region=Midwest", "lane=under 0.8"]
model_facts = [fact for fact in basket.columns if fact not in reference_facts]

model = LogisticRegression(max_iter=2000)
model.fit(basket[model_facts], train["was_late"])

weights = pd.DataFrame({"weight": model.coef_[0].round(2)}, index=model_facts)
weights["odds_x"] = np.exp(model.coef_[0]).round(2)
weights = weights.sort_values("weight", ascending=False)

print("\n---- logistic regression weights (training months) ----")
print(weights.to_string())
print("\nstarting point (an order with only the normal facts):",
      round(1 / (1 + np.exp(-model.intercept_[0])) * 100, 1), "% chance of being late")

weights.to_csv(config.REPORTS_DIR / "logistic_weights.csv")


#### step 14: test months - the model against "always on time" and the simple rule ####
# AUC: how well the model ranks risky orders above safe ones.
#      0.5 = coin toss, 1.0 = perfect.
# for a fair fight, the model flags exactly as many orders as each rule does:
# its riskiest orders, as many as the rule flags. then we compare what each catches.

from sklearn.metrics import roc_auc_score

test["risk"] = model.predict_proba(test_basket[model_facts])[:, 1]
auc = roc_auc_score(test["was_late"], test["risk"])
print("\nmodel AUC on the test months:", round(auc, 3))

# baseline 1: always say "on time"
always_on_time = (test["was_late"] == 0).mean() * 100
print(f"\n'always on time' is right {always_on_time:.1f}% of the time, and catches 0 late orders")

# baseline 2: the simple rule (from 05_analysis.py)
is_pinnacle = test["carrier"] == "Pinnacle Courier"
is_busy_lane = test["lane_load_ratio"] > 1.0
is_furniture = test["main_category"] == "Furniture"

simple_rules = {
    "Pinnacle": is_pinnacle,
    "Pinnacle or lane over 1.0": is_pinnacle | is_busy_lane,
    "Pinnacle or lane over 1.0 or Furniture": is_pinnacle | is_busy_lane | is_furniture,
}

def flag_counts(flag):
    flagged = flag.sum()
    caught = (flag & (test["was_late"] == 1)).sum()
    return {
        "flagged": flagged,
        "flagged_%": round(flagged / len(test) * 100, 1),
        "late_caught": caught,
        "late_caught_%": round(caught / test["was_late"].sum() * 100, 1),
        "false_alarms": flagged - caught,
        "flags_late_%": round(caught / flagged * 100, 1),
    }

rows = []
for name, rule_flag in simple_rules.items():
    rows.append({"method": "rule: " + name, **flag_counts(rule_flag)})

    # the model flags the same number of orders: its riskiest ones
    n_flags = rule_flag.sum()
    model_flag = test["risk"].rank(ascending=False, method="first") <= n_flags
    rows.append({"method": "model, same number of flags", **flag_counts(model_flag)})

comparison = pd.DataFrame(rows)
print("\n---- test months: simple rule vs model ----")
print(f"late orders to catch: {test['was_late'].sum()} of {len(test)}")
print(comparison.to_string(index=False))

comparison.to_csv(config.REPORTS_DIR / "model_vs_rule_test.csv", index=False)


#### step 15: late orders the model does not flag - any season or other pattern? ####
# the model flags its riskiest 2,674 test orders (the same number as the rule).
# for the orders it does NOT flag, we compare:
#   late      = how many were really late
#   expected  = how many the model expected to be late (the sum of their risk scores)
#   extra_late = late - expected. clearly above 0 = a pattern the model is missing
# we look by month and week (season), weekday, and the main inputs.

N_FLAGS = 2674
test["flagged"] = test["risk"].rank(ascending=False, method="first") <= N_FLAGS

test["dispatch_dt"] = pd.to_datetime(test["dispatch_date"], format=config.OUTPUT_DATE_FORMAT)
test["dispatch_week"] = test["dispatch_dt"].dt.to_period("W-SUN").astype(str)   # Monday to Sunday
test["dispatch_weekday"] = test["dispatch_dt"].dt.day_name()

not_flagged = test[~test["flagged"]]
print("\nnot flagged:", len(not_flagged), "orders,",
      not_flagged["was_late"].sum(), "late, model expected", round(not_flagged["risk"].sum(), 1))

def extra_late_by(df, col):
    table = df.groupby(col).agg(orders=("was_late", "size"),
                                late=("was_late", "sum"),
                                expected=("risk", "sum"))
    table["extra_late"] = (table["late"] - table["expected"]).round(1)
    table["late_%"] = (table["late"] / table["orders"] * 100).round(1)
    table["expected_%"] = (table["expected"] / table["orders"] * 100).round(1)
    table["expected"] = table["expected"].round(1)
    return table

for col in ["dispatch_month", "dispatch_week", "dispatch_weekday",
            "carrier", "shipping_region", "dispatch_whole_days"]:
    print(f"\n---- not flagged, by {col} ----")
    print(extra_late_by(not_flagged, col).to_string())

# is a pattern real, or luck? check if the same shows up in the training months too
train["risk"] = model.predict_proba(basket[model_facts])[:, 1]
train["dispatch_weekday"] = pd.to_datetime(train["dispatch_date"], format=config.OUTPUT_DATE_FORMAT).dt.day_name()

print("\n---- training months, all orders, by weekday ----")
print(extra_late_by(train, "dispatch_weekday").to_string())


#### step 16: risk scores for the AI Engineer ####
# one row per test order (Oct-Dec 2025) with the model's risk, so the AI Engineer
# can join it to feedback_with_orders.csv on order_id and check whether complaints
# come from the orders the model flagged.
#
# flagged uses the PROPOSED cut-off of 10% (a 10% or higher chance of being late).
# the cut-off is not confirmed yet, so the risk column is kept for other cut-offs.

CUT_OFF = 0.10

risk_scores = test[["order_id", "dispatch_month", "risk", "was_late"]].copy()
risk_scores["risk"] = risk_scores["risk"].round(4)
risk_scores["flagged_at_10pct"] = (risk_scores["risk"] >= CUT_OFF).astype(int)
risk_scores = risk_scores[["order_id", "dispatch_month", "risk", "flagged_at_10pct", "was_late"]]

print("\n---- risk scores for the AI Engineer (test months) ----")
print("orders:              ", len(risk_scores))
print("flagged at 10%:      ", risk_scores["flagged_at_10pct"].sum(),
      f"({risk_scores['flagged_at_10pct'].mean() * 100:.1f}%)")
print("late among flagged:  ", risk_scores.loc[risk_scores["flagged_at_10pct"] == 1, "was_late"].sum())
print("late not flagged:    ", risk_scores.loc[risk_scores["flagged_at_10pct"] == 0, "was_late"].sum())
print(risk_scores.head().to_string(index=False))

risk_scores.to_csv(config.REPORTS_DIR / "order_risk_scores.csv", index=False)
print("\nsaved reports/order_risk_scores.csv")
