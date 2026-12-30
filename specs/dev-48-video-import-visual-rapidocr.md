# DEV-48：录屏评论提取可视化向导 + RapidOCR 本地真实识别 + 预览确认入库

- 状态：已确认（产品负责人 2026-12-28 选择：① RapidOCR 本地；② 先预览确认再入库；③ 限制 10 分钟内、500MB 内短录屏）
- 范围：`/data` 入口、可视化选区页、本地 RapidOCR 适配器、预览/确认两阶段接口、视频上传与时长限制
- 对应测试：`tests/integration/test_dev48_video_import_rapidocr.py`（先红后绿）
- 不涉及：云端 OCR、长视频后台任务、自动评论区检测（可后续迭代）

## 1. 背景与目标

原「录屏评论提取」存在四个问题：`/data` 无入口且页面 GET 要求请求头令牌导致普通浏览器 403；表单要求填写 epoch 秒与像素 X/Y/W/H；后端使用 MockOCR（模拟 OCR 返回固定假文字 `hello world frame N`）；上传同步阻塞且一次性读入内存。

目标：用户在 `/data` 点击按钮进入可视化页面，选一段 10 分钟内、500MB 内录屏 → 自动显示首帧并一键选「抖音右侧评论区」或拖框调整 → 点击「开始提取评论」→ 本地 RapidOCR 识别并去重 → 预览勾选确认 → 导入当前场次并写入 `video_extract` 批次。

## 2. 需求与验收规则

| 编号 | 需求 | 影响文件 | 规则与验收标准 |
| --- | --- | --- | --- |
| R-48-01 | `/data` 增加入口，视频提取页普通浏览器可打开，写接口仍校验令牌 | `web/templates/sessions/data_home.html`、`api/routes_video_import.py`、`web/templates/sessions/video_import.html` | `/data` 的 `#video-entry-card` 有链接 `href="/s/{sid}/video-import"`（文字「从录屏提取评论」）；`GET /s/{sid}/video-import` 不再要求 `X-Session-Token` 请求头（与 `/data` 一致的本地只读页面），session 不存在返回 404；页面内嵌启动令牌供前端写接口使用；`POST /preview` 与 `POST /confirm` 继续 `require_boot_token`，无令牌 403。 |
| R-48-02 | RapidOCR 本地适配器 | `adapters/extractor/rapidocr_adapter.py`、`pyproject.toml` | `RapidOCRAdapter.detect(frame)` 懒加载 `rapidocr_onnxruntime.RapidOCR`，把结果 `[box, text, confidence]` 映射为 `TextBlock`（跳过空文本，bbox 为外接矩形，confidence 0~1）；未安装依赖时抛出带安装提示的 `RuntimeError`；路由层捕获后返回 `OCR_UNAVAILABLE` 503；所有识别在本机完成，不访问外部接口；`pyproject` 增加 `video` 可选依赖（`rapidocr-onnxruntime>=1.4.4`、`opencv-python>=4.5`）。 |
| R-48-03 | 预览/确认两阶段接口与限制 | `api/routes_video_import.py`、`application/video_import.py` | 限制：单文件 ≤ 500MB、时长 ≤ 600 秒、扩展名 mp4/mov/flv/mkv/webm；上传采用分块写入临时文件，永不整块读入内存；`POST /s/{sid}/video-import/preview` 校验扩展名/大小/时长/可打开/区域与开始时间，调用 OCR 抽帧识别，收集区域内所有文本块，按时间戳与 SimHash 去重，返回 `preview_id`、候选列表 `items[{index,text,confidence,occurred_at}]` 与统计；**预览阶段不写 comments、不创建 import_batches**；临时视频用完即删除；预览结果以 JSON 存在 `data/uploads/video_previews/{preview_id}.json`，超 1 小时自动清理；`POST /s/{sid}/video-import/confirm` 接收 `{preview_id, selected_indices}`，校验归属场次与索引，至少选 1 条，新建 `video_extract` 批次并 `done` 收尾，仅导入选中项，确认后删除预览文件（重复确认返回 404 `PREVIEW_NOT_FOUND`）。 |
| R-48-04 | 可视化极简交互契约 | `web/templates/sessions/video_import.html` | 页面提供：文件选择、视频首帧画布、可拖拽评论区选框（隐藏字段 region_x/y/w/h 由选区自动写入）、预设按钮「抖音右侧评论区」「整屏识别」、可见的本地日期时间选择「录制开始时间（可选，默认当前时间）」（隐藏 `start_time` 为 epoch 秒）、`高级设置` 折叠内 fps（默认 2.0）、主按钮「开始提取评论」、预览列表（默认全选复选框）、「确认导入选中评论」按钮与成功后的 `/data` 和 `/analysis` 链接；不展示直接手填 epoch/像素坐标的必填可见输入；页面提示识别可能误差与本地处理；旧 MockOCR 说明移除。 |

## 3. 接口约定

- `GET /s/{session_id}/video-import` → 200 HTML；未知 session 404。
- `POST /s/{session_id}/video-import/preview`（multipart，需 `X-Session-Token`）：
  - 字段：`video`（文件）、`start_time`（epoch 秒或 `YYYY-MM-DDTHH:MM` 本地时间，可空→当前时间）、`region_x/y/w/h`（可选，w/h≤0 时按整屏）、`target_fps`（默认 2.0，范围 0.5..10）。
  - 成功 200：`{code:"OK", preview_id, items, candidate_count, total_frames, ocr_success_frames, ocr_empty_frames, raw_text_count, dedup_removed, duration_sec, warnings}`。
  - 失败：`VIDEO_FORMAT_INVALID` 400、`VIDEO_TOO_LARGE` 413、`VIDEO_TOO_LONG` 400、`VIDEO_NOT_OPENABLE` 400、`VIDEO_IMPORT_FAILED` 400、`START_TIME_INVALID` 400、`SESSION_NOT_FOUND` 404、`OCR_UNAVAILABLE` 503。
- `POST /s/{session_id}/video-import/confirm`（JSON，需 `X-Session-Token`）：`{preview_id, selected_indices}` → 200 `{code:"OK", session_id, batch_id, selected_count, imported_count, dedup_removed, source_type:"video_extract"}`；失败 `PREVIEW_NOT_FOUND` 404、`NO_COMMENTS_SELECTED` 400、`INVALID_SELECTION` 400、`SESSION_NOT_FOUND` 404。

## 4. 测试设计（TDD）

- IT-48-01：`/data` 含入口链接；`GET /s/{sid}/video-import` 匿名 200、含画布/预设/时间控件/高级设置/预览确认契约；未知 session 404。
- IT-48-02：预览/确认接口无令牌 403；非法格式 400；超过大小上限 413（monkeypatch 常量）；超过时长 400（monkeypatch 常量）；不可打开 400。
- IT-48-03：`RapidOCRAdapter` 把 RapidOCR 输出映射为 `TextBlock` 并跳过空文本/处理 None；缺失依赖报清晰错误（可用 monkeypatch 模拟 ImportError）。
- IT-48-04：预览接口（注入假 OCR）不写评论不建批次，返回去重后的 items 与统计；确认接口只导入选中项、建 `done` 批次、写入 `video_extract`/`video` 字段、接受数正确；重复确认 404；空选择 400；越界索引 400；预览不存在 404。
- IT-48-05：服务层多帧多行识别 + 去重 + 时间戳 `start_time + frame.timestamp_sec`；列表页 `start_time` 支持本地日期时间字符串。
- 真实 RapidOCR 本地识别用合成中文画面/短视频人工验证并记录证据（自动化测试不依赖模型推理结果）。

## 5. 安全与边界

- 上传临时文件在 `finally` 中删除；预览 JSON 仅保存候选文本/置信度/时间，不保存路径和令牌，确认后删除，>1 小时清理。
- 识别结果仅供辅助，必须预览人工确认；页面不宣称 100% 准确率。
- 写接口全部保留启动令牌校验；GET 页面与 `/data` 一样的本地只读页面口径。
- 不修改历史 MockOCR 测试适配器（保留给单测/回滚）；线上路由默认使用 RapidOCR。
