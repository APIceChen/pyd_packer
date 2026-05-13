from pathlib import Path

from app.bootstrap import build_application_report


def main():
    project_root = Path(__file__).resolve().parent
    print('case5_nested_project start')
    print(build_application_report(project_root))


if __name__ == '__main__':
    main()
