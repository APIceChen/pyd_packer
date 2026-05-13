from pathlib import Path


def load_query_preview(sql_path):
    sql_text = Path(sql_path).read_text(encoding='utf-8')
    return ' '.join(line.strip() for line in sql_text.splitlines() if line.strip())[:160]
