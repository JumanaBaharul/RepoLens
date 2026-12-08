class QuotePolicy:
    def __init__(self, ceiling: int):
        self.ceiling = ceiling

    def allows(self, weight: int) -> bool:
        return 0 <= weight <= self.ceiling
