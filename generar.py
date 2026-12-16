import os
import re
import json
import time
import urllib.request
import urllib.error
import urllib.parse
from io import BytesIO
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from pypdf import PdfReader


# ============================================================
# DETRAS DE LA SANIDAD - GENERADOR DOCUMENTAL
# Requiere: Python 3.11, pypdf y secreto GEMINI_API_KEY
# ============================================================

MODELO = "gemini-3.5-flash-lite"
API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    + MODELO + ":generateContent"
)

ARCHIVO_TEMAS = Path("temas.txt")
ARCHIVO_FUENTES = Path("fuentes.json")
CARPETA_RESULTADOS = Path("resultados")

MINIMO_FUENTES = 2
MAXIMO_FUENTES = 8
MAX_BYTES_DESCARGA = 20 * 1024 * 1024
MAX_PAGINAS_PDF = 45
MAX_CARACTERES_POR_FUENTE = 18000
MAX_CARACTERES_INVESTIGACION = 65000
PALABRAS_MINIMAS_GUION = 650
PALABRAS_MAXIMAS_GUION = 1100

USER_AGENT = (
    "Mozilla/5.0 (compatible; DetrasDeLaSanidad/3.0; "
    "+https://github.com/detrasdelasanidad)"
)

IGNORAR = {
    "que", "como", "cuando", "donde", "para", "por", "una", "uno",
    "unos", "unas", "del", "las", "los", "con", "sin", "entre",
    "sobre", "realmente", "ocurre", "funciona", "hacer", "hace",
    "hay", "qué", "cual", "cuales", "desde", "hasta", "cada",
    "este", "esta", "estos", "estas", "sistema", "sanitario",
    "españa", "espanol", "español", "cataluña", "catalunya"
}


def imprimir(titulo):
    print("\n" + "=" * 68)
    print(titulo)
    print("=" * 68)


def limpiar_nombre(texto):
    texto = re.sub(r"[^a-zA-Z0-9áéíóúÁÉÍÓÚñÑ_-]+", "_", texto)
    return texto.strip("_")[:80]


def cargar_json(ruta):
    if not ruta.exists():
        raise FileNotFoundError(f"No existe {ruta}")
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{ruta} no contiene JSON válido: {error}")


def cargar_temas():
    if not ARCHIVO_TEMAS.exists():
        raise FileNotFoundError("No se encuentra temas.txt")
    temas = [
        linea.strip()
        for linea in ARCHIVO_TEMAS.read_text(encoding="utf-8").splitlines()
        if linea.strip() and not linea.strip().startswith("#")
    ]
    if not temas:
        raise RuntimeError("temas.txt está vacío.")
    return temas


def obtener_tema_pendiente():
    temas = cargar_temas()
    CARPETA_RESULTADOS.mkdir(exist_ok=True)

    completados = set()
    for archivo in CARPETA_RESULTADOS.glob("guion_*.txt"):
        try:
            texto = archivo.read_text(encoding="utf-8")
            coincidencia = re.search(r"(?m)^TEMA:\s*(.+)$", texto)
            if coincidencia:
                completados.add(coincidencia.group(1).strip().casefold())
        except OSError:
            pass

    for tema in temas:
        if tema.casefold() not in completados:
            return tema

    raise RuntimeError(
        "Los 100 temas (o todos los que haya en temas.txt) ya tienen guion. "
        "No se creará un duplicado."
    )


def dominio_autorizado(url, dominios):
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return any(
            host == d.lower() or host.endswith("." + d.lower())
            for d in dominios
        )
    except Exception:
        return False


def palabras_clave(texto):
    palabras = set(re.findall(r"[a-záéíóúüñ]{3,}", (texto or "").casefold()))
    return palabras - IGNORAR


def relevancia_documento(tema, texto, titulo=""):
    claves = palabras_clave(tema)
    contenido = palabras_clave((titulo or "") + " " + (texto or "")[:16000])
    if not claves:
        return 0
    return len(claves & contenido)


class BuscadorHTML(HTMLParser):
    """Lee los enlaces de resultados HTML de DuckDuckGo."""

    def __init__(self):
        super().__init__()
        self.resultados = []
        self.actual = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        attrs = dict(attrs)
        clases = attrs.get("class", "").split()
        if "result__a" in clases:
            self.actual = {"url": attrs.get("href", ""), "titulo": []}

    def handle_data(self, data):
        if self.actual is not None and data.strip():
            self.actual["titulo"].append(data.strip())

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.actual is not None:
            self.actual["titulo"] = " ".join(self.actual["titulo"])
            self.resultados.append(self.actual)
            self.actual = None


def peticion_web(url, timeout=20, max_bytes=1500000):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/pdf,application/rss+xml,*/*"
        }
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        datos = response.read(max_bytes + 1)
        if len(datos) > max_bytes:
            raise RuntimeError("Respuesta demasiado grande.")
        return datos, response.headers.get("Content-Type", "").lower(), response.geturl()


def buscar_en_duckduckgo(consulta):
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode(
        {"q": consulta, "kl": "es-es"}
    )
    datos, _, _ = peticion_web(url, timeout=18)
    parser = BuscadorHTML()
    parser.feed(datos.decode("utf-8", errors="replace"))
    return parser.resultados


def buscar_en_bing(consulta):
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(
        {"q": consulta, "format": "rss", "setlang": "es"}
    )
    datos, _, _ = peticion_web(url, timeout=18)
    import xml.etree.ElementTree as ET
    raiz = ET.fromstring(datos)
    return [
        {"url": (item.findtext("link") or "").strip(),
         "titulo": (item.findtext("title") or "").strip()}
        for item in raiz.findall(".//item")
    ]


def consultas_busqueda(tema, dominios):
    """
    No combina varios site: con AND. Crea consultas independientes
    por dominio para evitar que el buscador exija que una página esté
    simultáneamente en varios dominios.
    """
    consulta_base = " ".join(sorted(palabras_clave(tema)))
    if not consulta_base:
        consulta_base = tema
    dominios_prioritarios = dominios[:]
    return [f'{consulta_base} site:{dominio}' for dominio in dominios_prioritarios]


def buscar_fuentes_automaticas(tema, configuracion, urls_existentes):
    dominios = configuracion.get("canales_oficiales", [])
    candidatos = []
    vistos = set(urls_existentes)

    if not dominios:
        return []

    consultas = consultas_busqueda(tema, dominios)
    print(f"Se probarán {len(consultas)} búsquedas oficiales específicas.")

    for indice, consulta in enumerate(consultas, start=1):
        if len(candidatos) >= MAXIMO_FUENTES * 2:
            break

        resultados = []
        try:
            resultados = buscar_en_duckduckgo(consulta)
            print(f"Buscador principal {indice}/{len(consultas)}: {len(resultados)} resultados.")
        except Exception as error:
            print("DuckDuckGo no disponible:", str(error)[:160])

        if len(resultados) < 2:
            try:
                resultados += buscar_en_bing(consulta)
            except Exception as error:
                print("Bing no disponible:", str(error)[:160])

        for resultado in resultados:
            enlace = urllib.parse.urldefrag(
                str(resultado.get("url", "")).strip()
            )[0]
            partes = urllib.parse.urlparse(enlace)

            if (
                partes.scheme != "https"
                or not partes.path
                or not dominio_autorizado(enlace, dominios)
                or enlace in vistos
            ):
                continue

            vistos.add(enlace)
            host = partes.hostname or ""
            organismo = next(
                (d for d in dominios if host == d or host.endswith("." + d)),
                host
            )
            candidatos.append({
                "tema": tema,
                "nombre": str(resultado.get("titulo") or "Página oficial localizada")[:220],
                "organismo": organismo,
                "url": enlace,
                "tipo": "Página o documento oficial localizado mediante búsqueda",
                "advertencia": (
                    "Resultado de búsqueda. La existencia, legibilidad y "
                    "relación temática se validan durante la descarga."
                ),
                "origen": "busqueda_automatica"
            })

        time.sleep(0.35)

    print("Candidatos oficiales encontrados:", len(candidatos))
    return candidatos[:MAXIMO_FUENTES]


def llamar_gemini(prompt, temperatura=0.2, tokens=8192):
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Falta el secreto GEMINI_API_KEY en GitHub. No compartas la clave "
            "en el chat ni la escribas en el código."
        )

    cuerpo = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperatura,
            "maxOutputTokens": tokens
        }
    }
    datos = json.dumps(cuerpo).encode("utf-8")
    url = API_URL + "?key=" + urllib.parse.quote(api_key)
    ultimo_error = None

    for intento in range(3):
        req = urllib.request.Request(
            url, data=datos,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as response:
                resultado = json.loads(response.read().decode("utf-8"))
            candidatos = resultado.get("candidates", [])
            if not candidatos:
                raise RuntimeError("Gemini no devolvió candidatos.")
            partes = candidatos[0].get("content", {}).get("parts", [])
            texto = "\n".join(
                p.get("text", "") for p in partes if p.get("text")
            ).strip()
            if not texto:
                raise RuntimeError("Gemini devolvió una respuesta vacía.")
            return texto
        except urllib.error.HTTPError as error:
            detalle = error.read().decode("utf-8", errors="replace")
            ultimo_error = f"HTTP {error.code}: {detalle[:1200]}"
            if error.code == 429 or error.code >= 500:
                espera = 12 * (intento + 1)
                print(f"Gemini temporalmente no disponible. Reintento en {espera}s.")
                time.sleep(espera)
                continue
            raise RuntimeError("Error de Gemini: " + ultimo_error)
        except Exception as error:
            ultimo_error = str(error)
            if intento < 2:
                time.sleep(5)
    raise RuntimeError("No se pudo completar la petición a Gemini: " + str(ultimo_error))


def proponer_consultas_con_gemini(tema, dominios):
    """
    Gemini solo propone frases de búsqueda. No se le permite inventar
    URLs ni referencias: los enlaces siempre proceden del buscador y
    se validan descargando su contenido.
    """
    prompt = f"""
Necesito investigar un documental sanitario sobre: {tema}

Propón entre 4 y 7 consultas de búsqueda breves en español para encontrar
documentos oficiales concretos. Prioriza España y Cataluña.
Dominios permitidos: {", ".join(dominios)}

Devuelve únicamente un array JSON de cadenas de texto.
No devuelvas URLs, títulos de documentos ni nombres de fuentes.
Las consultas deben cubrir sinónimos y términos técnicos relevantes.
"""
    try:
        respuesta = llamar_gemini(prompt, temperatura=0.0, tokens=1200)
        inicio, final = respuesta.find("["), respuesta.rfind("]")
        if inicio < 0 or final <= inicio:
            return []
        datos = json.loads(respuesta[inicio:final + 1])
        return [str(x).strip() for x in datos if str(x).strip()][:7]
    except Exception as error:
        print("No se pudieron ampliar las consultas con Gemini:", str(error)[:180])
        return []


def buscar_fuentes(tema, configuracion, urls_existentes):
    dominios = configuracion.get("canales_oficiales", [])
    candidatas = buscar_fuentes_automaticas(tema, configuracion, urls_existentes)

    if len(candidatas) < MINIMO_FUENTES:
        consultas_extra = proponer_consultas_con_gemini(tema, dominios)
        vistas = set(urls_existentes) | {f["url"] for f in candidatas}

        for consulta in consultas_extra:
            if len(candidatas) >= MAXIMO_FUENTES:
                break
            for dominio in dominios:
                try:
                    resultados = buscar_en_duckduckgo(
                        f'{consulta} site:{dominio}'
                    )
                except Exception:
                    continue

                for resultado in resultados:
                    enlace = urllib.parse.urldefrag(
                        str(resultado.get("url", "")).strip()
                    )[0]
                    if (
                        enlace in vistas
                        or urllib.parse.urlparse(enlace).scheme != "https"
                        or not dominio_autorizado(enlace, dominios)
                    ):
                        continue
                    vistas.add(enlace)
                    host = urllib.parse.urlparse(enlace).hostname or ""
                    organismo = next(
                        (d for d in dominios if host == d or host.endswith("." + d)),
                        host
                    )
                    candidatas.append({
                        "tema": tema,
                        "nombre": str(resultado.get("titulo") or "Página oficial localizada")[:220],
                        "organismo": organismo,
                        "url": enlace,
                        "tipo": "Página o documento oficial localizado mediante búsqueda",
                        "advertencia": "Resultado localizado; contenido pendiente de validación.",
                        "origen": "busqueda_automatica"
                    })
                    if len(candidatas) >= MAXIMO_FUENTES:
                        break
                if len(candidatas) >= MAXIMO_FUENTES:
                    break

    return candidatas[:MAXIMO_FUENTES]


def obtener_fuentes_especificas(tema, configuracion):
    dominios = configuracion.get("canales_oficiales", [])
    registradas = configuracion.get("fuentes_iniciales", [])
    resultado = []

    for fuente in registradas:
        if str(fuente.get("tema", "")).strip().casefold() != tema.casefold():
            continue
        url = str(fuente.get("url", "")).strip()
        if (
            urllib.parse.urlparse(url).scheme == "https"
            and dominio_autorizado(url, dominios)
            and fuente.get("nombre")
            and fuente.get("organismo")
        ):
            resultado.append(dict(fuente))

    urls = {f["url"] for f in resultado}
    if len(resultado) < MINIMO_FUENTES:
        print("Fuentes específicas insuficientes; se inicia búsqueda automática.")
        resultado.extend(buscar_fuentes(tema, configuracion, urls))

    unicas, vistas = [], set()
    for fuente in resultado:
        if fuente["url"] not in vistas:
            unicas.append(fuente)
            vistas.add(fuente["url"])
    return unicas[:MAXIMO_FUENTES]


class LectorHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.textos = []
        self.profundidad_ignorada = 0
        self.etiquetas_ignoradas = {"script", "style", "noscript", "svg", "nav", "footer"}

    def handle_starttag(self, tag, attrs):
        if tag.lower() in self.etiquetas_ignoradas:
            self.profundidad_ignorada += 1

    def handle_endtag(self, tag):
        if tag.lower() in self.etiquetas_ignoradas:
            self.profundidad_ignorada = max(0, self.profundidad_ignorada - 1)

    def handle_data(self, data):
        if not self.profundidad_ignorada and data.strip():
            self.textos.append(data.strip())

    def obtener_texto(self):
        return "\n".join(self.textos)


def descargar_documento(url):
    datos, tipo, url_final = peticion_web(
        url, timeout=35, max_bytes=MAX_BYTES_DESCARGA
    )
    return datos, tipo, url_final


def extraer_texto(datos, tipo, url):
    es_pdf = (
        "pdf" in tipo
        or url.lower().endswith(".pdf")
        or datos[:4] == b"%PDF"
    )
    if es_pdf:
        lector = PdfReader(BytesIO(datos))
        if lector.is_encrypted:
            try:
                lector.decrypt("")
            except Exception:
                raise RuntimeError("PDF protegido por contraseña.")
        bloques = []
        for i, pagina in enumerate(lector.pages[:MAX_PAGINAS_PDF]):
            try:
                texto = pagina.extract_text()
            except Exception:
                texto = ""
            if texto and texto.strip():
                bloques.append(f"\n[PÁGINA {i + 1}]\n{texto.strip()}")
        texto = "\n".join(bloques)
        formato = "PDF"
    else:
        parser = LectorHTML()
        parser.feed(datos.decode("utf-8", errors="replace"))
        texto = parser.obtener_texto()
        formato = "HTML"

    texto = texto.replace("\x00", " ")
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto).strip()
    return texto, formato


def guardar_fuentes_verificadas(tema, documentos):
    configuracion = cargar_json(ARCHIVO_FUENTES)
    registradas = configuracion.setdefault("fuentes_iniciales", [])
    urls = {f.get("url") for f in registradas}

    for doc in documentos:
        if doc["url"] in urls:
            continue
        registradas.append({
            "tema": tema,
            "nombre": doc["nombre"],
            "organismo": doc["organismo"],
            "url": doc["url"],
            "tipo": doc["tipo"],
            "advertencia": doc["advertencia"]
        })
        urls.add(doc["url"])

    ARCHIVO_FUENTES.write_text(
        json.dumps(configuracion, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )


def descargar_fuentes(tema, configuracion):
    fuentes = obtener_fuentes_especificas(tema, configuracion)
    print(f"Candidatos para este episodio: {len(fuentes)}")
    documentos = []

    for numero, fuente in enumerate(fuentes, 1):
        print(f"\nValidando fuente {numero}/{len(fuentes)}: {fuente['nombre']}")
        try:
            datos, tipo, url_final = descargar_documento(fuente["url"])
            dominios = configuracion.get("canales_oficiales", [])
            if not dominio_autorizado(url_final, dominios):
                raise RuntimeError("La redirección termina fuera de los dominios oficiales.")

            texto, formato = extraer_texto(datos, tipo, url_final)
            if len(texto) < 500:
                raise RuntimeError("No se han podido extraer 500 caracteres legibles.")

            coincidencias = relevancia_documento(
                tema, texto, fuente.get("nombre", "")
            )
            # Las fuentes ya registradas pueden ser documentos transversales,
            # pero también se comprueba que aporten contenido legible.
            if fuente.get("origen") == "busqueda_automatica" and coincidencias < 1:
                raise RuntimeError("El contenido no coincide suficientemente con el tema.")

            documentos.append({
                "referencia": f"F{len(documentos) + 1}",
                "nombre": fuente["nombre"],
                "organismo": fuente["organismo"],
                "url": fuente["url"],
                "url_final": url_final,
                "tipo": fuente.get("tipo", formato),
                "advertencia": fuente.get("advertencia", ""),
                "formato": formato,
                "caracteres_extraidos": len(texto),
                "coincidencias_tema": coincidencias,
                "texto": texto[:MAX_CARACTERES_POR_FUENTE]
            })
            print(f"OK: {len(texto)} caracteres; coincidencias temáticas: {coincidencias}.")
        except Exception as error:
            print("Fuente descartada:", str(error)[:240])

    if len(documentos) < MINIMO_FUENTES:
        raise RuntimeError(
            f"Solo se han podido validar {len(documentos)} fuentes utilizables. "
            f"Se necesitan al menos {MINIMO_FUENTES}. No se generará un guion "
            "presentando una investigación insuficiente como si fuera rigurosa. "
            "Consulta el registro anterior para ver qué enlaces fallaron."
        )

    guardar_fuentes_verificadas(tema, documentos)
    return documentos


def preparar_documentos(documentos):
    partes = []
    for doc in documentos:
        partes.append(
            f"[{doc['referencia']}]\n"
            f"TÍTULO: {doc['nombre']}\n"
            f"ORGANISMO: {doc['organismo']}\n"
            f"TIPO: {doc['tipo']}\n"
            f"URL: {doc['url']}\n"
            f"ADVERTENCIA: {doc['advertencia']}\n"
            f"CONTENIDO:\n{doc['texto']}\n"
        )
    return "\n\n".join(partes)[:MAX_CARACTERES_INVESTIGACION]


def investigar(tema, documentos):
    imprimir("FASE 1: INVESTIGACIÓN DOCUMENTAL")
    material = preparar_documentos(documentos)
    prompt = f"""
Eres investigador documental especializado en sanidad española y catalana.

TEMA: {tema}

DOCUMENTOS OFICIALES DESCARGADOS Y LEÍDOS:
{material}

Prepara un dossier riguroso para un documental divulgativo.

REGLAS:
- Utiliza exclusivamente los documentos incluidos.
- No inventes cifras, leyes, fechas, protocolos, escalas ni procedimientos.
- Cada afirmación factual importante debe citar [F1], [F2], etc.
- No atribuyas a una fuente datos que no aparecen en su texto.
- Diferencia España, Cataluña y otros territorios.
- Distingue legislación, recomendaciones, guías y planes.
- Indica el año de estadísticas y documentos cuando conste.
- No presentes un documento antiguo como normativa vigente.
- No rellenes lagunas con conocimiento general.
- Si no consta un dato, escribe "No confirmado en las fuentes disponibles".
- Explica las limitaciones y posibles contradicciones.

ESTRUCTURA:
A. Resumen.
B. Hechos documentados.
C. Datos y estadísticas fechados.
D. Procedimientos descritos.
E. Sistemas y clasificaciones.
F. Normativa y recomendaciones.
G. Particularidades de Cataluña.
H. Aspectos comunes o estatales.
I. Contradicciones.
J. Información no confirmada.
K. Tabla de afirmaciones y referencias.
L. Fuentes consultadas.
"""
    dossier = llamar_gemini(prompt, temperatura=0.1, tokens=8192)
    refs = set(re.findall(r"\[F(\d+)\]", dossier))
    validas = {str(i) for i in range(1, len(documentos) + 1)}
    if refs - validas:
        raise RuntimeError("El dossier contiene referencias inexistentes.")
    if len(refs) < MINIMO_FUENTES:
        raise RuntimeError("El dossier no utiliza al menos dos fuentes distintas.")
    return dossier


def redactar_guion(tema, dossier, documentos):
    imprimir("FASE 2: REDACCIÓN")
    lista = "\n".join(
        f"[{d['referencia']}] {d['organismo']}: {d['nombre']} - {d['url']}"
        for d in documentos
    )
    prompt = f"""
Escribe un documental divulgativo profesional para "Detrás de la Sanidad".

TEMA: {tema}

DOSSIER DOCUMENTAL:
{dossier}

FUENTES AUTORIZADAS:
{lista}

Duración objetivo: 5-8 minutos. LONGITUD OBLIGATORIA: entre 750 y 900
palabras narradas. No superes nunca las 1000 palabras.
Español de España. Tono natural, riguroso, claro y atractivo.
Incluye título, introducción con gancho, desarrollo ordenado,
ejemplos hipotéticos claramente identificados si ayudan, diferencias
territoriales relevantes, limitaciones y conclusión.

REGLAS:
- No inventes escenas reales, testimonios, cifras, leyes ni protocolos.
- Cita afirmaciones importantes con [F1], [F2], etc.
- Usa solo información respaldada por el dossier.
- No generalices a todos los hospitales o comunidades si no se demuestra.
- Distingue recomendaciones de obligaciones legales.
- No presentes datos antiguos como actuales.
- No uses tiempos de espera universales sin respaldo.
- Si falta información, dilo.
- Añade indicaciones visuales breves entre corchetes cuando sean útiles.
- Entrega el guion completo listo para locución.
"""
    return llamar_gemini(prompt, temperatura=0.35, tokens=8192)


def contar_palabras(texto):
    texto = re.sub(r"\[F\d+\]", "", texto)
    texto = re.sub(r"\[[^\]]{1,120}\]", "", texto)
    return len(re.findall(r"\b[\wáéíóúüñÁÉÍÓÚÜÑ'-]+\b", texto))


def ajustar_longitud(guion, intentos=3):
    """Si el guion se sale del rango, pide a Gemini que lo reescriba."""
    for intento in range(intentos):
        palabras = contar_palabras(guion)
        print(f"Extensión aproximada: {palabras} palabras.")
        if PALABRAS_MINIMAS_GUION <= palabras <= PALABRAS_MAXIMAS_GUION:
            return guion

        objetivo = (PALABRAS_MINIMAS_GUION + PALABRAS_MAXIMAS_GUION) // 2
        accion = "acortar" if palabras > PALABRAS_MAXIMAS_GUION else "ampliar"
        print(
            f"Fuera de rango. Reescribiendo para {accion} "
            f"(intento {intento + 1}/{intentos})."
        )
        prompt = f"""
Debes {accion} este guion documental hasta unas {objetivo} palabras
(NUNCA menos de {PALABRAS_MINIMAS_GUION} ni más de {PALABRAS_MAXIMAS_GUION}),
sin contar las referencias [F1] ni las indicaciones visuales entre corchetes.

REGLAS:
- Mantén las referencias [F1], [F2]... en las afirmaciones importantes.
- No añadas datos nuevos que no estén ya en el guion.
- Conserva el tono, la estructura y las limitaciones señaladas.
- Devuelve solo el guion completo, sin comentarios.

GUION ACTUAL ({palabras} palabras):
{guion}
"""
        guion = llamar_gemini(prompt, temperatura=0.2, tokens=8192)
    return guion


def validar_guion(guion, documentos):
    palabras = contar_palabras(guion)
    print(f"Extensión aproximada: {palabras} palabras.")
    if not PALABRAS_MINIMAS_GUION <= palabras <= PALABRAS_MAXIMAS_GUION:
        raise RuntimeError(
            f"El guion tiene {palabras} palabras; el rango permitido es "
            f"{PALABRAS_MINIMAS_GUION}-{PALABRAS_MAXIMAS_GUION}."
        )

    refs = set(re.findall(r"\[F(\d+)\]", guion))
    validas = {str(i) for i in range(1, len(documentos) + 1)}
    if refs - validas:
        raise RuntimeError("El guion cita referencias inexistentes.")
    if len(refs) < MINIMO_FUENTES:
        raise RuntimeError("El guion debe citar al menos dos fuentes distintas.")
    return palabras


def revisar_guion(tema, dossier, guion, documentos):
    imprimir("FASE 3: REVISIÓN")
    fuentes = "\n\n".join(
        f"[{d['referencia']}] {d['nombre']} — {d['organismo']} — {d['url']}\n"
        f"Advertencia: {d['advertencia']}\n"
        f"Extracto:\n{d['texto'][:5500]}"
        for d in documentos
    )
    prompt = f"""
Actúa como revisor crítico de un documental sanitario.

TEMA: {tema}
DOSSIER: {dossier}
GUION: {guion}
DOCUMENTOS ORIGINALES:
{fuentes}

Contrasta las afirmaciones con los textos originales. Comprueba cifras,
fechas, citas, normativa, generalizaciones territoriales, vigencia,
protocolos, posibles errores médicos y claridad.

No inventes correcciones ni referencias. Elimina o matiza lo que no
esté respaldado. No llames independiente a esta revisión: también es IA.
El guion revisado debe mantenerse entre 750 y 950 palabras.

Devuelve exactamente:
1. GUION DOCUMENTAL REVISADO
[guion completo corregido]

2. INFORME DE REVISIÓN
[errores, cambios y limitaciones]

3. DATOS QUE NECESITAN REVISIÓN HUMANA
[lista concreta]

4. RESULTADO
APTO PARA REVISIÓN HUMANA o NO APTO: NECESITA NUEVA INVESTIGACIÓN
"""
    return llamar_gemini(prompt, temperatura=0.1, tokens=8192)


def extraer_guion_revisado(revision):
    inicio = re.search(
        r"1\.\s*GUION DOCUMENTAL REVISADO",
        revision,
        flags=re.IGNORECASE
    )
    if not inicio:
        raise RuntimeError("La revisión no contiene el apartado de guion revisado.")
    resto = revision[inicio.end():]
    fin = re.search(
        r"2\.\s*INFORME DE REVISI[ÓO]N",
        resto,
        flags=re.IGNORECASE
    )
    return resto[:fin.start()].strip() if fin else resto.strip()


def guardar_resultados(tema, dossier, guion, revision, documentos, palabras):
    CARPETA_RESULTADOS.mkdir(exist_ok=True)
    fecha = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    cabecera = f"""DETRÁS DE LA SANIDAD
TEMA: {tema}
FECHA UTC: {fecha}
MODELO: {MODELO}
PALABRAS DEL GUION: {palabras}

=======================================================
DOSSIER DE INVESTIGACIÓN
=======================================================

{dossier}

=======================================================
GUION DOCUMENTAL REVISADO
=======================================================

{guion}

=======================================================
INFORME DE REVISIÓN
=======================================================

{revision}

=======================================================
FUENTES DESCARGADAS Y VALIDADAS
=======================================================
"""
    for d in documentos:
        cabecera += (
            f"\n[{d['referencia']}] {d['nombre']}\n"
            f"Organismo: {d['organismo']}\n"
            f"Tipo: {d['tipo']}\nFormato: {d['formato']}\n"
            f"URL: {d['url']}\n"
            f"URL final: {d['url_final']}\n"
            f"Caracteres: {d['caracteres_extraidos']}\n"
            f"Coincidencias temáticas: {d['coincidencias_tema']}\n"
            f"Advertencia: {d['advertencia']}\n"
        )

    (CARPETA_RESULTADOS / f"guion_{fecha}.txt").write_text(cabecera, encoding="utf-8")
    (CARPETA_RESULTADOS / f"dossier_{fecha}.txt").write_text(dossier, encoding="utf-8")
    (CARPETA_RESULTADOS / f"revision_{fecha}.txt").write_text(revision, encoding="utf-8")
    (CARPETA_RESULTADOS / f"fuentes_{fecha}.txt").write_text(
        "\n\n".join(
            f"[{d['referencia']}] {d['nombre']}\n{d['organismo']}\n{d['url']}"
            for d in documentos
        ),
        encoding="utf-8"
    )

    print("Archivos guardados en resultados/:")
    print(f"- guion_{fecha}.txt")
    print(f"- dossier_{fecha}.txt")
    print(f"- revision_{fecha}.txt")
    print(f"- fuentes_{fecha}.txt")


def main():
    imprimir("DETRÁS DE LA SANIDAD - PRODUCTORA DOCUMENTAL")
    print("Modelo:", MODELO)

    configuracion = cargar_json(ARCHIVO_FUENTES)
    temas = cargar_temas()
    print("Temas detectados:", len(temas))

    tema = obtener_tema_pendiente()
    print("Tema seleccionado:", tema)

    imprimir("FASE 1: FUENTES")
    documentos = descargar_fuentes(tema, configuracion)
    print("Fuentes oficiales leídas:", len(documentos))

    dossier = investigar(tema, documentos)

    imprimir("FASE 2: GUION")
    guion_original = redactar_guion(tema, dossier, documentos)
    guion_original = ajustar_longitud(guion_original)
    validar_guion(guion_original, documentos)

    revision = revisar_guion(tema, dossier, guion_original, documentos)
    guion_revisado = extraer_guion_revisado(revision)
    guion_revisado = ajustar_longitud(guion_revisado)
    palabras = validar_guion(guion_revisado, documentos)

    imprimir("FASE 3: GUARDADO")
    guardar_resultados(
        tema, dossier, guion_revisado, revision, documentos, palabras
    )

    imprimir("PROCESO COMPLETADO")
    print("Tema:", tema)
    print("Fuentes verificadas:", len(documentos))
    print("Palabras:", palabras)
    print("Revisión humana antes de publicar: OBLIGATORIA")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        imprimir("ERROR EN LA PRODUCTORA")
        print(type(error).__name__ + ": " + str(error))
        raise
