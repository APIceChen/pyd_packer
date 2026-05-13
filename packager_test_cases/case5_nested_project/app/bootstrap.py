from pathlib import Path
import json

from .services.metrics import summarize_project_files
from .services.query import load_query_preview
from .utils.text_helper import load_text_file


def build_application_report(project_root):
    config_dir = project_root / 'config'
    assets_dir = project_root / 'assets'
    docs_dir = project_root / 'docs'
    summary = summarize_project_files(project_root)
    sql_preview = load_query_preview(assets_dir / 'sql' / 'query_template.sql')
    docs_preview = load_text_file(docs_dir / 'README.txt')
    settings_preview = load_text_file(config_dir / 'app_settings.json')
    feature_flags_preview = load_text_file(config_dir / 'feature_flags.yaml')
    payload = {
        'project_root': str(project_root),
        'summary': summary,
        'sql_preview': sql_preview,
        'docs_preview': docs_preview,
        'settings_preview': settings_preview,
        'feature_flags_preview': feature_flags_preview,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
