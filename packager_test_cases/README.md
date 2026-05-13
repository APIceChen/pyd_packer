# 打包测试用例

所有示例都遵循 `main()` 作为主入口：

```python
if __name__ == '__main__':
    main()
```

覆盖范围：
1. 单文件引入标准库
2. 单文件混合引入标准库、三方库
3. 主文件 + 本地辅助文件，混合引入标准库、三方库、本地文件
4. 多文件混合调用
5. 整个项目目录混合输入：多层文件夹、包嵌套、非 `.py` 资源文件
6. 目录模式下 `.gitignore` 排除规则生效，同时保留未排除资源文件复制

建议测试方式：
- 单文件模式：直接选择对应 `.py`
- 目录模式：选择整个 `case4_multi_module_app`、`case5_nested_project` 或 `case6_gitignore_exclude_project` 目录

## case6_gitignore_exclude_project

用于验证：项目原生 `.gitignore` 规则会参与资源复制过滤，而未命中的非 Python 资源仍会被正常复制。

关键规则：
- `docs/**` 排除 docs 目录
- `!docs/KEEP.txt` 重新包含指定文件
- `assets/private/` 排除私有资源
- `*.log` 排除日志文件
- `temp/` 与 `ignored_dir/` 排除临时目录与忽略目录

预期结果：
- 应保留：`config/public.json`、`config/private.json`、`assets/public/readme.txt`、`docs/KEEP.txt`
- 应排除：`docs/IGNORE.txt`、`assets/private/secret.txt`、`temp/runtime.tmp`、`ignored_dir/ignored.txt`、`debug.log`
