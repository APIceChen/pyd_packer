import json

from .services.collector import collect_case_report


def build_case_report(project_root):
    return json.dumps(collect_case_report(project_root), ensure_ascii=False, indent=2)
