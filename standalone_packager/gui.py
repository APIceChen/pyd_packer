from __future__ import annotations

from pathlib import Path
import os
import queue
import sys
import threading

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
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
    QSizePolicy,
    QSplitter,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from standalone_packager.packager import (
    BUILD_ENV_ROOT,
    BuildOptions,
    PackagerError,
    PythonInterpreterInfo,
    REQUIRED_BUILD_PACKAGES,
    build_pyd,
    check_build_dependencies,
    discover_uv_python_interpreters,
    ensure_build_environment_with_uv,
    install_build_dependencies_with_uv,
)


class PackagerWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle('通用 Python 打包器')
        self.resize(1180, 780)
        self.setMinimumSize(1040, 700)
        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._is_building = False
        self.interpreters: list[PythonInterpreterInfo] = []
        self._build_ui()
        self._load_interpreters(initial=True)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_logs)
        self._timer.start(150)

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        root.addWidget(self._build_header())
        root.addWidget(self._build_summary_cards())

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setSizes([580, 520])
        root.addWidget(splitter, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.build_button = QPushButton('开始打包')
        self.build_button.clicked.connect(self._start_build)
        self.check_python_button = QPushButton('检查解释器依赖')
        self.check_python_button.clicked.connect(self._check_selected_python_dependencies)
        self.install_python_button = QPushButton('自动安装构建依赖')
        self.install_python_button.clicked.connect(self._install_selected_python_dependencies)
        self.refresh_python_button = QPushButton('刷新解释器')
        self.refresh_python_button.clicked.connect(lambda: self._load_interpreters(initial=False))
        self.clear_log_button = QPushButton('清空日志')
        self.clear_log_button.clicked.connect(self._clear_log)
        self.open_output_button = QPushButton('打开输出目录')
        self.open_output_button.clicked.connect(self._open_output_dir)
        action_row.addWidget(self.build_button)
        action_row.addWidget(self.check_python_button)
        action_row.addWidget(self.install_python_button)
        action_row.addWidget(self.refresh_python_button)
        action_row.addWidget(self.clear_log_button)
        action_row.addWidget(self.open_output_button)
        action_row.addStretch(1)
        root.addLayout(action_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage('就绪')
        self._append_log('info', '请选择源路径、输出目录与 Python 解释器后开始打包。')

    def _build_header(self) -> QWidget:
        frame = QFrame()
        frame.setObjectName('HeaderCard')
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(6)

        title = QLabel('Python → PYD 打包器')
        title_font = QFont('Microsoft YaHei UI', 16)
        title_font.setBold(True)
        title.setFont(title_font)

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

        layout.addWidget(self.mode_card[0])
        layout.addWidget(self.python_card[0])
        layout.addWidget(self.status_card[0])
        return wrapper

    def _create_info_card(self, caption: str, value: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName('InfoCard')
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)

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
        layout.setSpacing(12)

        basic_group = QGroupBox('基础配置')
        basic_layout = QVBoxLayout(basic_group)
        basic_layout.setSpacing(10)

        mode_row = QHBoxLayout()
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
        form.setLabelAlignment(Qt.AlignRight)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)

        self.source_edit = QLineEdit()
        self.output_edit = QLineEdit()
        self.python_path_edit = QLineEdit(self._default_python())

        form.addRow('源路径', self._path_row(self.source_edit, self._choose_source))
        form.addRow('输出目录', self._path_row(self.output_edit, self._choose_output))
        form.addRow('解释器池', self._python_selector_row())
        form.addRow('解释器路径', self._path_row(self.python_path_edit, self._choose_python))
        basic_layout.addLayout(form)

        basic_hint = QLabel('优先使用 uv 已管理的解释器；手动路径适合外部 Python 或便携解释器。')
        basic_hint.setObjectName('HintLabel')
        basic_hint.setWordWrap(True)
        basic_layout.addWidget(basic_hint)

        options_group = QGroupBox('构建选项')
        options_layout = QVBoxLayout(options_group)
        options_layout.setSpacing(8)
        self.clean_output_check = QCheckBox('打包前清空输出目录')
        self.keep_artifacts_check = QCheckBox('保留中间构建产物')
        self.include_sources_check = QCheckBox('同时复制 .py 源文件')
        self.include_non_py_files_check = QCheckBox('复制非 Python 资源文件')
        self.include_non_py_files_check.setChecked(True)
        options_layout.addWidget(self.clean_output_check)
        options_layout.addWidget(self.keep_artifacts_check)
        options_layout.addWidget(self.include_sources_check)
        options_layout.addWidget(self.include_non_py_files_check)

        option_hint = QLabel('保留构建产物适合定位编译问题；复制源文件适合混合发布；资源文件默认原样复制并保留目录结构。')
        option_hint.setObjectName('HintLabel')
        option_hint.setWordWrap(True)
        options_layout.addWidget(option_hint)
        options_layout.addStretch(1)

        layout.addWidget(basic_group)
        layout.addWidget(options_group)
        layout.addStretch(1)
        return panel

    def _python_selector_row(self) -> QWidget:
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.python_combo = QComboBox()
        self.python_combo.currentIndexChanged.connect(self._on_python_combo_changed)
        self.python_source_label = QLabel('未加载')
        self.python_source_label.setObjectName('HintLabel')

        layout.addWidget(self.python_combo, 1)
        layout.addWidget(self.python_source_label)
        return wrapper

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        log_group = QGroupBox('执行日志')
        log_layout = QVBoxLayout(log_group)
        log_layout.setSpacing(8)

        log_hint = QLabel('构建过程中的标准输出、错误输出、解释器发现结果和最终生成文件会显示在这里。')
        log_hint.setObjectName('HintLabel')
        log_hint.setWordWrap(True)
        log_layout.addWidget(log_hint)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log_edit.setFont(QFont('Consolas', 10))
        log_layout.addWidget(self.log_edit, 1)

        layout.addWidget(log_group, 1)
        return panel

    def _path_row(self, line_edit: QLineEdit, callback) -> QWidget:
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        button = QPushButton('选择')
        button.setFixedWidth(88)
        button.clicked.connect(callback)
        layout.addWidget(line_edit, 1)
        layout.addWidget(button)
        return wrapper

    def _default_python(self) -> str:
        return sys.executable

    def _current_mode(self) -> str:
        return 'dir' if self.dir_mode_radio.isChecked() else 'file'

    def _sync_mode(self) -> None:
        mode_text = '文件夹/包 → 批量 .pyd' if self._current_mode() == 'dir' else '单文件 .py → .pyd'
        self.mode_card[1].setText(mode_text)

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

    def _check_selected_python_dependencies(self) -> None:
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
        if self._is_building:
            return
        source = self.source_edit.text().strip()
        output = self.output_edit.text().strip()
        python_exe = self.python_path_edit.text().strip()
        if not source or not output or not python_exe:
            QMessageBox.critical(self, '错误', '请先选择源路径、输出目录和 Python 解释器')
            return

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
        self.build_button.setEnabled(False)
        self.check_python_button.setEnabled(False)
        self.install_python_button.setEnabled(False)
        self.refresh_python_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self._set_status('打包中...')
        self.python_card[1].setText(python_exe)
        self._append_log('info', f'源路径: {source}')
        self._append_log('info', f'输出目录: {output}')
        self._append_log('info', f'Python(所选): {python_exe}')
        if build_python_exe != python_exe:
            self._append_log('info', f'Python(实际构建): {build_python_exe}')
        self._append_log('info', f'解释器来源: {self.python_source_label.text()}')
        self._append_log('info', f'模式: {self._current_mode()}')
        self._append_log('info', f'选项: 清空输出={self.clean_output_check.isChecked()} 保留构建产物={self.keep_artifacts_check.isChecked()} 复制源文件={self.include_sources_check.isChecked()} 复制资源文件={self.include_non_py_files_check.isChecked()}')

        thread = threading.Thread(target=self._run_build, args=(source, output, build_python_exe), daemon=True)
        thread.start()

    def _run_build(self, source: str, output: str, python_exe: str) -> None:
        options = BuildOptions(
            keep_build_artifacts=self.keep_artifacts_check.isChecked(),
            include_py_sources=self.include_sources_check.isChecked(),
            include_non_py_files=self.include_non_py_files_check.isChecked(),
            clean_output_dir=self.clean_output_check.isChecked(),
        )
        try:
            result = build_pyd(source, output, python_exe, options=options, log=self._queue_log)
            self.log_queue.put(('success', result.message))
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
            else:
                self._append_log(level, message)

    def _append_log(self, level: str, message: str) -> None:
        prefix = {'info': '[INFO]', 'success': '[OK]', 'error': '[ERROR]'}.get(level, '[INFO]')
        self.log_edit.appendPlainText(f'{prefix} {message}')
        scrollbar = self.log_edit.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _set_status(self, message: str) -> None:
        self.status_card[1].setText(message)
        self.statusBar().showMessage(message)

    def _finish_build(self) -> None:
        self._is_building = False
        self.build_button.setEnabled(True)
        self.check_python_button.setEnabled(True)
        self.install_python_button.setEnabled(True)
        self.refresh_python_button.setEnabled(True)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)

    def _clear_log(self) -> None:
        self.log_edit.clear()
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


def run_app() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName('通用 Python 打包器')
    app.setStyle('WindowsVista')
    app.setFont(QFont('Microsoft YaHei UI', 9))
    app.setStyleSheet(
        '''
        QMainWindow { background: #f3f4f6; }
        QGroupBox {
            background: #ffffff;
            border: 1px solid #d8dde6;
            border-radius: 10px;
            margin-top: 10px;
            font-weight: 600;
            padding-top: 10px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 12px;
            padding: 0 4px;
        }
        QFrame#HeaderCard, QFrame#InfoCard {
            background: #ffffff;
            border: 1px solid #d8dde6;
            border-radius: 10px;
        }
        QLabel#HintLabel, QLabel#CardCaption {
            color: #667085;
        }
        QLabel#CardValue {
            color: #101828;
            font-size: 15px;
            font-weight: 600;
        }
        QLineEdit, QPlainTextEdit, QComboBox {
            background: #ffffff;
            border: 1px solid #cfd4dc;
            border-radius: 8px;
            padding: 6px 8px;
        }
        QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
            border: 1px solid #2f6fed;
        }
        QPushButton {
            background: #ffffff;
            border: 1px solid #cfd4dc;
            border-radius: 8px;
            padding: 7px 14px;
        }
        QPushButton:hover {
            background: #f8fafc;
        }
        QPushButton:pressed {
            background: #eef2f7;
        }
        QPushButton:disabled {
            color: #98a2b3;
            background: #f2f4f7;
        }
        QProgressBar {
            background: #e5e7eb;
            border: 0;
            border-radius: 5px;
            min-height: 10px;
        }
        QProgressBar::chunk {
            background: #2f6fed;
            border-radius: 5px;
        }
        '''
    )
    window = PackagerWindow()
    window.show()
    app.exec()
