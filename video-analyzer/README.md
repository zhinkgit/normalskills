# video-analyzer

嵌入式软件开发调试用视频逐帧分析技能：用 `ffmpeg` 从视频中提取带采样时间戳的连续帧，再由当前具备图像视觉能力的 Agent 逐帧分析画面内容，定位异常时间点（也适用于无原生视频读取能力客户端的兜底取证）。

## 适用场景

- 装置显示屏录像中的数据跳位、编号不连续
- 界面状态异常、逻辑错误
- 操作过程中的意外行为定位
- 任何需要"按帧核对画面与时间戳"的调试场景

异常判断由当前具备视觉分析能力的 Agent 结合用户描述完成，不依赖预设规则。

## 使用方式

直接提供视频路径和要查找的现象，技能会自动触发：

> "分析这个视频 D:/videos/test.mp4，看看显示屏里的报告编号有没有跳号"

## 文件结构

```text
video-analyzer/
├── SKILL.md            # 技能定义（触发条件 + 工作流程）
├── config.example.json # 用户级配置片段样例（合并进 ~/.normalskills/config.json）
├── scripts/
│   └── extract.py      # 帧提取脚本（标准库实现，无外部 Python 依赖）
└── README.md
```

输出目录自动创建在视频同级：

```text
<视频所在目录>/
└── video-analyzer/
    └── <视频名>/
        ├── frames_<run>/        # 本次提取的独立帧目录（清单原子发布后清理旧目录）
        └── frames_manifest.json # 帧列表（含采样时间戳，单步原子替换）
```

## extract.py 参数

```bash
python scripts/extract.py <视频路径> [--fps N] [--max-frames N] [--ffmpeg PATH] [--config PATH] [--timeout S]
```

| 参数 | 说明 | 默认 |
|------|------|------|
| `--fps N` | 强制指定提取帧率（>0） | 自动（受 `max-frames` 约束） |
| `--max-frames N` | 最多提取帧数硬上限（`0` 表示不限制） | 60 |
| `--ffmpeg PATH` | 显式指定 `ffmpeg` 路径 | 自动探测（见下） |
| `--config PATH` | 显式指定配置文件（覆写 `NORMALSKILLS_CONFIG` / 默认路径） | `~/.normalskills/config.json` |
| `--timeout S` | `ffmpeg` 超时秒数 | 180 |

## ffmpeg 配置与发现

按以下优先级无交互解析 `ffmpeg`（不读写 Skill 安装目录内的 `config.json`；显式配置无效时直接报错，不静默回退 `PATH`）：

1. `--ffmpeg` 参数
2. 环境变量 `VIDEO_ANALYZER_FFMPEG` / `FFMPEG_PATH`
3. `~/.normalskills/config.json`（支持 `NORMALSKILLS_CONFIG` / `--config` 覆写）中的 `"video-analyzer.ffmpeg_path"`
4. 系统 `PATH`（未显式配置时自动探测）

## 依赖

- `ffmpeg` 与 `ffprobe`（需自行安装，[下载地址](https://ffmpeg.org/download.html)）
- Python 3.x（仅标准库）
- 支持 Windows / Linux / macOS
