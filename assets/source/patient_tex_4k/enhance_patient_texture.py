#!/usr/bin/env python3
"""Upscale and detail the patient's UV atlas to 4K without moving any UV island.
Every change is a per-pixel modulation inside the existing islands; the black background is copied back untouched."""
import numpy as np
from PIL import Image, ImageFilter
import sys, os

SRC, NRM, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
os.makedirs(OUT, exist_ok=True)
S = 4096
rng = np.random.default_rng(1337)
f32 = np.float32

def blur(a, r):
    """gaussian blur of a float array (any range) through PIL 'F' mode"""
    if a.ndim == 3:
        return np.stack([blur(a[..., c], r) for c in range(a.shape[2])], -1)
    a = a.astype(f32)
    if r <= 0: return a
    # three box passes ~ gaussian with sigma r
    w = max(1, int(round(np.sqrt(12 * r * r / 3 + 1))))
    k = w // 2
    for _ in range(3):
        for ax in (0, 1):
            p = np.pad(a, [(k + 1, k) if i == ax else (0, 0) for i in range(2)], mode='edge')
            cs = np.cumsum(p, axis=ax, dtype=np.float64)
            hi = np.take(cs, np.arange(w, w + a.shape[ax]), axis=ax)
            lo = np.take(cs, np.arange(0, a.shape[ax]), axis=ax)
            a = ((hi - lo) / w).astype(f32)
    return a

def up(a, mode=Image.LANCZOS):
    if a.ndim == 3:
        return np.stack([up(a[..., c], mode) for c in range(a.shape[2])], -1)
    return np.asarray(Image.fromarray(a.astype(f32), 'F').resize((S, S), mode), dtype=f32)

def noise(cells, sx=1.0, sy=1.0):
    """smooth value noise: random grid of cells*sx by cells*sy, bicubic-upscaled to S"""
    g = rng.random((max(2, int(cells * sy)), max(2, int(cells * sx)))).astype(f32)
    return np.asarray(Image.fromarray(g, 'F').resize((S, S), Image.BICUBIC), dtype=f32)

def fbm(base, oct=5, sx=1.0, sy=1.0):
    t, a, n = np.zeros((S, S), f32), 1.0, 0.0
    for o in range(oct):
        t += a * noise(base * 2 ** o, sx, sy); n += a; a *= .5
    return t / n

src = Image.open(SRC).convert('RGBA')
s1 = np.asarray(src, dtype=f32) / 255.
rgb1 = s1[..., :3]

# ---------- region masks at source resolution ----------
mx, mn = rgb1.max(-1), rgb1.min(-1)
sat = (mx - mn) / np.maximum(mx, 1e-4)
r, g, b = rgb1[..., 0], rgb1[..., 1], rgb1[..., 2]
bg1 = (mx < 0.055).astype(f32)
gown_core = ((sat < .2) & (mx > .42) & (r - b < .025)).astype(f32)
gown1 = np.clip(blur(gown_core, 5) * 2.2, 0, 1) * (1 - bg1)          # fills the dark dots into the gown area
blood1 = np.clip(((r - g) - .12) * 6, 0, 1) * np.clip((r - .18) * 6, 0, 1) * (1 - bg1)
hair1 = np.clip((.16 - mx) * 12, 0, 1) * (1 - bg1) * (1 - gown1)
skin1 = np.clip(1 - gown1 - hair1 - bg1, 0, 1)

U = lambda m: np.clip(up(m, Image.BILINEAR), 0, 1)
bg, gown, blood, hair, skin = U(bg1), U(gown1), U(blood1), U(hair1), U(skin1)
gown_s = U(blur(gown1, 2))

# ---------- base: lanczos 4x + unsharp mask so the dot print and stains stay crisp ----------
up_img = src.convert('RGB').resize((S, S), Image.LANCZOS).filter(ImageFilter.UnsharpMask(radius=3, percent=110, threshold=1))
c = np.asarray(up_img, dtype=f32) / 255.
lum = c @ np.array([.299, .587, .114], f32)

# ---------- gown: crisp check print, woven threads, wrinkles, faded patches, grime at seams ----------
loc = blur(lum, 5)
dots = lum - loc                                      # dark print dots are strong negatives
c += (np.clip(dots, -.25, .25) * .3)[..., None] * (gown * (1 - U(np.clip(blur(blood1, 1.5) * 3, 0, 1))))[..., None]
yy, xx = np.mgrid[0:S, 0:S].astype(f32)
jit = (noise(512) - .5) * 1.2
weave = .5 + .25 * np.sin((xx + jit) * (2 * np.pi / 3.1)) + .25 * np.sin((yy - jit) * (2 * np.pi / 3.1))
slub = noise(900, 1, .12)                             # thicker irregular threads along one direction
thread = (weave - .5) * .09 + (slub - .5) * .05 + (rng.random((S, S), dtype=f32) - .5) * .035
w1 = fbm(10, 4, 1.0, .35); w2 = fbm(14, 4, .4, 1.0)
wr = (1 - np.abs(2 * w1 - 1)) ** 3 * .9 + (1 - np.abs(2 * w2 - 1)) ** 4 * .6     # ridged folds
wrinkle = (wr - wr.mean()) * .16
fade = (fbm(6, 4) - .5)
dirt = np.clip((fbm(24, 5) - .45) * 2.2, 0, 1) ** 1.5
edge = np.clip((gown_s - U(blur(gown1, 16))) * 3, 0, 1)                # worn, grimy hems
gmul = 1 + thread + wrinkle + fade * .1
c = c * (1 + (gmul - 1) * gown)[..., None]
grime = np.array([.62, .55, .44], f32)
k = (dirt * .32 + edge * .45)[..., None] * gown[..., None]
c = c * (1 - k) + c * grime * k
yel = np.array([1.0, .975, .91], f32)                 # aged, yellowed cotton
c = c * (1 + (yel - 1) * (gown * (.6 + .4 * fade + .2))[..., None])

# ---------- skin: pale, pores, fine creases, blotchy bruised discoloration ----------
hf = blur(rng.random((S, S), dtype=f32), .7)
pores = np.clip((hf - .58) * 9, 0, 1)
grain = (blur(rng.random((S, S), dtype=f32), 1.4) - .5) * .09
cre1 = fbm(60, 3, 1, .25); cre = (1 - np.abs(2 * cre1 - 1)) ** 10
mott = np.clip((fbm(8, 5) - .42) * 2.2, 0, 1)
bruise = np.clip((fbm(5, 4) - .58) * 3.5, 0, 1)
smul = 1 - pores * .13 - cre * .12 + grain
c = c * (1 + (smul - 1) * (skin + hair * .4))[..., None]
sl = (c @ np.array([.299, .587, .114], f32))[..., None]
c = c + (sl - c) * (.16 * skin)[..., None]            # paler, sickly
cold = np.array([.86, .86, 1.0], f32); purple = np.array([.72, .58, .78], f32)
c = c * (1 + (cold - 1) * (mott * .55 * skin)[..., None])
c = c * (1 + (purple - 1) * (bruise * .5 * skin)[..., None])
# blood: deeper, slightly glossier tone kept, but less flat
c = c * (1 + (np.array([.92, .8, .8], f32) - 1) * (blood * .5)[..., None])

# ---------- put the untouched black background back, keep the original alpha ----------
c = np.clip(c, 0, 1)
orig_up = np.asarray(src.convert('RGB').resize((S, S), Image.LANCZOS), dtype=f32) / 255.
c = c * (1 - bg[..., None]) + orig_up * bg[..., None]
alpha = src.getchannel('A').resize((S, S), Image.LANCZOS)
out = Image.fromarray((c * 255 + .5).astype(np.uint8), 'RGB')
rgba = out.copy(); rgba.putalpha(alpha)
rgba.save(os.path.join(OUT, 'patient_basecolor_4k.png'), optimize=True)

# ---------- roughness (grey; glTF reads G) ----------
rough = (np.ones((S, S), f32)
         - gown * (.12 - thread * .4 - wrinkle * .2)
         - skin * (.38 - pores * .18 - cre * .1 - mott * .05)
         - hair * .28
         - blood * .45)
rough = np.clip(rough, .25, 1)
Image.fromarray((rough * 255 + .5).astype(np.uint8), 'L').save(os.path.join(OUT, 'patient_roughness_4k.png'), optimize=True)

# ---------- normal: original normal map upscaled + fabric / pore / crease micro-detail ----------
n0 = np.asarray(Image.open(NRM).convert('RGB').resize((S, S), Image.LANCZOS), dtype=f32) / 255. * 2 - 1
h = gown * (thread * 1.2 + wrinkle * 9 + dots * 1.5) + skin * (-pores * .5 - cre * .8 + grain * .6) + blood * (blur(lum, 2) * .4)
h = blur(h, .6)
dx = np.gradient(h, axis=1) * 9; dy = np.gradient(h, axis=0) * 9
nd = np.stack([-dx, dy, np.ones_like(dx)], -1)
nd /= np.linalg.norm(nd, axis=-1, keepdims=True)
n = np.stack([n0[..., 0] + nd[..., 0], n0[..., 1] + nd[..., 1], n0[..., 2] * nd[..., 2]], -1)   # whiteout blend
n /= np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-5)
n = n * (1 - bg[..., None]) + np.array([0, 0, 1], f32) * bg[..., None]
Image.fromarray(((n * .5 + .5) * 255 + .5).astype(np.uint8), 'RGB').save(os.path.join(OUT, 'patient_normal_4k.png'), optimize=True)

# 2K game copies (mobile GPU memory): JPEG
for nm, img in [('basecolor', out), ('normal', Image.open(os.path.join(OUT, 'patient_normal_4k.png'))),
                ('roughness', Image.open(os.path.join(OUT, 'patient_roughness_4k.png')))]:
    img.resize((2048, 2048), Image.LANCZOS).save(os.path.join(OUT, 'game_%s_2k.jpg' % nm), quality=90, subsampling=0 if nm != 'roughness' else 0)
print('done')
