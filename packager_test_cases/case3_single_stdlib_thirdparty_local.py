import json
from pathlib import Path

import requests

from local_helper_case3 import describe_order


def main():
    payload = describe_order('SO-2025-001', ['12.50', '8.00', '19.99'])
    payload['entry_file'] = Path(__file__).name
    payload['requests_package'] = requests.__name__
    print('case3_single_with_local_import start')
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
