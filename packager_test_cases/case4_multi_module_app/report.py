import json

import requests

from .config import AppConfig
from .services import summarize


def render_result(config):
    result = summarize(config.values)
    payload = {
        'app_name': config.app_name,
        'root': str(config.root),
        'requests_version': requests.__version__,
        'summary': result,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
