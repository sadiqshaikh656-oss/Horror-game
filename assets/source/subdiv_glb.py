#!/usr/bin/env python3
"""Loop-subdivide every skinned primitive of a glTF binary (GLB), keeping UVs, skin joints and weights.
Positions are smoothed on the welded topology (UV seams do not tear), attributes are interpolated per split vertex,
and smooth normals are recomputed over the welded mesh. Usage: subdiv.py in.glb out.glb level_for_body [level_others]"""
import json, struct, sys
import numpy as np

CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NC = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}

def load(path):
    d = open(path, 'rb').read()
    L = struct.unpack('<I', d[12:16])[0]
    j = json.loads(d[20:20 + L])
    o = 20 + L
    BL = struct.unpack('<I', d[o:o + 4])[0]
    return j, bytearray(d[o + 8:o + 8 + BL])

def read_acc(j, b, i):
    a = j['accessors'][i]; bv = j['bufferViews'][a['bufferView']]
    dt = CT[a['componentType']]; n = NC[a['type']]
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    stride = bv.get('byteStride', 0); isz = np.dtype(dt).itemsize * n
    if stride and stride != isz:
        raw = np.frombuffer(bytes(b[off:off + stride * a['count']]), np.uint8).reshape(a['count'], stride)[:, :isz]
        arr = np.frombuffer(raw.tobytes(), dt).reshape(a['count'], n)
    else:
        arr = np.frombuffer(bytes(b[off:off + isz * a['count']]), dt).reshape(a['count'], n)
    arr = arr.astype(np.float64) if dt == np.float32 else arr.copy()
    if a.get('normalized') and dt != np.float32:
        arr = arr.astype(np.float64) / np.iinfo(dt).max
    return arr

def loop(P, A, F):
    """P: (n,3) positions, A: dict of per-vertex attribute arrays (float), F: (m,3) tris. Returns new P, A, F."""
    n = len(P)
    key = np.round(P / 1e-5).astype(np.int64)
    _, wid, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1); W = len(wid); WP = P[wid]
    WF = inv[F]
    # welded edges -> opposite vertices
    ed = {}
    for t in range(len(F)):
        for k in range(3):
            a, b, c = WF[t, k], WF[t, (k + 1) % 3], WF[t, (k + 2) % 3]
            e = (a, b) if a < b else (b, a)
            ed.setdefault(e, []).append(c)
    nb = [set() for _ in range(W)]; bnd = [[] for _ in range(W)]
    for (a, b), opp in ed.items():
        nb[a].add(b); nb[b].add(a)
        if len(opp) == 1:
            bnd[a].append(b); bnd[b].append(a)
    # new positions of old (welded) vertices
    NWP = np.empty_like(WP)
    for v in range(W):
        if bnd[v]:
            if len(bnd[v]) == 2:
                NWP[v] = .75 * WP[v] + .125 * (WP[bnd[v][0]] + WP[bnd[v][1]])
            else:
                NWP[v] = WP[v]
        else:
            k = len(nb[v])
            if k < 3:
                NWP[v] = WP[v]; continue
            beta = (5 / 8 - (3 / 8 + .25 * np.cos(2 * np.pi / k)) ** 2) / k
            NWP[v] = (1 - k * beta) * WP[v] + beta * WP[list(nb[v])].sum(0)
    # edge points (welded)
    EP = {}
    for (a, b), opp in ed.items():
        if len(opp) == 2:
            EP[(a, b)] = .375 * (WP[a] + WP[b]) + .125 * (WP[opp[0]] + WP[opp[1]])
        else:
            EP[(a, b)] = .5 * (WP[a] + WP[b])
    # build split vertices
    newP = [NWP[inv[i]] for i in range(n)]
    newA = {k: [v[i] for i in range(n)] for k, v in A.items()}
    sv = {}
    def mid(i, j):
        k2 = (i, j) if i < j else (j, i)
        if k2 in sv: return sv[k2]
        a, b = inv[i], inv[j]; e = (a, b) if a < b else (b, a)
        idx = len(newP); newP.append(EP[e])
        for k, v in A.items():
            if k == 'skin':
                newA[k].append(merge_skin(v[i], v[j]))
            else:
                newA[k].append(.5 * (v[i] + v[j]))
        sv[k2] = idx; return idx
    NF = []
    for t in range(len(F)):
        a, b, c = F[t]
        ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
        NF += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
    return np.array(newP), {k: (np.array(v) if k != 'skin' else v) for k, v in newA.items()}, np.array(NF, np.int64)

def merge_skin(s1, s2):
    d = {}
    for jn, w in list(s1) + list(s2):
        if w > 0: d[jn] = d.get(jn, 0) + w * .5
    top = sorted(d.items(), key=lambda q: -q[1])[:4]
    tot = sum(w for _, w in top) or 1
    return [(jn, w / tot) for jn, w in top]

def normals(P, F):
    key = np.round(P / 1e-5).astype(np.int64)
    _, inv = np.unique(key, axis=0, return_inverse=True); inv = inv.reshape(-1)
    fn = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    acc = np.zeros((inv.max() + 1, 3))
    for k in range(3): np.add.at(acc, inv[F[:, k]], fn)
    N = acc[inv]; N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
    return N

def main():
    src, dst = sys.argv[1], sys.argv[2]
    lv_body = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    lv_other = int(sys.argv[4]) if len(sys.argv) > 4 else 1
    j, b = load(src)
    new_chunks = []          # (bytes, target, type, ctype, count, min, max)
    def add_acc(arr, ctype, typ, target=None, minmax=False):
        data = np.ascontiguousarray(arr).astype(CT[ctype]).tobytes()
        new_chunks.append(data)
        bvi = len(j['bufferViews']); j['bufferViews'].append({'buffer': 0, 'byteLength': len(data), '_new': len(new_chunks) - 1})
        if target: j['bufferViews'][bvi]['target'] = target
        acc = {'bufferView': bvi, 'componentType': ctype, 'count': int(len(arr)), 'type': typ}
        if minmax:
            acc['min'] = [float(x) for x in arr.min(0)]; acc['max'] = [float(x) for x in arr.max(0)]
        j['accessors'].append(acc); return len(j['accessors']) - 1
    for m in j['meshes']:
        lv = lv_body if m.get('name', '').lower().startswith('body') else lv_other
        for p in m['primitives']:
            at = p['attributes']
            P = read_acc(j, b, at['POSITION'])
            F = read_acc(j, b, p['indices']).reshape(-1, 3).astype(np.int64)
            A = {}
            if 'TEXCOORD_0' in at: A['uv'] = read_acc(j, b, at['TEXCOORD_0'])
            if 'JOINTS_0' in at:
                J = read_acc(j, b, at['JOINTS_0']).astype(np.int64); Wt = read_acc(j, b, at['WEIGHTS_0']).astype(np.float64)
                A['skin'] = [[(int(J[i, k]), float(Wt[i, k])) for k in range(4)] for i in range(len(P))]
            for _ in range(lv):
                P, A, F = loop(P, A, F)
            N = normals(P, F)
            na = {'POSITION': add_acc(P, 5126, 'VEC3', 34962, True), 'NORMAL': add_acc(N, 5126, 'VEC3', 34962)}
            if 'uv' in A: na['TEXCOORD_0'] = add_acc(A['uv'], 5126, 'VEC2', 34962)
            if 'skin' in A:
                J = np.zeros((len(P), 4), np.uint16); Wt = np.zeros((len(P), 4), np.float32)
                for i, s in enumerate(A['skin']):
                    for k, (jn, w) in enumerate(s): J[i, k] = jn; Wt[i, k] = w
                na['JOINTS_0'] = add_acc(J, 5123, 'VEC4', 34962); na['WEIGHTS_0'] = add_acc(Wt, 5126, 'VEC4', 34962)
            p['attributes'] = na
            p['indices'] = add_acc(F.reshape(-1), 5125, 'SCALAR', 34963)
            print(m.get('name'), 'verts', len(P), 'tris', len(F))
    # RGB textures -> JPEG (alpha / palette images stay PNG)
    import io
    from PIL import Image
    for im in j.get('images', []):
        bv = j['bufferViews'][im['bufferView']]
        raw = bytes(b[bv.get('byteOffset', 0):bv.get('byteOffset', 0) + bv['byteLength']])
        I = Image.open(io.BytesIO(raw))
        if I.mode == 'RGB':
            o2 = io.BytesIO(); I.save(o2, 'JPEG', quality=90); data = o2.getvalue()
            new_chunks.append(data); j['bufferViews'].append({'buffer': 0, 'byteLength': len(data), '_new': len(new_chunks) - 1})
            im['bufferView'] = len(j['bufferViews']) - 1; im['mimeType'] = 'image/jpeg'
    # garbage-collect accessors / bufferViews and repack the binary
    used_acc = set()
    for m in j['meshes']:
        for p in m['primitives']:
            used_acc |= set(p['attributes'].values()); used_acc.add(p['indices'])
    for s in j.get('skins', []):
        if 'inverseBindMatrices' in s: used_acc.add(s['inverseBindMatrices'])
    for a in j.get('animations', []):
        for s in a['samplers']: used_acc |= {s['input'], s['output']}
    amap = {}; acc2 = []
    for i, a in enumerate(j['accessors']):
        if i in used_acc: amap[i] = len(acc2); acc2.append(a)
    used_bv = {a['bufferView'] for a in acc2} | {im['bufferView'] for im in j.get('images', []) if 'bufferView' in im}
    bmap = {}; bv2 = []; out = bytearray()
    for i, bv in enumerate(j['bufferViews']):
        if i not in used_bv: continue
        data = new_chunks[bv['_new']] if '_new' in bv else bytes(b[bv.get('byteOffset', 0):bv.get('byteOffset', 0) + bv['byteLength']])
        while len(out) % 4: out.append(0)
        nb = {k: v for k, v in bv.items() if k != '_new'}; nb['byteOffset'] = len(out); nb['byteLength'] = len(data)
        out += data; bmap[i] = len(bv2); bv2.append(nb)
    for a in acc2: a['bufferView'] = bmap[a['bufferView']]
    for im in j.get('images', []):
        if 'bufferView' in im: im['bufferView'] = bmap[im['bufferView']]
    j['accessors'] = acc2; j['bufferViews'] = bv2
    for m in j['meshes']:
        for p in m['primitives']:
            p['attributes'] = {k: amap[v] for k, v in p['attributes'].items()}; p['indices'] = amap[p['indices']]
    for s in j.get('skins', []):
        if 'inverseBindMatrices' in s: s['inverseBindMatrices'] = amap[s['inverseBindMatrices']]
    for a in j.get('animations', []):
        for s in a['samplers']: s['input'] = amap[s['input']]; s['output'] = amap[s['output']]
    while len(out) % 4: out.append(0)
    j['buffers'] = [{'byteLength': len(out)}]
    js = json.dumps(j, separators=(',', ':')).encode()
    while len(js) % 4: js += b' '
    glb = struct.pack('<III', 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(out)) + struct.pack('<II', len(js), 0x4E4F534A) + js + struct.pack('<II', len(out), 0x004E4942) + bytes(out)
    open(dst, 'wb').write(glb); print('wrote', dst, len(glb))

main()
