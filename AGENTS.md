# Qwen Image Generator（AGENTS.md）

Profile: general
Apple Silicon 本地 Qwen-Image 2.1 生图 GUI：Python 3 标准库后端（零依赖）+ 单页 WebKit UI + Swift 外壳（macOS 15+）。

## 目录地图（禁扫 `models/`、`bin/`、`outputs/`、`tmp/`、`bench_out/`、`*.app/`、`launcher/.build/`）
- `app.py`：HTTP 服务、下载队列、`sd-server`/`mlx-serve` 常驻与生成排队
- `index.html`：单文件前端界面与内联 JS
- `launcher/`、`build.sh`、`.github/workflows/release.yml`：macOS 外壳、`.app` 打包与发布
- `tools/verify.py`、`tools/bench.py`：Boot & Verify 脚本与引擎测速

## 验证命令
```bash
python3 -m py_compile app.py tools/bench.py && bash -n build.sh  # 语法检查
python3 tools/verify.py                                          # Boot & Verify（语法/单测/启服探活/退出）
./build.sh                                                       # macOS：打包 Qwen 生图.app
```

## 不可代码化红线
- 保持零 pip/npm 运行时依赖，不提交 `models/`、`outputs/`、`settings.json` 等运行数据。
- 守住 `H.trusted()`（CSRF/Host 校验）、`inside()` 路径防越界、`Content-Length` 边界与 `to_trash()` 可恢复删除。
- 未经授权禁 `git push` 或打 `v*` tag（会触发自动发布 Release）。

## 协作闭环
- 复杂改动先 3 行对齐（目标/范围/验收命令），窄改动后实跑 `python3 tools/verify.py`；修 Bug 抽隐式不变量补 Property/Guard Test；禁废话注释。
- 提交、发 PR 或改完 Review 前统一走 `ship-gate`（独立盲审 + 硬验证 + 本地 commit，等明确确认后再 push）。
