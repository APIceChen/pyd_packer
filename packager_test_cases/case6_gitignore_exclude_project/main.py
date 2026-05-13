from pathlib import Path

from app.runner import build_case_report


def main():
    project_root = Path(__file__).resolve().parent
    print('case6_gitignore_exclude_project start')
    print(build_case_report(project_root))


if __name__ == '__main__':
    main()
