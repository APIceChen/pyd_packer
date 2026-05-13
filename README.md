# pyd_packer

用于将 Python 源码打包为 `.pyd` 的桌面工具项目。

## 当前能力
- 单文件 `.py` 打包为 `.pyd`
- 目录/包批量打包为 `.pyd`
- PySide6 图形界面
- 自动发现 `uv` 管理的 Python 解释器
- 对 `uv` 基础解释器自动创建并复用专属构建虚拟环境
- 支持构建依赖检查与自动准备

## 运行

```bash
python standalone_packager/main.py
```

## 主要目录
- `standalone_packager/`：打包器主体
- `packager_test_cases/`：打包测试用例
- `pack_check.py`：简单测试脚本
