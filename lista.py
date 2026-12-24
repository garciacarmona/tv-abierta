import collections, concurrent.futures as cf, datetime, json, os, re, subprocess, sys, time, unicodedata
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

E = os.environ.get
MIN_ALTO = int(E("MIN_ALTO", "720"))
MI_PAIS = E("MI_PAIS", "AR").upper()
EXCLUIR = [x.strip().lower() for x in E("EXCLUIR_GRUPOS", "VOD").split(",") if x.strip()]
HILOS = int(E("HILOS", "24"))
BASE = E("BASE", "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8")
RESPALDO = Path(E("RESPALDO", "iptv-org/streams"))
SALIDA = Path(E("SALIDA", "lista.m3u"))
GUIAS = E("GUIAS", "AR1,UY1,CL1,BR1,MX1,ES1,IT1,FR1,UK1,US1").split(",")
IP_OK = E("PERMITIR_IP", "") == "1"
UA = "TiviMate/5.1.6 (Android TV)"
PAGINAS = ("youtube.com", "youtu.be", "twitch.tv", "dailymotion.com")   # páginas, no señales directas
# Proxies y retransmisores no oficiales: no se usan aunque funcionen
DUDOSOS = """workers.dev vercel.app tinyurl.com nxplay.com.br cdntvms.com.br bitred.cl satlabscloud.com.br iptvperu.tv
centaurychile.com brasilstream.com.br onnethn.com edgectc.com usastreams.com freem3u.xyz dethich.pw qd.je aynaott.com
iiptvcdn.com daydreamer-json.cc trapemn.tv tucableip.com githubusercontent.com""".split()
TOPE = int(E("CANALES_POR_PAIS", "10"))
RESERVAS = 12          # candidatos extra que se prueban por país
RELLENO_NO = re.compile(r"radio|\d*fm\d*\b|spin 103|qvc|shop|gems|jewel|hobby|ewtn|tbn|kids|quran|gospel|lottery|racing", re.I)
NOTICIAS = re.compile(r"news|notici|\bn1\b|24(?!/)|haber|info\b|новост|nyheter", re.I)

ES = {"Albania":"Albania","Andorra":"Andorra","Argentina":"Argentina","Armenia":"Armenia","Australia":"Australia",
"Austria":"Austria","Azerbaijan":"Azerbaiyán","Belarus":"Bielorrusia","Belgium":"Bélgica","Bosnia and Herzegovina":"Bosnia y Herzegovina",
"Brazil":"Brasil","Bulgaria":"Bulgaria","Business":"Economía y negocios","Canada":"Canadá","Chad":"Chad","Chile":"Chile","China":"China",
"Croatia":"Croacia","Cyprus":"Chipre","Czech Republic":"República Checa","Denmark":"Dinamarca","Documentaries (AR)":"Documentales (árabe)",
"Documentaries (EN)":"Documentales (inglés)","Dominican Republic":"República Dominicana","Egypt":"Egipto","Faroe Islands":"Islas Feroe",
"Finland":"Finlandia","France":"Francia","Germany":"Alemania","Greece":"Grecia","Greenland":"Groenlandia","Hungary":"Hungría",
"Iceland":"Islandia","Iran":"Irán","Iraq":"Irak","Ireland":"Irlanda","Italy":"Italia","Kazakhstan":"Kazajistán","Kenya":"Kenia",
"Korea":"Corea del Sur","Latvia":"Letonia","Lebanon":"Líbano","Lithuania":"Lituania","Luxembourg":"Luxemburgo","Macau":"Macao",
"Mexico":"México","Moldova":"Moldavia","Monaco":"Mónaco","Music (EN)":"Música (inglés)","Netherlands":"Países Bajos",
"News":"Noticias (internacional)","News (AR)":"Noticias (árabe)","News (ES)":"Noticias (español)","North Korea":"Corea del Norte",
"North Macedonia":"Macedonia del Norte","Norway":"Noruega","Peru":"Perú","Poland":"Polonia","Romania":"Rumania","Russia":"Rusia",
"Saudi Arabia":"Arabia Saudita","Slovakia":"Eslovaquia","Slovenia":"Eslovenia","Spain":"España","Sweden":"Suecia","Switzerland":"Suiza",
"Taiwan":"Taiwán","Trinidad":"Trinidad y Tobago","Turkey":"Turquía","Turkmenistan":"Turkmenistán","UK":"Reino Unido","USA":"Estados Unidos",
"Ukraine":"Ucrania","United Arab Emirates":"Emiratos Árabes Unidos","Weather":"Clima","日本 / Japan":"Japón"}


def bajar(url, limite=3_000_000, espera=12):
    r = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(r, timeout=espera) as f:
        return f.read(limite), f.geturl()


def atributo(linea, nombre):
    m = re.search(nombre + r'="([^"]*)"', linea)
    return m[1].strip() if m else ""


def clave(nombre):
    n = re.sub(r"\((?:\d+[pi]|not 24/7)[^)]*\)|\[[^\]]*\]|[ⓈⒼⓎⓉⒹ]", " ", nombre, flags=re.I)
    n = "".join(c for c in unicodedata.normalize("NFKD", n) if not unicodedata.combining(c)).lower()
    n = re.sub(r"\b(hd|fhd|sd)\b", " ", n.replace("+", "plus"))
    return "".join(c for c in n if c.isalnum())


def leer_ranking(ruta):
    """[(grupo, código, [(es_noticia, nombre o @Id)])]"""
    out = []
    for l in Path(ruta).read_text("utf-8").splitlines():
        m = re.match(r"([^#\[]+)\[(..)\]:(.*)", l.strip())
        if m:
            cs = [c.strip() for c in m[3].split(",") if c.strip()]
            out.append((m[1].strip(), m[2], [(c.startswith("*"), c.lstrip("*").strip()) for c in cs]))
    return out


def leer(texto):
    info, opciones = None, False
    for l in texto.splitlines():
        l = l.strip()
        if l.startswith("#EXTINF"):
            info, opciones = l, False
        elif l.startswith("#EXTVLCOPT"):
            opciones = True
        elif l and not l.startswith("#") and info:
            nombre = re.sub(r'^#EXTINF:\S+(?:\s+[\w-]+="[^"]*")*\s*,', "", info)
            yield info, nombre, l, opciones
            info = None


def utilizable(url):
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not url.lower().startswith(("http://", "https://")) or not h:
        return False
    if any(h == p or h.endswith("." + p) for p in PAGINAS + tuple(DUDOSOS)):
        return False
    return IP_OK or not re.fullmatch(r"[\d.]+|.*:.*", h)   # IP pelada = retransmisión no oficial


def variante(texto, url):
    """Mejor calidad de una lista maestra: (alto, url)."""
    mejor, info = None, None
    for l in texto.splitlines():
        l = l.strip()
        if l.startswith("#EXT-X-STREAM-INF"):
            info = l
        elif l and not l.startswith("#") and info:
            r = re.search(r"RESOLUTION=\d+x(\d+)", info)
            b = re.search(r"[:,]BANDWIDTH=(\d+)", info)
            c = (int(r[1]) if r else 0, int(b[1]) if b else 0, urllib.parse.urljoin(url, l))
            mejor = max(mejor, c) if mejor else c
            info = None
    return (mejor[0], mejor[2]) if mejor else None


def segmentos(texto, url):
    out, dur = [], 0.0
    for l in texto.splitlines():
        l = l.strip()
        if l.startswith("#EXTINF:"):
            m = re.match(r"#EXTINF:([\d.]+)", l)
            dur = float(m[1]) if m else 0.0
        elif l and not l.startswith("#"):
            out.append((dur, urllib.parse.urljoin(url, l)))
    return out


def probar(url):
    """Devuelve (motivo, alto). motivo 'ok' = funciona ahora con la calidad pedida."""
    try:
        t0, final = bajar(url, 400_000)
    except urllib.error.HTTPError as e:
        return ("bloqueo" if e.code in (401, 403, 451) else f"http {e.code}"), 0
    except Exception:
        return "sin respuesta", 0
    destino, alto = url, 0
    try:
        t = t0.decode("utf-8", "ignore")
        if "#EXTM3U" in t[:300]:
            destino = final
            v = variante(t, final)
            if v:
                alto, destino = v
                if alto and alto < MIN_ALTO:
                    return "baja calidad", alto
                b, destino = bajar(destino, 3_000_000)
                t = b.decode("utf-8", "ignore")
            seg = segmentos(t, destino)
            if not seg:
                return "sin video", alto
            if "#EXT-X-ENDLIST" in t:
                return "no es en vivo", alto
            # velocidad: el servidor debe entregar más rápido que el tiempo real
            dur, su = seg[-1]
            ini = time.time()
            datos, _ = bajar(su, 25_000_000, 15)
            if len(datos) < 1000:
                return "sin video", alto
            if dur and time.time() - ini > max(dur, 2):
                return "servidor lento", alto
            # señal congelada: la lista tiene que avanzar
            m = re.search(r"#EXT-X-TARGETDURATION:(\d+)", t)
            paso, avanza = min(max(int(m[1]) if m else 6, 2), 12), False
            for _ in range(3):
                time.sleep(paso)
                if segmentos(bajar(destino)[0].decode("utf-8", "ignore"), destino) != seg:
                    avanza = True
                    break
            if not avanza:
                return "congelado", alto
    except urllib.error.HTTPError as e:
        return ("bloqueo" if e.code in (401, 403, 451) else f"http {e.code}"), alto
    except Exception:
        return "corte al reproducir", alto
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-user_agent", UA, "-rw_timeout", "15000000",
            "-select_streams", "v", "-show_entries", "stream=width,height", "-of", "json", destino],
            capture_output=True, text=True, timeout=45)
        altos = [s.get("height") or 0 for s in json.loads(p.stdout or "{}").get("streams", [])]
    except Exception:
        return "no decodifica", alto
    if not altos or not max(altos):
        return "no decodifica", alto
    alto = max(altos)
    return ("ok" if alto >= MIN_ALTO else "baja calidad"), alto


def respaldo():
    por_id, por_nombre, nombres = collections.defaultdict(list), collections.defaultdict(list), {}
    for f in sorted(RESPALDO.glob("*.m3u")):
        pais = f.stem[:2].upper()
        for info, nombre, url, opciones in leer(f.read_text("utf-8", "ignore")):
            if opciones or "geo-blocked" in nombre.lower() and pais != MI_PAIS or not utilizable(url):
                continue
            m = re.search(r"\((\d+)p\)", nombre)
            alto = int(m[1]) if m else 0
            if alto and alto < MIN_ALTO:
                continue
            i = atributo(info, "tvg-id").split("@")[0].lower()
            if i:
                nombres.setdefault(i, re.sub(r"\s*[(\[].*", "", nombre))
                por_id[i].append((alto, url))
            por_nombre[pais, clave(nombre)].append((alto, url))
    return por_id, por_nombre, nombres


def orden(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def main():
    afuera = collections.Counter()
    texto = Path(BASE).read_text("utf-8") if os.path.exists(BASE) else bajar(BASE, 20_000_000, 60)[0].decode("utf-8")
    por_id, por_nombre, nombres = respaldo()
    f = Path("excluir.txt")
    vetados = {clave(x) for x in f.read_text("utf-8").splitlines() if x.strip()} if f.exists() else set()

    # 1. Todos los canales de la lista base, unificando duplicados
    fuente, orden_grupos = collections.defaultdict(dict), []
    for info, nombre, url, _ in leer(texto):
        grupo, pais, ident = atributo(info, "group-title"), atributo(info, "tvg-country").upper(), atributo(info, "tvg-id")
        if any(grupo.lower().startswith(x) for x in EXCLUIR):
            continue
        pais = "GB" if pais == "UK" else pais
        grupo = ES.get(grupo, grupo)
        limpio = re.sub(r"\s*(?:[ⓈⒼⓎⓉⒹ]|\(\d+[pi]\)|\[[^\]]*\])\s*", " ", nombre).strip()
        c = fuente[grupo].setdefault(clave(nombre), dict(nombre=limpio, id=ident, logo=atributo(info, "tvg-logo"),
                                                         pais=pais, local=pais == MI_PAIS, cand=[]))
        if utilizable(url) and (c["local"] or "Ⓖ" not in nombre):
            c["cand"].append(url)
        extra = por_id.get(ident.lower(), []) if ident else []
        extra = extra + por_nombre.get(("UK" if pais == "GB" else pais, clave(nombre)), [])
        c["cand"] += [u for _, u in sorted(extra, reverse=True)]

    # 2. Orden por país: primero el ranking y después el resto como reserva
    ranking = leer_ranking(E("RANKING", "ranking.txt"))
    canales, sin_enlace, puestos = [], collections.defaultdict(list), {}

    def agregar(grupo, c, noticia):
        n = puestos[grupo] = puestos.get(grupo, 0) + 1
        cand = list(dict.fromkeys(c["cand"]))[:5]
        if cand:
            canales.append(dict(c, grupo=grupo, cand=cand, noticia=noticia, puesto=n))
        elif n <= TOPE + 2:
            sin_enlace[grupo].append(c["nombre"])
        return bool(cand)

    for grupo, pais, lista in ranking:
        usados, utiles = set(), 0
        for noticia, ref in lista:
            if ref.startswith("@"):
                i = ref[1:].lower()
                nombre = nombres.get(i, ref[1:].split(".")[0])
                c = dict(nombre=nombre, id=ref[1:], logo="", pais=pais, local=pais == MI_PAIS,
                         cand=[u for _, u in sorted(por_id.get(i, []), reverse=True)])
            else:
                k = clave(ref)
                c = fuente.get(grupo, {}).get(k) or next((g[k] for g in fuente.values() if k in g), None) or \
                    dict(nombre=ref, id="", logo="", pais=pais, local=pais == MI_PAIS,
                         cand=[u for _, u in sorted(por_nombre.get(("UK" if pais == "GB" else pais, k), []), reverse=True)])
            k = clave(c["nombre"])
            if k in usados or k in vetados:
                continue
            usados.add(k)
            utiles += agregar(grupo, c, noticia)
        for k, c in fuente.get(grupo, {}).items():
            if k not in usados and k not in vetados and utiles < TOPE + RESERVAS and not RELLENO_NO.search(c["nombre"]):
                utiles += agregar(grupo, c, bool(NOTICIAS.search(c["nombre"])))
    # países sin ranking propio: noticias primero y luego el orden de la fuente
    TEMAS = ("noticias (", "documentales", "economia", "clima", "musica")
    for grupo, cs in fuente.items():
        if grupo in puestos or orden(grupo).startswith(TEMAS):
            continue
        utiles = 0
        for k, c in sorted(cs.items(), key=lambda x: not NOTICIAS.search(x[1]["nombre"])):
            if k not in vetados and utiles < TOPE + RESERVAS and not RELLENO_NO.search(c["nombre"]):
                utiles += agregar(grupo, c, bool(NOTICIAS.search(c["nombre"])))
    print(f"Canales a probar: {len(canales)} en {len(puestos)} países", flush=True)
    if E("SOLO_CONTAR"):
        por = collections.defaultdict(list)
        for c in canales:
            por[c["grupo"]].append(("*" if c["noticia"] else "") + c["nombre"])
        for g in puestos:
            print(f"{g} ({len(por[g])}): {', '.join(por[g][:12])} || sin enlace: {', '.join(sin_enlace[g])}")
        return

    def elegir(c):
        primero, bloqueado = None, None
        for u in c["cand"]:
            motivo, alto = probar(u)
            if motivo == "ok":
                return c, u, motivo, alto
            primero = primero or motivo
            if motivo == "bloqueo":
                bloqueado = bloqueado or u
        # El control corre fuera del país: un bloqueo geográfico en un canal propio no prueba que esté roto.
        if c["local"] and bloqueado:
            return c, bloqueado, "ok sin verificar", 0
        return c, None, primero, 0

    buenos, pendientes = [], canales
    for vuelta in (1, 2):   # segunda vuelta para fallas pasajeras
        malos = []
        with cf.ThreadPoolExecutor(HILOS) as ex:
            for c, u, motivo, alto in ex.map(elegir, pendientes):
                if u:
                    buenos.append((c, u, motivo, alto))
                else:
                    malos.append((c, motivo))
        print(f"Vuelta {vuelta}: {len(buenos)} buenos, {len(malos)} caídos", flush=True)
        fijos = {"baja calidad", "no es en vivo"}
        if vuelta == 1:
            primeros = {id(c): m for c, m in malos}
        pendientes = [c for c, m in malos if m not in fijos]
        if vuelta == 1:
            for c, m in malos:
                if m in fijos:
                    afuera[m] += 1
            if not pendientes:
                malos = []
                break
    for c, m in malos:
        afuera[m] += 1

    # 3. Los mejores TOPE de cada país; las noticias se muestran primero
    por_grupo, mostrado = collections.defaultdict(list), set()
    for b in sorted(buenos, key=lambda b: b[0]["puesto"]):
        if len(por_grupo[b[0]["grupo"]]) < TOPE:
            por_grupo[b[0]["grupo"]].append(b)
    buenos = [b for g in por_grupo.values() for b in g]

    previos = SALIDA.read_text("utf-8").count("#EXTINF") if SALIDA.exists() else 0
    if not buenos or len(buenos) < previos * 0.5 and not E("FORZAR"):
        sys.exit(f"Sólo {len(buenos)} canales contra {previos} de la versión anterior: no se publica, queda la anterior.")

    propio = ES.get("Argentina") if MI_PAIS == "AR" else next((c["grupo"] for c, *_ in buenos if c["local"]), "")
    buenos.sort(key=lambda b: (b[0]["grupo"] != propio, b[0]["grupo"] != "Noticias internacionales",
                               orden(b[0]["grupo"]), not b[0]["noticia"], b[0]["puesto"]))
    guias = [g for g in re.split(r"[,\s]+", atributo(texto.splitlines()[0], "x-tvg-url"))
             if any(g.endswith(f"_{p.strip()}.xml.gz") for p in GUIAS)]
    lineas = [f'#EXTM3U x-tvg-url="{",".join(guias)}"']
    for c, u, _, _ in buenos:
        lineas += [f'#EXTINF:-1 tvg-id="{c["id"]}" tvg-name="{c["nombre"]}" tvg-logo="{c["logo"]}" '
                   f'tvg-country="{c["pais"]}" group-title="{c["grupo"]}",{c["nombre"]}', u]
    SALIDA.write_text("\n".join(lineas) + "\n", "utf-8")

    ahora = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3)))
    dudosos = [c["nombre"] for c, _, m, _ in buenos if m != "ok"]
    r = [f"# Lista de TV abierta", "", f"Actualizada: {ahora:%d/%m/%Y %H:%M} (Buenos Aires)", "",
         f"**{len(buenos)} canales** en {len(por_grupo)} carpetas (hasta {TOPE} por país). Mínimo: {MIN_ALTO}p.", ""]
    if dudosos:
        r += ["Incluidos sin verificar por bloqueo geográfico: " + ", ".join(dudosos), ""]
    r += ["| País | Canales | Principales que faltan hoy |", "|---|---|---|"]
    fallas = collections.defaultdict(list)
    for c in canales:
        if id(c) in primeros and c["puesto"] <= TOPE and not any(b[0] is c for b in buenos):
            fallas[c["grupo"]].append(f"{c['nombre']} ({primeros[id(c)]})")
    for g in dict.fromkeys(b[0]["grupo"] for b in buenos):
        nombres_g = ", ".join(b[0]["nombre"] for b in buenos if b[0]["grupo"] == g)
        faltan = fallas[g] + [f"{n} (sin enlace directo)" for n in sin_enlace[g]]
        r.append(f"| {g} | {nombres_g} | {', '.join(faltan)} |")
    r += ["", "| Motivo de exclusión | Canales |", "|---|---|"] + [f"| {m} | {n} |" for m, n in afuera.most_common()]
    SALIDA.with_name("README.md").write_text("\n".join(r) + "\n", "utf-8")
    print("\n".join(r))


if __name__ == "__main__":
    main()
