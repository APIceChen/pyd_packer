from __future__ import annotations

from pathlib import Path
import argparse
import contextlib
import io
import os
import queue
import shlex
import sys
import threading
import time

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QProgressBar,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from pathspec import PathSpec
from pathspec.patterns.gitwildmatch import GitWildMatchPattern

from standalone_packager.packager import (
    BUILD_ENV_ROOT,
    BuildOptions,
    DEFAULT_EXCLUDE_PATTERNS,
    OutputConflictStrategy,
    PackagerError,
    PythonInterpreterInfo,
    REQUIRED_BUILD_PACKAGES,
    build_pyd,
    check_build_dependencies,
    check_msvc_environment,
    detect_fastapi_app,
    discover_uv_python_interpreters,
    ensure_build_environment_with_uv,
    find_project_dependency_files,
    install_build_dependencies_with_uv,
    install_requirements_with_uv,
    load_project_exclude_patterns,
    load_requirements_file,
    preview_build_files,
    rebuild_build_environment_with_uv,
    remove_build_environment_for_python,
    sync_project_with_uv,
)


class ExcludePatternsDialog(QDialog):
    def __init__(self, patterns: list[str], default_patterns: list[str], project_patterns: list[str], source_path: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.default_patterns = list(default_patterns)
        self.project_patterns = list(project_patterns)
        self.source_path = source_path
        self.setWindowTitle('排除规则管理')
        self.resize(880, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        hint = QLabel('每行一条排除规则。用于控制打包时哪些目录或文件既不打包，也不复制。\n默认会合并系统规则与当前项目 .gitignore 中的忽略规则。')
        hint.setObjectName('HintLabel')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.summary_label = QLabel()
        self.summary_label.setObjectName('HintLabel')
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.editor = QPlainTextEdit()
        self.editor.setPlainText('\n'.join(patterns))
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.editor.setFont(QFont('Cascadia Code', 11))
        self.editor.textChanged.connect(self._refresh_summary)
        layout.addWidget(self.editor, 1)

        select_row = QHBoxLayout()
        select_row.setSpacing(8)
        self.select_exclude_button = QPushButton('可视化选择文件/目录')
        self.select_exclude_button.setToolTip('从源路径树形选择需要排除的文件或目录，自动生成排除规则')
        if source_path and source_path.is_dir():
            self.select_exclude_button.clicked.connect(self._select_exclude_paths)
        else:
            self.select_exclude_button.setEnabled(False)
            self.select_exclude_button.setToolTip('请先选择源路径')
        select_row.addWidget(self.select_exclude_button)
        select_row.addStretch(1)
        layout.addLayout(select_row)

        button_row = QHBoxLayout()
        self.reset_button = QPushButton('恢复默认规则')
        self.reset_button.clicked.connect(self._reset_defaults)
        self.save_button = QPushButton('保存并关闭')
        self.save_button.clicked.connect(self.accept)
        self.cancel_button = QPushButton('取消')
        self.cancel_button.clicked.connect(self.reject)
        button_row.addWidget(self.reset_button)
        button_row.addStretch(1)
        button_row.addWidget(self.cancel_button)
        button_row.addWidget(self.save_button)
        layout.addLayout(button_row)
        self._refresh_summary()

    def _select_exclude_paths(self) -> None:
        if not self.source_path or not self.source_path.is_dir():
            QMessageBox.warning(self, '选择排除文件/目录', '源路径无效')
            return
        current_patterns = tuple(self.patterns())
        dialog = ExcludePathSelectDialog(self.source_path, current_patterns, self)
        if dialog.exec() != QDialog.Accepted:
            return
        added = 0
        removed = 0
        for pattern in dialog.selected_patterns:
            if pattern.startswith('!'):
                remove_pattern = pattern[1:]
                existing = self.patterns()
                if remove_pattern in existing:
                    text = self.editor.toPlainText()
                    lines = [line for line in text.splitlines() if line.strip() != remove_pattern]
                    self.editor.setPlainText('\n'.join(lines))
                    removed += 1
            else:
                existing = self.patterns()
                if pattern not in existing:
                    self.editor.appendPlainText(pattern)
                    added += 1
        if added > 0 or removed > 0:
            self._refresh_summary()

    def _reset_defaults(self) -> None:
        self.editor.setPlainText('\n'.join(self.default_patterns))

    def _refresh_summary(self) -> None:
        patterns = self.patterns()
        system_set = set(self.default_patterns)
        project_set = set(self.project_patterns)
        system_count = sum(1 for item in patterns if item in system_set)
        project_count = sum(1 for item in patterns if item in project_set)
        custom_count = sum(1 for item in patterns if item not in system_set and item not in project_set)
        negation_count = sum(1 for item in patterns if item.startswith('!'))
        self.summary_label.setText(
            f'规则统计：共 {len(patterns)} 条｜系统默认 {system_count} 条｜项目 .gitignore {project_count} 条｜手动补充 {custom_count} 条｜反向包含 {negation_count} 条'
        )

    def patterns(self) -> list[str]:
        return [line.strip() for line in self.editor.toPlainText().splitlines() if line.strip()]


class FastAPIConfigDialog(QDialog):
    def __init__(self, app: str = 'main:app', host: str = '0.0.0.0', port: int = 8000, reload: bool = False, extra_args: str = '', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle('FastAPI / Uvicorn 启动配置')
        self.resize(520, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        hint = QLabel('配置使用 python -m uvicorn 启动 FastAPI 应用的参数。\n应用格式为 module:attribute，如 main:app 或 app.main:app。')
        hint.setObjectName('HintLabel')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)

        self.app_edit = QLineEdit(app)
        self.app_edit.setPlaceholderText('main:app 或 app.main:app')
        form.addRow('应用:', self.app_edit)

        host_port_row = QHBoxLayout()
        host_port_row.setSpacing(8)
        self.host_edit = QLineEdit(host)
        self.host_edit.setMaximumWidth(140)
        self.host_edit.setPlaceholderText('0.0.0.0')
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(port)
        self.port_spin.setMaximumWidth(100)
        host_port_row.addWidget(QLabel('Host:'))
        host_port_row.addWidget(self.host_edit)
        host_port_row.addWidget(QLabel('Port:'))
        host_port_row.addWidget(self.port_spin)
        host_port_row.addStretch(1)
        form.addRow('监听地址:', host_port_row)

        options_row = QHBoxLayout()
        options_row.setSpacing(16)
        self.reload_check = QCheckBox('启用 reload')
        self.reload_check.setChecked(reload)
        options_row.addWidget(self.reload_check)
        options_row.addStretch(1)
        form.addRow('选项:', options_row)

        self.extra_args_edit = QLineEdit(extra_args)
        self.extra_args_edit.setPlaceholderText('额外 uvicorn 参数，如 --workers 2')
        form.addRow('额外参数:', self.extra_args_edit)

        layout.addLayout(form)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        cancel_button = QPushButton('取消')
        cancel_button.clicked.connect(self.reject)
        ok_button = QPushButton('确定')
        ok_button.clicked.connect(self.accept)
        ok_button.setDefault(True)
        button_row.addWidget(cancel_button)
        button_row.addWidget(ok_button)
        layout.addLayout(button_row)

    @property
    def config(self) -> dict:
        return {
            'app': self.app_edit.text().strip() or 'main:app',
            'host': self.host_edit.text().strip() or '0.0.0.0',
            'port': self.port_spin.value(),
            'reload': self.reload_check.isChecked(),
            'extra_args': self.extra_args_edit.text().strip(),
        }


class BuildPreviewDialog(QDialog):
    def __init__(self, source_path: Path, result, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source_path = source_path.resolve()
        self.setWindowTitle('文件预览')
        self.resize(880, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        summary = QLabel(f'待编译 {len(result.module_files)} 个｜资源 {len(result.resource_files)} 个｜跳过 {len(result.skipped_files)} 个')
        summary.setObjectName('HintLabel')
        layout.addWidget(summary)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['文件', '处理方式'])
        self.tree.setColumnWidth(0, 560)
        layout.addWidget(self.tree, 1)

        self._nodes: dict[str, QTreeWidgetItem] = {}
        self._add_group('待编译 .py', result.module_files, '编译为 .pyd')
        self._add_group('资源文件', result.resource_files, '复制资源')
        self._add_group('跳过文件', result.skipped_files, '跳过/保留入口')
        self.tree.expandToDepth(1)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        close_button = QPushButton('关闭')
        close_button.clicked.connect(self.accept)
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

    def _relative_label(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.source_path).as_posix()
        except ValueError:
            return str(path)

    def _add_group(self, title: str, files: list[Path], action: str) -> None:
        group = QTreeWidgetItem([f'{title} ({len(files)})', action])
        self.tree.addTopLevelItem(group)
        group_key = title
        for file_path in sorted(files, key=lambda item: self._relative_label(item)):
            relative = self._relative_label(file_path)
            parent = group
            prefix = group_key
            parts = relative.split('/')
            for part in parts[:-1]:
                prefix = f'{prefix}/{part}'
                node = self._nodes.get(prefix)
                if node is None:
                    node = QTreeWidgetItem([part, '目录'])
                    parent.addChild(node)
                    self._nodes[prefix] = node
                parent = node
            parent.addChild(QTreeWidgetItem([parts[-1], action]))


class ExcludePathSelectDialog(QDialog):
    def __init__(self, source_path: Path, exclude_patterns: tuple[str, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source_path = source_path.resolve()
        self.selected_patterns: list[str] = []
        self.existing_matched: set[str] = set()
        self.setWindowTitle('选择排除文件/目录')
        self.resize(820, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        hint = QLabel('勾选需要排除的文件或目录。\n☑ 已勾选项表示当前已被排除规则匹配，取消勾选可移除对应规则；☐ 未勾选表示未排除，勾选后加入排除列表。')
        hint.setObjectName('HintLabel')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['文件/目录', '排除规则', '状态'])
        self.tree.setColumnWidth(0, 320)
        self.tree.setColumnWidth(1, 200)
        self.tree.setColumnWidth(2, 80)
        self.tree.setAlternatingRowColors(True)
        layout.addWidget(self.tree, 1)

        self.matched_count_label = QLabel()
        self.matched_count_label.setObjectName('HintLabel')
        layout.addWidget(self.matched_count_label)

        self._populate(exclude_patterns)
        self.tree.expandToDepth(1)
        self._update_matched_count()

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        cancel_button = QPushButton('取消')
        cancel_button.clicked.connect(self.reject)
        ok_button = QPushButton('确认选择')
        ok_button.clicked.connect(self._accept_selection)
        button_row.addWidget(cancel_button)
        button_row.addWidget(ok_button)
        layout.addLayout(button_row)

    def _populate(self, exclude_patterns: tuple[str, ...]) -> None:
        spec = PathSpec.from_lines(GitWildMatchPattern, exclude_patterns) if exclude_patterns else None
        self._add_path(self.source_path, self.tree.invisibleRootItem(), spec)

    def _is_matched_by_pattern(self, path: Path, spec: PathSpec | None) -> bool:
        if not spec:
            return False
        try:
            relative = path.relative_to(self.source_path)
            relative_posix = relative.as_posix()
            if relative_posix == '.':
                return False
            return bool(spec.match_file(relative_posix))
        except ValueError:
            return False

    def _find_matching_pattern(self, path: Path, patterns: tuple[str, ...]) -> str | None:
        try:
            relative = path.relative_to(self.source_path)
            relative_posix = relative.as_posix()
        except ValueError:
            return None
        for pattern in patterns:
            pattern_spec = PathSpec.from_lines(GitWildMatchPattern, [pattern])
            if pattern_spec.match_file(relative_posix):
                return pattern
        return None

    def _add_path(self, path: Path, parent: QTreeWidgetItem, spec: PathSpec | None) -> None:
        try:
            relative = path.relative_to(self.source_path)
        except ValueError:
            return
        is_root = relative.as_posix() == '.'
        label = path.name if is_root else path.name
        relative_posix = '' if is_root else relative.as_posix()

        is_matched = self._is_matched_by_pattern(path, spec)
        pattern = f'{relative_posix}/**' if (path.is_dir() and not is_root) else (relative_posix if not is_root else '')

        item = QTreeWidgetItem([label, pattern or '-', '已排除' if is_matched else '未排除'])
        item.setData(0, Qt.UserRole, pattern)
        item.setData(0, Qt.UserRole + 1, is_matched)

        if is_matched and pattern:
            item.setCheckState(0, Qt.Checked)
            item.setForeground(2, QColor('#d97706'))
            self.existing_matched.add(pattern)
        elif is_matched and not pattern:
            item.setCheckState(0, Qt.Unchecked)
            item.setForeground(2, QColor('#6b7280'))
        else:
            item.setCheckState(0, Qt.Unchecked)
            item.setForeground(2, QColor('#10b981'))

        parent.addChild(item)

        if path.is_dir():
            children = sorted(path.iterdir(), key=lambda item_path: (not item_path.is_dir(), item_path.name.lower()))
            for child in children:
                if child.name in {'__pycache__', '.git', '.venv', 'venv', 'node_modules'}:
                    continue
                self._add_path(child, item, spec)

    def _update_matched_count(self) -> None:
        total = len(self.existing_matched)
        if total > 0:
            self.matched_count_label.setText(f'当前已有 {total} 项被排除规则匹配（显示为 ☑ 已排除）')
        else:
            self.matched_count_label.setText('当前无排除规则匹配项')

    def _collect_checked(self, item: QTreeWidgetItem) -> None:
        pattern = item.data(0, Qt.UserRole)
        was_matched = item.data(0, Qt.UserRole + 1)
        if item.checkState(0) == Qt.Checked and pattern:
            if not was_matched:
                self.selected_patterns.append(str(pattern))
        elif item.checkState(0) == Qt.Unchecked and pattern and was_matched:
            self.selected_patterns.append(f'!{pattern}')
        for index in range(item.childCount()):
            self._collect_checked(item.child(index))

    def _accept_selection(self) -> None:
        self.selected_patterns = []
        root = self.tree.invisibleRootItem()
        for index in range(root.childCount()):
            self._collect_checked(root.child(index))
        self.accept()


class EntryFileSelectDialog(QDialog):
    def __init__(self, source_path: Path, exclude_patterns: tuple[str, ...], current_entry: str = '', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source_path = source_path.resolve()
        self.selected_entry = current_entry.strip().replace('\\', '/')
        self.setWindowTitle('选择入口文件')
        self.resize(740, 540)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        hint = QLabel('选择一个 .py 文件作为入口文件。入口文件会保留源码并由 launcher.py 启动。')
        hint.setObjectName('HintLabel')
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['文件', '相对路径'])
        self.tree.setColumnWidth(0, 360)
        self.tree.itemDoubleClicked.connect(self._accept_item)
        layout.addWidget(self.tree, 1)

        self._nodes: dict[str, QTreeWidgetItem] = {}
        self._populate(exclude_patterns)
        self.tree.expandToDepth(1)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        cancel_button = QPushButton('取消')
        cancel_button.clicked.connect(self.reject)
        ok_button = QPushButton('选择')
        ok_button.clicked.connect(self._accept_current)
        button_row.addWidget(cancel_button)
        button_row.addWidget(ok_button)
        layout.addLayout(button_row)

    def _populate(self, exclude_patterns: tuple[str, ...]) -> None:
        spec = None
        if exclude_patterns:
            spec = PathSpec.from_lines(GitWildMatchPattern, exclude_patterns)
        for file_path in sorted(self.source_path.rglob('*.py')):
            relative = file_path.relative_to(self.source_path)
            relative_posix = relative.as_posix()
            if spec and any(spec.match_file(candidate) for candidate in (relative_posix,)):
                continue
            parent = self.tree.invisibleRootItem()
            prefix = ''
            parts = relative.parts
            for part in parts[:-1]:
                prefix = f'{prefix}/{part}' if prefix else part
                node = self._nodes.get(prefix)
                if node is None:
                    node = QTreeWidgetItem([part, prefix])
                    node.setData(0, Qt.UserRole, '')
                    parent.addChild(node)
                    self._nodes[prefix] = node
                parent = node
            item = QTreeWidgetItem([parts[-1], relative_posix])
            item.setData(0, Qt.UserRole, relative_posix)
            parent.addChild(item)
            if relative_posix == self.selected_entry:
                self.tree.setCurrentItem(item)

    def _accept_item(self, item: QTreeWidgetItem) -> None:
        value = item.data(0, Qt.UserRole)
        if value:
            self.selected_entry = str(value)
            self.accept()

    def _accept_current(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            QMessageBox.warning(self, '选择入口文件', '请先选择一个 .py 文件')
            return
        value = item.data(0, Qt.UserRole)
        if not value:
            QMessageBox.warning(self, '选择入口文件', '请选择具体的 .py 文件，不能选择目录')
            return
        self.selected_entry = str(value)
        self.accept()


class PressAnimationFilter(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QWidget):
            return False
        if event.type() == QEvent.MouseButtonPress and watched.isEnabled():
            watched.setProperty('pressedMotion', True)
            watched.style().unpolish(watched)
            watched.style().polish(watched)
        elif event.type() in (QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick, QEvent.Leave):
            if watched.property('pressedMotion'):
                watched.setProperty('pressedMotion', False)
                watched.style().unpolish(watched)
                watched.style().polish(watched)
        return False


class PackagerWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle('通用 Python 打包器')
        self.resize(1320, 860)
        self.setMinimumSize(1180, 780)
        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._is_building = False
        self._build_started_at = 0.0
        self.interpreters: list[PythonInterpreterInfo] = []
        self.project_pyproject_path: Path | None = None
        self.project_requirements_path: Path | None = None
        self.system_exclude_patterns: list[str] = list(DEFAULT_EXCLUDE_PATTERNS)
        self.project_exclude_patterns: list[str] = []
        self.default_exclude_patterns: list[str] = list(BuildOptions().exclude_patterns)
        self.exclude_patterns: list[str] = list(BuildOptions().exclude_patterns)
        self._build_ui()
        self._install_motion_effects()
        self._load_interpreters(initial=True)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_logs)
        self._timer.start(150)

    def _build_ui(self) -> None:
        central = QFrame()
        central.setObjectName('AppSurface')
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        root.addWidget(self._build_header())
        root.addWidget(self._build_summary_cards())

        splitter = QSplitter(Qt.Horizontal)
        left_scroll = QScrollArea()
        left_scroll.setObjectName('SideScrollArea')
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left_scroll.setWidget(self._build_left_panel())
        splitter.addWidget(left_scroll)
        splitter.addWidget(self._build_right_panel())
        splitter.setSizes([620, 700])
        root.addWidget(splitter, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.build_button = QPushButton('开始打包')
        self.build_button.setObjectName('PrimaryButton')
        self.build_button.setMinimumHeight(32)
        self.build_button.clicked.connect(self._start_build)
        self.preview_button = QPushButton('预览文件')
        self.preview_button.clicked.connect(self._preview_build_files)
        self.check_python_button = QPushButton('检查依赖')
        self.check_python_button.clicked.connect(self._check_selected_python_dependencies)
        self.check_msvc_button = QPushButton('检查 MSVC')
        self.check_msvc_button.clicked.connect(self._check_msvc_environment)
        self.rebuild_env_button = QPushButton('重建环境')
        self.rebuild_env_button.clicked.connect(self._rebuild_selected_build_environment)
        self.install_python_button = QPushButton('准备构建环境')
        self.install_python_button.clicked.connect(self._install_selected_python_dependencies)
        self.refresh_python_button = QPushButton('刷新解释器')
        self.refresh_python_button.clicked.connect(lambda: self._load_interpreters(initial=False))
        self.clear_log_button = QPushButton('清空日志')
        self.clear_log_button.clicked.connect(self._clear_log)
        self.open_output_button = QPushButton('打开输出目录')
        self.open_output_button.clicked.connect(self._open_output_dir)
        action_row.addWidget(self.build_button)
        action_row.addWidget(self.preview_button)
        action_row.addWidget(self.check_python_button)
        action_row.addWidget(self.check_msvc_button)
        action_row.addWidget(self.install_python_button)
        action_row.addWidget(self.rebuild_env_button)
        action_row.addWidget(self.refresh_python_button)
        action_row.addWidget(self.clear_log_button)
        action_row.addWidget(self.open_output_button)
        action_row.addStretch(1)
        root.addLayout(action_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat('等待开始')
        self.progress.setTextVisible(True)
        self.progress.setMinimumHeight(20)
        root.addWidget(self.progress)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage('就绪')
        self._append_log('info', '请选择源路径、输出目录与 Python 解释器后开始打包。')

    def _install_motion_effects(self) -> None:
        self._press_animation_filter = PressAnimationFilter(self)
        targets = self.findChildren(QPushButton) + self.findChildren(QComboBox) + self.findChildren(QSpinBox)
        for widget in targets:
            widget.installEventFilter(self._press_animation_filter)

    def _build_header(self) -> QWidget:
        frame = QFrame()
        frame.setObjectName('HeaderCard')
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(6)

        title = QLabel('Python → PYD 打包器')
        title.setObjectName('HeaderTitle')

        subtitle = QLabel('支持从 uv 自动发现已安装解释器，优先选择 uv 管理版本；仅在未纳入 uv 时再手动指定解释器路径。')
        subtitle.setWordWrap(True)
        subtitle.setObjectName('HintLabel')

        layout.addWidget(title)
        layout.addWidget(subtitle)
        return frame

    def _build_summary_cards(self) -> QWidget:
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.mode_card = self._create_info_card('当前模式', '单文件 .py → .pyd')
        self.python_card = self._create_info_card('解释器', self._default_python())
        self.status_card = self._create_info_card('构建状态', '就绪')
        self.current_task_card = self._create_info_card('当前任务', '等待开始')

        layout.addWidget(self.mode_card[0])
        layout.addWidget(self.python_card[0])
        layout.addWidget(self.status_card[0])
        layout.addWidget(self.current_task_card[0])
        return wrapper

    def _create_info_card(self, caption: str, value: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName('InfoCard')
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)

        caption_label = QLabel(caption)
        caption_label.setObjectName('CardCaption')
        value_label = QLabel(value)
        value_label.setObjectName('CardValue')
        value_label.setWordWrap(True)

        layout.addWidget(caption_label)
        layout.addWidget(value_label)
        return card, value_label

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        basic_group = QGroupBox('基础配置')
        basic_layout = QVBoxLayout(basic_group)
        basic_layout.setSpacing(8)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        self.file_mode_radio = QRadioButton('单文件 .py → .pyd')
        self.dir_mode_radio = QRadioButton('文件夹/包 → 批量 .pyd')
        self.file_mode_radio.setChecked(True)
        self.file_mode_radio.toggled.connect(self._sync_mode)
        self.dir_mode_radio.toggled.connect(self._sync_mode)
        mode_row.addWidget(self.file_mode_radio)
        mode_row.addWidget(self.dir_mode_radio)
        mode_row.addStretch(1)
        basic_layout.addLayout(mode_row)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        form.setContentsMargins(0, 4, 0, 4)

        self.source_edit = QLineEdit()
        self.output_edit = QLineEdit()
        self.python_path_edit = QLineEdit(self._default_python())

        form.addRow('源路径', self._path_row(self.source_edit, self._choose_source))
        form.addRow('输出目录', self._path_row(self.output_edit, self._choose_output))
        form.addRow('解释器池', self._python_selector_row())
        form.addRow('解释器路径', self._path_row(self.python_path_edit, self._choose_python))
        basic_layout.addLayout(form)

        basic_hint = QLabel('优先使用 uv 管理的解释器；手动路径适合外部 Python。')
        basic_hint.setObjectName('HintLabel')
        basic_layout.addWidget(basic_hint)

        options_group = QGroupBox('构建选项')
        options_layout = QVBoxLayout(options_group)
        options_layout.setSpacing(8)

        checkbox_row1 = QHBoxLayout()
        checkbox_row1.setSpacing(14)
        self.clean_output_check = QCheckBox('清空输出目录')
        self.keep_artifacts_check = QCheckBox('保留构建产物')
        self.requirements_check = QCheckBox('安装 requirements.txt')
        self.requirements_check.setEnabled(False)
        self.uv_sync_check = QCheckBox('普通模式执行 uv sync')
        self.uv_sync_check.setToolTip('仅在"不携带运行环境"时可用；完整打包会自动同步输出 .venv，配置打包由目标机器 bootstrap.bat 同步。')
        self.uv_sync_check.setEnabled(False)
        self.runtime_mode_combo = QComboBox()
        self.runtime_mode_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.runtime_mode_combo.setMinimumContentsLength(8)
        self.runtime_mode_combo.addItem('不携带运行环境', 'none')
        self.runtime_mode_combo.addItem('完整打包：Python + .venv + 依赖', 'complete')
        self.runtime_mode_combo.addItem('配置打包：Python + uv + 锁文件', 'config')
        self.runtime_mode_combo.setToolTip('完整打包会复制当前虚拟环境、重写 pyvenv.cfg home 并安装项目依赖；配置打包会复制 Python Runtime、uv.exe、pyproject.toml、uv.lock，在目标机器首次启动时同步。')
        self.runtime_mode_combo.currentIndexChanged.connect(self._sync_runtime_mode_ui)
        self.runtime_mode_hint_label = QLabel()
        self.runtime_mode_hint_label.setObjectName('HintLabel')
        self.launcher_mode_combo = QComboBox()
        self.launcher_mode_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.launcher_mode_combo.setMinimumContentsLength(8)
        self.launcher_mode_combo.addItem('普通 Python 脚本', 'script')
        self.launcher_mode_combo.addItem('FastAPI / Uvicorn', 'fastapi')
        self.launcher_mode_combo.currentIndexChanged.connect(self._on_launcher_mode_changed)
        self.fastapi_app_edit = QLineEdit('main:app')
        self.fastapi_app_edit.setPlaceholderText('main:app 或 app.main:app')
        self.fastapi_host_edit = QLineEdit('0.0.0.0')
        self.fastapi_host_edit.setMaximumWidth(120)
        self.fastapi_port_spin = QSpinBox()
        self.fastapi_port_spin.setRange(1, 65535)
        self.fastapi_port_spin.setValue(8000)
        self.fastapi_port_spin.setMaximumWidth(90)
        self.fastapi_reload_check = QCheckBox('reload')
        self.fastapi_extra_args_edit = QLineEdit()
        self.fastapi_extra_args_edit.setPlaceholderText('额外 uvicorn 参数，如 --workers 2')
        checkbox_row1.addWidget(self.clean_output_check)
        checkbox_row1.addWidget(self.keep_artifacts_check)
        checkbox_row1.addWidget(self.requirements_check)
        checkbox_row1.addWidget(self.uv_sync_check)
        checkbox_row1.addStretch(1)

        checkbox_row2 = QHBoxLayout()
        checkbox_row2.setSpacing(14)
        self.include_sources_check = QCheckBox('复制 .py 源文件')
        self.include_non_py_files_check = QCheckBox('复制资源文件')
        self.include_non_py_files_check.setChecked(True)
        self.entry_files_edit = QLineEdit()
        self.entry_files_edit.setPlaceholderText('目录模式入口文件，如 main.py')
        self.entry_select_button = QPushButton('选择入口')
        self.entry_select_button.clicked.connect(self._select_entry_file)
        checkbox_row2.addWidget(self.include_sources_check)
        checkbox_row2.addWidget(self.include_non_py_files_check)
        checkbox_row2.addStretch(1)

        self.parallel_jobs_spin = QSpinBox()
        self.parallel_jobs_spin.setRange(0, 64)
        self.parallel_jobs_spin.setValue(0)
        self.parallel_jobs_spin.setSpecialValueText('自动')
        self.parallel_jobs_spin.setToolTip('0 表示自动按模块数和 CPU 核心数选择并行任务数')
        self.parallel_jobs_spin.setMinimumWidth(104)
        self.parallel_jobs_spin.setMaximumWidth(120)

        self.init_strategy_combo = QComboBox()
        self.init_strategy_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.init_strategy_combo.setMinimumContentsLength(8)
        self.init_strategy_combo.addItem('保留原 __init__.py', 'preserve')
        self.init_strategy_combo.addItem('生成空 __init__.py', 'empty')
        self.init_strategy_combo.addItem('不复制', 'skip')
        self.init_strategy_combo.setToolTip('控制包标记文件 __init__.py 的处理方式')
        self.output_strategy_combo = QComboBox()
        self.output_strategy_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.output_strategy_combo.setMinimumContentsLength(8)
        self.output_strategy_combo.addItem('保留并覆盖同名文件', OutputConflictStrategy.KEEP)
        self.output_strategy_combo.addItem('打包前清空输出目录', OutputConflictStrategy.CLEAN)
        self.output_strategy_combo.addItem('输出目录非空则停止', OutputConflictStrategy.FAIL_IF_NOT_EMPTY)
        self.output_strategy_combo.setToolTip('控制输出目录已有内容的处理方式')
        settings_form = QFormLayout()
        settings_form.setContentsMargins(0, 4, 0, 2)
        settings_form.setHorizontalSpacing(10)
        settings_form.setVerticalSpacing(8)
        settings_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        settings_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        settings_form.addRow('并行', self.parallel_jobs_spin)
        settings_form.addRow('__init__', self.init_strategy_combo)
        settings_form.addRow('输出', self.output_strategy_combo)
        settings_form.addRow('运行', self.runtime_mode_combo)
        settings_form.addRow('启动', self.launcher_mode_combo)

        action_grid = QGridLayout()
        action_grid.setContentsMargins(0, 0, 0, 0)
        action_grid.setHorizontalSpacing(8)
        action_grid.setVerticalSpacing(8)
        action_grid.setColumnStretch(0, 1)
        action_grid.setColumnStretch(1, 1)
        self.fastapi_config_button = QPushButton('FastAPI...')
        self.fastapi_config_button.setEnabled(False)
        self.fastapi_config_button.clicked.connect(self._open_fastapi_config_dialog)
        action_grid.addWidget(self.fastapi_config_button, 0, 0)
        self.exclude_manage_button = QPushButton('排除规则')
        self.exclude_manage_button.clicked.connect(self._open_exclude_dialog)
        action_grid.addWidget(self.exclude_manage_button, 0, 1)

        self.exclude_summary_label = QLabel()
        self.exclude_summary_label.setObjectName('HintLabel')
        self.exclude_summary_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        options_layout.addLayout(checkbox_row1)
        options_layout.addLayout(checkbox_row2)
        entry_row = QHBoxLayout()
        entry_row.setContentsMargins(0, 4, 0, 2)
        entry_row.setSpacing(8)
        entry_row.addWidget(QLabel('入口文件:'))
        entry_row.addWidget(self.entry_files_edit, 1)
        entry_row.addWidget(self.entry_select_button)
        options_layout.addLayout(entry_row)
        options_layout.addLayout(settings_form)
        options_layout.addLayout(action_grid)
        options_layout.addWidget(self.exclude_summary_label)
        options_layout.addWidget(self.runtime_mode_hint_label)
        options_layout.addStretch(1)
        self._refresh_exclude_summary()
        self._sync_runtime_mode_ui()
        self._on_launcher_mode_changed(self.launcher_mode_combo.currentIndex())

        layout.addWidget(basic_group)
        layout.addWidget(options_group)
        layout.addStretch(1)
        return panel

    def _open_exclude_dialog(self) -> None:
        source = self.source_edit.text().strip()
        source_path = Path(source).resolve() if source else None
        dialog = ExcludePatternsDialog(self.exclude_patterns, self.system_exclude_patterns, self.project_exclude_patterns, source_path, self)
        if dialog.exec() == QDialog.Accepted:
            self.exclude_patterns = dialog.patterns()
            self._refresh_exclude_summary()
            self._append_log('info', f'已更新排除规则，共 {len(self.exclude_patterns)} 条')


    def _open_fastapi_config_dialog(self) -> None:
        dialog = FastAPIConfigDialog(
            app=self.fastapi_app_edit.text().strip(),
            host=self.fastapi_host_edit.text().strip(),
            port=self.fastapi_port_spin.value(),
            reload=self.fastapi_reload_check.isChecked(),
            extra_args=self.fastapi_extra_args_edit.text().strip(),
            parent=self,
        )
        if dialog.exec() == QDialog.Accepted:
            cfg = dialog.config
            self.fastapi_app_edit.setText(cfg['app'])
            self.fastapi_host_edit.setText(cfg['host'])
            self.fastapi_port_spin.setValue(cfg['port'])
            self.fastapi_reload_check.setChecked(cfg['reload'])
            self.fastapi_extra_args_edit.setText(cfg['extra_args'])

    def _on_launcher_mode_changed(self, index: int) -> None:
        if not hasattr(self, 'launcher_mode_combo'):
            return
        is_fastapi = self.launcher_mode_combo.currentData() == 'fastapi'
        self.fastapi_config_button.setEnabled(is_fastapi)
        if is_fastapi:
            self.mode_card[1].setText('文件夹/包 → 批量 .pyd (FastAPI)')
        else:
            self._sync_mode()

    def _refresh_exclude_summary(self) -> None:
        patterns = list(self.exclude_patterns)
        default_set = set(self.default_exclude_patterns)
        project_count = sum(1 for item in patterns if item not in default_set)
        total = len(patterns)
        if not patterns:
            text = '排除规则：无'
        elif project_count > 0:
            text = f'排除规则：{total} 条（含 {project_count} 条项目规则）'
        else:
            text = f'排除规则：{total} 条（系统默认）'
        self.exclude_summary_label.setText(text)
        self.exclude_summary_label.setToolTip('\n'.join(patterns[:20]) + (f'\n... 等共 {len(patterns)} 条' if len(patterns) > 20 else '') if patterns else '无排除规则')

    def _python_selector_row(self) -> QWidget:
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.python_combo = QComboBox()
        self.python_combo.currentIndexChanged.connect(self._on_python_combo_changed)
        self.python_source_label = QLabel('未加载')
        self.python_source_label.setObjectName('HintLabel')
        self.python_source_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        layout.addWidget(self.python_combo, 1)
        layout.addWidget(self.python_source_label)
        return wrapper

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        log_group = QGroupBox('执行日志')
        log_layout = QVBoxLayout(log_group)
        log_layout.setSpacing(6)

        log_hint = QLabel('构建输出、错误信息、解释器发现结果和生成文件会显示在此。')
        log_hint.setObjectName('HintLabel')
        log_layout.addWidget(log_hint)

        self.current_task_label = QLabel('当前任务：等待开始')
        self.current_task_label.setObjectName('HintLabel')
        self.current_task_label.setWordWrap(True)
        log_layout.addWidget(self.current_task_label)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.log_edit.setFont(QFont('Cascadia Code', 11))
        log_layout.addWidget(self.log_edit, 1)

        cli_group = QGroupBox('命令行执行')
        cli_layout = QVBoxLayout(cli_group)
        cli_layout.setSpacing(6)
        cli_hint = QLabel('可输入命令行参数，例如：build --source app --output dist --runtime complete --entry main.py；输入 --help 查看命令指南。')
        cli_hint.setObjectName('HintLabel')
        cli_hint.setWordWrap(True)
        cli_layout.addWidget(cli_hint)
        cli_row = QHBoxLayout()
        self.cli_command_edit = QLineEdit()
        self.cli_command_edit.setPlaceholderText('build --source <路径> --output <路径> --runtime complete --entry main.py')
        self.cli_command_edit.returnPressed.connect(self._execute_cli_command)
        self.cli_run_button = QPushButton('执行命令')
        self.cli_run_button.clicked.connect(self._execute_cli_command)
        self.cli_help_button = QPushButton('命令指南')
        self.cli_help_button.clicked.connect(self._show_cli_help)
        cli_row.addWidget(self.cli_command_edit, 1)
        cli_row.addWidget(self.cli_run_button)
        cli_row.addWidget(self.cli_help_button)
        cli_layout.addLayout(cli_row)

        layout.addWidget(log_group, 1)
        layout.addWidget(cli_group)
        return panel

    def _path_row(self, line_edit: QLineEdit, callback) -> QWidget:
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        button = QPushButton('浏览')
        button.setMinimumWidth(56)
        button.setMaximumWidth(80)
        button.clicked.connect(callback)
        layout.addWidget(line_edit, 1)
        layout.addWidget(button)
        return wrapper

    def _default_python(self) -> str:
        return sys.executable

    def _show_cli_help(self) -> None:
        self.cli_command_edit.setText('--help')
        self._execute_cli_command()

    def _quote_cli_value(self, value: str) -> str:
        value = value.strip()
        if not value:
            return '""'
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"'

    def _set_cli_command(self, command: str, source: str = '按钮') -> None:
        self.cli_command_edit.setText(command)
        self._append_log('info', f'{source}已生成命令: standalone-packager {command}')

    def _fastapi_extra_args(self) -> tuple[str, ...]:
        raw = self.fastapi_extra_args_edit.text().strip()
        if not raw:
            return ()
        try:
            return tuple(shlex.split(raw, posix=False))
        except ValueError:
            return tuple(raw.split())

    def _current_build_cli_command(self) -> str:
        parts = [
            'build',
            '--source', self._quote_cli_value(self.source_edit.text()),
            '--output', self._quote_cli_value(self.output_edit.text()),
            '--python', self._quote_cli_value(self.python_path_edit.text()),
            '--runtime', str(self.runtime_mode_combo.currentData()),
            '--launcher-mode', str(self.launcher_mode_combo.currentData()),
            '--init-strategy', str(self.init_strategy_combo.currentData()),
            '--output-strategy', str(self._output_conflict_strategy()),
            '--parallel', str(self.parallel_jobs_spin.value()),
        ]
        entry_files = self._entry_files()
        if entry_files:
            parts.extend(['--entry', self._quote_cli_value(entry_files[0])])
        if self.launcher_mode_combo.currentData() == 'fastapi':
            parts.extend([
                '--fastapi-app', self._quote_cli_value(self.fastapi_app_edit.text()),
                '--host', self._quote_cli_value(self.fastapi_host_edit.text()),
                '--port', str(self.fastapi_port_spin.value()),
            ])
            if self.fastapi_reload_check.isChecked():
                parts.append('--reload')
            for item in self._fastapi_extra_args():
                parts.extend(['--uvicorn-arg', self._quote_cli_value(item)])
        if self.include_sources_check.isChecked():
            parts.append('--include-sources')
        if not self.include_non_py_files_check.isChecked():
            parts.append('--no-resources')
        if self.clean_output_check.isChecked():
            parts.append('--clean')
        default_set = set(DEFAULT_EXCLUDE_PATTERNS)
        for pattern in self.exclude_patterns:
            if pattern not in default_set:
                parts.extend(['--exclude', self._quote_cli_value(pattern)])
        return ' '.join(parts)

    def _current_preview_cli_command(self) -> str:
        parts = ['preview', '--source', self._quote_cli_value(self.source_edit.text())]
        entry_files = self._entry_files()
        if entry_files:
            parts.extend(['--entry', self._quote_cli_value(entry_files[0])])
        if not self.include_non_py_files_check.isChecked():
            parts.append('--no-resources')
        return ' '.join(parts)

    def _current_check_cli_command(self) -> str:
        return f'check --python {self._quote_cli_value(self.python_path_edit.text())}'

    def _highlight_cli_action(self, command: str) -> None:
        try:
            argv = shlex.split(command, posix=False)
        except ValueError:
            return
        if not argv:
            return
        action_map = {
            'build': self.build_button,
            'preview': self.preview_button,
            'check': self.check_python_button,
            'msvc-check': self.check_msvc_button,
        }
        button = action_map.get(argv[0])
        if button is None:
            return
        old_style = button.styleSheet()
        button.setStyleSheet('font-weight: bold; border: 2px solid #2f80ed;')
        QTimer.singleShot(1200, lambda: button.setStyleSheet(old_style))
        self._append_log('info', f'命令匹配到界面操作: {button.text()}')

    def _execute_cli_command(self) -> None:
        command = self.cli_command_edit.text().strip()
        if not command:
            QMessageBox.information(self, '命令行执行', '请输入命令行参数')
            return
        try:
            argv = shlex.split(command, posix=False)
        except ValueError as exc:
            QMessageBox.warning(self, '命令解析失败', str(exc))
            return
        self._append_log('info', f'$ standalone-packager {command}')
        self._highlight_cli_action(command)
        thread = threading.Thread(target=self._run_cli_command, args=(argv,), daemon=True)
        thread.start()

    def _run_cli_command(self, argv: list[str]) -> None:
        from standalone_packager.cli import main as cli_main

        stdout = io.StringIO()
        stderr = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = cli_main(argv)
        except SystemExit as exc:
            exit_code = int(exc.code or 0) if isinstance(exc.code, int) else 1
        except Exception as exc:
            exit_code = 1
            stderr.write(f'{type(exc).__name__}: {exc}\n')
        for line in stdout.getvalue().splitlines():
            self.log_queue.put(('info', line))
        for line in stderr.getvalue().splitlines():
            self.log_queue.put(('error', line))
        level = 'success' if exit_code == 0 else 'error'
        self.log_queue.put((level, f'命令退出码: {exit_code}'))

    def _current_mode(self) -> str:
        return 'dir' if self.dir_mode_radio.isChecked() else 'file'

    def _sync_mode(self) -> None:
        mode_text = '文件夹/包 → 批量 .pyd' if self._current_mode() == 'dir' else '单文件 .py → .pyd'
        self.mode_card[1].setText(mode_text)
        if hasattr(self, 'entry_select_button'):
            is_dir_mode = self._current_mode() == 'dir'
            self.entry_select_button.setEnabled(is_dir_mode)
            self.entry_files_edit.setEnabled(is_dir_mode)

    def _select_entry_file(self) -> None:
        source = self.source_edit.text().strip()
        if self._current_mode() != 'dir':
            QMessageBox.information(self, '选择入口文件', '单文件模式不需要选择入口文件')
            return
        if not source:
            QMessageBox.warning(self, '选择入口文件', '请先选择源路径')
            return
        source_path = Path(source).resolve()
        if not source_path.is_dir():
            QMessageBox.warning(self, '选择入口文件', '入口文件选择仅支持目录模式')
            return
        dialog = EntryFileSelectDialog(source_path, tuple(self.exclude_patterns), self.entry_files_edit.text().strip(), self)
        if dialog.exec() == QDialog.Accepted:
            self.entry_files_edit.setText(dialog.selected_entry)
            self._append_log('info', f'已选择入口文件: {dialog.selected_entry}')


    def _sync_runtime_mode_ui(self) -> None:
        if not hasattr(self, 'runtime_mode_combo'):
            return
        mode = self.runtime_mode_combo.currentData()
        has_pyproject = self.project_pyproject_path is not None
        if mode == 'none':
            self.uv_sync_check.setEnabled(has_pyproject)
            self.uv_sync_check.setToolTip('普通模式下对项目执行 uv sync；仅发现 pyproject.toml 时可用。')
            self.runtime_mode_hint_label.setText('运行环境：不携带 Python Runtime；目标机器需自行准备兼容 Python 与依赖。')
        elif mode == 'complete':
            self.uv_sync_check.setChecked(False)
            self.uv_sync_check.setEnabled(False)
            self.uv_sync_check.setToolTip('完整打包会自动同步输出 .venv，不能重复勾选普通模式 uv sync。')
            self.runtime_mode_hint_label.setText('运行环境：完整打包会复制 Python Runtime 和 .venv，重写 pyvenv.cfg，并在输出 .venv 中安装项目依赖。')
        else:
            self.uv_sync_check.setChecked(False)
            self.uv_sync_check.setEnabled(False)
            self.uv_sync_check.setToolTip('配置打包由目标机器上的 bootstrap.bat 执行 uv sync。')
            self.runtime_mode_hint_label.setText('运行环境：配置打包会携带 Python Runtime、uv.exe、pyproject.toml 和 uv.lock，目标机器首次启动时创建 .venv。')

    def _load_interpreters(self, initial: bool) -> None:
        try:
            interpreters = discover_uv_python_interpreters()
        except PackagerError as exc:
            self.interpreters = []
            self.python_combo.clear()
            self.python_combo.addItem('未发现 uv 解释器，请手动选择')
            self.python_path_edit.setText(self._default_python())
            self.python_source_label.setText('手动')
            self.python_card[1].setText(self._default_python())
            self._append_log('error', f'解释器发现失败: {exc}')
            return

        self.interpreters = interpreters
        self.python_combo.blockSignals(True)
        self.python_combo.clear()
        for info in interpreters:
            tag = 'uv' if info.source == 'uv' else 'system'
            display = f'{info.version} | {info.label} | {tag}'
            self.python_combo.addItem(display, str(info.executable))
        self.python_combo.addItem('手动指定解释器...', '__manual__')
        self.python_combo.blockSignals(False)

        preferred_index = self._preferred_interpreter_index()
        self.python_combo.setCurrentIndex(preferred_index)
        self._on_python_combo_changed(preferred_index)
        self._update_python_dependency_status()

        if initial:
            self._append_log('info', f'已发现 {len(interpreters)} 个可用解释器')
        else:
            self._append_log('info', f'已刷新解释器列表，共 {len(interpreters)} 个')

    def _preferred_interpreter_index(self) -> int:
        current = Path(self._default_python()).resolve()
        for index, info in enumerate(self.interpreters):
            if info.executable.resolve() == current:
                return index
        for index, info in enumerate(self.interpreters):
            if info.source == 'uv' and info.version.startswith('3.13'):
                return index
        return 0 if self.interpreters else self.python_combo.count() - 1

    def _on_python_combo_changed(self, index: int) -> None:
        data = self.python_combo.itemData(index)
        if data == '__manual__' or data is None:
            if not hasattr(self, 'python_path_edit'):
                return
            if not self.python_path_edit.text().strip():
                self.python_path_edit.setText(self._default_python())
            self.python_source_label.setText('手动')
            self.python_card[1].setText(self.python_path_edit.text().strip())
            return
        self.python_path_edit.setText(str(data))
        selected = self.interpreters[index] if 0 <= index < len(self.interpreters) else None
        self.python_source_label.setText('uv 管理' if selected and selected.source == 'uv' else '系统发现')
        self.python_card[1].setText(str(data))
        self._update_python_dependency_status()

    def _choose_source(self) -> None:
        if self._current_mode() == 'file':
            path, _ = QFileDialog.getOpenFileName(self, '选择 Python 文件', '', 'Python Files (*.py);;All Files (*.*)')
        else:
            path = QFileDialog.getExistingDirectory(self, '选择文件夹或包目录')
        if path:
            self.source_edit.setText(path)
            self._load_project_excludes(path)
            self._detect_fastapi_source(path)
            if not self.output_edit.text().strip():
                self.output_edit.setText(str(Path(path).resolve().parent / 'dist_pyd'))

    def _choose_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, '选择输出目录')
        if path:
            self.output_edit.setText(path)

    def _choose_python(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, '选择 Python 解释器', '', 'Executable (*.exe);;All Files (*.*)')
        if path:
            self.python_path_edit.setText(path)
            self.python_source_label.setText('手动')
            self.python_card[1].setText(path)
            self._update_python_dependency_status()
            manual_index = self.python_combo.findData('__manual__')
            if manual_index >= 0:
                self.python_combo.setCurrentIndex(manual_index)

    def _detect_fastapi_source(self, path: str) -> None:
        detected = detect_fastapi_app(path)
        if not detected:
            return
        self.fastapi_app_edit.setText(detected)
        if self.runtime_mode_combo.currentData() == 'none':
            self.runtime_mode_combo.setCurrentIndex(self.runtime_mode_combo.findData('complete'))
        self.launcher_mode_combo.setCurrentIndex(self.launcher_mode_combo.findData('fastapi'))
        self._on_launcher_mode_changed(self.launcher_mode_combo.currentIndex())
        self._append_log('info', f'检测到 FastAPI 应用，已切换 Uvicorn 启动: {detected}')

    def _load_project_excludes(self, path: str) -> None:
        target = Path(path).resolve()
        project_root = target if target.is_dir() else target.parent
        pyproject_path = project_root / 'pyproject.toml'
        gitignore_path = project_root / '.gitignore'
        merged_patterns = list(load_project_exclude_patterns(project_root))
        if self.exclude_patterns and self.exclude_patterns != self.default_exclude_patterns:
            return
        self.project_exclude_patterns = [item for item in merged_patterns if item not in self.system_exclude_patterns]
        self.exclude_patterns = list(merged_patterns)
        self.default_exclude_patterns = list(merged_patterns)
        self._refresh_exclude_summary()
        if pyproject_path.exists():
            self._append_log('info', f'已加载项目配置: {pyproject_path}')
        if gitignore_path.exists():
            self._append_log('info', f'已合并项目 .gitignore 规则: {gitignore_path}')
        self.project_pyproject_path, self.project_requirements_path = find_project_dependency_files(project_root)
        self.requirements_check.setEnabled(self.project_requirements_path is not None)
        self.uv_sync_check.setChecked(False)
        self.requirements_check.setChecked(False)
        self._sync_runtime_mode_ui()
        if self.project_pyproject_path:
            self._append_log('info', f'已发现 pyproject.toml，可选择执行 uv sync: {self.project_pyproject_path}')
        requirements = load_requirements_file(project_root)
        if requirements:
            self.requirements_check.setChecked(True)
            self._append_log('info', f'已发现 requirements.txt，共 {len(requirements)} 条依赖')

    def _output_conflict_strategy(self) -> str:
        if self.clean_output_check.isChecked():
            return OutputConflictStrategy.CLEAN
        return self.output_strategy_combo.currentData()

    def _entry_files(self) -> tuple[str, ...]:
        raw = self.entry_files_edit.text().strip()
        if not raw:
            return ()
        first = raw.replace(',', ';').split(';', 1)[0].strip().replace('\\', '/')
        return (first,) if first else ()

    def _preview_build_files(self) -> None:
        self._set_cli_command(self._current_preview_cli_command(), '预览文件按钮')
        source = self.source_edit.text().strip()
        if not source:
            QMessageBox.critical(self, '错误', '请先选择源路径')
            return
        try:
            result = preview_build_files(
                source,
                exclude_patterns=tuple(self.exclude_patterns),
                include_non_py_files=self.include_non_py_files_check.isChecked(),
                entry_files=self._entry_files(),
            )
        except PackagerError as exc:
            self._append_log('error', str(exc))
            QMessageBox.critical(self, '预览失败', str(exc))
            return
        self._append_log('info', f'预览：待编译 {len(result.module_files)} 个 .py，资源 {len(result.resource_files)} 个，跳过 {len(result.skipped_files)} 个')
        dialog = BuildPreviewDialog(Path(source), result, self)
        dialog.exec()

    def _check_selected_python_dependencies(self) -> None:
        self._set_cli_command(self._current_check_cli_command(), '检查依赖按钮')
        python_exe = self.python_path_edit.text().strip()
        if not python_exe:
            QMessageBox.critical(self, '错误', '请先选择 Python 解释器')
            return
        try:
            result = check_build_dependencies(python_exe)
        except PackagerError as exc:
            self._append_log('error', str(exc))
            QMessageBox.critical(self, '错误', str(exc))
            return

        if result.is_uv_managed:
            message = f'当前是 uv 管理解释器，将使用专属构建环境: {BUILD_ENV_ROOT}'
            self._append_log('info', message)
            self._append_log('info', 'uv 基础解释器自身缺少 setuptools/Cython 属正常现象，实际构建会使用专属虚拟环境。')
            QMessageBox.information(self, '解释器依赖检查', '当前为 uv 管理解释器，将自动创建或复用专属构建环境。')
        elif result.missing_packages:
            message = f'缺少构建依赖: {", ".join(result.missing_packages)}'
            self._append_log('error', message)
            QMessageBox.warning(self, '解释器依赖检查', message)
        else:
            message = f'解释器依赖完整: {", ".join(result.available_packages)}'
            self._append_log('success', message)
            QMessageBox.information(self, '解释器依赖检查', message)
        self._update_python_dependency_status(result)

    def _sync_project_dependencies(self, python_exe: str, source: str, target_root: str | None = None) -> bool:
        project_root = Path(target_root or source).resolve()
        if project_root.is_file():
            project_root = project_root.parent
        if self.uv_sync_check.isChecked():
            try:
                output = sync_project_with_uv(project_root, python_exe)
            except PackagerError as exc:
                self._append_log('error', str(exc))
                QMessageBox.critical(self, 'uv sync 失败', str(exc))
                return False
            self._append_log('success', f'uv sync 执行完成: {project_root}')
            for line in output.splitlines():
                if line.strip():
                    self._append_log('info', line)
        return self._install_project_requirements(python_exe, source)

    def _install_project_requirements(self, python_exe: str, source: str) -> bool:
        if not self.requirements_check.isChecked():
            return True
        project_root = Path(source).resolve()
        if project_root.is_file():
            project_root = project_root.parent
        requirements = load_requirements_file(project_root)
        if not requirements:
            self._append_log('info', '未发现 requirements.txt 或文件中没有可安装依赖')
            return True
        try:
            output = install_requirements_with_uv(python_exe, requirements)
        except PackagerError as exc:
            self._append_log('error', str(exc))
            QMessageBox.critical(self, '安装 requirements.txt 失败', str(exc))
            return False
        self._append_log('success', f'已安装 requirements.txt 依赖，共 {len(requirements)} 条')
        for line in output.splitlines():
            if line.strip():
                self._append_log('info', line)
        return True

    def _check_msvc_environment(self) -> None:
        self._set_cli_command('msvc-check', '检查 MSVC 按钮')
        result = check_msvc_environment()
        if result.available:
            self._append_log('success', f'MSVC 编译环境可用: {result.cl_path}')
            QMessageBox.information(self, 'MSVC 检查', f'MSVC 编译环境可用。\n\ncl.exe: {result.cl_path}\nlink.exe: {result.link_path}')
            return
        message = '未检测到完整 MSVC 编译环境，请安装 Visual Studio Build Tools，并在 Developer Command Prompt 或已配置 PATH 的环境中运行。'
        self._append_log('error', message)
        QMessageBox.warning(self, 'MSVC 检查', message)

    def _rebuild_selected_build_environment(self) -> None:
        python_exe = self.python_path_edit.text().strip()
        if not python_exe:
            QMessageBox.critical(self, '错误', '请先选择 Python 解释器')
            return
        confirm = QMessageBox.question(self, '重建构建环境', f'将删除并重建该解释器的专属构建环境：\n\n{python_exe}\n\n是否继续？')
        if confirm != QMessageBox.Yes:
            return
        try:
            result = check_build_dependencies(python_exe)
            if result.is_uv_managed:
                env_info = rebuild_build_environment_with_uv(python_exe)
            else:
                remove_build_environment_for_python(python_exe)
                env_info = ensure_build_environment_with_uv(python_exe)
        except PackagerError as exc:
            self._append_log('error', str(exc))
            QMessageBox.critical(self, '重建失败', str(exc))
            return
        self._append_log('success', f'已重建构建环境: {env_info.environment_dir}')
        self._append_log('info', f'构建解释器: {env_info.python_executable}')
        QMessageBox.information(self, '重建完成', f'已重建构建环境：\n{env_info.environment_dir}')

    def _install_selected_python_dependencies(self) -> None:
        python_exe = self.python_path_edit.text().strip()
        if not python_exe:
            QMessageBox.critical(self, '错误', '请先选择 Python 解释器')
            return
        confirm = QMessageBox.question(
            self,
            '安装构建依赖',
            f'将为以下解释器准备构建依赖: {", ".join(REQUIRED_BUILD_PACKAGES)}\n\n{python_exe}\n\nuv 管理解释器会自动创建或复用专属构建虚拟环境。是否继续？',
        )
        if confirm != QMessageBox.Yes:
            return

        try:
            result = check_build_dependencies(python_exe)
            if result.is_uv_managed:
                env_info = ensure_build_environment_with_uv(python_exe)
                action = '已复用' if not env_info.created else '已创建'
                self._append_log('success', f'{action} uv 构建虚拟环境')
                self._append_log('info', f'构建环境目录: {env_info.environment_dir}')
                self._append_log('info', f'构建环境解释器: {env_info.python_executable}')
            else:
                output = install_build_dependencies_with_uv(python_exe)
                self._append_log('success', '解释器构建依赖安装完成')
                for line in output.splitlines():
                    if line.strip():
                        self._append_log('info', line)
        except PackagerError as exc:
            self._append_log('error', str(exc))
            QMessageBox.critical(self, '安装失败', str(exc))
            return

        self._update_python_dependency_status()
        QMessageBox.information(self, '安装完成', '已完成构建依赖准备并刷新状态')

    def _update_python_dependency_status(self, result=None) -> None:
        python_exe = self.python_path_edit.text().strip()
        if not python_exe:
            self.python_source_label.setText('未选择')
            return
        try:
            result = result or check_build_dependencies(python_exe)
        except PackagerError:
            return
        source = self.python_source_label.text().split(' | ')[0]
        if result.is_uv_managed:
            self.python_source_label.setText(f'{source} | 构建环境模式')
            self.status_card[1].setText('就绪') if not self._is_building else None
            return
        if result.missing_packages:
            self.python_source_label.setText(f'{source} | 直接环境模式 | 缺少: {", ".join(result.missing_packages)}')
        else:
            self.python_source_label.setText(f'{source} | 直接环境模式 | 依赖完整')

    def _start_build(self) -> None:
        self._set_cli_command(self._current_build_cli_command(), '开始打包按钮')
        if self._is_building:
            return
        source = self.source_edit.text().strip()
        output = self.output_edit.text().strip()
        python_exe = self.python_path_edit.text().strip()
        if not source or not output or not python_exe:
            QMessageBox.critical(self, '错误', '请先选择源路径、输出目录和 Python 解释器')
            return

        exclude_patterns = tuple(self.exclude_patterns)
        self._refresh_exclude_summary()

        try:
            dependency_result = check_build_dependencies(python_exe)
        except PackagerError as exc:
            self._append_log('error', str(exc))
            QMessageBox.critical(self, '错误', str(exc))
            return

        build_python_exe = python_exe
        self._update_python_dependency_status(dependency_result)
        if dependency_result.is_uv_managed:
            try:
                env_info = ensure_build_environment_with_uv(python_exe)
                build_python_exe = str(env_info.python_executable)
                action = '复用' if not env_info.created else '创建'
                self._append_log('info', f'{action} uv 构建环境: {env_info.environment_dir}')
                self._append_log('info', f'实际构建解释器: {build_python_exe}')
                dependency_result = check_build_dependencies(build_python_exe)
                self.python_source_label.setText('uv 管理 | 构建环境模式 | 依赖完整')
            except PackagerError as exc:
                self._append_log('error', str(exc))
                QMessageBox.critical(self, '构建环境准备失败', str(exc))
                return

        if dependency_result.missing_packages:
            confirm = QMessageBox.question(
                self,
                '缺少构建依赖',
                f'当前构建解释器缺少构建依赖: {", ".join(dependency_result.missing_packages)}\n\n是否立即自动安装后继续打包？',
            )
            if confirm != QMessageBox.Yes:
                self._append_log('error', f'已取消打包，缺少依赖: {", ".join(dependency_result.missing_packages)}')
                return
            try:
                install_output = install_build_dependencies_with_uv(build_python_exe, tuple(dependency_result.missing_packages))
                self._append_log('success', '已自动安装缺失的构建依赖')
                for line in install_output.splitlines():
                    if line.strip():
                        self._append_log('info', line)
                dependency_result = check_build_dependencies(build_python_exe)
                self._update_python_dependency_status(dependency_result)
            except PackagerError as exc:
                self._append_log('error', str(exc))
                QMessageBox.critical(self, '安装失败', str(exc))
                return

        self._is_building = True
        self._build_started_at = time.perf_counter()
        self.build_button.setEnabled(False)
        self.preview_button.setEnabled(False)
        self.check_python_button.setEnabled(False)
        self.check_msvc_button.setEnabled(False)
        self.install_python_button.setEnabled(False)
        self.rebuild_env_button.setEnabled(False)
        self.refresh_python_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setFormat('打包处理中...')
        self._set_status('打包中...')
        self.current_task_label.setText('当前任务：准备开始')
        self.current_task_card[1].setText('准备开始')
        self.python_card[1].setText(python_exe)
        self._append_log('info', f'源路径: {source}')
        self._append_log('info', f'输出目录: {output}')
        self._append_log('info', f'Python(所选): {python_exe}')
        if build_python_exe != python_exe:
            self._append_log('info', f'Python(实际构建): {build_python_exe}')
        self._append_log('info', f'解释器来源: {self.python_source_label.text()}')
        self._append_log('info', f'模式: {self._current_mode()}')
        self._append_log('info', f'排除规则数量: {len(exclude_patterns)}')
        self._append_log('info', f'并行任务数: {self.parallel_jobs_spin.value() or "自动"}')
        self._append_log('info', f'选项: 输出策略={self.output_strategy_combo.currentText()} 清空输出={self.clean_output_check.isChecked()} uv_sync={self.uv_sync_check.isChecked()} 安装requirements={self.requirements_check.isChecked()} 保留构建产物={self.keep_artifacts_check.isChecked()} 复制源文件={self.include_sources_check.isChecked()} 复制资源文件={self.include_non_py_files_check.isChecked()} __init__.py处理={self.init_strategy_combo.currentText()} 运行环境={self.runtime_mode_combo.currentText()} 启动方式={self.launcher_mode_combo.currentText()} FastAPI={self.fastapi_app_edit.text().strip()} {self.fastapi_host_edit.text().strip()}:{self.fastapi_port_spin.value()} reload={self.fastapi_reload_check.isChecked()} uvicorn参数={self.fastapi_extra_args_edit.text().strip() or "无"} 入口文件={"; ".join(self._entry_files()) or "无"}')

        thread = threading.Thread(target=self._run_build, args=(source, output, build_python_exe, exclude_patterns), daemon=True)
        thread.start()

    def _prepare_output_project_for_uv_sync(self, source: str, output: str) -> None:
        if not self.uv_sync_check.isChecked():
            return
        pyproject = self.project_pyproject_path
        if pyproject is None or not pyproject.exists():
            return
        output_root = Path(output).resolve()
        output_root.mkdir(parents=True, exist_ok=True)
        target = output_root / 'pyproject.toml'
        if not target.exists():
            target.write_text(pyproject.read_text(encoding='utf-8', errors='replace'), encoding='utf-8')
        uv_lock = pyproject.parent / 'uv.lock'
        if uv_lock.exists():
            lock_target = output_root / 'uv.lock'
            if not lock_target.exists():
                lock_target.write_text(uv_lock.read_text(encoding='utf-8', errors='replace'), encoding='utf-8')
        self._append_log('info', f'已准备输出目录 uv 项目配置: {target}')

    def _run_build(self, source: str, output: str, python_exe: str, exclude_patterns: tuple[str, ...]) -> None:
        options = BuildOptions(
            keep_build_artifacts=self.keep_artifacts_check.isChecked(),
            include_py_sources=self.include_sources_check.isChecked(),
            include_non_py_files=self.include_non_py_files_check.isChecked(),
            clean_output_dir=self.clean_output_check.isChecked(),
            output_conflict_strategy=self._output_conflict_strategy(),
            exclude_patterns=exclude_patterns,
            parallel_jobs=self.parallel_jobs_spin.value(),
            init_file_strategy=self.init_strategy_combo.currentData(),
            entry_files=self._entry_files(),
            runtime_mode=self.runtime_mode_combo.currentData(),
            launcher_mode=self.launcher_mode_combo.currentData(),
            fastapi_app=self.fastapi_app_edit.text().strip() or 'main:app',
            fastapi_host=self.fastapi_host_edit.text().strip() or '0.0.0.0',
            fastapi_port=self.fastapi_port_spin.value(),
            fastapi_reload=self.fastapi_reload_check.isChecked(),
            fastapi_extra_args=self._fastapi_extra_args(),
        )
        try:
            result = build_pyd(source, output, python_exe, options=options, log=self._queue_log)
            self._prepare_output_project_for_uv_sync(source, output)
            if not self._sync_project_dependencies(python_exe, source, output):
                self.log_queue.put(('status', '依赖同步失败'))
                return
            self.log_queue.put(('success', result.message))
            for warning in result.warning_messages:
                self.log_queue.put(('summary', warning))
            if result.error_messages:
                self.log_queue.put(('summary', f'错误日志条数: {len(result.error_messages)}'))
                for message in result.error_messages[:5]:
                    self.log_queue.put(('summary_error', message))
            if result.log_file:
                self.log_queue.put(('success', f'完整构建日志: {result.log_file}'))
            if result.runtime_info:
                self.log_queue.put(('success', f'运行环境已生成: {result.runtime_info.output_dir}'))
                self.log_queue.put(('info', f'Python Runtime: {result.runtime_info.python_runtime_dir}'))
                if result.runtime_info.virtualenv_dir:
                    self.log_queue.put(('info', f'虚拟环境: {result.runtime_info.virtualenv_dir}'))
                if result.runtime_info.uv_executable:
                    self.log_queue.put(('info', f'uv: {result.runtime_info.uv_executable}'))
            if result.skipped_files:
                preview = ', '.join(path.name for path in result.skipped_files[:5])
                if len(result.skipped_files) > 5:
                    preview += ' ...'
                self.log_queue.put(('summary', f'跳过文件示例: {preview}'))
            for file_path in result.built_files:
                self.log_queue.put(('info', str(file_path)))
            self.log_queue.put(('status', '打包完成'))
        except PackagerError as exc:
            self.log_queue.put(('error', str(exc)))
            self.log_queue.put(('status', '打包失败'))
        except Exception as exc:
            self.log_queue.put(('error', f'未知错误: {exc}'))
            self.log_queue.put(('status', '打包失败'))
        finally:
            self.log_queue.put(('control', 'build_finished'))

    def _queue_log(self, level: str, message: str) -> None:
        self.log_queue.put((level, message))

    def _poll_logs(self) -> None:
        while True:
            try:
                level, message = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if level == 'status':
                self._set_status(message)
            elif level == 'control' and message == 'build_finished':
                self._finish_build()
            elif level == 'summary':
                self._append_log('success', f'构建摘要: {message}')
            elif level == 'summary_error':
                self._append_log('error', f'关键错误: {message}')
            else:
                self._append_log(level, message)

    def _append_log(self, level: str, message: str) -> None:
        prefix = {'info': '[INFO]', 'success': '[OK]', 'error': '[ERROR]'}.get(level, '[INFO]')
        self.log_edit.appendPlainText(f'{prefix} {message}')
        self._update_current_task(message)
        scrollbar = self.log_edit.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _update_current_task(self, message: str) -> None:
        if message.startswith('正在编译扩展:'):
            task = message.replace('正在编译扩展:', '编译模块:', 1).strip()
        elif message.startswith('编译源码:'):
            task = message.replace('编译源码:', '处理源码:', 1).strip()
        elif message.startswith('创建目录:'):
            task = message
        elif message.startswith('复制文件:'):
            task = message
        elif message.startswith('调用 MSVC 编译器'):
            task = '调用 MSVC 编译器'
        elif message.startswith('调用链接器'):
            task = '调用链接器生成 pyd'
        elif message.startswith('打包完成'):
            task = '全部任务完成'
        elif message.startswith('构建摘要:'):
            task = '生成构建摘要'
        else:
            return
        self.current_task_label.setText(f'当前任务：{task}')
        self.current_task_card[1].setText(task)

    def _set_status(self, message: str) -> None:
        self.status_card[1].setText(message)
        self.statusBar().showMessage(message)

    def _finish_build(self) -> None:
        self._is_building = False
        elapsed = time.perf_counter() - self._build_started_at if self._build_started_at else 0.0
        self.build_button.setEnabled(True)
        self.preview_button.setEnabled(True)
        self.check_python_button.setEnabled(True)
        self.check_msvc_button.setEnabled(True)
        self.install_python_button.setEnabled(True)
        self.rebuild_env_button.setEnabled(True)
        self.refresh_python_button.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.progress.setFormat(f'完成，耗时 {elapsed:.2f}s')
        self.current_task_label.setText('当前任务：全部完成')
        self.current_task_card[1].setText('全部完成')

    def _clear_log(self) -> None:
        self.log_edit.clear()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat('等待开始')
        self.current_task_label.setText('当前任务：等待开始')
        self.current_task_card[1].setText('等待开始')
        self._set_status('就绪')

    def _open_output_dir(self) -> None:
        output = self.output_edit.text().strip()
        if not output:
            QMessageBox.information(self, '提示', '请先选择输出目录')
            return
        path = Path(output)
        if not path.exists():
            QMessageBox.critical(self, '错误', '输出目录不存在')
            return
        os.startfile(str(path))


def _windows_accent_color() -> str:
    if sys.platform != 'win32':
        return '#3b82f6'
    try:
        import ctypes
        color = ctypes.c_uint32()
        opaque = ctypes.c_bool()
        if ctypes.windll.dwmapi.DwmGetColorizationColor(ctypes.byref(color), ctypes.byref(opaque)) != 0:
            return '#3b82f6'
        value = color.value
        red = (value >> 16) & 0xff
        green = (value >> 8) & 0xff
        blue = value & 0xff
        return f'#{red:02x}{green:02x}{blue:02x}'
    except Exception:
        return '#3b82f6'


def _apply_windows_backdrop(window: QMainWindow, dark: bool) -> None:
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        hwnd = int(window.winId())
        backdrop = ctypes.c_int(2)
        dark_mode = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop))
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(dark_mode), ctypes.sizeof(dark_mode))
    except Exception:
        return


def _apply_modern_windows_style(app: QApplication) -> bool:
    app.setStyle('Fusion')
    app.setFont(QFont('Segoe UI Variable', 9))
    palette = app.palette()
    window_color = palette.color(QPalette.Window)
    is_dark = window_color.lightness() < 128
    accent = _windows_accent_color()
    if is_dark:
        surface = 'rgba(32, 33, 37, 232)'
        surface_solid = '#202125'
        card = 'rgba(44, 45, 51, 224)'
        card_hover = 'rgba(56, 57, 64, 236)'
        border = 'rgba(255, 255, 255, 24)'
        border_light = 'rgba(255, 255, 255, 14)'
        input_bg = 'rgba(30, 31, 36, 232)'
        input_focus = accent
        muted = '#a1a1aa'
        text = '#e5e7eb'
        strong = '#f9fafb'
        button_bg = 'rgba(50, 51, 57, 224)'
        button_hover = 'rgba(62, 63, 71, 236)'
        button_pressed = 'rgba(38, 39, 44, 244)'
        progress_bg = 'rgba(255, 255, 255, 18)'
        menu_bg = 'rgba(38, 39, 45, 248)'
        code_bg = 'rgba(24, 25, 29, 238)'
        group_title = '#e5e7eb'
        accent_hover = '#60a5fa'
        accent_soft = 'rgba(96, 165, 250, 32)'
        divider = 'rgba(255, 255, 255, 18)'
        scrollbar_thumb = 'rgba(255, 255, 255, 42)'
        scrollbar_thumb_hover = 'rgba(255, 255, 255, 68)'
        disabled_bg = 'rgba(255, 255, 255, 10)'
        disabled_border = 'rgba(255, 255, 255, 12)'
        disabled_text = 'rgba(229, 231, 235, 82)'
    else:
        surface = 'rgba(248, 250, 252, 238)'
        surface_solid = '#f8fafc'
        card = 'rgba(255, 255, 255, 236)'
        card_hover = 'rgba(255, 255, 255, 250)'
        border = 'rgba(100, 116, 139, 42)'
        border_light = 'rgba(148, 163, 184, 28)'
        input_bg = 'rgba(255, 255, 255, 244)'
        input_focus = accent
        muted = '#64748b'
        text = '#1e293b'
        strong = '#0f172a'
        button_bg = 'rgba(255, 255, 255, 232)'
        button_hover = 'rgba(248, 250, 252, 250)'
        button_pressed = 'rgba(241, 245, 249, 255)'
        progress_bg = 'rgba(226, 232, 240, 128)'
        menu_bg = 'rgba(255, 255, 255, 250)'
        code_bg = 'rgba(248, 250, 252, 238)'
        group_title = '#334155'
        accent_hover = '#2563eb'
        accent_soft = 'rgba(59, 130, 246, 24)'
        divider = 'rgba(148, 163, 184, 38)'
        scrollbar_thumb = 'rgba(148, 163, 184, 76)'
        scrollbar_thumb_hover = 'rgba(100, 116, 139, 112)'
        disabled_bg = 'rgba(226, 232, 240, 92)'
        disabled_border = 'rgba(148, 163, 184, 36)'
        disabled_text = 'rgba(100, 116, 139, 118)'

    arrow_icon = 'ui_chevron_down_dark.svg' if is_dark else 'ui_chevron_down_light.svg'
    up_arrow_icon = 'ui_chevron_up_dark.svg' if is_dark else 'ui_chevron_up_light.svg'
    arrow_path = (Path(__file__).with_name(arrow_icon)).as_posix()
    up_arrow_path = (Path(__file__).with_name(up_arrow_icon)).as_posix()
    disabled_arrow_path = (Path(__file__).with_name('ui_chevron_down_disabled.svg')).as_posix()
    disabled_up_arrow_path = (Path(__file__).with_name('ui_chevron_up_disabled.svg')).as_posix()

    app.setStyleSheet(f'''
        * {{
            font-family: "Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
            font-size: 13px;
            color: {text};
            outline: none;
        }}
        QToolTip {{
            background: {menu_bg};
            color: {text};
            border: 1px solid {border};
            border-radius: 6px;
            padding: 6px 8px;
        }}
        QMainWindow {{ background: {surface_solid}; }}
        QFrame#AppSurface {{ background: {surface}; border: 1px solid {border_light}; border-radius: 12px; }}
        QFrame#HeaderCard {{ background: {card}; border: 1px solid {border}; border-radius: 12px; }}
        QScrollArea#SideScrollArea {{ background: transparent; border: none; }}
        QScrollArea#SideScrollArea > QWidget > QWidget {{ background: transparent; }}
        QFrame#InfoCard {{ background: {card}; border: 1px solid {border}; border-radius: 10px; }}
        QFrame#InfoCard:hover {{ background: {card_hover}; border-color: {accent}; }}
        QGroupBox {{
            background: {card};
            border: 1px solid {border};
            border-radius: 10px;
            margin-top: 10px;
            padding: 18px 16px 14px 16px;
            font-weight: 600;
            font-size: 13px;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 14px;
            padding: 2px 8px;
            color: {group_title};
            background: transparent;
        }}
        QLabel#HeaderTitle {{ color: {strong}; font-size: 22px; font-weight: 700; letter-spacing: -0.3px; }}
        QLabel#HintLabel, QLabel#CardCaption {{ color: {muted}; font-size: 12px; line-height: 1.4; }}
        QLabel#CardValue {{ color: {strong}; font-size: 13px; font-weight: 600; word-break: break-all; }}
        QLineEdit, QComboBox, QSpinBox {{
            background: {input_bg};
            border: 1px solid {border};
            border-radius: 6px;
            padding: 6px 10px;
            min-height: 20px;
            selection-background-color: {accent};
            selection-color: #ffffff;
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QPlainTextEdit:disabled {{
            background: {disabled_bg};
            border-color: {disabled_border};
            color: {disabled_text};
        }}
        QComboBox:disabled::down-arrow {{ color: {disabled_text}; }}
        QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{ border-color: {scrollbar_thumb_hover}; }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 1px solid {input_focus}; background: {input_bg}; }}
        QComboBox[pressedMotion="true"], QSpinBox[pressedMotion="true"] {{ background: {button_pressed}; border-color: {accent}; }}
        QPlainTextEdit {{
            background: {code_bg};
            border: 1px solid {border};
            border-radius: 6px;
            padding: 8px 10px;
            font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
            font-size: 12px;
            line-height: 1.45;
            selection-background-color: {accent};
            selection-color: #ffffff;
        }}
        QPlainTextEdit:focus {{ border: 1px solid {input_focus}; }}
        QPlainTextEdit:hover {{ border-color: {scrollbar_thumb_hover}; }}
        QComboBox {{ padding-right: 30px; }}
        QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right; border: none; width: 28px; background: transparent; border-top-right-radius: 6px; border-bottom-right-radius: 6px; }}
        QComboBox::drop-down:hover {{ background: {accent_soft}; }}
        QComboBox::down-arrow {{
            image: url("{arrow_path}");
            width: 12px;
            height: 12px;
            margin-right: 8px;
        }}
        QComboBox::down-arrow:disabled {{
            image: url("{disabled_arrow_path}");
        }}
        QComboBox QAbstractItemView {{
            background: {menu_bg};
            border: 1px solid {border};
            border-radius: 8px;
            padding: 4px;
            selection-background-color: {accent};
            selection-color: #ffffff;
            outline: none;
            color: {text};
        }}
        QComboBox QAbstractItemView::item {{ padding: 6px 20px 6px 12px; border-radius: 4px; min-height: 28px; }}
        QComboBox QAbstractItemView::item:hover {{ background-color: {accent_soft}; color: {strong}; }}
        QComboBox QAbstractItemView::item:selected {{ background-color: {accent}; color: #ffffff; }}
        QMenu {{ background: {menu_bg}; border: 1px solid {border}; border-radius: 8px; padding: 4px; color: {text}; }}
        QMenu::item {{ padding: 6px 28px 6px 14px; border-radius: 4px; min-height: 28px; }}
        QMenu::item:selected {{ background-color: {accent}; color: #ffffff; }}
        QMenu::separator {{ height: 1px; background: {divider}; margin: 4px 8px; }}
        QPushButton {{
            background: {button_bg};
            border: 1px solid {border};
            border-radius: 6px;
            padding: 6px 18px;
            min-height: 24px;
            font-weight: 500;
            font-size: 13px;
            color: {text};
        }}
        QPushButton:hover {{ background: {button_hover}; border-color: {scrollbar_thumb_hover}; }}
        QPushButton[pressedMotion="true"] {{ padding-top: 7px; padding-bottom: 5px; background: {button_pressed}; border-color: {accent}; }}
        QPushButton:pressed {{ background: {button_pressed}; border-color: {accent}; }}
        QPushButton:disabled {{
            color: {disabled_text};
            background: {disabled_bg};
            border: 1px solid {disabled_border};
        }}
        QPushButton#PrimaryButton {{ color: #ffffff; background: {accent}; border: 1px solid {accent}; font-weight: 600; padding: 6px 22px; border-radius: 6px; }}
        QPushButton#PrimaryButton:hover {{ background: {accent_hover}; border-color: {accent_hover}; }}
        QPushButton#PrimaryButton[pressedMotion="true"] {{ padding-top: 7px; padding-bottom: 5px; background: {accent}; border-color: {accent}; }}
        QPushButton#PrimaryButton:pressed {{ background: {accent}; border-color: {accent}; }}
        QPushButton#PrimaryButton:disabled {{ color: rgba(255, 255, 255, 110); background: {disabled_bg}; border-color: {disabled_border}; }}
        QCheckBox, QRadioButton {{ spacing: 6px; font-size: 13px; }}
        QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; }}
        QCheckBox::indicator {{ border: 1px solid {scrollbar_thumb_hover}; border-radius: 4px; background: {input_bg}; }}
        QCheckBox::indicator:hover {{ border-color: {accent}; }}
        QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; }}
        QCheckBox::indicator:checked:hover {{ background: {accent_hover}; border-color: {accent_hover}; }}
        QCheckBox::indicator:disabled {{ background: {disabled_bg}; border-color: {disabled_border}; }}
        QCheckBox::indicator:checked:disabled {{ background: {disabled_border}; border-color: {disabled_border}; }}
        QCheckBox:disabled, QRadioButton:disabled {{ color: {disabled_text}; }}
        QRadioButton::indicator {{ border: 1px solid {scrollbar_thumb_hover}; border-radius: 8px; background: {input_bg}; }}
        QRadioButton::indicator:hover {{ border-color: {accent}; }}
        QRadioButton::indicator:checked {{ border: 1px solid {accent}; background: {accent}; }}
        QRadioButton::indicator:disabled {{ background: {disabled_bg}; border-color: {disabled_border}; }}
        QRadioButton::indicator:checked:disabled {{ border: 1px solid {disabled_border}; background: {disabled_border}; }}
        QSpinBox {{ padding-right: 22px; }}
        QSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; border: none; width: 22px; height: 12px; top: 2px; right: 2px; background: transparent; border-top-right-radius: 5px; }}
        QSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; border: none; width: 22px; height: 12px; bottom: 2px; right: 2px; background: transparent; border-bottom-right-radius: 5px; }}
        QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {accent_soft}; }}
        QSpinBox::up-arrow {{ image: url("{up_arrow_path}"); width: 10px; height: 10px; }}
        QSpinBox::down-arrow {{ image: url("{arrow_path}"); width: 10px; height: 10px; }}
        QSpinBox::up-arrow:disabled {{ image: url("{disabled_up_arrow_path}"); }}
        QSpinBox::down-arrow:disabled {{ image: url("{disabled_arrow_path}"); }}
        QProgressBar {{ background: {progress_bg}; border: none; border-radius: 5px; min-height: 16px; max-height: 20px; text-align: center; font-size: 11px; color: {muted}; }}
        QProgressBar::chunk {{ background: {accent}; border-radius: 5px; }}
        QSplitter::handle {{ background: transparent; width: 6px; height: 6px; }}
        QSplitter::handle:horizontal {{ width: 3px; margin: 4px 0; background: {divider}; border-radius: 2px; }}
        QSplitter::handle:horizontal:hover {{ background: {accent}; }}
        QScrollBar:vertical {{ background: transparent; width: 11px; margin: 2px 1px 2px 1px; }}
        QScrollBar::handle:vertical {{ background: {scrollbar_thumb}; border-radius: 5px; min-height: 36px; margin: 1px; }}
        QScrollBar::handle:vertical:hover {{ background: {scrollbar_thumb_hover}; }}
        QScrollBar::handle:vertical:pressed {{ background: {accent}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 1px 2px 1px 2px; }}
        QScrollBar::handle:horizontal {{ background: {scrollbar_thumb}; border-radius: 5px; min-width: 36px; margin: 1px; }}
        QScrollBar::handle:horizontal:hover {{ background: {scrollbar_thumb_hover}; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
        QStatusBar {{ background: transparent; color: {muted}; font-size: 12px; border-top: 1px solid {divider}; padding: 2px 8px; }}
        QMessageBox, QDialog {{ background: {surface}; }}
        QTreeWidget {{ background: {input_bg}; border: 1px solid {border}; border-radius: 6px; padding: 4px; selection-background-color: {accent}; selection-color: #ffffff; outline: none; alternate-background-color: {card_hover}; }}
        QTreeWidget::item {{ padding: 3px 6px; min-height: 24px; border-radius: 3px; }}
        QTreeWidget::item:hover {{ background-color: {card_hover}; color: {strong}; }}
        QTreeWidget::item:selected {{ background-color: {accent}; color: #ffffff; }}
        ''')
    return is_dark


def run_app() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName('通用 Python 打包器')
    is_dark = _apply_modern_windows_style(app)
    window = PackagerWindow()
    window.show()
    _apply_windows_backdrop(window, is_dark)
    app.exec()