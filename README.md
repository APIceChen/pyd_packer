# pyd_packer

用于将 Python 源码打包为 Windows `.pyd` 扩展模块的桌面工具，支持单文件、目录/包批量构建，并可选择生成运行环境与启动脚本。

## 功能特性

- 单个 `.py` 文件打包为 `.pyd`
- 整个目录/包批量打包为 `.pyd`
- PySide6 图形界面，支持实时日志与结果查看
- 自动发现 `uv` 管理的 Python 解释器，也支持手动指定解释器
- 对 `uv` 基础解释器自动创建并复用专属构建虚拟环境
- 支持构建依赖检查、自动准备与构建环境重建
- 支持预览待编译文件、资源文件、跳过文件
- 支持复制非 `.py` 资源文件并保留目录结构
- 支持配置排除规则，默认合并通用规则与目标项目 `.gitignore`
- 支持生成普通脚本启动方式或 FastAPI/Uvicorn 启动配置

## 环境要求

- Windows
- Python `>=3.12,<3.14`
- C/C++ 编译环境：Visual Studio Build Tools / MSVC
- 推荐安装 `uv`

项目依赖见 `pyproject.toml`，主要包括：

- `setuptools`
- `Cython`
- `PySide6`
- `pathspec`
- `requests`

## 安装依赖

推荐使用 `uv`：

```bash
uv sync
```

如未使用 `uv`，可使用当前 Python 环境安装：

```bash
python -m pip install -e .
```

## 启动方式

### 方式一：双击启动

在项目根目录双击：

```text
start.bat
```

`start.bat` 会优先使用 `.venv\Scripts\python.exe`，不存在时回退到系统 `python`。

### 方式二：命令行启动图形界面

```bash
python launcher.py
```

或：

```bash
python standalone_packager/main.py
```

安装为可编辑包后，也可以执行：

```bash
standalone-packager gui
```

## 图形界面使用说明

1. 启动程序。
2. 选择源路径：可选择单个 `.py` 文件，也可选择项目目录/包目录。
3. 选择输出目录：生成的 `.pyd`、资源文件、启动文件会输出到该目录。
4. 选择 Python 解释器：优先选择目标项目实际运行版本对应的解释器。
5. 按需配置构建选项：
   - 清空输出目录：构建前删除旧产物，避免历史文件干扰。
   - 保留中间构建产物：用于排查 Cython/MSVC 编译问题。
   - 同时复制 `.py` 源文件：适合混合发布或调试场景。
   - 复制非 Python 资源文件：目录模式默认开启。
   - 排除规则：可手动补充不需要打包或复制的文件/目录。
6. 如为目录模式，配置入口文件，例如 `main.py`、`app/main.py`。
7. 如需发布运行环境，选择运行环境模式与启动方式。
8. 点击开始构建，等待日志提示完成。
9. 构建完成后打开输出目录检查产物。

## 命令行使用说明

不带参数时默认启动图形界面：

```bash
python -m standalone_packager.cli
```

查看帮助：

```bash
python -m standalone_packager.cli --help
```

### 检查构建依赖

```bash
python -m standalone_packager.cli check --python C:\Path\To\python.exe
```

### 检查 MSVC 编译环境

```bash
python -m standalone_packager.cli msvc-check
```

### 预览构建文件

```bash
python -m standalone_packager.cli preview ^
  --source D:\project\demo ^
  --entry main.py
```

输出会展示：

- `C`：待编译为 `.pyd` 的 `.py` 文件
- `R`：会复制的资源文件
- `S`：会跳过的文件

### 构建单个文件

```bash
python -m standalone_packager.cli build ^
  --source D:\project\demo\main.py ^
  --output D:\project\demo_dist ^
  --python C:\Path\To\python.exe ^
  --clean
```

### 构建目录/包

```bash
python -m standalone_packager.cli build ^
  --source D:\project\demo ^
  --output D:\project\demo_dist ^
  --python C:\Path\To\python.exe ^
  --entry main.py ^
  --clean
```

### 构建 FastAPI 项目

```bash
python -m standalone_packager.cli build ^
  --source D:\project\fastapi_app ^
  --output D:\project\fastapi_dist ^
  --python C:\Path\To\python.exe ^
  --entry main.py ^
  --runtime config ^
  --launcher-mode fastapi ^
  --fastapi-app app.main:app ^
  --host 0.0.0.0 ^
  --port 8000 ^
  --clean
```

如需追加 Uvicorn 参数：

```bash
python -m standalone_packager.cli build ^
  --source D:\project\fastapi_app ^
  --output D:\project\fastapi_dist ^
  --launcher-mode fastapi ^
  --fastapi-app app.main:app ^
  --uvicorn-arg --workers=2
```

## 常用参数

| 参数 | 说明 |
| --- | --- |
| `--source`, `-s` | 源 `.py` 文件或项目目录 |
| `--output`, `-o` | 输出目录 |
| `--python`, `-p` | 用于构建的 Python 解释器 |
| `--entry` | 目录模式入口文件，如 `main.py` |
| `--clean` | 构建前清空输出目录 |
| `--include-sources` | 同时复制 `.py` 源文件 |
| `--no-resources` | 不复制非 Python 资源文件 |
| `--exclude` | 追加排除规则，可重复传入 |
| `--parallel` | 并行编译任务数，`0` 表示自动 |
| `--init-strategy` | `__init__.py` 处理策略：`preserve`、`empty`、`skip` |
| `--runtime` | 运行环境模式：`none`、`complete`、`config` |
| `--launcher-mode` | 启动方式：`script`、`fastapi` |
| `--fastapi-app` | FastAPI 应用对象，如 `app.main:app` |
| `--host` / `--port` | Uvicorn 监听地址与端口 |
| `--reload` | Uvicorn 启用 reload |
| `--uvicorn-arg` | 追加 Uvicorn 参数，可重复传入 |

## 排除规则

默认会排除常见无关目录与缓存，例如：

- `.git/`
- `.venv/`
- `__pycache__/`
- `build/`
- `dist/`
- `node_modules/`
- `tests/`
- `docs/`
- `exec_logs/`
- `.xxlcode/`

目录模式下会自动读取目标项目 `.gitignore` 并合并到排除规则中。界面中可通过“排除规则管理”继续补充或恢复默认规则。

命令行追加排除规则示例：

```bash
python -m standalone_packager.cli build ^
  --source D:\project\demo ^
  --output D:\project\demo_dist ^
  --exclude logs/ ^
  --exclude "*.db"
```

## 输出产物

构建完成后，输出目录通常包含：

- 编译生成的 `.pyd` 文件
- 复制的资源文件
- 可选的 `.py` 源文件
- 可选的运行环境目录
- 可选的启动脚本或 FastAPI 启动配置
- 构建日志文件

## 常见问题

### 提示缺少 Cython、setuptools 等依赖

优先使用界面中的自动准备能力，或手动执行：

```bash
python -m pip install setuptools cython wheel
```

### 提示 MSVC 不可用

安装 Visual Studio Build Tools，并勾选 C++ 桌面开发相关组件。安装后重新打开终端或重启程序。

### 生成的 `.pyd` 无法在目标环境导入

确认目标运行环境的 Python 大版本、小版本、位数与构建解释器一致。例如 `cp312-win_amd64.pyd` 通常需要 Python 3.12 64 位环境。

## 主要目录

- `standalone_packager/`：打包器主体代码
- `standalone_packager/gui.py`：图形界面
- `standalone_packager/cli.py`：命令行入口
- `standalone_packager/packager.py`：核心构建逻辑
- `packager_test_cases/`：打包测试用例
- `tests/`：自动化测试
- `launcher.py`：图形界面启动入口
- `start.bat`：Windows 双击启动脚本
- `pack_check.py`：简单测试脚本
