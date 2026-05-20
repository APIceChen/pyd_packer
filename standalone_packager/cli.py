from __future__ import annotations

import argparse
import sys
from pathlib import Path

from standalone_packager.packager import (
    BuildOptions,
    DEFAULT_EXCLUDE_PATTERNS,
    OutputConflictStrategy,
    PackagerError,
    build_pyd,
    check_build_dependencies,
    check_msvc_environment,
    preview_build_files,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='standalone-packager',
        description='通用 Python .pyd 打包器，支持 GUI、预览、环境检查和命令行构建。',
    )
    parser.add_argument('--version', action='version', version='standalone-packager 0.1.0')
    subparsers = parser.add_subparsers(dest='command', metavar='COMMAND')

    gui_parser = subparsers.add_parser('gui', help='启动图形界面')
    gui_parser.set_defaults(func=_cmd_gui)

    build_cmd = subparsers.add_parser('build', help='构建 .pyd 打包产物')
    build_cmd.add_argument('--source', '-s', required=True, help='源 .py 文件或项目目录')
    build_cmd.add_argument('--output', '-o', required=True, help='输出目录')
    build_cmd.add_argument('--python', '-p', default=sys.executable, help='用于构建的 Python 解释器，默认使用当前解释器')
    build_cmd.add_argument('--runtime', choices=('none', 'complete', 'config'), default='none', help='运行环境模式：none 不携带；complete 完整打包；config 配置打包')
    build_cmd.add_argument('--launcher-mode', choices=('script', 'fastapi'), default='script', help='启动方式：script 普通 Python 入口；fastapi 使用 uvicorn 启动')
    build_cmd.add_argument('--fastapi-app', default='main:app', help='FastAPI/Uvicorn 应用对象，例如 main:app 或 app.main:app')
    build_cmd.add_argument('--host', default='0.0.0.0', help='FastAPI/Uvicorn 监听地址')
    build_cmd.add_argument('--port', type=int, default=8000, help='FastAPI/Uvicorn 监听端口')
    build_cmd.add_argument('--reload', action='store_true', help='FastAPI/Uvicorn 启用 reload')
    build_cmd.add_argument('--uvicorn-arg', action='append', default=[], help='追加 uvicorn 参数，可重复传入，例如 --uvicorn-arg --workers=2')
    build_cmd.add_argument('--entry', default='', help='目录模式入口文件，如 main.py')
    build_cmd.add_argument('--include-sources', action='store_true', help='复制 .py 源文件')
    build_cmd.add_argument('--no-resources', action='store_true', help='不复制非 Python 资源文件')
    build_cmd.add_argument('--clean', action='store_true', help='构建前清空输出目录')
    build_cmd.add_argument('--output-strategy', choices=(OutputConflictStrategy.KEEP, OutputConflictStrategy.CLEAN, OutputConflictStrategy.FAIL_IF_NOT_EMPTY), default=OutputConflictStrategy.KEEP, help='输出目录冲突策略')
    build_cmd.add_argument('--init-strategy', choices=('preserve', 'empty', 'skip'), default='preserve', help='__init__.py 处理策略')
    build_cmd.add_argument('--parallel', type=int, default=0, help='并行编译任务数，0 表示自动')
    build_cmd.add_argument('--exclude', action='append', default=[], help='追加排除规则，可重复传入')
    build_cmd.set_defaults(func=_cmd_build)

    preview_cmd = subparsers.add_parser('preview', help='预览将被编译/复制/跳过的文件')
    preview_cmd.add_argument('--source', '-s', required=True, help='源 .py 文件或项目目录')
    preview_cmd.add_argument('--entry', default='', help='目录模式入口文件，如 main.py')
    preview_cmd.add_argument('--no-resources', action='store_true', help='不预览非 Python 资源文件')
    preview_cmd.add_argument('--exclude', action='append', default=[], help='追加排除规则，可重复传入')
    preview_cmd.set_defaults(func=_cmd_preview)

    check_cmd = subparsers.add_parser('check', help='检查 Python 构建依赖')
    check_cmd.add_argument('--python', '-p', default=sys.executable, help='Python 解释器路径')
    check_cmd.set_defaults(func=_cmd_check)

    msvc_cmd = subparsers.add_parser('msvc-check', help='检查 MSVC 编译环境')
    msvc_cmd.set_defaults(func=_cmd_msvc_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        from standalone_packager.gui import run_app

        return run_app()
    args = parser.parse_args(argv)
    if not hasattr(args, 'func'):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except PackagerError as exc:
        print(f'错误: {exc}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('已取消', file=sys.stderr)
        return 130


def _cmd_gui(args: argparse.Namespace) -> int:
    from standalone_packager.gui import run_app

    return run_app()


def _combined_exclude_patterns(extra: list[str]) -> tuple[str, ...]:
    patterns = list(DEFAULT_EXCLUDE_PATTERNS)
    for item in extra:
        if item and item not in patterns:
            patterns.append(item)
    return tuple(patterns)


def _entry_tuple(entry: str) -> tuple[str, ...]:
    value = entry.strip().replace('\\', '/')
    return (value,) if value else ()


def _cmd_build(args: argparse.Namespace) -> int:
    options = BuildOptions(
        keep_build_artifacts=False,
        include_py_sources=args.include_sources,
        include_non_py_files=not args.no_resources,
        clean_output_dir=args.clean,
        output_conflict_strategy=args.output_strategy,
        exclude_patterns=_combined_exclude_patterns(args.exclude),
        parallel_jobs=args.parallel,
        init_file_strategy=args.init_strategy,
        entry_files=_entry_tuple(args.entry),
        runtime_mode=args.runtime,
        launcher_mode=args.launcher_mode,
        fastapi_app=args.fastapi_app,
        fastapi_host=args.host,
        fastapi_port=args.port,
        fastapi_reload=args.reload,
        fastapi_extra_args=tuple(args.uvicorn_arg),
    )

    def log(level: str, message: str) -> None:
        print(f'[{level}] {message}')

    result = build_pyd(args.source, args.output, args.python, options=options, log=log)
    print(result.message)
    if result.log_file:
        print(f'构建日志: {result.log_file}')
    if result.runtime_info:
        print(f'运行环境: {result.runtime_info.output_dir}')
        print(f'Python Runtime: {result.runtime_info.python_runtime_dir}')
        if result.runtime_info.virtualenv_dir:
            print(f'虚拟环境: {result.runtime_info.virtualenv_dir}')
        if result.runtime_info.uv_executable:
            print(f'uv: {result.runtime_info.uv_executable}')
    if args.launcher_mode == 'fastapi':
        extra = ' '.join(args.uvicorn_arg)
        print(f'FastAPI 启动: uvicorn {args.fastapi_app} --host {args.host} --port {args.port}{" --reload" if args.reload else ""}{(" " + extra) if extra else ""}')
    return 0


def _cmd_preview(args: argparse.Namespace) -> int:
    result = preview_build_files(
        args.source,
        exclude_patterns=_combined_exclude_patterns(args.exclude),
        include_non_py_files=not args.no_resources,
        entry_files=_entry_tuple(args.entry),
    )
    print(f'待编译 .py: {len(result.module_files)}')
    for path in result.module_files[:50]:
        print(f'  C {path}')
    if len(result.module_files) > 50:
        print(f'  ... 其余 {len(result.module_files) - 50} 个')
    print(f'资源文件: {len(result.resource_files)}')
    for path in result.resource_files[:50]:
        print(f'  R {path}')
    if len(result.resource_files) > 50:
        print(f'  ... 其余 {len(result.resource_files) - 50} 个')
    print(f'跳过文件: {len(result.skipped_files)}')
    for path in result.skipped_files[:50]:
        print(f'  S {path}')
    if len(result.skipped_files) > 50:
        print(f'  ... 其余 {len(result.skipped_files) - 50} 个')
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    result = check_build_dependencies(Path(args.python))
    print(f'Python: {result.executable}')
    print(f'uv 管理: {"是" if result.is_uv_managed else "否"}')
    print(f'已安装: {", ".join(result.available_packages) or "无"}')
    print(f'缺失: {", ".join(result.missing_packages) or "无"}')
    return 1 if result.missing_packages and not result.is_uv_managed else 0


def _cmd_msvc_check(args: argparse.Namespace) -> int:
    result = check_msvc_environment()
    print(f'MSVC 可用: {"是" if result.available else "否"}')
    print(f'cl.exe: {result.cl_path or "未找到"}')
    print(f'link.exe: {result.link_path or "未找到"}')
    if result.raw_output:
        print(result.raw_output)
    return 0 if result.available else 1
