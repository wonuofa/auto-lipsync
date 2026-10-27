import copy, math, os, sys
sys.path.insert(0, os.getcwd())
from lipsync.config import load_config, DEFAULT_CONFIG, _deep_merge
from lipsync.timeline import Timeline
from lipsync.renderer import (Assets, plan_frame, _keyframe_transform,
                              _audio_pulse_factor, _scale_anim_active)

tl = Timeline(intervals=[(0, 1, "closed"), (1, 3, "A"), (3, 4, "closed")],
              default_shape="closed")
cfg0, _ = load_config("demo/config.demo.json")

# ---- 关键帧补间 ----
c = copy.deepcopy(cfg0)
c["character"]["keyframe"] = {
    "enabled": True, "period": 2.0, "ease": "linear", "amp": 1.0,
    "a": [100.0, -50.0, 1.2, 0.9], "b": [0.0, 0.0, 1.0, 1.0],
}
# t=0 → A；t=1.0（半周期）→ B；t=0.5 → 中点
dx0, dy0, sx0, sy0 = _keyframe_transform(c, 0.0)
assert abs(dx0 - 100) < 1e-6 and abs(sx0 - 1.2) < 1e-6
dx1, dy1, sx1, sy1 = _keyframe_transform(c, 1.0)
assert abs(dx1) < 1e-6 and abs(sx1 - 1.0) < 1e-6
dxm, _, sxm, _ = _keyframe_transform(c, 0.5)
assert abs(dxm - 50) < 1e-6 and abs(sxm - 1.1) < 1e-6
# 幅度 50%：半程
c["character"]["keyframe"]["amp"] = 0.5
dxh, _, sxh, _ = _keyframe_transform(c, 0.0)
assert abs(dxh - 50) < 1e-6 and abs(sxh - 1.1) < 1e-6
# ease_out 在 u=0.25 处推进比 linear 快 → 更接近 B（sx 更接近 1.0）
c["character"]["keyframe"]["amp"] = 1.0
c["character"]["keyframe"]["ease"] = "ease_out"
_, _, sx_e, _ = _keyframe_transform(c, 0.25)
c["character"]["keyframe"]["ease"] = "linear"
_, _, sx_l, _ = _keyframe_transform(c, 0.25)
assert 1.0 < sx_e < sx_l
# 只设 A：B=初始姿态
c["character"]["keyframe"]["b"] = None
dx, dy, sx, sy = _keyframe_transform(c, 1.0)
assert abs(dx) < 1e-6 and abs(sx - 1.0) < 1e-6
# 关闭 → 全零
c["character"]["keyframe"]["enabled"] = False
assert _keyframe_transform(c, 0.5) == (0.0, 0.0, 1.0, 1.0)
print("关键帧补间 OK")

# ---- 呼吸让位：关键帧开 → 呼吸压制 ----
c2 = copy.deepcopy(cfg0)
c2["character"]["breath"] = {"enabled": True, "scale": 0.02, "period": 3.2,
                             "ground": False, "min_gap": 0.0}
c2["character"]["speech_bounce"] = {"enabled": False}
c2["character"]["spin"] = {"enabled": False}
c2["character"]["keyframe"] = {"enabled": True, "a": [10, 0, 1.1, 1.0],
                               "b": None, "period": 2.0, "ease": "linear",
                               "amp": 1.0}
c2["character"]["audio_pulse"] = {"enabled": False}
a2 = Assets(c2)
_, sp = plan_frame(a2, c2, tl, 2.5, [])
charw = [s for s in sp if s[0].startswith("swap") or s[0] == "char"][0][4]
base_w = a2.character.width * c2["character"]["scale"] * 1.1 * 1.0  # kf sx=1.1 (t=2.5 → u=0.5→中点 1.05)
# 只断言呼吸没混进来：宽度与"无呼吸的理论值"一致
c2b = copy.deepcopy(c2); c2b["character"]["breath"]["enabled"] = False
a2b = Assets(c2b)
_, sp2 = plan_frame(a2b, c2b, tl, 2.5, [])
charw2 = [s for s in sp2 if s[0].startswith("swap") or s[0] == "char"][0][4]
assert charw == charw2, "关键帧开启时呼吸不应影响宽度"
print("关键帧压制呼吸 OK")

# ---- 音频响应 ----
c3 = copy.deepcopy(cfg0)
c3["character"]["audio_pulse"] = {"enabled": True, "gain": 1.0,
                                  "_env": [0.0, 1.0, 0.5], "_hop": 1.0,
                                  "_mean": 0.5}
assert abs(_audio_pulse_factor(c3, 0.0) - (1.0 + (0.0 - 0.5))) < 1e-9
assert abs(_audio_pulse_factor(c3, 1.0) - (1.0 + 0.5)) < 1e-9
c3["character"]["audio_pulse"]["enabled"] = False
assert _audio_pulse_factor(c3, 1.0) == 1.0
print("音频响应系数 OK")

# ---- 包络计算（ffmpeg 路径，真实 wav）----
from lipsync.audio_env import load_envelope
env, hop = load_envelope("demo/flat_swap/demo_jp.wav", 150)
assert env and hop == 0.01 and max(env) == 1.0
print(f"包络 OK（{len(env)} 跳）")

# ---- 优先级表 ----
assert _scale_anim_active({"keyframe": {"enabled": True}})
assert _scale_anim_active({"audio_pulse": {"enabled": True}})
assert _scale_anim_active({"spin": {"enabled": True}})
assert not _scale_anim_active({})
print("优先级表 OK")

# ---- 旧配置兼容 ----
merged = _deep_merge(DEFAULT_CONFIG, {"character": {"x": 100}})
assert merged["character"]["keyframe"]["enabled"] is False
assert merged["character"]["audio_pulse"]["enabled"] is False
print("旧配置合并 OK")
print("KF_PULSE_ALL_OK")
