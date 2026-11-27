import json

from ..models import Order
from . import fees


def charge(order: Order):
    amount = order.total() + fees.compute(order)
    payload = json.dumps({"amount": amount})
    record(payload)
    return payload


def record(payload):
    print(payload)
