from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import venv
from typing import Callable

from pathspec import PathSpec
from pathspec.patterns.gitwildmatch import GitWildMatchPattern


REQUIRED_BUILD_PACKAGES = ('setuptools', 'Cython')
BUILD_ENV_ROOT = Path.home() / '.standalone_packager' / 'build_envs'
DEFAULT_EXCLUDE_PATTERNS = (
    '.git/**',
    '.venv/**',
    'venv/**',
    'env/**',
    '__pycache__/**',
    '.mypy_cache/**',
    '.pytest_cache/**',
    '.ruff_cache/**',
    '.xxlcode/**',
    'exec_logs/**',
    'build/**',
    'dist/**',
    '.packager_build/**',
    'node_modules/**',
    'migrations/**',
    'alembic/**',
    'tests/**',
    'scripts/**',
    'examples/**',
    'docs/**',
    '*.pyc',
    '*.pyo',
)


class OutputConflictStrategy:
    KEEP = 'keep'
    CLEAN = 'clean'
    FAIL_IF_NOT_EMPTY = 'fail_if_not_empty'


@dataclass(slots=True)
class PythonInterpreterInfo:
    label: str
    executable: Path
    source: str
    version: str


@dataclass(slots=True)
class DependencyCheckResult:
    executable: Path
    missing_packages: list[str]
    available_packages: list[str]
    raw_output: str
    is_uv_managed: bool = False
    managed_base_executable: Path | None = None


@dataclass(slots=True)
class MsvcCheckResult:
    cl_path: Path | None
    link_path: Path | None
    available: bool
    raw_output: str


@dataclass(slots=True)
class BuildPrecheckResult:
    warnings: list[str]
    errors: list[str]
    msvc: MsvcCheckResult


@dataclass(slots=True)
class BuildPreviewResult:
    module_files: list[Path]
    resource_files: list[Path]
    skipped_files: list[Path]


@dataclass(slots=True)
class BuildEnvironmentInfo:
    base_executable: Path
    environment_dir: Path
    python_executable: Path
    created: bool


@dataclass(slots=True)
class PortableRuntimeInfo:
    mode: str
    output_dir: Path
    python_runtime_dir: Path
    virtualenv_dir: Path | None
    uv_executable: Path | None


@dataclass(slots=True)
class BuildRequest:
    source_path: Path
    output_dir: Path
    python_executable: Path
    keep_build_artifacts: bool = False
    include_py_sources: bool = False
    include_non_py_files: bool = True
    clean_output_dir: bool = False
    output_conflict_strategy: str = OutputConflictStrategy.KEEP
    exclude_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_PATTERNS
    parallel_jobs: int = 0
    init_file_strategy: str = 'preserve'
    entry_files: tuple[str, ...] = ()
    runtime_mode: str = 'none'
    launcher_mode: str = 'script'
    fastapi_app: str = 'main:app'
    fastapi_host: str = '0.0.0.0'
    fastapi_port: int = 8000
    fastapi_reload: bool = False
    fastapi_extra_args: tuple[str, ...] = ()


@dataclass(slots=True)
class BuildResult:
    success: bool
    message: str
    built_files: list[Path]
    skipped_files: list[Path]
    warning_messages: list[str]
    error_messages: list[str]
    log_file: Path | None = None
    runtime_info: PortableRuntimeInfo | None = None


@dataclass(slots=True)
class BuildOptions:
    keep_build_artifacts: bool = False
    include_py_sources: bool = False
    include_non_py_files: bool = True
    clean_output_dir: bool = False
    output_conflict_strategy: str = OutputConflictStrategy.KEEP
    exclude_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_PATTERNS
    parallel_jobs: int = 0
    init_file_strategy: str = 'preserve'
    entry_files: tuple[str, ...] = ()
    runtime_mode: str = 'none'
    launcher_mode: str = 'script'
    fastapi_app: str = 'main:app'
    fastapi_host: str = '0.0.0.0'
    fastapi_port: int = 8000
    fastapi_reload: bool = False
    fastapi_extra_args: tuple[str, ...] = ()


LogCallback = Callable[[str, str], None]


class PackagerError(RuntimeError):
    pass


class PydPackager:
    def __init__(self) -> None:
        self._skipped_files: list[Path] = []
        self._exclude_spec_cache: dict[tuple[str, tuple[str, ...]], PathSpec] = {}

    def build(self, request: BuildRequest, log: LogCallback | None = None) -> BuildResult:
        self._skipped_files = []
        source_path = request.source_path.resolve()
        output_dir = request.output_dir.resolve()
        python_executable = request.python_executable.resolve()

        if not python_executable.exists():
            raise PackagerError(f'Python 不存在: {python_executable}')
        if not source_path.exists():
            raise PackagerError(f'源路径不存在: {source_path}')

        if request.clean_output_dir:
            request.output_conflict_strategy = OutputConflictStrategy.CLEAN
        if output_dir.exists() and request.output_conflict_strategy == OutputConflictStrategy.FAIL_IF_NOT_EMPTY and any(output_dir.iterdir()):
            raise PackagerError(f'输出目录非空，已按策略停止构建: {output_dir}')
        if request.output_conflict_strategy == OutputConflictStrategy.CLEAN and output_dir.exists():
            shutil.rmtree(output_dir, ignore_errors=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        log_file = _create_build_log_file(output_dir)
        _append_build_log(log_file, f'源路径: {source_path}')
        _append_build_log(log_file, f'输出目录: {output_dir}')
        _append_build_log(log_file, f'Python: {python_executable}')

        precheck = precheck_build_request(request)
        for warning in precheck.warnings:
            if log:
                log('info', f'预检警告: {warning}')
            _append_build_log(log_file, f'[WARNING] {warning}')
        if precheck.msvc.available:
            if log:
                log('info', f'MSVC 编译环境可用: {precheck.msvc.cl_path}')
            _append_build_log(log_file, f'MSVC cl.exe: {precheck.msvc.cl_path}')
            _append_build_log(log_file, f'MSVC link.exe: {precheck.msvc.link_path}')
        for error in precheck.errors:
            _append_build_log(log_file, f'[ERROR] {error}')
        if precheck.errors:
            raise PackagerError('\n'.join(precheck.errors))

        module_specs = self._collect_module_specs(source_path, request.exclude_patterns, request.entry_files)
        if not module_specs:
            raise PackagerError('未找到可打包的 .py 文件')

        warning_messages: list[str] = []
        error_messages: list[str] = []
        if log:
            log('info', f'共发现 {len(module_specs)} 个待打包模块')
            if self._skipped_files:
                warning_messages.append(f'已跳过 {len(self._skipped_files)} 个非法模块文件')
                log('info', f'已跳过 {len(self._skipped_files)} 个非法模块文件')
            if request.include_non_py_files and source_path.is_dir():
                resource_count = self._count_non_python_files(source_path, request.exclude_patterns)
                log('info', f'共发现 {resource_count} 个资源文件待复制')

        with tempfile.TemporaryDirectory(prefix='standalone_packager_') as tmp_dir:
            tmp_root = Path(tmp_dir)
            setup_path = tmp_root / 'build_pyd.py'
            parallel_jobs = _resolve_parallel_jobs(request.parallel_jobs, len(module_specs))
            if log:
                log('info', f'并行任务数: {parallel_jobs}')
            self._write_setup_script(setup_path, module_specs, output_dir, request.keep_build_artifacts, parallel_jobs)
            process = subprocess.Popen(
                [str(python_executable), str(setup_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding='utf-8',
                errors='replace',
                bufsize=1,
            )
            collected_lines: list[str] = []
            assert process.stdout is not None
            for raw_line in process.stdout:
                collected_lines.append(raw_line)
                _append_build_log(log_file, raw_line.rstrip())
                if log:
                    for line in self._format_build_output(raw_line):
                        log('info', line)
            process.wait()
            output = ''.join(collected_lines).strip()
            if process.returncode != 0:
                error_messages.extend(self._format_build_output(output))
                _append_build_log(log_file, f'[ERROR] 构建进程退出码: {process.returncode}')
                raise PackagerError(output or '打包失败')

        if request.include_py_sources:
            self._copy_python_sources(source_path, output_dir, request.exclude_patterns)
        else:
            handle_python_package_markers(source_path, output_dir, request.exclude_patterns, request.init_file_strategy)
            self._copy_entry_files(source_path, output_dir, request.entry_files)

        if request.include_non_py_files:
            self._copy_non_python_files(source_path, output_dir, request.exclude_patterns)

        runtime_info = None
        if request.runtime_mode != 'none':
            runtime_info = prepare_portable_runtime(
                output_dir,
                python_executable,
                request.runtime_mode,
                source_path,
                request.entry_files,
                request.launcher_mode,
                request.fastapi_app,
                request.fastapi_host,
                request.fastapi_port,
                request.fastapi_reload,
                request.fastapi_extra_args,
            )
            _append_build_log(log_file, f'运行环境模式: {request.runtime_mode}')
            _append_build_log(log_file, f'启动方式: {request.launcher_mode}')
            if request.launcher_mode == 'fastapi':
                _append_build_log(log_file, f'FastAPI 应用: {request.fastapi_app}')
                _append_build_log(log_file, f'FastAPI 地址: {request.fastapi_host}:{request.fastapi_port}')
                if request.fastapi_reload:
                    _append_build_log(log_file, 'FastAPI reload: True')
                if request.fastapi_extra_args:
                    _append_build_log(log_file, f'FastAPI 额外参数: {" ".join(request.fastapi_extra_args)}')
            _append_build_log(log_file, f'Python Runtime: {runtime_info.python_runtime_dir}')
            if runtime_info.virtualenv_dir:
                _append_build_log(log_file, f'虚拟环境: {runtime_info.virtualenv_dir}')
            if runtime_info.uv_executable:
                _append_build_log(log_file, f'uv: {runtime_info.uv_executable}')

        built_files = self._collect_built_files(output_dir, source_path, request.include_py_sources, request.include_non_py_files)
        _append_build_log(log_file, f'打包完成，共生成 {len(built_files)} 个文件')
        return BuildResult(
            success=True,
            message=f'打包完成，共生成 {len(built_files)} 个文件',
            built_files=built_files,
            skipped_files=list(self._skipped_files),
            warning_messages=warning_messages,
            error_messages=error_messages,
            log_file=log_file,
            runtime_info=runtime_info,
        )

    def _collect_module_specs(self, source_path: Path, exclude_patterns: tuple[str, ...], entry_files: tuple[str, ...] = ()) -> list[tuple[str, str]]:
        if source_path.is_file():
            if source_path.suffix.lower() != '.py':
                raise PackagerError('单文件模式仅支持 .py 文件')
            if not source_path.stem.isidentifier():
                raise PackagerError(f'非法模块文件名，无法打包: {source_path.name}')
            return [(source_path.stem, source_path.as_posix())]

        root_parent = source_path.parent
        source_has_init = (source_path / '__init__.py').exists()
        entry_file_set = _normalize_entry_files(entry_files)
        specs: list[tuple[str, str]] = []
        for file_path in sorted(source_path.rglob('*.py')):
            if self._is_excluded(file_path, source_path, exclude_patterns):
                continue
            relative_to_source = file_path.relative_to(source_path).as_posix()
            if relative_to_source in entry_file_set:
                self._skipped_files.append(file_path)
                continue
            if source_has_init:
                relative = file_path.relative_to(root_parent)
            else:
                relative = file_path.relative_to(source_path)
            module_parts = relative.with_suffix('').parts
            if not all(part.isidentifier() for part in module_parts):
                self._skipped_files.append(file_path)
                continue
            module_name = '.'.join(module_parts)
            specs.append((module_name, file_path.as_posix()))
        return specs

    def _write_setup_script(self, setup_path: Path, module_specs: list[tuple[str, str]], output_dir: Path, keep_build_artifacts: bool, parallel_jobs: int) -> None:
        script = textwrap.dedent(
            f'''
            from pathlib import Path
            from setuptools import Extension, setup
            from Cython.Build import cythonize
            import os
            import shutil

            module_specs = {module_specs!r}
            output_dir = Path(r"{str(output_dir)}")
            build_temp = output_dir / '.packager_build'
            keep_build_artifacts = {keep_build_artifacts!r}
            parallel_jobs = {parallel_jobs!r}

            extensions = [Extension(module_name, [source_path]) for module_name, source_path in module_specs]
            generated_c_files = [Path(source_path).with_suffix('.c') for _, source_path in module_specs]
            build_args = ['build_ext']
            if parallel_jobs > 1:
                build_args.extend(['--parallel', str(parallel_jobs)])
            build_args.extend(['--build-lib', str(output_dir), '--build-temp', str(build_temp)])
            for extension in extensions:
                extension.extra_compile_args = ['/MP']
            setup(
                script_args=build_args,
                ext_modules=cythonize(
                    extensions,
                    compiler_directives={{'language_level': '3'}},
                    quiet=True,
                ),
                packages=[],
                py_modules=[],
            )

            if not keep_build_artifacts and build_temp.exists():
                shutil.rmtree(build_temp, ignore_errors=True)
            if not keep_build_artifacts:
                for item in generated_c_files:
                    if item.exists():
                        item.unlink()
            '''
        ).strip()
        setup_path.write_text(script, encoding='utf-8')

    def _copy_python_sources(self, source_path: Path, output_dir: Path, exclude_patterns: tuple[str, ...]) -> None:
        source_path = source_path.resolve()
        output_dir = output_dir.resolve()
        if source_path.is_file():
            shutil.copy2(source_path, output_dir / source_path.name)
            return
        source_has_init = (source_path / '__init__.py').exists()
        root_base = source_path.parent if source_has_init else source_path
        for py_file in source_path.rglob('*.py'):
            if self._is_excluded(py_file, source_path, exclude_patterns):
                continue
            relative = py_file.relative_to(root_base)
            target = output_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(py_file, target)

    def _copy_entry_files(self, source_path: Path, output_dir: Path, entry_files: tuple[str, ...]) -> None:
        if source_path.is_file() or not entry_files:
            return
        source_path = source_path.resolve()
        output_dir = output_dir.resolve()
        source_has_init = (source_path / '__init__.py').exists()
        root_base = source_path.parent if source_has_init else source_path
        for entry in _normalize_entry_files(entry_files):
            entry_path = (source_path / entry).resolve()
            try:
                entry_path.relative_to(source_path)
            except ValueError:
                continue
            if not entry_path.is_file() or entry_path.suffix.lower() != '.py':
                continue
            relative = entry_path.relative_to(root_base)
            target = output_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(entry_path, target)

    def _copy_non_python_files(self, source_path: Path, output_dir: Path, exclude_patterns: tuple[str, ...]) -> None:
        source_path = source_path.resolve()
        output_dir = output_dir.resolve()
        if source_path.is_file():
            return
        source_has_init = (source_path / '__init__.py').exists()
        root_base = source_path.parent if source_has_init else source_path
        excluded_suffixes = {'.py', '.pyc', '.pyo', '.pyd', '.so', '.dll', '.obj', '.exp', '.lib'}
        copied_count = 0
        for file_path in source_path.rglob('*'):
            if not file_path.is_file():
                continue
            if self._is_excluded(file_path, source_path, exclude_patterns):
                continue
            if file_path.suffix.lower() in excluded_suffixes:
                continue
            relative = file_path.relative_to(root_base)
            target = output_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file_path, target)
            copied_count += 1

    def _count_non_python_files(self, source_path: Path, exclude_patterns: tuple[str, ...]) -> int:
        if source_path.is_file():
            return 0
        excluded_suffixes = {'.py', '.pyc', '.pyo', '.pyd', '.so', '.dll', '.obj', '.exp', '.lib'}
        count = 0
        for file_path in source_path.rglob('*'):
            if not file_path.is_file():
                continue
            if self._is_excluded(file_path, source_path, exclude_patterns):
                continue
            if file_path.suffix.lower() in excluded_suffixes:
                continue
            count += 1
        return count

    def _is_excluded(self, file_path: Path, source_root: Path, exclude_patterns: tuple[str, ...]) -> bool:
        try:
            relative = file_path.resolve().relative_to(source_root.resolve())
        except ValueError:
            return False
        spec = self._get_exclude_spec(source_root, exclude_patterns)
        return _matches_exclude_spec(relative, spec)

    def _get_exclude_spec(self, source_root: Path, exclude_patterns: tuple[str, ...]) -> PathSpec:
        cache_key = (str(source_root.resolve()).lower(), exclude_patterns)
        spec = self._exclude_spec_cache.get(cache_key)
        if spec is None:
            spec = PathSpec.from_lines(GitWildMatchPattern, exclude_patterns)
            self._exclude_spec_cache[cache_key] = spec
        return spec

    def _format_build_output(self, output: str) -> list[str]:
        lines: list[str] = []
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if self._looks_like_mojibake(line):
                continue
            normalized = self._normalize_build_line(line)
            if normalized:
                lines.append(normalized)
        return self._deduplicate_summary_lines(lines)

    def _deduplicate_summary_lines(self, lines: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for line in lines:
            key = line.strip()
            if key in seen:
                continue
            seen.add(key)
            result.append(line)
        return result

    def _looks_like_mojibake(self, text: str) -> bool:
        bad_markers = ('���', '����', '\ufffd')
        return any(marker in text for marker in bad_markers)

    def _normalize_build_line(self, line: str) -> str:
        if line == 'running build_ext':
            return '开始执行 build_ext'
        if line.startswith('building ') and line.endswith(' extension'):
            return f'正在编译扩展: {line[9:-10]}'
        if line.startswith('creating '):
            return f'创建目录: {line[9:]}'
        if line.startswith('copying '):
            return f'复制文件: {line[8:]}'
        if line.startswith('warning: '):
            return f'警告: {line[9:]}'
        if line.endswith('.c') or line.endswith('.cpp'):
            return f'编译源码: {line}'
        if 'cl.exe' in line:
            return '调用 MSVC 编译器编译 C 源码'
        if 'link.exe' in line:
            return '调用链接器生成 pyd 文件'
        if line.startswith('error: '):
            return f'错误: {line[7:]}'
        return line

    def _collect_built_files(self, output_dir: Path, source_path: Path, include_py_sources: bool, include_non_py_files: bool) -> list[Path]:
        built_files = sorted(path for path in output_dir.rglob('*.pyd'))
        if source_path.is_dir():
            built_files.extend(sorted(path for path in output_dir.rglob('__init__.py')))
        if include_py_sources:
            built_files.extend(sorted(path for path in output_dir.rglob('*.py')))
        if include_non_py_files:
            built_files.extend(
                sorted(
                    path for path in output_dir.rglob('*')
                    if path.is_file() and path.suffix.lower() not in {'.py', '.pyc', '.pyo', '.pyd', '.so', '.dll', '.obj', '.exp', '.lib'}
                )
            )
        return built_files


def _normalize_entry_files(entry_files: tuple[str, ...]) -> set[str]:
    return {item.strip().replace('\\', '/').strip('/') for item in entry_files if item.strip()}


def _run_command_for_probe(command: list[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            encoding='utf-8',
            errors='replace',
        )
    except FileNotFoundError:
        return 1, ''
    output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
    return result.returncode, output


def _find_executable(name: str) -> Path | None:
    path = shutil.which(name)
    return Path(path).resolve() if path else None


def check_msvc_environment() -> MsvcCheckResult:
    cl_path = _find_executable('cl.exe')
    link_path = _find_executable('link.exe')
    outputs: list[str] = []
    if cl_path:
        _, output = _run_command_for_probe([str(cl_path)])
        if output:
            outputs.append(output)
    if link_path:
        _, output = _run_command_for_probe([str(link_path)])
        if output:
            outputs.append(output)
    return MsvcCheckResult(
        cl_path=cl_path,
        link_path=link_path,
        available=cl_path is not None and link_path is not None,
        raw_output='\n'.join(outputs),
    )


def precheck_build_request(request: BuildRequest) -> BuildPrecheckResult:
    errors: list[str] = []
    warnings: list[str] = []
    source_path = request.source_path.resolve()
    output_dir = request.output_dir.resolve()
    python_executable = request.python_executable.resolve()

    if not source_path.exists():
        errors.append(f'源路径不存在: {source_path}')
    if not python_executable.exists():
        errors.append(f'Python 不存在: {python_executable}')
    if source_path.exists():
        if request.output_conflict_strategy not in {OutputConflictStrategy.KEEP, OutputConflictStrategy.CLEAN, OutputConflictStrategy.FAIL_IF_NOT_EMPTY}:
            errors.append(f'未知输出目录处理策略: {request.output_conflict_strategy}')
        if request.init_file_strategy not in {'preserve', 'empty', 'skip'}:
            errors.append(f'未知 __init__.py 处理策略: {request.init_file_strategy}')
        if source_path.is_file() and source_path.suffix.lower() != '.py':
            errors.append('单文件模式仅支持 .py 文件')
        source_root = source_path.parent if source_path.is_file() else source_path
        try:
            output_dir.relative_to(source_root)
            warnings.append('输出目录位于源目录内部，可能被后续目录打包重复扫描；建议输出到源目录外部')
        except ValueError:
            pass
        try:
            source_root.relative_to(output_dir)
            warnings.append('源目录位于输出目录内部，清空输出目录时可能误删源文件；请谨慎使用“清空输出目录”')
        except ValueError:
            pass

    if request.launcher_mode not in {'script', 'fastapi'}:
        errors.append(f'未知启动方式: {request.launcher_mode}')
    if request.fastapi_port < 1 or request.fastapi_port > 65535:
        errors.append(f'FastAPI 端口无效: {request.fastapi_port}')
    if request.launcher_mode == 'fastapi' and ':' not in request.fastapi_app:
        warnings.append('FastAPI 应用建议使用 module:app 格式，例如 main:app')

    msvc = check_msvc_environment()
    if not msvc.available:
        errors.append('未检测到完整 MSVC 编译环境，请安装 Visual Studio Build Tools，并确认 cl.exe/link.exe 可在当前环境中访问')

    return BuildPrecheckResult(warnings=warnings, errors=errors, msvc=msvc)


def _create_build_log_file(output_dir: Path) -> Path:
    log_dir = output_dir / '.packager_logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return log_dir / f'build_{timestamp}.log'


def _append_build_log(log_file: Path, message: str) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open('a', encoding='utf-8', errors='replace') as file:
        file.write(message.rstrip() + '\n')


def _resolve_parallel_jobs(parallel_jobs: int, module_count: int) -> int:
    if module_count <= 1:
        return 1
    cpu_count = os.cpu_count() or 1
    auto_jobs = min(cpu_count, module_count, 8)
    if parallel_jobs <= 0:
        return max(1, auto_jobs)
    return max(1, min(parallel_jobs, module_count))


def find_project_dependency_files(project_root: str | Path) -> tuple[Path | None, Path | None]:
    root = Path(project_root).resolve()
    if root.is_file():
        root = root.parent
    pyproject_path = root / 'pyproject.toml'
    requirements_path = root / 'requirements.txt'
    return (
        pyproject_path if pyproject_path.exists() else None,
        requirements_path if requirements_path.exists() else None,
    )


def load_requirements_file(project_root: str | Path) -> list[str]:
    root = Path(project_root).resolve()
    if root.is_file():
        root = root.parent
    requirements_path = root / 'requirements.txt'
    if not requirements_path.exists():
        return []
    requirements: list[str] = []
    for raw_line in requirements_path.read_text(encoding='utf-8', errors='replace').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith(('-r ', '--requirement ', '-c ', '--constraint ')):
            continue
        requirements.append(line)
    return requirements


def sync_project_with_uv(project_root: str | Path, python_executable: str | Path) -> str:
    root = Path(project_root).resolve()
    if root.is_file():
        root = root.parent
    pyproject_path = root / 'pyproject.toml'
    if not pyproject_path.exists():
        raise PackagerError(f'未找到 pyproject.toml: {pyproject_path}')
    python_path = Path(python_executable).resolve()
    try:
        result = subprocess.run(
            ['uv', 'sync', '--python', str(python_path)],
            cwd=str(root),
            capture_output=True,
            encoding='utf-8',
            errors='replace',
        )
    except FileNotFoundError as exc:
        raise PackagerError('未找到 uv，请先安装 uv 后再执行 uv sync') from exc
    output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
    if result.returncode != 0:
        raise PackagerError(output or f'uv sync 执行失败: {root}')
    return output or f'uv sync 执行完成: {root}'


def install_requirements_with_uv(python_executable: str | Path, requirements: list[str]) -> str:
    if not requirements:
        return 'requirements.txt 中没有需要安装的依赖'
    python_path = Path(python_executable).resolve()
    try:
        result = subprocess.run(
            ['uv', 'pip', 'install', '--python', str(python_path), *requirements],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
        )
    except FileNotFoundError as exc:
        raise PackagerError('未找到 uv，请先安装 uv 后再安装 requirements.txt 依赖') from exc
    output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
    if result.returncode != 0:
        raise PackagerError(output or f'安装 requirements.txt 依赖失败: {python_path}')
    return output or f'已安装 requirements.txt 依赖: {len(requirements)} 个'


def load_project_exclude_patterns(project_root: str | Path, base_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_PATTERNS) -> tuple[str, ...]:
    root = Path(project_root).resolve()
    if root.is_file():
        root = root.parent

    patterns: list[str] = list(base_patterns)
    gitignore_path = root / '.gitignore'
    if gitignore_path.exists():
        for raw_line in gitignore_path.read_text(encoding='utf-8', errors='replace').splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#'):
                continue
            is_negation = line.startswith('!')
            normalized = line[1:] if is_negation else line
            normalized = normalized.replace('\\', '/')
            if normalized.startswith('./'):
                normalized = normalized[2:]
            if normalized.endswith('/'):
                normalized += '**'
            if not normalized:
                continue
            final_pattern = f'!{normalized}' if is_negation else normalized
            if final_pattern not in patterns:
                patterns.append(final_pattern)
    return tuple(patterns)


def check_build_dependencies(python_executable: str | Path, required_packages: tuple[str, ...] = REQUIRED_BUILD_PACKAGES) -> DependencyCheckResult:
    python_path = Path(python_executable).resolve()
    script = textwrap.dedent(
        f'''
        import importlib.util
        import os
        from pathlib import Path

        required = {required_packages!r}
        missing = []
        available = []
        for name in required:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
            else:
                available.append(name)

        exe = Path(os.path.realpath(__import__('sys').executable)).resolve()
        is_uv_managed = 'AppData\\\\Roaming\\\\uv\\\\python' in str(exe)
        print('AVAILABLE=' + ','.join(available))
        print('MISSING=' + ','.join(missing))
        print('IS_UV_MANAGED=' + ('1' if is_uv_managed else '0'))
        print('EXECUTABLE=' + str(exe))
        '''
    ).strip()
    result = subprocess.run(
        [str(python_path), '-c', script],
        capture_output=True,
        encoding='utf-8',
        errors='replace',
    )
    output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
    if result.returncode != 0:
        raise PackagerError(output or f'依赖检查失败: {python_path}')

    available_packages: list[str] = []
    missing_packages: list[str] = []
    is_uv_managed = False
    managed_executable: Path | None = None
    for line in result.stdout.splitlines():
        if line.startswith('AVAILABLE='):
            value = line.removeprefix('AVAILABLE=')
            available_packages = [item for item in value.split(',') if item]
        elif line.startswith('MISSING='):
            value = line.removeprefix('MISSING=')
            missing_packages = [item for item in value.split(',') if item]
        elif line.startswith('IS_UV_MANAGED='):
            is_uv_managed = line.removeprefix('IS_UV_MANAGED=') == '1'
        elif line.startswith('EXECUTABLE='):
            managed_executable = Path(line.removeprefix('EXECUTABLE='))
    return DependencyCheckResult(
        executable=python_path,
        missing_packages=missing_packages,
        available_packages=available_packages,
        raw_output=output,
        is_uv_managed=is_uv_managed,
        managed_base_executable=managed_executable,
    )


def _build_env_name_for_python(base_python: Path) -> str:
    safe = str(base_python.resolve()).replace(':', '').replace('\\', '_').replace('/', '_')
    return safe.lower()


def ensure_build_environment_with_uv(base_python_executable: str | Path, packages: tuple[str, ...] = REQUIRED_BUILD_PACKAGES) -> BuildEnvironmentInfo:
    base_python = Path(base_python_executable).resolve()
    env_dir = BUILD_ENV_ROOT / _build_env_name_for_python(base_python)
    python_exe = env_dir / 'Scripts' / 'python.exe'
    created = False

    try:
        BUILD_ENV_ROOT.mkdir(parents=True, exist_ok=True)
        if not python_exe.exists():
            result = subprocess.run(
                ['uv', 'venv', str(env_dir), '--python', str(base_python)],
                capture_output=True,
                encoding='utf-8',
                errors='replace',
            )
            output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
            if result.returncode != 0:
                raise PackagerError(output or f'创建构建环境失败: {env_dir}')
            created = True

        install_result = subprocess.run(
            ['uv', 'pip', 'install', '--python', str(python_exe), *packages],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
        )
    except FileNotFoundError as exc:
        raise PackagerError('未找到 uv，请先安装 uv 后再创建构建环境') from exc

    install_output = '\n'.join(part for part in [install_result.stdout.strip(), install_result.stderr.strip()] if part)
    if install_result.returncode != 0:
        raise PackagerError(install_output or f'安装构建依赖失败: {python_exe}')

    return BuildEnvironmentInfo(
        base_executable=base_python,
        environment_dir=env_dir,
        python_executable=python_exe,
        created=created,
    )


def rebuild_build_environment_with_uv(base_python_executable: str | Path, packages: tuple[str, ...] = REQUIRED_BUILD_PACKAGES) -> BuildEnvironmentInfo:
    base_python = Path(base_python_executable).resolve()
    env_dir = BUILD_ENV_ROOT / _build_env_name_for_python(base_python)
    if env_dir.exists():
        shutil.rmtree(env_dir, ignore_errors=True)
    return ensure_build_environment_with_uv(base_python, packages)


def remove_build_environment_for_python(base_python_executable: str | Path) -> Path:
    base_python = Path(base_python_executable).resolve()
    env_dir = BUILD_ENV_ROOT / _build_env_name_for_python(base_python)
    if env_dir.exists():
        shutil.rmtree(env_dir, ignore_errors=True)
    return env_dir


def install_build_dependencies_with_uv(python_executable: str | Path, packages: tuple[str, ...] = REQUIRED_BUILD_PACKAGES) -> str:
    python_path = Path(python_executable).resolve()
    dependency_result = check_build_dependencies(python_path, packages)
    if dependency_result.is_uv_managed:
        env_info = ensure_build_environment_with_uv(python_path, packages)
        return f'已为 uv 解释器创建/复用构建环境: {env_info.environment_dir}\n实际构建解释器: {env_info.python_executable}'
    try:
        result = subprocess.run(
            ['uv', 'pip', 'install', '--python', str(python_path), *packages],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
        )
    except FileNotFoundError as exc:
        raise PackagerError('未找到 uv，请先安装 uv 后再自动补齐解释器依赖') from exc

    output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
    if result.returncode != 0:
        raise PackagerError(output or f'安装依赖失败: {python_path}')
    return output or f'已为 {python_path} 安装依赖: {", ".join(packages)}'


def discover_uv_python_interpreters() -> list[PythonInterpreterInfo]:
    try:
        result = subprocess.run(
            ['uv', 'python', 'list'],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
        )
    except FileNotFoundError as exc:
        raise PackagerError('未找到 uv，请先安装 uv 后再使用解释器自动发现功能') from exc

    if result.returncode != 0:
        message = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
        raise PackagerError(message or 'uv python list 执行失败')

    interpreters: list[PythonInterpreterInfo] = []
    seen_paths: set[str] = set()
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line or '<download available>' in line:
            continue
        parts = line.rsplit(None, 1)
        if len(parts) != 2:
            continue
        label, executable = parts
        executable_path = Path(executable)
        normalized = str(executable_path).lower()
        if normalized in seen_paths or not executable_path.exists():
            continue
        seen_paths.add(normalized)
        version = _extract_version_from_label(label)
        source = 'uv' if 'AppData\\Roaming\\uv\\python' in str(executable_path) else 'system'
        interpreters.append(PythonInterpreterInfo(label=label, executable=executable_path, source=source, version=version))
    return interpreters


def _extract_version_from_label(label: str) -> str:
    prefixes = ('cpython-', 'pypy-', 'graalpy-')
    for prefix in prefixes:
        if label.startswith(prefix):
            version = label[len(prefix):].split('-', 1)[0]
            return version.replace('+freethreaded', ' ft')
    return label


def _find_pyvenv_cfg(start: Path) -> Path | None:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate_dir in (current, *current.parents):
        candidate = candidate_dir / 'pyvenv.cfg'
        if candidate.exists():
            return candidate
    return None


def _parse_pyvenv_cfg(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        if '=' not in raw_line:
            continue
        key, value = raw_line.split('=', 1)
        values[key.strip().lower()] = value.strip()
    return values


def _base_runtime_dir_for_python(python_executable: str | Path) -> Path:
    python_path = Path(python_executable).resolve()
    cfg_path = _find_pyvenv_cfg(python_path)
    if cfg_path is not None:
        home = _parse_pyvenv_cfg(cfg_path).get('home')
        if home:
            return Path(home).resolve()
    script = "import sys; from pathlib import Path; print(Path(getattr(sys, '_base_executable', sys.executable)).resolve().parent)"
    result = subprocess.run(
        [str(python_path), '-c', script],
        capture_output=True,
        encoding='utf-8',
        errors='replace',
    )
    if result.returncode != 0:
        output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
        raise PackagerError(output or f'无法识别 Python Runtime: {python_path}')
    return Path(result.stdout.strip()).resolve()


def _copy_python_runtime(base_runtime_dir: Path, target_dir: Path) -> None:
    if not (base_runtime_dir / 'python.exe').exists():
        raise PackagerError(f'Python Runtime 不完整，未找到 python.exe: {base_runtime_dir}')
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo')
    shutil.copytree(base_runtime_dir, target_dir, ignore=ignore)


def _copy_current_virtualenv(python_executable: Path, target_venv_dir: Path, runtime_python_dir: Path) -> Path:
    cfg_path = _find_pyvenv_cfg(python_executable)
    if cfg_path is None:
        raise PackagerError(f'当前构建解释器不是虚拟环境，无法复制 .venv: {python_executable}')
    source_venv_dir = cfg_path.parent
    if target_venv_dir.exists():
        shutil.rmtree(target_venv_dir, ignore_errors=True)
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo')
    shutil.copytree(source_venv_dir, target_venv_dir, ignore=ignore)
    target_cfg = target_venv_dir / 'pyvenv.cfg'
    if target_cfg.exists():
        values = _parse_pyvenv_cfg(target_cfg)
        lines = []
        written_home = False
        for raw_line in target_cfg.read_text(encoding='utf-8', errors='replace').splitlines():
            if raw_line.lower().startswith('home') and '=' in raw_line:
                lines.append(f'home = {runtime_python_dir.resolve()}')
                written_home = True
            else:
                lines.append(raw_line)
        if not written_home:
            lines.insert(0, f'home = {runtime_python_dir.resolve()}')
        target_cfg.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return target_venv_dir / 'Scripts' / 'python.exe'


def _copy_uv_executable(target_tools_dir: Path) -> Path:
    uv_path = shutil.which('uv') or shutil.which('uv.exe')
    if not uv_path:
        raise PackagerError('未找到 uv，无法生成配置打包产物')
    target_tools_dir.mkdir(parents=True, exist_ok=True)
    target = target_tools_dir / 'uv.exe'
    shutil.copy2(uv_path, target)
    return target


def _copy_uv_project_files(source_path: Path, output_dir: Path) -> None:
    root = source_path if source_path.is_dir() else source_path.parent
    for name in ('pyproject.toml', 'uv.lock'):
        source_file = root / name
        if source_file.exists():
            shutil.copy2(source_file, output_dir / name)


def _sync_output_virtualenv(output_dir: Path, venv_python: Path) -> None:
    pyproject_path = output_dir / 'pyproject.toml'
    requirements_path = output_dir / 'requirements.txt'
    if pyproject_path.exists():
        try:
            result = subprocess.run(
                ['uv', 'sync', '--python', str(venv_python)],
                cwd=str(output_dir),
                capture_output=True,
                encoding='utf-8',
                errors='replace',
            )
        except FileNotFoundError as exc:
            raise PackagerError('未找到 uv，无法为完整打包产物安装项目依赖') from exc
        output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
        if result.returncode != 0:
            raise PackagerError(output or f'完整打包依赖同步失败: {output_dir}')
        return
    if requirements_path.exists():
        try:
            result = subprocess.run(
                ['uv', 'pip', 'install', '--python', str(venv_python), '-r', str(requirements_path)],
                cwd=str(output_dir),
                capture_output=True,
                encoding='utf-8',
                errors='replace',
            )
        except FileNotFoundError as exc:
            raise PackagerError('未找到 uv，无法为完整打包产物安装 requirements.txt 依赖') from exc
        output = '\n'.join(part for part in [result.stdout.strip(), result.stderr.strip()] if part)
        if result.returncode != 0:
            raise PackagerError(output or f'完整打包 requirements.txt 安装失败: {output_dir}')


def _write_runtime_launchers(
    output_dir: Path,
    mode: str,
    entry_files: tuple[str, ...] = (),
    launcher_mode: str = 'script',
    fastapi_app: str = 'main:app',
    fastapi_host: str = '0.0.0.0',
    fastapi_port: int = 8000,
    fastapi_reload: bool = False,
    fastapi_extra_args: tuple[str, ...] = (),
) -> None:
    entry_file = entry_files[0].replace('\\', '/') if entry_files else 'main.py'
    launcher = output_dir / 'launcher.py'
    if launcher_mode == 'fastapi':
        extra_args = list(fastapi_extra_args)
        if fastapi_reload and '--reload' not in extra_args:
            extra_args.append('--reload')
        launcher.write_text(
            "from pathlib import Path\n"
            "import subprocess\n"
            "import sys\n\n"
            "ROOT = Path(__file__).resolve().parent\n"
            "sys.path.insert(0, str(ROOT))\n"
            f"APP = {fastapi_app!r}\n"
            f"HOST = {fastapi_host!r}\n"
            f"PORT = {int(fastapi_port)!r}\n"
            f"EXTRA_ARGS = {extra_args!r}\n\n"
            "command = [sys.executable, '-m', 'uvicorn', APP, '--host', HOST, '--port', str(PORT), *EXTRA_ARGS, *sys.argv[1:]]\n"
            "raise SystemExit(subprocess.call(command, cwd=str(ROOT)))\n",
            encoding='utf-8',
        )
    else:
        launcher.write_text(
            "from pathlib import Path\n"
            "import runpy\n"
            "import sys\n\n"
            "ROOT = Path(__file__).resolve().parent\n"
            "sys.path.insert(0, str(ROOT))\n"
            f"ENTRY = ROOT / {entry_file!r}\n"
            "if not ENTRY.exists():\n"
            "    raise SystemExit(f'入口文件不存在: {ENTRY}')\n"
            "runpy.run_path(str(ENTRY), run_name='__main__')\n",
            encoding='utf-8',
        )
    if mode == 'complete':
        start = "@echo off\r\nchcp 65001 >nul\r\ncd /d \"%~dp0\"\r\n\".venv\\Scripts\\python.exe\" launcher.py %*\r\n"
    else:
        start = "@echo off\r\nchcp 65001 >nul\r\ncd /d \"%~dp0\"\r\nif not exist \".venv\\Scripts\\python.exe\" call bootstrap.bat\r\n\".venv\\Scripts\\python.exe\" launcher.py %*\r\n"
        (output_dir / 'bootstrap.bat').write_text(
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "cd /d \"%~dp0\"\r\n"
            "\"runtime\\python\\python.exe\" \"tools\\uv.exe\" sync --python \"runtime\\python\\python.exe\"\r\n",
            encoding='utf-8',
        )
    (output_dir / 'start.bat').write_text(start, encoding='utf-8')

def prepare_portable_runtime(
    output_dir: Path,
    python_executable: str | Path,
    mode: str,
    source_path: Path,
    entry_files: tuple[str, ...] = (),
    launcher_mode: str = 'script',
    fastapi_app: str = 'main:app',
    fastapi_host: str = '0.0.0.0',
    fastapi_port: int = 8000,
    fastapi_reload: bool = False,
    fastapi_extra_args: tuple[str, ...] = (),
) -> PortableRuntimeInfo:
    if mode not in {'complete', 'config'}:
        raise PackagerError(f'未知运行环境模式: {mode}')
    output_dir = output_dir.resolve()
    runtime_python_dir = output_dir / 'runtime' / 'python'
    base_runtime_dir = _base_runtime_dir_for_python(python_executable)
    _copy_python_runtime(base_runtime_dir, runtime_python_dir)
    uv_executable = None
    virtualenv_dir = None
    if mode == 'complete':
        virtualenv_dir = output_dir / '.venv'
        venv_python = _copy_current_virtualenv(Path(python_executable), virtualenv_dir, runtime_python_dir)
        _copy_uv_project_files(source_path, output_dir)
        _sync_output_virtualenv(output_dir, venv_python)
    else:
        uv_executable = _copy_uv_executable(output_dir / 'tools')
        _copy_uv_project_files(source_path, output_dir)
    _write_runtime_launchers(
        output_dir,
        mode,
        entry_files,
        launcher_mode,
        fastapi_app,
        fastapi_host,
        fastapi_port,
        fastapi_reload,
        fastapi_extra_args,
    )
    return PortableRuntimeInfo(
        mode=mode,
        output_dir=output_dir,
        python_runtime_dir=runtime_python_dir,
        virtualenv_dir=virtualenv_dir,
        uv_executable=uv_executable,
    )


def handle_python_package_markers(source_path: Path, output_dir: Path, exclude_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_PATTERNS, strategy: str = 'preserve') -> None:
    if strategy == 'skip':
        return
    if strategy not in {'preserve', 'empty'}:
        raise PackagerError(f'未知 __init__.py 处理策略: {strategy}')
    source_path = source_path.resolve()
    output_dir = output_dir.resolve()
    if source_path.is_file():
        return
    source_has_init = (source_path / '__init__.py').exists()
    root_base = source_path.parent if source_has_init else source_path
    exclude_spec = PathSpec.from_lines(GitWildMatchPattern, exclude_patterns)
    for init_file in source_path.rglob('__init__.py'):
        relative_to_source = init_file.relative_to(source_path)
        if _matches_exclude_spec(relative_to_source, exclude_spec):
            continue
        relative = init_file.relative_to(root_base)
        target = output_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if strategy == 'empty':
            target.write_text('', encoding='utf-8')
        else:
            shutil.copy2(init_file, target)


def copy_python_package_markers(source_path: Path, output_dir: Path, exclude_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_PATTERNS) -> None:
    handle_python_package_markers(source_path, output_dir, exclude_patterns, 'preserve')


def _matches_exclude_spec(relative_path: Path, exclude_spec: PathSpec) -> bool:
    relative_posix = relative_path.as_posix().strip('/')
    if not relative_posix:
        return False
    candidates = [relative_posix]
    if relative_path.suffix == '':
        candidates.append(relative_posix + '/')
    return any(exclude_spec.match_file(candidate) for candidate in candidates)


def preview_build_files(source_path: str | Path, exclude_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_PATTERNS, include_non_py_files: bool = True, entry_files: tuple[str, ...] = ()) -> BuildPreviewResult:
    packager = PydPackager()
    source = Path(source_path).resolve()
    module_specs = packager._collect_module_specs(source, exclude_patterns, entry_files)
    module_files = [Path(path) for _, path in module_specs]
    resource_files: list[Path] = []
    if include_non_py_files and source.is_dir():
        excluded_suffixes = {'.py', '.pyc', '.pyo', '.pyd', '.so', '.dll', '.obj', '.exp', '.lib'}
        for file_path in sorted(source.rglob('*')):
            if not file_path.is_file():
                continue
            if packager._is_excluded(file_path, source, exclude_patterns):
                continue
            if file_path.suffix.lower() in excluded_suffixes:
                continue
            resource_files.append(file_path)
    return BuildPreviewResult(module_files=module_files, resource_files=resource_files, skipped_files=list(packager._skipped_files))


def detect_fastapi_app(source_path: str | Path) -> str | None:
    source = Path(source_path).resolve()
    root = source if source.is_dir() else source.parent
    candidates = [source] if source.is_file() else [root / 'main.py', root / 'app' / 'main.py', *root.rglob('*.py')]
    seen: set[Path] = set()
    for file_path in candidates:
        if file_path in seen or not file_path.is_file() or file_path.suffix.lower() != '.py':
            continue
        seen.add(file_path)
        try:
            text = file_path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        if 'FastAPI' not in text:
            continue
        match = re.search(r'(?m)^\s*([A-Za-z_]\w*)\s*=\s*FastAPI\s*\(', text)
        if not match:
            continue
        app_name = match.group(1)
        try:
            relative = file_path.relative_to(root).with_suffix('')
        except ValueError:
            continue
        module = '.'.join(relative.parts)
        if module == '__init__':
            module = root.name
        return f'{module}:{app_name}'
    return None


def build_pyd(source_path: str, output_dir: str, python_executable: str | None = None, options: BuildOptions | None = None, log: LogCallback | None = None) -> BuildResult:
    options = options or BuildOptions()
    request = BuildRequest(
        source_path=Path(source_path),
        output_dir=Path(output_dir),
        python_executable=Path(python_executable or sys.executable),
        keep_build_artifacts=options.keep_build_artifacts,
        include_py_sources=options.include_py_sources,
        include_non_py_files=options.include_non_py_files,
        clean_output_dir=options.clean_output_dir,
        output_conflict_strategy=options.output_conflict_strategy,
        exclude_patterns=options.exclude_patterns,
        parallel_jobs=options.parallel_jobs,
        init_file_strategy=options.init_file_strategy,
        entry_files=options.entry_files,
        runtime_mode=options.runtime_mode,
        launcher_mode=options.launcher_mode,
        fastapi_app=options.fastapi_app,
        fastapi_host=options.fastapi_host,
        fastapi_port=options.fastapi_port,
        fastapi_reload=options.fastapi_reload,
        fastapi_extra_args=options.fastapi_extra_args,
    )
    return PydPackager().build(request, log=log)
