"""Domain models."""


class Base:
    def save(self):
        return self.validate()

    def validate(self):
        return True


class Order(Base):
    def __init__(self, items):
        self.items = items

    def total(self):
        return sum(i.price for i in self.items)

    def validate(self):
        ok = super().validate()
        return ok and self.total() >= 0
