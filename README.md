# 烤肉工作台（重构中）

一个桌面工作台：导入视频 → 自动识别语音 → 自动翻译成字幕 → 在同一个界面里检查、修改、预览 → 导出成片。
这个分支（`studio/rewrite`）是从产品设计到技术架构的完整重做，**还没有完成**，进度见下文。

重构之前的程序（tkinter 工作台和 v2 流水线）原样移到了 [`legacy/`](legacy/)，可以照旧使用；
重构前的最后一个版本也打了标签 `legacy-tk-final`。

## 结构

```text
studio/        本机服务（Python）：项目数据、媒体处理、识别、翻译、检查、导出、任务调度
  server.py      HTTP + WebSocket 接口（只监听 127.0.0.1），并提供界面文件
  api_project.py 项目相关的接口：建立/打开项目、编辑字幕、撤销重做、术语、开始任务
  store.py       项目 = 一个文件夹 + project.db（SQLite）；每次修改即时落盘，可跨重启撤销
  media.py       FFmpeg/ffprobe：探测、统一时间基准（首个画面帧 = 0）、识别音频、波形、预览、编码器
  asr_worker.py  识别子进程（faster-whisper），asr.py 负责启动/取消/释放显存
  segment.py     识别结果 → 字幕：文字来自识别，时间按波形对齐到真实发声
  translate.py   翻译与 AI 复查：本机 Sakura（llama-server）或任何 OpenAI 兼容接口
  qc.py          自动检查规则（“需要看看”列表）
  jobs.py        后台任务、一键流程、断点续做
  export.py      导出：硬字幕 MP4、软字幕 MKV、字幕文件（预览和压制用同一份 ASS）
  subs.py        SRT/VTT/ASS 读写与统一的 ASS 生成
  glossary.py    术语与识别纠错（首次运行时导入旧版词典）
  settings.py    设置、自动查找工具和模型、API 密钥（Windows DPAPI 加密）
  shell.py       桌面窗口（pywebview / WebView2）
web/           界面（React + TypeScript + Vite），构建结果输出到 studio/static
legacy/        重构前的程序，未改动
```

## 运行（开发方式）

```powershell
py -3.10 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
cd web; npm install; npm run build; cd ..
.venv\Scripts\python -m studio          # 打开桌面窗口
.venv\Scripts\python -m studio --server # 只运行本机服务，打印地址
```

需要 FFmpeg/ffprobe、一个 faster-whisper 模型文件夹（识别），以及 llama-server + Sakura GGUF（本机翻译）或在线接口的密钥（在线翻译）。
首次打开时，“自动查找”会在常见位置搜索这些文件；也可以在设置里逐项选择。

## 进度

已完成并用真实视频跑通（合成的日语对话视频，Windows 语音合成朗读，4 分钟）：

- 识别：GPU 上 4 分钟音频约 22 秒；字幕时间按波形对齐后，起点平均误差约 30 毫秒（原始识别时间约 360 毫秒）
- 本机 Sakura 翻译、自动检查、项目保存与重新打开
- 界面：预览（字幕叠加与成片同源）、字幕表编辑、撤销/重做、拆分/合并、时间轴拖动、单句重新翻译

还没做或还没验证：

- 单句重新识别、AI 复查、导出成片和字幕文件的端到端验收
- 长视频（半小时素材已准备）期间的界面响应、任务中断后的恢复
- 多种格式（HEVC 10bit MKV、竖屏 VP9 WebM，素材已准备）
- 桌面窗口外壳与一键启动、安装包
- 首次使用流程的可用性检查
