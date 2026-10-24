"""Денежные расчёты для учёта платежей.

Отдельный модуль без зависимостей от config/БД: им пользуются и `database.py`
(разовая разноска истории), и `models.py` (разнесение новых платежей).
"""
from decimal import Decimal, ROUND_DOWN


def split_amount(total, parts: int) -> list[Decimal]:
    """Делит сумму на равные части так, чтобы сумма частей совпала с исходной.

    Копейки: делим до копейки и остаток отдаём последней части — иначе в учёте
    появлялись бы «потерянные» копейки.
    """
    if parts <= 0:
        return []
    total = Decimal(str(total or 0)).quantize(Decimal("0.01"))
    base = (total / Decimal(parts)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    shares = [base] * (parts - 1)
    shares.append(total - base * (parts - 1))
    return shares
