"""Synthetic starter records for the isolated, read-only public demo."""

from datetime import date, timedelta

from .datasets import commit_dataset
from .db import Import


def seed_demo(db):
    if db.query(Import.id).first():
        return
    today = date.today()
    previous, next_week = today - timedelta(days=7), today + timedelta(days=7)
    orders = f"""order_id,customer_id,customer_name,order_date,dispatch_date,promised_date,delivered_date,order_status,carrier,shipping_region,is_simulated
DEMO-101,DEMO-C1,Demo Customer A,{previous},{previous},{previous},{today},delivered,Sample Parcel,West,yes
DEMO-102,DEMO-C2,Demo Customer B,{previous},{previous},{today},{today},delivered,Example Freight,East,yes
DEMO-103,DEMO-C1,Demo Customer A,{previous},{previous},{previous},,delayed,Sample Parcel,West,yes
DEMO-104,DEMO-C3,Demo Customer C,{today},,{next_week},,processing,Example Freight,East,yes
DEMO-105,DEMO-C4,Demo Customer D,{today},{today},{next_week},,dispatched,Sample Parcel,West,yes
DEMO-106,DEMO-C5,Demo Customer E,{today},,{next_week},,received,Sample Parcel,South,yes
"""
    feedback = f"""feedback_id,order_id,customer_id,text,complaint,rating,date
DEMO-F1,DEMO-101,DEMO-C1,My package was delayed,yes,2,{previous}
DEMO-F2,DEMO-103,DEMO-C1,I was charged twice,yes,1,{today}
DEMO-F3,DEMO-102,DEMO-C2,The item arrived damaged,yes,2,{today}
DEMO-F4,DEMO-102,DEMO-C2,The carrier arrived on time,no,5,{previous}
"""
    commit_dataset(db, orders.encode(), "synthetic-demo-orders.csv", "orders", {})
    commit_dataset(db, feedback.encode(), "synthetic-demo-feedback.csv", "feedback", {})
    db.commit()
