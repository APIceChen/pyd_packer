from pathlib import Path


def collect_case_report(project_root):
    root = Path(project_root)
    checks = {
        'docs_keep_exists': (root / 'docs' / 'KEEP.txt').exists(),
        'docs_ignore_exists': (root / 'docs' / 'IGNORE.txt').exists(),
        'public_json_exists': (root / 'config' / 'public.json').exists(),
        'private_json_exists': (root / 'config' / 'private.json').exists(),
        'private_asset_exists': (root / 'assets' / 'private' / 'secret.txt').exists(),
        'public_asset_exists': (root / 'assets' / 'public' / 'readme.txt').exists(),
        'temp_file_exists': (root / 'temp' / 'runtime.tmp').exists(),
        'ignored_dir_exists': (root / 'ignored_dir' / 'ignored.txt').exists(),
        'log_exists': (root / 'debug.log').exists(),
    }
    resource_files = sorted(
        str(path.relative_to(root)).replace('\\', '/')
        for path in root.rglob('*')
        if path.is_file() and path.suffix.lower() not in {'.py', '.pyc', '.pyd'}
    )
    return {
        'project_root': str(root),
        'checks': checks,
        'resource_files': resource_files,
    }
