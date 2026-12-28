#!/usr/bin/env python3
"""Genera previews/ y actualiza index.json a partir de Estructuras/ (.bp, .litematic y .nbt).
La categoría es la subcarpeta; si no hay, la que ya tenga index.json.

  pip install nbtlib pillow
  python tools/generar_previews.py --modo render      # una imagen isométrica por estructura
  python tools/generar_previews.py --modo categoria   # un icono compartido por categoría
"""
import argparse, gzip, hashlib, io, json, re, struct, sys, unicodedata
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from urllib.parse import quote

import nbtlib
from PIL import Image, ImageDraw

TAM = 128
# El primer texto contenido en el nombre del bloque gana.
COLORES = [("grass_block", "6a9f45"), ("grass", "5c9438"), ("fern", "4e8533"), ("moss", "5f7f2c"), ("vine", "3f7028"),
    ("azalea", "5e8a35"), ("bush", "4c7a30"), ("andesite", "858789"), ("diorite", "c4c4c4"), ("tuff", "6d6e66"), ("leaves", "4f8a32"), ("water", "3f66d8"), ("lava", "e86a10"),
    ("redstone", "b01810"), ("glowstone", "f0c870"), ("farmland", "6b4423"), ("glass", "b8dbe8"), ("snow", "f2f6f8"), ("ice", "9cc0f5"), ("dark_oak", "4a3019"),
    ("spruce", "6e5030"), ("birch", "c8b77a"), ("jungle", "a87850"), ("acacia", "ad5d32"), ("mangrove", "77342f"),
    ("cherry", "e3b3ad"), ("oak", "a2834e"), ("deepslate", "55555a"), ("blackstone", "302c33"),
    ("sandstone", "d8cc98"), ("sand", "dbd0a0"), ("quartz", "ece6de"), ("nether_brick", "3a1c20"),
    ("brick", "97604c"), ("cobblestone", "808080"), ("stone", "8a8a8a"), ("dirt", "86603f"), ("iron", "d8d8d8"),
    ("gold", "f5d040"), ("diamond", "60e0d8"), ("copper", "c07050"), ("prismarine", "65a596"), ("hay", "c4a016")]
TINTES = {"light_blue": "3aafd9", "light_gray": "8e8e86", "white": "e9ecec", "orange": "f07613",
    "magenta": "bd44b3", "yellow": "f8c627", "lime": "70b919", "pink": "ed8dac", "gray": "3e4447",
    "cyan": "158991", "purple": "792aac", "blue": "35399d", "brown": "724728", "green": "546d1b",
    "red": "a12722", "black": "141519"}

def color(nombre):
    n = nombre.split(":")[-1]
    if re.search(r"wool|concrete|terracotta|stained|carpet|bed", n):
        for k, v in TINTES.items():
            if n.startswith(k):
                return tuple(bytes.fromhex(v))
    for k, v in COLORES:
        if k in n:
            return tuple(bytes.fromhex(v))
    h = hashlib.md5(n.encode()).digest()  # desconocido: tono estable
    return tuple(80 + b % 120 for b in h[:3])

def partes_bp(ruta):
    """Un .bp de Axiom: número mágico y tres bloques con su longitud (cabecera, miniatura, datos)."""
    with open(ruta, "rb") as f:
        if f.read(4) != bytes.fromhex("0ae5bb36"):
            raise ValueError("no es un .bp de Axiom")
        return [f.read(struct.unpack(">i", f.read(4))[0]) for _ in range(3)]

def leer_bp(ruta):
    raiz = nbtlib.File.parse(io.BytesIO(gzip.decompress(partes_bp(ruta)[2])))
    bloques = {}
    for sec in raiz["BlockRegion"]:
        estados = sec["BlockStates"]
        nombres = [str(p if isinstance(p, str) else p.get("Name", p.get("id", p.get("", "air")))) for p in estados["palette"]]
        datos = [int(v) & (2**64 - 1) for v in estados.get("data", [])]
        bits = max(4, (len(nombres) - 1).bit_length())
        por = 64 // bits
        for i in range(4096):
            v = (datos[i // por] >> (i % por * bits)) & ((1 << bits) - 1) if datos else 0
            bloques[(int(sec["X"])*16 + (i & 15), int(sec["Y"])*16 + (i >> 8), int(sec["Z"])*16 + ((i >> 4) & 15))] = nombres[v]
    return bloques

def leer_litematic(ruta):
    bloques = {}
    for r in nbtlib.load(ruta)["Regions"].values():
        t = [int(r["Size"][k]) for k in "xyz"]
        o = [int(r["Position"][k]) for k in "xyz"]
        for i in range(3):
            if t[i] < 0:
                o[i] += t[i] + 1
                t[i] = -t[i]
        if t[0] * t[1] * t[2] > 8_000_000:
            raise ValueError("región demasiado grande")
        nombres = [str(p["Name"]) for p in r["BlockStatePalette"]]
        datos = [int(v) & (2**64 - 1) for v in r["BlockStates"]]
        bits = max(2, (len(nombres) - 1).bit_length())
        for i in range(t[0] * t[1] * t[2]):
            a, d = divmod(i * bits, 64)
            v = datos[a] >> d
            if d + bits > 64:
                v |= datos[a + 1] << (64 - d)
            bloques[(o[0] + i % t[0], o[1] + i // (t[0]*t[2]), o[2] + i // t[0] % t[2])] = nombres[v & ((1 << bits) - 1)]
    return bloques

def leer_nbt(ruta):
    raiz = nbtlib.load(ruta)
    paleta = raiz["palette"] if "palette" in raiz else raiz["palettes"][0]
    nombres = [str(p["Name"]) for p in paleta]
    bloques = {}
    for b in raiz["blocks"]:
        bloques[tuple(int(v) for v in b["pos"])] = nombres[int(b["state"])]
    return bloques

def leer(ruta):
    lector = {".bp": leer_bp, ".litematic": leer_litematic, ".nbt": leer_nbt}[ruta.suffix.lower()]
    vacios = ("air", "cave_air", "void_air", "structure_void")
    bloques = {p: n for p, n in lector(ruta).items() if n.split(":")[-1] not in vacios}
    if not bloques:
        raise ValueError("sin bloques")
    return bloques

def render(bloques):
    # los totalmente tapados por delante no se ven
    vis = [(p, n) for p, n in bloques.items()
           if not all(q in bloques for q in ((p[0]+1, p[1], p[2]), (p[0], p[1]+1, p[2]), (p[0], p[1], p[2]+1)))]
    iso = lambda x, y, z: ((x - z), (x + z) * 0.5 - y)
    pts = [iso(p[0]+i, p[1]+j, p[2]+k) for p, _ in vis for i in (0, 1) for j in (0, 1) for k in (0, 1)]
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    lado = TAM * 3  # se dibuja grande y se reduce: bordes suaves
    s = (lado - 12) / max(x1 - x0, y1 - y0)
    ox, oy = (lado - (x1 + x0) * s) / 2, (lado - (y1 + y0) * s) / 2
    img = Image.new("RGBA", (lado, lado))
    d = ImageDraw.Draw(img)
    for (x, y, z), n in sorted(vis, key=lambda v: (sum(v[0]), v[0][1])):
        c = color(n)
        def cara(esquinas, luz):
            d.polygon([(ox + u*s, oy + v*s) for u, v in (iso(x+i, y+j, z+k) for i, j, k in esquinas)],
                      fill=tuple(int(v * luz) for v in c))
        cara(((0,1,0), (1,1,0), (1,1,1), (0,1,1)), 1.0)
        cara(((0,0,1), (1,0,1), (1,1,1), (0,1,1)), 0.75)
        cara(((1,0,0), (1,0,1), (1,1,1), (1,1,0)), 0.58)
    return img.resize((TAM, TAM), Image.LANCZOS)

def slug(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_") or "x"

def icono(categoria, destino):
    if destino.exists():  # puedes reemplazarlo por tu propio dibujo de 128x128
        return
    h = hashlib.md5(categoria.encode()).digest()
    img = Image.new("RGBA", (TAM, TAM))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, TAM-5, TAM-5), 20, fill=tuple(50 + b % 130 for b in h[:3]))
    k, b = slug(categoria), "white"
    if "arquitect" in k or "casa" in k:
        d.polygon([(24, 62), (64, 26), (104, 62)], fill=b); d.rectangle((36, 62, 92, 102), fill=b)
    elif "granja" in k:
        for x in (36, 64, 92):
            d.line((x, 104, x, 40), fill=b, width=6); d.ellipse((x-10, 24, x+10, 56), fill=b)
    elif "redstone" in k:
        d.line((28, 100, 64, 64, 100, 64), fill=b, width=10); d.ellipse((78, 42, 122, 86), fill=(220, 30, 20))
    elif "decor" in k:
        d.polygon([(64, 20), (76, 52), (108, 64), (76, 76), (64, 108), (52, 76), (20, 64), (52, 52)], fill=b)
    elif "arbol" in k:
        d.ellipse((30, 20, 98, 80), fill=b); d.rectangle((56, 70, 72, 108), fill=b)
    else:
        d.polygon([(64, 24), (100, 44), (100, 84), (64, 104), (28, 84), (28, 44)], outline=b, width=8)
    img.save(destino)

def dibujar(tarea):
    origen, destino = tarea
    try:
        render(leer(origen)).save(destino, optimize=True)
        return None
    except Exception as e:
        return f"{origen}: {e}"

def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--modo", choices=("render", "categoria"), default="categoria")
    a.add_argument("--carpeta", default="Estructuras")
    a.add_argument("--categoria", default="Otros", help="para archivos nuevos sin subcarpeta")
    a.add_argument("--raiz", type=Path, default=Path(__file__).resolve().parent.parent)
    a.add_argument("--repo", default="AmatsukaCreator/structure_biblioteca_AmatMirror")
    a.add_argument("--rama", default="main")
    a.add_argument("--forzar", action="store_true", help="volver a dibujar todo")
    op = a.parse_args()
    base = f"https://raw.githubusercontent.com/{op.repo}/{op.rama}/"
    url = lambda p: base + quote(p.relative_to(op.raiz).as_posix())
    indice = op.raiz / "index.json"
    viejo = {}
    if indice.exists():
        viejo = {e["downloadUrl"]: e for e in json.loads(indice.read_text("utf-8"))["structures"]}
    previas = op.raiz / "previews"
    (previas / "categorias").mkdir(parents=True, exist_ok=True)
    entradas, tareas, ids = [], [], set()
    # huella de cada archivo ya dibujado: en GitHub las fechas no sirven para saber si cambió
    registro = previas / "huellas.json"
    huellas = json.loads(registro.read_text("utf-8")) if registro.exists() else {}
    nuevas = {}
    origen = op.raiz / op.carpeta
    natural = lambda f: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", f.as_posix())]
    for f in sorted((f for f in origen.rglob("*") if f.suffix.lower() in (".bp", ".litematic", ".nbt")), key=natural):
        partes = f.relative_to(origen).parts
        previo = viejo.get(url(f), {})
        cat = partes[0] if len(partes) > 1 else previo.get("category") or op.categoria
        ident = previo.get("id") or slug(f.stem)
        n = 2
        while ident in ids:
            ident, n = f"{slug(f.stem)}_{n}", n + 1
        ids.add(ident)
        compartido = previas / "categorias" / f"{slug(cat)}.png"
        icono(cat, compartido)
        imagen = compartido
        if op.modo == "render":
            imagen = previas / f"{ident}.png"
            huella = hashlib.sha1(f.read_bytes()).hexdigest()[:12]
            nuevas[ident] = huella
            if op.forzar or not imagen.exists() or huellas.get(ident) != huella:
                imagen.unlink(missing_ok=True)  # si falla, se usa el icono de la categoría
                tareas.append((f, imagen))
        entradas.append(({"id": ident, "name": previo.get("name") or f.stem.replace("_", " ").title(),
                          "category": cat, "downloadUrl": url(f)}, imagen, compartido))
    with ProcessPoolExecutor() as pool:
        for error in pool.map(dibujar, tareas, chunksize=8):
            if error:
                print("AVISO:", error, file=sys.stderr)
    salida = [{"id": e["id"], "name": e["name"], "category": e["category"],
               "preview": url(img) + "?v=" + nuevas[e["id"]] if img != comp and img.exists() else url(comp), "downloadUrl": e["downloadUrl"]}
              for e, img, comp in entradas]
    indice.write_text(json.dumps({"version": 1, "structures": salida}, ensure_ascii=False, indent=1), "utf-8")
    registro.write_text(json.dumps(nuevas, indent=1), "utf-8")
    print(f"{len(salida)} estructuras en index.json ({len(tareas)} imágenes procesadas)")

if __name__ == "__main__":
    main()
