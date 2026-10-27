import os, sys, importlib

CUR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, CUR)
OLD = os.path.join(CUR, "backups", "2026-10-23_v24_关键帧音频响应UI重排前")

from lipsync.config import load_config
from lipsync.timeline import Timeline
from lipsync.renderer import Assets, compose_frame

tl = Timeline(intervals=[(0, 1, "closed"), (1, 5, "A"), (5, 6, "closed")],
              default_shape="closed")
cfg, _ = load_config(os.path.join("demo", "config.demo.json"))
assets = Assets(cfg)
new_frames = [compose_frame(assets, cfg, tl, i / 30.0, []) for i in range(0, 90, 10)]

# 卸载当前 lipsync，加载备份版
for m in [m for m in sys.modules if m.startswith("lipsync")]:
    del sys.modules[m]
sys.path.insert(0, OLD)
import lipsync.config as oc, lipsync.timeline as ot, lipsync.renderer as orr

cfg_old, _ = oc.load_config(os.path.join("demo", "config.demo.json"))
tl_old = ot.Timeline(intervals=[(0, 1, "closed"), (1, 5, "A"), (5, 6, "closed")],
                     default_shape="closed")
assets_old = orr.Assets(cfg_old)
old_frames = [orr.compose_frame(assets_old, cfg_old, tl_old, i / 30.0, [])
              for i in range(0, 90, 10)]

from PIL import ImageChops
for i, (a, b) in enumerate(zip(new_frames, old_frames)):
    diff = ImageChops.difference(a, b)
    assert diff.getbbox() is None, f"帧 {i} 与旧版不一致"
print("与 v17 备份逐帧完全一致 OK")
