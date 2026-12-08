"""配置加载与校验。

所有素材路径、口型命名、嘴巴位置、动画参数都由 config.json 指定，
脚本本身不写死任何路径。相对路径相对于 config.json 所在目录解析。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

# 六个基础口型（与 MMD / Vocaloid 惯例一致）
CANONICAL_SHAPES = ["A", "I", "U", "E", "O", "closed"]

# 扩展口型在素材缺失时的回退表
EXTENDED_FALLBACK = {
    "F": "E",    # f / v：上牙咬下唇，最接近 E
    "TH": "I",   # th：舌尖伸出，最接近 I
    "L": "E",    # l / r：舌尖抵上颚，最接近 E
    "neutral": "closed",
}

DEFAULT_CONFIG = {
    "language": "auto",            # auto / zh / ja / en
    "fps": 30,
    "video": {
        "mov_codec": "prores",     # 透明 MOV 编码器：prores / qtrle
        # 渲染质量：fast = 预缩放小图 + BILINEAR（快一个数量级，肉眼几乎无差）
        #           high = 原图 + LANCZOS（旧行为，最慢）
        "render_quality": "fast",
    },

    "canvas": {
        "width": 1280,
        "height": 720,
        # 背景色 RGBA；设为 null 则输出透明背景（仅 webm / 帧序列支持）
        "background": [24, 24, 28, 255],
    },

    "character": {
        "path": "assets/character.png",
        # 贴嘴模式的无嘴闭眼立绘（整张身体，眨眼时替换基础立绘）
        "blink_path": None,
        "x": 640,                  # 立绘中心锚点（画布坐标）
        "y": 400,
        "scale": 0.9,
        # 呼吸：轻微缩放（默认开启，独立于其他动作，可单独开关）
        "breath": {
            "enabled": True,
            "scale": 0.006,        # 呼吸最大缩放幅度
            "period": 3.2,         # 一个完整呼吸周期的秒数
            "ground": True,        # True = 呼吸缩放以脚底为锚点（脚不动）
            "min_gap": 1.0,        # 呼吸只在长度 ≥ 该值的停顿里生效（秒）
        },
        # 说话弹跳：发音期间立绘持续上下 Q 弹（平滑 bob + 纵向挤压）
        "speech_bounce": {
            "enabled": True,
            "amplitude_y": 6,      # 弹跳幅度（像素，向上）
            "frequency": 1.0,      # 弹跳频率（Hz，越大弹得越快）
            "decay": 0.01,         # 长句收敛速度（0 = 全程弹；越大越早停）
            "squash": 0.02,        # 纵向挤压拉伸幅度（0 关闭）
            "ground": True,        # True = 双脚固定在地面：弹跳转为拉伸，脚不动
            "lead": 0.06,          # 预弹跳：每段发音前提早启动的秒数
            "release": 0.25,       # 余振：唱完后继续弹并逐渐停下的秒数
            "bridge": 0.4,         # 连贯间隙：短于此值的停顿不打断弹跳
            "attack": 0.05,        # 渐入：开口后弹到满幅需要的秒数（越小越干脆）
            "mode": "voiced",      # voiced=有音符时弹 / always=全程持续弹跳
            "squash_h": 0.016,     # 横向挤压幅度（独立；正值=压扁时变宽，负值=同相，0=不动）
        },
        # 陀螺转：伪 3D 绕 Y 轴持续旋转（水平宽度周期压缩 + 过半圈镜像）
        "spin": {
            "enabled": False,
            "period": 3.0,         # 转一圈的秒数
        },
        # 双关键帧自定义动画：A/B 两个姿态（dx,dy,sx,sy）之间按周期循环补间
        "keyframe": {
            "enabled": False,
            "period": 2.0,         # A→B→A 一个循环的秒数
            "ease": "ease_in_out", # linear / ease_in_out / ease_out
            "amp": 1.0,            # 幅度 0~2（1 = 完整 A→B）
            "a": None,             # [dx, dy, sx, sy]（画布像素与倍率）
            "b": None,
        },
        # 音频响应：RMS 包络驱动动画参数（音量越大，倍率越高）
        "audio_pulse": {
            "enabled": False,
            "target": "bounce_amp",  # bounce_amp=弹跳幅度 / spin_rate=旋转速度 / scale=整体缩放
            "gain": 1.0,           # 增益 0~3
            "smooth_ms": 150,      # 平滑窗 50~500ms
        },
        # 红温：识别「长乐句」，在乐句结尾前 lead 秒开始升温，到结尾最红，然后 Q 弹回弹
        "heat": {
            "enabled": False,
            "min_duration": 6.0,   # 连续发声合并后 ≥ 该秒数才算"长乐句"
            "gap": 0.5,            # 间断不超过该秒数仍算同一乐句（跨换气）
            "lead": 2.0,           # 结尾前多少秒到达最红
            "hold": 0.2,           # 到达最红后再保持多少秒
            "stretch": 0.25,       # 最大横向拉伸（0.25 = 宽 1.25 倍）
            "color_max": 0.7,      # 红度上限 0~1
            "release": 0.6,        # 回弹时长（秒）
            "overshoot": 0.35,     # 回弹过冲 0~1（越大摆得越久越 Q）
            # 与其它动画的叠加关系：True=叠加（照常），False=红温期间让位
            "stack_breath": False,
            "stack_bounce": True,
            "stack_spin": True,
            "stack_keyframe": True,
            "stack_pulse": True,
        },
    },

    "mouth": {
        # 合成模式：
        #   overlay = 无嘴立绘 + 嘴巴贴图（需要 anchor_x/y 锚点）
        #   swap    = 整图切换：每个口型是一张与立绘同尺寸的完整立绘，无需锚点
        "mode": "overlay",
        # 口型素材锚点：嘴巴贴图中心在画布上的位置（不做待机动作时的基准位置）
        "anchor_x": 640,
        "anchor_y": 480,
        "scale": 0.9,           # 嘴的整体大小
        "stretch_x": 1.0,       # 横向额外拉伸（1.0 = 不拉伸）
        "stretch_y": 1.0,       # 纵向额外拉伸（调"张嘴幅度"最有用）
        "mirror": False,        # 左右镜像（画的是左脸嘴、贴到右脸时用）
        "rotation": 0,          # 旋转角度（度，顺时针为正，用于歪头的角色）
        "trim": True,           # 加载嘴图时自动裁掉透明留白（不同图的边距不会影响大小）
        "normalize": False,     # 默认关闭：不同嘴型按原尺寸显示，用"逐口型缩放"自己调
        "scales": {},           # 逐口型缩放 {"A": 1.2, "closed": 3.0}（相对全局）
        # 口型名 -> PNG 路径。键名可以自定义，但至少要能覆盖六个基础口型
        "shapes": {
            "A": "assets/mouth/a.png",
            "I": "assets/mouth/i.png",
            "U": "assets/mouth/u.png",
            "E": "assets/mouth/e.png",
            "O": "assets/mouth/o.png",
            "closed": "assets/mouth/closed.png",
        },
        # 别名：把你自己的命名 / 扩展口型映射到标准口型
        "aliases": {
            # "neutral": "closed",
        },
        # 每个口型相对锚点的额外像素偏移 [dx, dy]，可选
        "offsets": {},
    },

    # 可选：眨眼。不需要就把 closed_path 设为 null
    "eyes": {
        "closed_path": None,
        "anchor_x": 640,
        "anchor_y": 360,
        "scale": 1.0,
        "blink_random": True,       # True=随机间隔（每次渲染都不同）；False=固定间隔
        "blink_min_interval": 2.0,  # 两次眨眼之间的最小/最大间隔（秒）
        "blink_max_interval": 4.6,
        "blink_duration": 0.12,     # 单次眨眼持续秒数
    },

    "timing": {
        "consonant_lead": 0.07,     # 声母（b/p/m/f/l/th）在音符开头占用的秒数
        "glide_lead": 0.09,         # 半音滑动（w/y）占用的秒数
        "coda_closure": 0.10,       # 鼻音韵尾（n/ng/ん）结尾闭口秒数
        "gap_threshold": 0.06,      # 相邻音符间隙大于该值才插入闭口，否则保持口型
        "min_segment": 0.025,       # 单个口型片段的最短时长（防止闪烁）
        "default_shape": "closed",  # 无歌词 / 间隙时的默认口型
        "tail_seconds": 0.3,        # 视频结尾留白秒数
        # 同元音口型变体：长音 / 相同元音连读时自动换用同元音的另一张素材
        # （素材命名 character_a2.png / mouth/a2.png，没有第二张则不生效）
        "vowel_variant": {
            "enabled": False,
            "min_duration": 0.8,    # 单段元音持续 ≥ 该秒数才切分
            "switch_at": 0.6,       # 切分位置（0.3~0.9）
        },
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """递归合并：override 中的键覆盖 base，dict 类型继续递归。"""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(config_path: str | Path) -> tuple[dict, Path]:
    """读取配置文件，与默认配置合并，并把素材相对路径解析为绝对路径。

    返回 (合并后的配置 dict, 配置文件所在目录 Path)。
    """
    config_path = Path(config_path).resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"找不到配置文件: {config_path}")

    with open(config_path, "r", encoding="utf-8") as f:
        user_cfg = json.load(f)

    cfg = _deep_merge(DEFAULT_CONFIG, user_cfg)
    base_dir = config_path.parent

    def _resolve(p):
        if p is None:
            return None
        path = Path(p)
        if not path.is_absolute():
            path = base_dir / path
        return str(path)

    cfg["character"]["path"] = _resolve(cfg["character"]["path"])

    mouth = cfg["mouth"]
    mouth["shapes"] = {k: _resolve(v) for k, v in mouth["shapes"].items()}

    eyes = cfg["eyes"]
    if eyes.get("closed_path"):
        eyes["closed_path"] = _resolve(eyes["closed_path"])

    # 校验：默认口型必须有素材
    default_shape = cfg["timing"]["default_shape"]
    available = set(mouth["shapes"].keys())
    if default_shape not in available:
        raise ValueError(
            f"timing.default_shape='{default_shape}'，但 mouth.shapes 中没有该口型。"
            f"当前可用口型: {sorted(available)}"
        )

    return cfg, base_dir


def resolve_shape(shape: str, cfg: dict) -> str:
    """把标准/扩展口型名解析为配置中实际存在素材的口型名。

    顺序：直接存在 -> 用户别名 -> 扩展口型回退 -> 默认口型。
    """
    mouth = cfg["mouth"]
    available = set(mouth["shapes"].keys())
    aliases = mouth.get("aliases", {})

    if shape in available:
        return shape
    if shape in aliases and aliases[shape] in available:
        return aliases[shape]

    # 别名链可能指向另一个标准口型
    fb = EXTENDED_FALLBACK.get(shape)
    if fb and fb in available:
        return fb
    if fb and fb in aliases and aliases[fb] in available:
        return aliases[fb]

    return cfg["timing"]["default_shape"]
