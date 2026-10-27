import copy, os, sys
sys.path.insert(0, os.getcwd())
from PIL import Image, ImageChops
from lipsync.config import load_config
from lipsync.timeline import Timeline
from lipsync.renderer import Assets, plan_frame, compose_frame
from lipsync.gpu_renderer import GpuComposer

tl = Timeline(intervals=[(0, 7.0, "A")], default_shape="closed")
cfg0, _ = load_config("demo/config.demo.json")

c = copy.deepcopy(cfg0)
c["character"]["breath"] = {"enabled": False}
c["character"]["speech_bounce"] = {"enabled": False}
c["character"]["spin"] = {"enabled": True, "period": 3.0}
a = Assets(c)
comp = GpuComposer(c["canvas"]["width"], c["canvas"]["height"])

for t, tag in [(2.5, "half"), (0.73, "thin"), (1.0, "flip_half")]:
    cpu_img = compose_frame(a, c, tl, t, [])
    bg, sprites = plan_frame(a, c, tl, t, [])
    raw = comp.draw(bg, sprites)
    gpu_img = Image.frombytes("RGBA", cpu_img.size, raw).transpose(Image.FLIP_TOP_BOTTOM)
    diff = ImageChops.difference(cpu_img, gpu_img).convert("L")
    # 统计：不同差值档位的像素数
    hist = diff.histogram()
    total = sum(hist)
    gt10 = sum(hist[11:])
    gt60 = sum(hist[61:])
    print(f"{tag} t={t}: >10灰度像素 {gt10/total*100:.3f}%, >60灰度 {gt60/total*100:.4f}%")
    diff.save(f"demo/_diff_{tag}.png")
    cpu_img.save(f"demo/_cpu_{tag}.png")
    gpu_img.save(f"demo/_gpu_{tag}.png")
comp.release()
print("saved demo/_diff_*.png")
