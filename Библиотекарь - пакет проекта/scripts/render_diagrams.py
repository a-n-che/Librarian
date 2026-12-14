#!/usr/bin/env python3
"""Рендер HTML-диаграмм в PNG (Playwright, scale=2) + замер размеров в dims.json."""
import json
import os

from PIL import Image
from playwright.sync_api import sync_playwright

BASE = os.path.dirname(os.path.abspath(__file__))
DIAG = os.path.join(BASE, "diagrams")
ASSETS = os.path.join(BASE, "assets")
os.makedirs(ASSETS, exist_ok=True)

JOBS = [
    ("architecture.html", "architecture.png"),
    ("pipeline.html", "pipeline.png"),
    ("search_flow.html", "search_flow.png"),
]


def main():
    dims = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1000, "height": 900}, device_scale_factor=2)
        for src, dst in JOBS:
            html_path = os.path.join(DIAG, src)
            out_path = os.path.join(ASSETS, dst)
            page.goto(f"file://{html_path}", wait_until="networkidle")
            page.wait_for_timeout(400)
            el = page.locator("#root")
            bbox = el.bounding_box()
            if bbox:
                fit_w = max(1000, int(bbox["width"] + 100))
                fit_h = int(bbox["height"] + 100)
                page.set_viewport_size({"width": fit_w, "height": fit_h})
                page.wait_for_timeout(200)
            el.screenshot(path=out_path)
            with Image.open(out_path) as im:
                w, h = im.size
            dims[dst] = {"w": w, "h": h}
            print(f"OK {dst}: {w}x{h}px, {os.path.getsize(out_path) / 1024:.0f} KB")
        browser.close()

    with open(os.path.join(ASSETS, "dims.json"), "w", encoding="utf-8") as f:
        json.dump(dims, f, ensure_ascii=False, indent=2)
    print("dims.json written")


if __name__ == "__main__":
    main()
