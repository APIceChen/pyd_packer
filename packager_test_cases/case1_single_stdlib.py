import json
import math
from datetime import datetime
from pathlib import Path


def build_report(numbers):
    return {
        'timestamp': datetime.now().isoformat(timespec='seconds'),
        'cwd': str(Path.cwd()),
        'count': len(numbers),
        'sum': sum(numbers),
        'sqrt_sum': round(math.sqrt(sum(numbers)), 4),
    }


def main():
    numbers = [4, 9, 16, 25]
    report = build_report(numbers)
    print('case1_single_stdlib start')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
