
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
import xml.etree.ElementTree as ET

from pypdf import PdfReader


# ============================================================
# DETRÁS DE LA SANIDAD
# PRODUCTORA DOCUMENTAL - GENERADOR MEJORADO
# ============================================================

MODELO = "gemini-3.5-flash-lite"
API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    + MODELO
    + ":generateContent"
)

ARCHIVO_TEMAS = Path("temas.txt")
ARCHIVO_FUENTES = Path("fuentes.json")
CARPETA_RESULTADOS = Path("resultados")

MINIMO_FUENTES = 2
MAXIMO_FUENTES = 8

MAX_BYTES_DESCARGA = 20 * 1024 * 1024
MAX_PAGINAS_PDF = 40
MAX_CARACTERES_POR_FUENTE = 18000
MAX_CARACTERES_INVESTIGACION = 65000

PALABRAS_MINIMAS_GUION = 650
PALABRAS_MAXIMAS_GUION = 1100

USER_AGENT = (
    "Mozilla/5.0 (compatible; DetrasDeLaSanidad/2.0; "
    "+https://github.com/detrasdelasanidad)"
)


# ============================================================
# UTILIDADES
# ============================================================

def imprimir(titulo):
    print("\n" + "=" * 65)
    print(titulo)
    print("=" * 65)


def limpiar_nombre(texto):
    texto = re.sub(r"[^a-zA-Z0-9áéíóúÁÉÍÓÚñÑ_-]+", "_", texto)
    return texto.strip("_")[:70]


def cargar_json(ruta):
    if not ruta.exists():
        raise FileNotFoundError(f"No existe el archivo {ruta}")

    try:
        with ruta.open("r", encoding="utf-8") as archivo:
            return json.load(archivo)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"El archivo {ruta} contiene un error JSON: {error}"
        )


def cargar_temas():
    if not ARCHIVO_TEMAS.exists():
        raise FileNotFoundError("No se encuentra temas.txt")

    contenido = ARCHIVO_TEMAS.read_text(encoding="utf-8")

    temas = [
        linea.strip()
        for linea in contenido.splitlines()
        if linea.strip() and not linea.strip().startswith("#")
    ]

    if not temas:
        raise RuntimeError("temas.txt no contiene episodios.")

    return temas


def obtener_tema_pendiente():
    temas = cargar_temas()

    CARPETA_RESULTADOS.mkdir(exist_ok=True)

    generados = {
        archivo.stem.replace("guion_", "")
        for archivo in CARPETA_RESULTADOS.glob("guion_*.txt")
    }

    for tema in temas:
        identificador = limpiar_nombre(tema).lower()

        ya_generado = False

        for archivo in CARPETA_RESULTADOS.glob("guion_*.txt"):
            try:
                contenido = archivo.read_text(encoding="utf-8")
                if tema.lower() in contenido.lower()[:1500]:
                    ya_generado = True
                    break
            except OSError:
                continue

        if not ya_generado:
            return tema

    raise RuntimeError(
        "Todos los temas de temas.txt parecen tener ya un guion. "
        "No se generará un episodio duplicado."
    )


# ============================================================
# VALIDACIÓN DE FUENTES
# ============================================================

def dominio_autorizado(url, dominios):
    try:
        host = urllib.parse.urlparse(url).hostname

        if not host:
            return False

        host = host.lower()

        return any(
            host == dominio.lower()
            or host.endswith("." + dominio.lower())
            for dominio in dominios
        )

    except Exception:
        return False


class ParserResultadosBusqueda(HTMLParser):
    """Extrae únicamente los enlaces de resultados del buscador."""

    def __init__(self):
        super().__init__()
        self.resultados = []
        self.actual = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            atributos = dict(attrs)
            clases = atributos.get("class", "")
            if "result__a" in clases.split():
                self.actual = {"url": atributos.get("href", ""), "titulo": []}

    def handle_data(self, data):
        if self.actual is not None:
            texto = data.strip()
            if texto:
                self.actual["titulo"].append(texto)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.actual is not None:
            self.actual["titulo"] = " ".join(self.actual["titulo"]).strip()
            self.resultados.append(self.actual)
            self.actual = None


def palabras_clave(texto):
    palabras = set(re.findall(r"[a-záéíóúüñ]{3,}", texto.casefold()))
    ignorar = {
        "que", "como", "cuando", "donde", "para", "por", "una", "uno",
        "unos", "unas", "del", "las", "los", "con", "sin", "entre",
        "sobre", "realmente", "ocurre", "funciona", "hacer", "hace",
        "hay", "qué", "cual", "cuales", "desde", "hasta", "cada",
        "este", "esta", "estos", "estas", "sistema", "sanitario"
    }
    return palabras - ignorar


def relevancia_documento(tema, texto, titulo=""):
    claves = palabras_clave(tema)
    if not claves:
        return 0
    contenido = palabras_clave((titulo or "") + " " + (texto or "")[:12000])
    return len(claves.intersection(contenido))


def buscar_fuentes_automaticas(tema, configuracion, urls_existentes):
    """
    Busca en dos motores públicos y acepta únicamente enlaces https
    alojados en dominios oficiales autorizados. Cada página se descarga
    y se evalúa después; el título del buscador nunca se toma como prueba.
    """
    dominios = configuracion.get("canales_oficiales", [])
    if not dominios:
        return []

    resultados = []
    vistos = set(urls_existentes)
    grupos = [dominios[i:i + 5] for i in range(0, len(dominios), 5)]

    def registrar(enlace, titulo):
        enlace = urllib.parse.urldefrag(enlace.strip())[0]
        partes = urllib.parse.urlparse(enlace)
        if partes.scheme != "https" or not dominio_autorizado(enlace, dominios):
            return
        if enlace in vistos or not partes.path or len(partes.path.strip("/")) < 2:
            return

        vistos.add(enlace)
        host = (partes.hostname or "").lower()
        organismo = next(
            (d for d in dominios if host == d or host.endswith("." + d)),
            host
        )
        resultados.append({
            "tema": tema,
            "nombre": (titulo or "Documento oficial localizado automáticamente")[:220],
            "organismo": organismo,
            "url": enlace,
            "tipo": "página oficial localizada automáticamente",
            "advertencia": (
                "Localizada automáticamente. Dominio, descarga, legibilidad "
                "y relación temática pendientes de validación."
            ),
            "origen": "busqueda_automatica"
        })

    for grupo in grupos:
        consulta = '"' + tema.replace('"', " ") + '" ' + " ".join(
            "site:" + dominio for dominio in grupo
        )

        # Motor 1: DuckDuckGo HTML.
        try:
            url_ddg = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode(
                {"q": consulta, "kl": "es-es"}
            )
            req = urllib.request.Request(
                url_ddg,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                pagina = resp.read(1500000).decode("utf-8", errors="replace")
            parser = ParserResultadosBusqueda()
            parser.feed(pagina)

            for item in parser.resultados:
                enlace = item.get("url", "")
                partes = urllib.parse.urlparse(enlace)
                parametros = urllib.parse.parse_qs(partes.query)
                if "uddg" in parametros:
                    enlace = parametros["uddg"][0]
                registrar(enlace, item.get("titulo", ""))
        except Exception as error:
            print("DuckDuckGo no disponible para este grupo:", str(error)[:180])

        # Motor 2: Bing RSS, como respaldo independiente.
        if len(resultados) < MINIMO_FUENTES:
            try:
                url_bing = "https://www.bing.com/search?" + urllib.parse.urlencode({
                    "q": consulta,
                    "format": "rss",
                    "setlang": "es"
                })
                req = urllib.request.Request(
                    url_bing,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml"}
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    xml = resp.read(1500000)
                raiz = ET.fromstring(xml)
                for item in raiz.findall(".//item"):
                    enlace = (item.findtext("link") or "").strip()
                    titulo = (item.findtext("title") or "").strip()
                    registrar(enlace, titulo)
            except Exception as error:
                print("Bing RSS no disponible para este grupo:", str(error)[:180])

        if len(resultados) >= MAXIMO_FUENTES * 2:
            break
        time.sleep(0.5)

    print("Resultados oficiales candidatos localizados:", len(resultados))
    return resultados[:MAXIMO_FUENTES]


def buscar_fuentes_con_gemini(tema, configuracion, urls_existentes):
    """
    Segundo respaldo: Gemini propone páginas concretas de organismos
    oficiales. Ninguna propuesta se acepta sin descargarla y verificarla.
    """
    dominios = configuracion.get("canales_oficiales", [])
    prompt = f"""
Necesito localizar documentación REAL y específica para investigar
un documental sobre este tema del sistema sanitario español o catalán:

TEMA: {tema}

Solo puedes proponer páginas o documentos que conozcas con suficiente
certeza que existen en estos dominios oficiales autorizados:
{json.dumps(dominios, ensure_ascii=False)}

Devuelve EXCLUSIVAMENTE un array JSON de hasta 8 objetos con las claves:
nombre, organismo, url, tipo, advertencia.

REGLAS:
- No inventes URLs, títulos de documentos, organismos ni referencias.
- Prioriza Ministerio de Sanidad, CatSalut, Departament de Salut,
  BOE y organismos públicos competentes según el tema.
- Las URLs deben ser páginas concretas relacionadas con el tema,
  no portadas genéricas.
- No incluyas Wikipedia, prensa, blogs ni webs comerciales.
- Si no conoces al menos dos referencias concretas y fiables,
  devuelve únicamente [].
- No incluyas URLs que no estés razonablemente seguro de que existen.
"""
    try:
        respuesta = llamar_gemini(prompt, temperatura=0.0, tokens=4096)
        inicio = respuesta.find("[")
        final = respuesta.rfind("]")
        if inicio < 0 or final <= inicio:
            print("Gemini no devolvió una lista JSON de fuentes.")
            return []
        propuestas = json.loads(respuesta[inicio:final + 1])
        if not isinstance(propuestas, list):
            return []
    except Exception as error:
        print("No se pudo obtener respaldo documental de Gemini:", str(error)[:250])
        return []

    resultados = []
    vistos = set(urls_existentes)

    for fuente in propuestas:
        if not isinstance(fuente, dict):
            continue
        url = str(fuente.get("url", "")).strip()
        partes = urllib.parse.urlparse(url)
        if partes.scheme != "https" or not dominio_autorizado(url, dominios):
            continue
        url = urllib.parse.urldefrag(url)[0]
        if url in vistos:
            continue
        vistos.add(url)
        resultados.append({
            "tema": tema,
            "nombre": str(fuente.get("nombre") or "Documento oficial")[:220],
            "organismo": str(fuente.get("organismo") or (partes.hostname or ""))[:120],
            "url": url,
            "tipo": str(fuente.get("tipo") or "Documento oficial")[:120],
            "advertencia": str(fuente.get("advertencia") or
                "Referencia propuesta automáticamente; contenido pendiente de comprobación.")[:400],
            "origen": "gemini_candidato"
        })

    print("Referencias oficiales propuestas por Gemini:", len(resultados))
    return resultados[:MAXIMO_FUENTES]


def obtener_fuentes_especificas(tema, configuracion):
    dominios = configuracion.get("canales_oficiales", [])
    registradas = configuracion.get("fuentes_iniciales", [])

    resultado = []

    for fuente in registradas:
        if fuente.get("tema", "").strip().casefold() != tema.strip().casefold():
            continue

        url = fuente.get("url", "").strip()

        if not url.startswith("https://"):
            print("Fuente descartada: URL no segura.")
            continue

        if not dominio_autorizado(url, dominios):
            print("Fuente descartada: dominio no autorizado.")
            continue

        if not fuente.get("nombre") or not fuente.get("organismo"):
            print("Fuente descartada: faltan datos identificativos.")
            continue

        resultado.append(fuente)

    unicas = []
    urls_vistas = set()

    for fuente in resultado:
        url = fuente["url"]
        if url not in urls_vistas:
            urls_vistas.add(url)
            unicas.append(fuente)

    if len(unicas) < MINIMO_FUENTES:
        print(
            "Fuentes manuales insuficientes. Se activa la búsqueda "
            "automática en los dominios oficiales autorizados."
        )
        automaticas = buscar_fuentes_automaticas(
            tema, configuracion, urls_vistas
        )
        unicas.extend(automaticas)
        urls_vistas.update(f.get("url") for f in automaticas)

    if len(unicas) < MINIMO_FUENTES:
        print(
            "Los buscadores externos no han encontrado suficientes "
            "resultados. Se activa el respaldo documental de Gemini."
        )
        propuestas = buscar_fuentes_con_gemini(
            tema, configuracion, urls_vistas
        )
        unicas.extend(propuestas)

    return unicas[:MAXIMO_FUENTES]


def guardar_fuentes_verificadas(tema, documentos):
    """Guarda en fuentes.json las fuentes automáticas que sí se pudieron leer."""
    configuracion = cargar_json(ARCHIVO_FUENTES)
    registradas = configuracion.setdefault("fuentes_iniciales", [])
    urls = {f.get("url") for f in registradas}

    for documento in documentos:
        url = documento.get("url")
        if not url or url in urls:
            continue
        registradas.append({
            "tema": tema,
            "nombre": documento["nombre"],
            "organismo": documento["organismo"],
            "url": url,
            "tipo": documento["tipo"],
            "advertencia": documento["advertencia"]
        })
        urls.add(url)

    ARCHIVO_FUENTES.write_text(
        json.dumps(configuracion, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )


# ============================================================
# EXTRACCIÓN DE PÁGINAS WEB
# ============================================================

class LectorHTML(HTMLParser):

    def __init__(self):
        super().__init__()
        self.textos = []
        self.ignorar = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in (
            "script",
            "style",
            "noscript",
            "svg",
            "nav",
            "footer"
        ):
            self.ignorar += 1

    def handle_endtag(self, tag):
        if tag.lower() in (
            "script",
            "style",
            "noscript",
            "svg",
            "nav",
            "footer"
        ):
            self.ignorar = max(0, self.ignorar - 1)

    def handle_data(self, data):
        if self.ignorar == 0:
            texto = data.strip()

            if texto:
                self.textos.append(texto)

    def obtener_texto(self):
        return "\n".join(self.textos)


def descargar_url(url):
    peticion = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/pdf,*/*"
        }
    )

    with urllib.request.urlopen(peticion, timeout=35) as respuesta:

        url_final = respuesta.geturl()
        contenido = respuesta.read(MAX_BYTES_DESCARGA + 1)
        tipo = respuesta.headers.get("Content-Type", "").lower()

    if len(contenido) > MAX_BYTES_DESCARGA:
        raise RuntimeError("El documento supera el límite de descarga.")

    return contenido, tipo, url_final


def extraer_pdf(datos):
    lector = PdfReader(BytesIO(datos))

    if lector.is_encrypted:
        try:
            lector.decrypt("")
        except Exception:
            raise RuntimeError("El PDF está protegido.")

    textos = []

    total = min(len(lector.pages), MAX_PAGINAS_PDF)

    for numero in range(total):

        pagina = lector.pages[numero]

        try:
            texto = pagina.extract_text(extraction_mode="layout")
        except TypeError:
            texto = pagina.extract_text()
        except Exception:
            texto = pagina.extract_text()

        if texto and texto.strip():
            textos.append(
                f"\n--- PÁGINA {numero + 1} ---\n{texto.strip()}"
            )

    return "\n".join(textos)


def extraer_html(datos):
    texto_html = datos.decode("utf-8", errors="replace")

    lector = LectorHTML()
    lector.feed(texto_html)

    return lector.obtener_texto()


def limpiar_texto(texto):
    texto = texto.replace("\x00", " ")
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)

    return texto.strip()


# ============================================================
# DESCARGA Y ANÁLISIS DOCUMENTAL
# ============================================================

def descargar_fuentes(tema, configuracion):
    fuentes = obtener_fuentes_especificas(tema, configuracion)

    print(f"Fuentes específicas registradas: {len(fuentes)}")

    if len(fuentes) < MINIMO_FUENTES:
        print(
            "La búsqueda no ha encontrado suficientes candidatos oficiales. "
            "Se probará la descarga de los disponibles y se informará si "
            "la investigación sigue siendo insuficiente."
        )

    documentos = []

    for numero, fuente in enumerate(fuentes, start=1):

        print(
            f"\nDescargando fuente {numero}/{len(fuentes)}: "
            f"{fuente['nombre']}"
        )

        try:
            datos, tipo, url_final = descargar_url(fuente["url"])

            dominios = configuracion.get("canales_oficiales", [])

            if not dominio_autorizado(url_final, dominios):
                raise RuntimeError(
                    "La dirección final redirige a un dominio no autorizado."
                )

            es_pdf = (
                "pdf" in tipo
                or fuente["url"].lower().endswith(".pdf")
                or datos[:4] == b"%PDF"
            )

            if es_pdf:
                texto = extraer_pdf(datos)
                formato = "PDF"
            else:
                texto = extraer_html(datos)
                formato = "HTML"

            texto = limpiar_texto(texto)

            if len(texto) < 500:
                raise RuntimeError(
                    "El documento se descargó, pero no se pudo extraer "
                    "suficiente texto legible."
                )

            if fuente.get("origen") in ("busqueda_automatica", "gemini_candidato"):
                coincidencias = relevancia_documento(
                    tema, texto, fuente.get("nombre", "")
                )
                if coincidencias < 2:
                    raise RuntimeError(
                        "El contenido descargado no presenta relación "
                        "suficiente con el tema del episodio."
                    )

            documento = {
                "referencia": f"F{len(documentos) + 1}",
                "nombre": fuente["nombre"],
                "organismo": fuente["organismo"],
                "url": fuente["url"],
                "url_final": url_final,
                "tipo": fuente.get("tipo", formato),
                "advertencia": fuente.get("advertencia", ""),
                "formato": formato,
                "caracteres_extraidos": len(texto),
                "texto": texto[:MAX_CARACTERES_POR_FUENTE]
            }

            documentos.append(documento)

            print(
                f"Fuente descargada correctamente. "
                f"Texto extraído: {len(texto)} caracteres."
            )

        except Exception as error:
            print(f"Fuente no utilizable: {error}")

    if len(documentos) < MINIMO_FUENTES:
        raise RuntimeError(
            f"Solo se han podido leer {len(documentos)} fuentes. "
            f"Se necesitan al menos {MINIMO_FUENTES}. "
            "No se generará un guion con investigación insuficiente."
        )

    # Persistir solo fuentes que han superado descarga y lectura.
    guardar_fuentes_verificadas(tema, documentos)

    return documentos


# ============================================================
# PREPARACIÓN DEL MATERIAL PARA GEMINI
# ============================================================

def preparar_documentos(documentos):
    bloques = []

    for documento in documentos:
        bloques.append(
            f"""
[{documento['referencia']}]
TÍTULO: {documento['nombre']}
ORGANISMO: {documento['organismo']}
TIPO: {documento['tipo']}
FORMATO: {documento['formato']}
URL: {documento['url']}
ADVERTENCIA: {documento['advertencia']}

CONTENIDO EXTRAÍDO:
{documento['texto']}
"""
        )

    contenido = "\n\n".join(bloques)

    return contenido[:MAX_CARACTERES_INVESTIGACION]


# ============================================================
# CONEXIÓN CON GEMINI
# ============================================================

def llamar_gemini(prompt, temperatura=0.2, tokens=8192):
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError(
            "No se encuentra GEMINI_API_KEY. "
            "Comprueba el secreto de GitHub."
        )

    cuerpo = {
        "contents": [
            {
                "parts": [
                    {"text": prompt}
                ]
            }
        ],
        "generationConfig": {
            "temperature": temperatura,
            "maxOutputTokens": tokens
        }
    }

    datos = json.dumps(cuerpo).encode("utf-8")

    url = API_URL + "?key=" + urllib.parse.quote(api_key)

    peticion = urllib.request.Request(
        url,
        data=datos,
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT
        },
        method="POST"
    )

    ultimo_error = None

    for intento in range(3):

        try:
            with urllib.request.urlopen(peticion, timeout=180) as respuesta:
                resultado = json.loads(
                    respuesta.read().decode("utf-8")
                )

            candidatos = resultado.get("candidates", [])

            if not candidatos:
                raise RuntimeError(
                    "Gemini no ha devuelto ningún candidato de respuesta."
                )

            partes = (
                candidatos[0]
                .get("content", {})
                .get("parts", [])
            )

            texto = "\n".join(
                parte.get("text", "")
                for parte in partes
                if parte.get("text")
            ).strip()

            if not texto:
                raise RuntimeError(
                    "Gemini ha devuelto una respuesta vacía."
                )

            return texto

        except urllib.error.HTTPError as error:

            detalle = error.read().decode(
                "utf-8",
                errors="replace"
            )

            ultimo_error = (
                f"HTTP {error.code}: {detalle[:2500]}"
            )

            if error.code == 429 or error.code >= 500:
                espera = 15 * (intento + 1)
                print(
                    f"Servicio temporalmente no disponible. "
                    f"Reintentando en {espera} segundos."
                )
                time.sleep(espera)
                continue

            raise RuntimeError(
                f"Error de Gemini: {ultimo_error}"
            )

        except Exception as error:
            ultimo_error = str(error)

            if intento < 2:
                time.sleep(5)
                continue

    raise RuntimeError(
        f"No se pudo completar la petición a Gemini: {ultimo_error}"
    )


# ============================================================
# INVESTIGACIÓN DOCUMENTAL
# ============================================================

def investigar(tema, documentos):
    imprimir("FASE 1: INVESTIGACIÓN DOCUMENTAL")

    material = preparar_documentos(documentos)

    prompt = f"""
Actúa como investigador documental especializado en el sistema
sanitario español y catalán.

TEMA DEL EPISODIO:
{tema}

DOCUMENTOS OFICIALES DESCARGADOS:
{material}

OBJETIVO:
Elabora un dossier documental riguroso que servirá de base para
un documental divulgativo.

REGLAS OBLIGATORIAS:

1. Utiliza exclusivamente la información contenida en los documentos.
2. No inventes cifras, fechas, leyes, protocolos, nombres de sistemas,
   tiempos de espera ni procedimientos.
3. Cada afirmación factual importante debe llevar su referencia
   [F1], [F2], etc.
4. No atribuyas a una fuente información que no aparezca en ella.
5. Diferencia España, Cataluña y otros territorios.
6. Diferencia leyes, recomendaciones, guías y planes estratégicos.
7. Indica el año de cada estadística.
8. Si un documento es antiguo, indícalo expresamente.
9. Si hay contradicciones entre fuentes, descríbelas sin ocultarlas.
10. No presentes una recomendación como obligación legal.
11. No supongas que todos los hospitales utilizan el mismo protocolo.
12. No confundas el triaje hospitalario con el triaje telefónico,
    extrahospitalario o de los CUAP.
13. Si el documento no permite confirmar un dato, escribe
    "No confirmado en las fuentes disponibles".
14. No uses conocimiento general para rellenar lagunas documentales.

ESTRUCTURA:

A. Resumen del tema.
B. Hechos documentados.
C. Datos y estadísticas con fechas.
D. Procedimientos descritos en las fuentes.
E. Sistemas, escalas o clasificaciones mencionados.
F. Normativa y recomendaciones.
G. Información específica de Cataluña.
H. Información aplicable al conjunto de España.
I. Contradicciones o diferencias entre documentos.
J. Aspectos que no se han podido confirmar.
K. Tabla de afirmaciones y referencias que las respaldan.
L. Fuentes consultadas.

IMPORTANTE:
Si las fuentes no contienen información suficiente sobre una parte
del tema, no la completes inventando. Explica la limitación.
"""

    dossier = llamar_gemini(
        prompt,
        temperatura=0.1,
        tokens=8192
    )

    referencias = set(
        re.findall(r"\[F(\d+)\]", dossier)
    )

    referencias_validas = {
        str(i)
        for i in range(1, len(documentos) + 1)
    }

    referencias_invalidas = referencias - referencias_validas

    if referencias_invalidas:
        raise RuntimeError(
            "El dossier contiene referencias inexistentes: "
            + ", ".join(sorted(referencias_invalidas))
        )

    if len(referencias) < MINIMO_FUENTES:
        raise RuntimeError(
            "El dossier no utiliza suficientes fuentes distintas."
        )

    print("Dossier documental generado correctamente.")

    return dossier


# ============================================================
# REDACCIÓN DEL DOCUMENTAL
# ============================================================

def redactar_guion(tema, dossier, documentos):
    imprimir("FASE 2: REDACCIÓN DEL DOCUMENTAL")

    lista_fuentes = "\n".join(
        f"[{d['referencia']}] {d['organismo']}: "
        f"{d['nombre']} - {d['url']}"
        for d in documentos
    )

    prompt = f"""
Actúa como guionista de documentales sanitarios profesionales
para el proyecto español "Detrás de la Sanidad".

TEMA:
{tema}

DOSSIER DOCUMENTAL:
{dossier}

FUENTES AUTORIZADAS:
{lista_fuentes}

OBJETIVO:
Escribe un documental divulgativo de entre 5 y 8 minutos,
aproximadamente entre 700 y 1000 palabras de narración.

ESTILO:
- Profesional, claro, natural y atractivo.
- Español de España.
- Narración fluida, no una lista de datos.
- Explicaciones comprensibles para el público general.
- Rigor documental y terminología sanitaria correcta.
- Sin sensacionalismo.
- Sin afirmaciones grandilocuentes.
- Evita repetir ideas.
- No uses frases artificiales del tipo "en el fascinante mundo de".

ESTRUCTURA:

1. Título atractivo y preciso.
2. Introducción con gancho narrativo.
3. Explicación del funcionamiento real del tema.
4. Desarrollo por apartados lógicos.
5. Ejemplos explicativos, solo si están respaldados o claramente
   identificados como ejemplos hipotéticos.
6. Diferencias entre España y Cataluña cuando corresponda.
7. Retos y limitaciones documentados.
8. Conclusión clara.
9. Fuentes consultadas.

REGLAS DE RIGOR:

- No inventes escenas reales, testimonios ni casos clínicos.
- No inventes tiempos de espera ni porcentajes.
- No inventes nombres de escalas o protocolos.
- No atribuyas un procedimiento a todos los hospitales si las
  fuentes no demuestran que sea universal.
- Cita las afirmaciones importantes con [F1], [F2], etc.
- Utiliza exclusivamente referencias existentes en el dossier.
- Los datos antiguos deben llevar su año en la narración.
- Si dos documentos ofrecen tiempos o clasificaciones diferentes,
  explica a qué sistema pertenece cada uno.
- No mezcles escalas distintas.
- No conviertas recomendaciones técnicas en leyes.
- No añadas información médica que no esté respaldada.
- No inventes una duración de espera universal.

Si las fuentes no permiten explicar una cuestión, dilo claramente
y no rellenes el vacío con suposiciones.

FORMATO:
Escribe un guion completo, listo para locución.
Incluye indicaciones visuales breves entre corchetes cuando ayuden
a la edición, pero no cuentes esas indicaciones como narración.
"""

    guion = llamar_gemini(
        prompt,
        temperatura=0.45,
        tokens=8192
    )

    return guion


# ============================================================
# COMPROBACIONES AUTOMÁTICAS
# ============================================================

def contar_palabras(texto):
    texto_sin_referencias = re.sub(
        r"\[F\d+\]",
        "",
        texto
    )

    texto_sin_indicaciones = re.sub(
        r"\[[^\]]{1,100}\]",
        "",
        texto_sin_referencias
    )

    return len(
        re.findall(r"\b[\wáéíóúüñÁÉÍÓÚÜÑ'-]+\b", texto_sin_indicaciones)
    )


def validar_referencias(texto, documentos):
    referencias = set(
        re.findall(r"\[F(\d+)\]", texto)
    )

    validas = {
        str(i)
        for i in range(1, len(documentos) + 1)
    }

    invalidas = referencias - validas

    if invalidas:
        raise RuntimeError(
            "Se han detectado referencias que no existen: "
            + ", ".join(sorted(invalidas))
        )

    if len(referencias) < MINIMO_FUENTES:
        raise RuntimeError(
            "El guion no cita al menos dos fuentes distintas."
        )

    return referencias


def validar_guion(guion, documentos):
    palabras = contar_palabras(guion)

    print(f"Extensión aproximada: {palabras} palabras.")

    if palabras < PALABRAS_MINIMAS_GUION:
        raise RuntimeError(
            f"El guion es demasiado corto: {palabras} palabras. "
            "Se necesitan al menos "
            f"{PALABRAS_MINIMAS_GUION}."
        )

    if palabras > PALABRAS_MAXIMAS_GUION:
        raise RuntimeError(
            f"El guion es demasiado largo: {palabras} palabras. "
            "Se permiten como máximo "
            f"{PALABRAS_MAXIMAS_GUION}."
        )

    referencias = validar_referencias(guion, documentos)

    print(
        "Referencias utilizadas: "
        + ", ".join(f"[F{x}]" for x in sorted(referencias, key=int))
    )

    return palabras


# ============================================================
# REVISIÓN DOCUMENTAL INDEPENDIENTE
# ============================================================

def revisar_guion(tema, dossier, guion, documentos):
    imprimir("FASE 3: REVISIÓN DE CALIDAD")

    fuentes = "\n".join(
        f"[{d['referencia']}] {d['nombre']} - "
        f"{d['organismo']} - {d['url']}\n"
        f"Advertencia: {d['advertencia']}\n"
        f"Extracto disponible:\n{d['texto'][:6500]}"
        for d in documentos
    )

    prompt = f"""
Actúa como revisor documental externo y extremadamente exigente
de un documental sanitario.

TEMA:
{tema}

DOSSIER:
{dossier}

GUION QUE DEBES REVISAR:
{guion}

DOCUMENTOS ORIGINALES DISPONIBLES:
{fuentes}

TU TRABAJO:

Contrasta el guion con el material documental original.

Comprueba especialmente:

1. Si cada cifra está realmente en las fuentes.
2. Si las fechas son correctas.
3. Si las referencias respaldan las frases a las que acompañan.
4. Si hay afirmaciones sin respaldo.
5. Si se confunden recomendaciones y legislación.
6. Si se generaliza a toda España información de Cataluña.
7. Si se presentan documentos antiguos como actuales.
8. Si se mezclan sistemas de clasificación diferentes.
9. Si se inventan tiempos de espera, protocolos o procedimientos.
10. Si existen contradicciones entre las fuentes.
11. Si hay explicaciones médicas potencialmente engañosas.
12. Si el guion es comprensible y tiene una duración adecuada.

REGLAS:

- No inventes datos para corregir otros datos.
- No añadas referencias inexistentes.
- Si una afirmación no puede verificarse, elimínala o identifícala
  expresamente como no confirmada.
- Conserva las afirmaciones correctas.
- No conviertas recomendaciones en obligaciones.
- No ocultes las limitaciones de las fuentes.
- Si no puedes comprobar una afirmación, no la declares verificada.

DEVUELVE EXACTAMENTE ESTAS SECCIONES:

1. GUION DOCUMENTAL REVISADO
Escribe el guion completo corregido, no un resumen.

2. INFORME DE REVISION
Enumera errores detectados, cambios realizados y limitaciones.

3. DATOS QUE NECESITAN REVISION HUMANA
Señala qué aspectos no pueden certificarse mediante esta revisión.

4. RESULTADO
Indica:
- APTO PARA REVISION HUMANA
o
- NO APTO: NECESITA NUEVA INVESTIGACION

IMPORTANTE:
Tu revisión también es una revisión asistida por IA, no una
verificación independiente ni una certificación médica.
"""

    revision = llamar_gemini(
        prompt,
        temperatura=0.1,
        tokens=8192
    )

    return revision


# ============================================================
# EXTRACCIÓN DEL GUION REVISADO
# ============================================================

def extraer_guion_revisado(revision):
    patron = r"1\.\s*GUION DOCUMENTAL REVISADO"

    coincidencia = re.search(
        patron,
        revision,
        flags=re.IGNORECASE
    )

    if not coincidencia:
        return revision

    inicio = coincidencia.end()

    finales = [
        r"2\.\s*INFORME DE REVISION",
        r"2\.\s*INFORME DE REVISIÓN"
    ]

    posiciones = []

    for patron_final in finales:
        resultado = re.search(
            patron_final,
            revision[inicio:],
            flags=re.IGNORECASE
        )

        if resultado:
            posiciones.append(resultado.start())

    if not posiciones:
        return revision[inicio:].strip()

    final = min(posiciones)

    return revision[inicio:inicio + final].strip()


# ============================================================
# GUARDADO DE RESULTADOS
# ============================================================

def guardar_resultados(
    tema,
    dossier,
    guion,
    revision,
    documentos,
    palabras
):
    CARPETA_RESULTADOS.mkdir(exist_ok=True)

    fecha = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    identificador = limpiar_nombre(tema)

    cabecera = f"""
DETRÁS DE LA SANIDAD
PRODUCTORA DOCUMENTAL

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
DOCUMENTOS DESCARGADOS
=======================================================
"""

    for documento in documentos:
        cabecera += f"""

[{documento['referencia']}] {documento['nombre']}
Organismo: {documento['organismo']}
Tipo: {documento['tipo']}
Formato: {documento['formato']}
URL: {documento['url']}
Advertencia: {documento['advertencia']}
Caracteres extraídos: {documento['caracteres_extraidos']}

"""

    archivo_guion = (
        CARPETA_RESULTADOS
        / f"guion_{fecha}.txt"
    )

    archivo_dossier = (
        CARPETA_RESULTADOS
        / f"dossier_{fecha}.txt"
    )

    archivo_revision = (
        CARPETA_RESULTADOS
        / f"revision_{fecha}.txt"
    )

    archivo_fuentes = (
        CARPETA_RESULTADOS
        / f"fuentes_{fecha}.txt"
    )

    archivo_guion.write_text(
        cabecera,
        encoding="utf-8"
    )

    archivo_dossier.write_text(
        dossier,
        encoding="utf-8"
    )

    archivo_revision.write_text(
        revision,
        encoding="utf-8"
    )

    archivo_fuentes.write_text(
        "\n\n".join(
            f"[{d['referencia']}] {d['nombre']}\n"
            f"Organismo: {d['organismo']}\n"
            f"URL: {d['url']}\n"
            f"Advertencia: {d['advertencia']}"
            for d in documentos
        ),
        encoding="utf-8"
    )

    print("\nArchivos guardados:")
    print(archivo_guion)
    print(archivo_dossier)
    print(archivo_revision)
    print(archivo_fuentes)

    return archivo_guion


# ============================================================
# PROCESO PRINCIPAL
# ============================================================

def main():
    imprimir("DETRÁS DE LA SANIDAD")
    print("PRODUCTORA DOCUMENTAL - VERSIÓN MEJORADA")
    print("Modelo:", MODELO)

    if not ARCHIVO_FUENTES.exists():
        raise FileNotFoundError("No se encuentra fuentes.json")

    configuracion = cargar_json(ARCHIVO_FUENTES)

    tema = obtener_tema_pendiente()

    print("\nTEMA SELECCIONADO:")
    print(tema)

    imprimir("FASE 1: DESCARGA DE DOCUMENTOS")

    documentos = descargar_fuentes(
        tema,
        configuracion
    )

    dossier = investigar(
        tema,
        documentos
    )

    imprimir("FASE 2: REDACCIÓN")

    guion_original = redactar_guion(
        tema,
        dossier,
        documentos
    )

    palabras_originales = validar_guion(
        guion_original,
        documentos
    )

    imprimir("FASE 3: REVISIÓN")

    revision = revisar_guion(
        tema,
        dossier,
        guion_original,
        documentos
    )

    guion_revisado = extraer_guion_revisado(
        revision
    )

    palabras_finales = validar_guion(
        guion_revisado,
        documentos
    )

    imprimir("FASE 4: GUARDADO")

    guardar_resultados(
        tema,
        dossier,
        guion_revisado,
        revision,
        documentos,
        palabras_finales
    )

    imprimir("PROCESO COMPLETADO")

    print("Tema:", tema)
    print("Fuentes descargadas:", len(documentos))
    print("Palabras del guion:", palabras_finales)
    print("Revisión humana: OBLIGATORIA")
    print("Publicación automática: DESACTIVADA")


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        imprimir("ERROR EN LA PRODUCTORA")
        print(type(error).__name__ + ": " + str(error))
        raise
