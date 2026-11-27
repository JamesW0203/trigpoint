from shop import Order
from shop.payments.gateway import charge


def checkout(items, session):
    order = Order(items)
    order.save()
    session.record()
    return charge(order)
