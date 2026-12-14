---
legacy-tileserver: patch
---

- Image tiles draw only the line types the web map draws (no contacts or map boundaries), with faint grey unit outlines fading in from z10, kept off tile edges; compilation mode needs the updated `tile_layers.carto_image_lines`
