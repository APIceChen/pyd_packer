from pathlib import Path


def summarize_project_files(project_root):
    root = Path(project_root)
    counts = {
        'py_files': 0,
        'json_files': 0,
        'yaml_files': 0,
        'sql_files': 0,
        'txt_files': 0,
    }
    for file_path in root.rglob('*'):
        if not file_path.is_file():
            continue
        suffix = file_path.suffix.lower()
        if suffix == '.py':
            counts['py_files'] += 1
        elif suffix == '.json':
            counts['json_files'] += 1
        elif suffix in {'.yaml', '.yml'}:
            counts['yaml_files'] += 1
        elif suffix == '.sql':
            counts['sql_files'] += 1
        elif suffix == '.txt':
            counts['txt_files'] += 1
    counts['total_files'] = sum(counts.values())
    return counts
