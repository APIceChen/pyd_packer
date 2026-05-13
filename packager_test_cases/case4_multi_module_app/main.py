from pathlib import Path

from .config import AppConfig
from .report import render_result


def main():
    config = AppConfig(
        app_name='case4_multi_module_app',
        root=Path(__file__).resolve().parent,
        values=[2, 4, 6, 8, 10],
    )
    print('case4_multi_module_app start')
    print(render_result(config))


if __name__ == '__main__':
    main()
