import json
from statistics import mean

import requests


def collect_runtime_info():
    return {
        'requests_version': requests.__version__,
        'sample_mean': mean([3, 5, 8, 13]),
        'available_attrs': len(dir(requests)),
    }


def main():
    print('case2_single_stdlib_third_party start')
    print(json.dumps(collect_runtime_info(), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
