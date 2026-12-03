#!/usr/bin/env python3
"""
视频帧提取工具 - 为具备视觉能力的 Agent 准备带采样时间戳的连续帧图像
"""

import argparse
from decimal import Decimal
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

SKILL_NAME = "video-analyzer"
DEFAULT_CONFIG_PATH = Path.home() / ".normalskills" / "config.json"
FLAT_VIDEO_KEYS = {"ffmpeg_path"}


def _load_json_no_dupes(path):
    def _reject_dupes(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                sys.exit(f"[ERROR] 配置文件存在重复键 {key!r}：{path}")
            obj[key] = value
        return obj

    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        sys.exit(f"[ERROR] 无法读取配置文件 {path}：{e}")
    try:
        data = json.loads(raw, object_pairs_hook=_reject_dupes)
    except json.JSONDecodeError as e:
        sys.exit(f"[ERROR] 配置文件 JSON 格式错误（{path}）：{e}")
    if not isinstance(data, dict):
        sys.exit(f"[ERROR] 配置文件顶层必须是 JSON 对象：{path}")
    return data


def resolve_config_path(cli_config=None):
    if cli_config:
        return Path(cli_config).expanduser(), "cli"
    env_path = os.environ.get("NORMALSKILLS_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser(), "env"
    return DEFAULT_CONFIG_PATH, "default"


def load_config(cli_config=None):
    config_path, source = resolve_config_path(cli_config)
    if not config_path.is_file():
        if source in ("cli", "env"):
            sys.exit(f"[ERROR] 显式指定的配置文件不存在（来源 {source}）：{config_path}")
        return {}, None

    data = _load_json_no_dupes(config_path)
    if SKILL_NAME in data:
        section = data[SKILL_NAME]
        if not isinstance(section, dict):
            sys.exit(f"[ERROR] 配置文件 {config_path} 中的 \"{SKILL_NAME}\" 段必须是对象")
        return dict(section), config_path
    if source == "cli" and any(k in data for k in FLAT_VIDEO_KEYS):
        return dict(data), config_path
    return {}, config_path


def _resolve_explicit_executable(value, source_label, base_dir=None):
    if not isinstance(value, str):
        sys.exit(f"[ERROR] {source_label} 必须是字符串：{value!r}")
    raw = value.strip()
    if not raw:
        sys.exit(f"[ERROR] {source_label} 不能为空或纯空白；如需回退 PATH 请省略该项或设为 null")
    if re.match(r"^[A-Za-z]:(?![\\/])", raw):
        sys.exit(f"[ERROR] {source_label} 包含歧义的 Windows 盘符相对路径：{raw}")

    has_sep = ("/" in raw) or ("\\" in raw) or raw.startswith("~")
    if has_sep:
        p = Path(raw).expanduser()
        if not p.is_absolute() and base_dir is not None:
            p = (base_dir / p).resolve()
        if p.is_file():
            return str(p)
        sys.exit(f"[ERROR] {source_label} 指向的 ffmpeg 文件不存在或不可用：{raw}（解析路径：{p}）")

    found = shutil.which(raw)
    if found:
        return found
    sys.exit(f"[ERROR] {source_label} 指定的命令在 PATH 中不可用：{raw}")


def resolve_ffmpeg(config, config_path=None, cli_ffmpeg=None):
    if cli_ffmpeg is not None:
        return _resolve_explicit_executable(cli_ffmpeg, "参数 --ffmpeg")

    for env_key in ("VIDEO_ANALYZER_FFMPEG", "FFMPEG_PATH"):
        if env_key in os.environ and os.environ[env_key] != "":
            return _resolve_explicit_executable(os.environ[env_key], f"环境变量 {env_key}")

    if "ffmpeg_path" in config and config["ffmpeg_path"] is not None:
        label = f"配置文件 {config_path} 的 {SKILL_NAME}.ffmpeg_path" if config_path else f"配置项 {SKILL_NAME}.ffmpeg_path"
        return _resolve_explicit_executable(
            config["ffmpeg_path"],
            label,
            base_dir=config_path.parent if config_path else None,
        )

    found = shutil.which("ffmpeg")
    if found:
        return found

    sys.exit(
        "[ERROR] 未找到 ffmpeg。请先安装 ffmpeg 并加入 PATH，"
        "或通过 --ffmpeg / 环境变量 FFMPEG_PATH / ~/.normalskills/config.json 的 \"video-analyzer.ffmpeg_path\" 指定可执行文件路径。"
    )


def get_ffprobe(ffmpeg_path):
    p = Path(ffmpeg_path)
    candidate = p.parent / ("ffprobe" + p.suffix)
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ffprobe") or "ffprobe"


def parse_frame_rate(fps_str):
    if not fps_str or "/" not in fps_str:
        return 0.0
    try:
        num, den = map(int, fps_str.split("/", 1))
        return round(num / den, 3) if den > 0 and num > 0 else 0.0
    except ValueError:
        return 0.0


def get_video_info(ffprobe, video_path, timeout=30):
    cmd = [
        ffprobe, "-v", "quiet", "-print_format", "json",
        "-show_streams", "-show_format", str(video_path),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=timeout)
        data = json.loads(r.stdout)
        vs = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
        fmt = data.get("format", {})
        duration = float(fmt.get("duration", 0) or 0)
        fps = parse_frame_rate(vs.get("avg_frame_rate")) or parse_frame_rate(vs.get("r_frame_rate"))
        return {
            "duration": round(duration, 3),
            "width": int(vs.get("width", 0) or 0),
            "height": int(vs.get("height", 0) or 0),
            "fps": fps,
            "codec": vs.get("codec_name", "unknown"),
            "size_mb": round(int(fmt.get("size", 0) or 0) / 1024 / 1024, 2),
            "total_frames": round(duration * fps) if duration > 0 and fps > 0 else 0,
        }
    except subprocess.TimeoutExpired:
        print(f"[WARN] ffprobe 获取视频信息超时（>{timeout}s）", file=sys.stderr)
        return {}
    except Exception as e:
        print(f"[WARN] 获取视频信息失败: {e}", file=sys.stderr)
        return {}


def calc_extract_fps(duration, original_fps, max_frames):
    """
    根据视频时长和最大帧数计算合适的提取帧率。
    不再强行设 0.5fps 下限，确保长视频也不会突破 max_frames 预算。
    """
    if duration <= 0:
        return 1.0
    if max_frames <= 0:
        return round(original_fps, 4) if original_fps > 0 else 1.0
    target = max_frames / duration
    if original_fps > 0:
        target = min(target, original_fps)
    return round(max(1e-6, target), 6)


def fmt_time(seconds):
    if seconds is None:
        return "unknown"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def format_fps_filter(fps):
    text = format(Decimal(str(fps)), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


_UNREADABLE = object()


def _same_path(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, ValueError):
        return str(a) == str(b)


def read_manifest_frames_dir(manifest_path):
    """
    读取当前已发布清单指向的帧目录：
    - 清单不存在：返回 None
    - 读取或解析失败（fail-closed）：返回 _UNREADABLE
    - 正常读取：返回 Path 或 None（无 frames_dir 字段）
    """
    try:
        if not manifest_path.exists():
            return None
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        active = data.get("frames_dir")
        return Path(active) if isinstance(active, str) and active else None
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
        return _UNREADABLE


def is_managed_frame_dir(candidate, output_dir):
    """严格校验待清理目录必须是 output_dir 下非符号链接/非重解析点的直接子目录且名称以 frames 开头。"""
    if not isinstance(candidate, Path):
        return False
    if candidate.name != "frames" and not candidate.name.startswith("frames_"):
        return False
    try:
        st = candidate.lstat()
        if stat.S_ISLNK(st.st_mode) or (
            getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        ):
            return False
        if not stat.S_ISDIR(st.st_mode):
            return False
        resolved_out = output_dir.resolve()
        resolved_cand = candidate.resolve()
        return resolved_cand.parent == resolved_out and candidate.parent.resolve() == resolved_out
    except (OSError, ValueError):
        return False


def should_keep_published_dir(manifest_path, target_dir):
    """fail-closed 判断：清单指向 target_dir 或无法确认（读取失败）时返回 True（不删除）。"""
    active = read_manifest_frames_dir(manifest_path)
    if active is _UNREADABLE:
        return True
    return active is not None and _same_path(active, target_dir)


def cleanup_previous_frame_dir(previous_dir, keep_dir, output_dir, manifest_path):
    """仅清理 output_dir 内的上一版已发布帧目录（拒绝越界与符号链接，不碰并发运行中目录）；fail-closed。"""
    if not is_managed_frame_dir(previous_dir, output_dir):
        return
    if _same_path(previous_dir, keep_dir):
        return
    if should_keep_published_dir(manifest_path, previous_dir):
        return
    shutil.rmtree(previous_dir, ignore_errors=True)


def extract_frames(ffmpeg, video_path, run_dir, fps, max_frames, timeout=180):
    """在调用方预先创建的独立不可变目录中提帧并校验 ffmpeg 返回码。"""
    cmd = [
        ffmpeg, "-hide_banner", "-i", str(video_path),
        "-vf", f"fps={format_fps_filter(fps)},showinfo",
    ]
    if max_frames > 0:
        cmd += ["-frames:v", str(max_frames)]
    cmd += [
        "-q:v", "2",
        str(run_dir / "frame_%04d.jpg"),
        "-y",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        sys.exit(f"[ERROR] ffmpeg 提帧超时（>{timeout}s），请增大 --timeout 或降低 --fps / --max-frames")

    if result.returncode != 0:
        err_tail = "\n".join(result.stderr.strip().splitlines()[-10:])
        sys.exit(f"[ERROR] ffmpeg 提帧失败（退出码 {result.returncode}）：\n{err_tail}")

    timestamps = []
    for line in result.stderr.splitlines():
        if "pts_time" in line and "showinfo" in line:
            m = re.search(r"pts_time:([\d.]+)", line)
            if m:
                timestamps.append(float(m.group(1)))

    final_files = sorted(run_dir.glob("frame_*.jpg"))
    if not final_files:
        sys.exit("[ERROR] ffmpeg 未生成任何帧图像，请检查视频流或提取参数")

    if len(timestamps) != len(final_files):
        print(
            f"[WARN] showinfo 时间戳数量（{len(timestamps)}）与生成帧数（{len(final_files)}）不一致，"
            "缺失项将按采样帧率估算",
            file=sys.stderr,
        )

    frames = []
    for i, f in enumerate(final_files):
        ts = timestamps[i] if i < len(timestamps) else i / fps
        frames.append({
            "index": i + 1,
            "file": str(f),
            "timestamp": round(ts, 3),
            "timestamp_str": fmt_time(ts),
            "timestamp_estimated": i >= len(timestamps),
        })
    return frames


def positive_float(value):
    try:
        num = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"无效的帧率值: {value}")
    if not math.isfinite(num) or num < 1e-6:
        raise argparse.ArgumentTypeError("帧率必须是 >= 1e-6 的有限数值")
    return num


def non_negative_int(value):
    try:
        num = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"无效的整数值: {value}")
    if num < 0:
        raise argparse.ArgumentTypeError("数值不能为负")
    return num


def positive_int(value):
    try:
        num = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"无效的整数值: {value}")
    if num <= 0:
        raise argparse.ArgumentTypeError("数值必须大于 0")
    return num


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="视频帧提取工具（供视觉分析使用）")
    parser.add_argument("video", help="视频文件路径")
    parser.add_argument("--fps", type=positive_float, default=None, help="强制指定提取帧率（>0，覆盖自动计算）")
    parser.add_argument("--max-frames", type=non_negative_int, default=60, help="最多提取帧数（默认 60；设为 0 表示不限制）")
    parser.add_argument("--ffmpeg", default=None, help="显式指定 ffmpeg 可执行文件路径")
    parser.add_argument(
        "--config",
        default=None,
        help="显式指定配置文件路径（覆盖 NORMALSKILLS_CONFIG 与 ~/.normalskills/config.json；兼容分段与旧平面格式）",
    )
    parser.add_argument("--timeout", type=positive_int, default=180, help="ffmpeg 提帧超时时间（秒），默认 180")
    args = parser.parse_args()

    video_path = Path(args.video)
    if not video_path.is_file():
        sys.exit(f"[ERROR] 文件不存在: {video_path}")

    config, config_path = load_config(cli_config=args.config)
    ffmpeg = resolve_ffmpeg(config, config_path=config_path, cli_ffmpeg=args.ffmpeg)
    ffprobe = get_ffprobe(ffmpeg)

    output_dir = video_path.parent / "video-analyzer" / video_path.stem

    print(f"[INFO] 视频: {video_path.name}")
    video_info = get_video_info(ffprobe, video_path)
    if video_info:
        print(
            f"[INFO] {video_info['width']}x{video_info['height']}  "
            f"{video_info['fps']}fps  "
            f"时长={fmt_time(video_info['duration'])}  "
            f"总帧≈{video_info['total_frames']}"
        )

    duration = video_info.get("duration", 0)
    orig_fps = video_info.get("fps", 0)
    fps = args.fps or calc_extract_fps(duration, orig_fps, args.max_frames)
    est = max(1, round(duration * fps)) if duration > 0 else args.max_frames
    if args.max_frames > 0 and duration > 0 and est > args.max_frames:
        print(
            f"[WARN] 按 {fps}fps 预计产生约 {est} 帧，已受 --max-frames {args.max_frames} 截断；"
            "如需覆盖整段视频请增大 --max-frames 或设为 0",
            file=sys.stderr,
        )
        est = args.max_frames
    print(f"[INFO] 提取帧率: {fps}fps  上限: {args.max_frames or '无限制'}  预计: {est} 张  输出: {output_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "frames_manifest.json"
    previous_dir = read_manifest_frames_dir(manifest_path)
    run_dir = None
    mkdir_confirmed = False
    tmp_manifest = None
    replace_attempted = False
    published = False

    try:
        for _ in range(8):
            run_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:12]}"
            candidate = output_dir / f"frames_{run_id}"
            if candidate.exists():
                continue
            run_dir = candidate
            try:
                candidate.mkdir(exist_ok=False)
                mkdir_confirmed = True
                break
            except FileExistsError:
                run_dir = None
        else:
            sys.exit(f"[ERROR] 无法在 {output_dir} 下创建唯一提帧目录")
        tmp_manifest = output_dir / f".frames_manifest.{uuid.uuid4().hex[:8]}.tmp"

        frames = extract_frames(ffmpeg, video_path, run_dir, fps, args.max_frames, timeout=args.timeout)
        print(f"[INFO] 提取完成: {len(frames)} 张帧")

        manifest = {
            "extracted_at": datetime.now().isoformat(timespec="seconds"),
            "video": {"path": str(video_path), "name": video_path.name, **video_info},
            "extract_fps": fps,
            "max_frames": args.max_frames,
            "timestamp_mode": "resampled_fps_showinfo",
            "output_dir": str(output_dir),
            "frames_dir": str(run_dir),
            "frame_count": len(frames),
            "frames": frames,
        }
        try:
            with open(tmp_manifest, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=2)
            replace_attempted = True
            os.replace(tmp_manifest, manifest_path)
            published = True
        except OSError as e:
            sys.exit(f"[ERROR] 原子发布清单 {manifest_path} 失败，已保留上一版清单与帧目录：{e}")
    finally:
        if tmp_manifest is not None and tmp_manifest.exists():
            tmp_manifest.unlink(missing_ok=True)
        if run_dir is not None and run_dir.exists() and not published:
            if not mkdir_confirmed:
                try:
                    run_dir.rmdir()
                except OSError:
                    pass
            elif not replace_attempted or not should_keep_published_dir(manifest_path, run_dir):
                shutil.rmtree(run_dir, ignore_errors=True)

    cleanup_previous_frame_dir(previous_dir, run_dir, output_dir, manifest_path)

    print(f"\nMANIFEST={manifest_path}")
    print("\n帧列表（index | 采样时间戳 | 文件路径）：")
    for fr in frames:
        print(f"  {fr['index']:4d} | {fr['timestamp_str']} | {fr['file']}")


if __name__ == "__main__":
    main()
