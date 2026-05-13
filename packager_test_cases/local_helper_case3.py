from decimal import Decimal

import requests


def describe_order(order_id, prices):
    total = sum(Decimal(value) for value in prices)
    return {
        'order_id': order_id,
        'line_count': len(prices),
        'total': f'{total:.2f}',
        'requests_version': requests.__version__,
    }
