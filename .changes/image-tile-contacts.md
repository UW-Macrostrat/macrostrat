---
legacy-tileserver: minor
---

- Image tiles draw faint contacts at every zoom, from unit edges, and no longer show pale seams between units
- Image tiles are palette PNGs, about a quarter of the size
- An image tile no map covers is a 404 rather than an empty image (compilation mode)
- Water stays clear of contact lines; needs the updated `tile_layers.carto_image_units`, applied after this version is deployed
