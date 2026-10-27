"""交互式锚点选取工具：在人物立绘上点击嘴巴（或闭眼叠加位置），
自动算出 config 里需要的 mouth.anchor_x / anchor_y（画布坐标）。

用法::

    .venv\\Scripts\\python.exe tools_pick_anchor.py --config myproject/config.json
    .venv\\Scripts\\python.exe tools_pick_anchor.py --config myproject/config.json --target eyes

说明：
- 窗口中显示立绘，鼠标点击目标位置后，控制台会打印可直接粘贴进 config 的坐标；
- 坐标换算基于 config 中 character.x / character.y（立绘中心在画布上的位置）。
"""

from __future__ import annotations

import argparse
import json
import tkinter as tk
from pathlib import Path

from PIL import Image, ImageTk

MAX_W = 1000
MAX_H = 800


def main() -> None:
    p = argparse.ArgumentParser(description="口型/眼睛锚点交互选取")
    p.add_argument("--config", required=True)
    p.add_argument("--target", choices=["mouth", "eyes"], default="mouth")
    args = p.parse_args()

    cfg_path = Path(args.config).resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    base_dir = cfg_path.parent

    char_rel = cfg["character"]["path"]
    char_path = Path(char_rel)
    if not char_path.is_absolute():
        char_path = base_dir / char_path

    img = Image.open(char_path).convert("RGBA")
    scale = min(MAX_W / img.width, MAX_H / img.height, 1.0)
    show = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)

    char_x = cfg["character"].get("x", img.width / 2)
    char_y = cfg["character"].get("y", img.height / 2)

    root = tk.Tk()
    root.title(f"点击{('嘴巴' if args.target=='mouth' else '闭眼素材中心')}位置（关闭窗口退出）")
    photo = ImageTk.PhotoImage(show)
    label = tk.Label(root, image=photo)
    label.pack()

    info = tk.Label(root, text="点击后此处显示坐标", font=("Consolas", 12))
    info.pack()

    def on_click(event):
        local_x = event.x / scale
        local_y = event.y / scale
        canvas_x = round(local_x - img.width / 2 + char_x)
        canvas_y = round(local_y - img.height / 2 + char_y)
        if args.target == "mouth":
            snippet = f'"anchor_x": {canvas_x}, "anchor_y": {canvas_y}'
        else:
            snippet = f'"anchor_x": {canvas_x}, "anchor_y": {canvas_y}'
        info.config(text=f"画布坐标: anchor_x={canvas_x}, anchor_y={canvas_y}")
        print(f"[结果] 请粘贴到 {'mouth' if args.target=='mouth' else 'eyes'} 配置中：")
        print("   ", snippet)

    label.bind("<Button-1>", on_click)
    root.mainloop()


if __name__ == "__main__":
    main()
