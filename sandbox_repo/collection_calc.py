def calculate_collected_total(payments: list[dict], include_pending: bool = False) -> int:
    total = 0
    for p in payments:
        status = p.get('status')
        if status == 'SETTLED' or (include_pending and status == 'PENDING'):
            total += int(p.get('amount', 0))
    return total
