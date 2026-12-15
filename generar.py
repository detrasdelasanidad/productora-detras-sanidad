
import os
import re
import json
import time
import html
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlparse, parse_qs, unquote

# ============================================================
# CONFIGURACIÓN
# ============================================================

CARPETA_RESULTADOS = "resultados"
ARCHIVO_TEMAS = "temas.txt"
ARCHIVO_FUENTES = "fuentes.json"

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

MINIMO_FUENTES = 2
MAXIMO_FUENTES = 8
MINIMO_CARACTERES = 500

CABECERAS = {
    "User-Agent": "Mozilla/5.0 (compatible; DetrasDeLaSanidad/1.0)"
}


# ============================================================
# LECTOR DE PÁGINAS WEB
# ============================================================

class LectorHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.textos = []
        self.ocultar = 0

    def handle_starttag(self, tag, attrs):
        if tag.lower() in (
            "script", "style", "nav", "footer",
            "header", "noscript", "svg"
        ):
            self.ocultar += 1

    def handle_endtag(self, tag):
        if tag.lower() in (
            "script", "style", "nav", "footer",
            "header", "noscript", "svg"
        ):
            self.ocultar = max(0, self.ocultar - 1)

    def handle_data(self, data):
        if not self.ocultar:
            texto = data.strip()
            if texto:
                self.textos.append(texto)


# ============================================================
# CARGAR CONFIGURACIÓN
# ============================================================

def cargar_json(ruta):
    with open(ruta, "r", encoding="utf-8") as archivo:
        return json.load(archivo)


def cargar_temas():
    with open(ARCHIVO_TEMAS, "r", encoding="utf-8") as archivo:
        temas = [
            linea.strip()
            for linea in archivo
            if linea.strip()
        ]

    if not temas:
        raise RuntimeError("No hay temas en temas.txt")

    return temas


def dominio_permitido(url, dominios):
    try:
        dominio = urlparse(url).hostname or ""
        dominio = dominio.lower().removeprefix("www.")

        return any(
            dominio == permitido
            or dominio.endswith("." + permitido)
            for permitido in dominios
        )
    except Exception:
        return False


# ============================================================
# DESCARGAR Y LEER FUENTES
# ============================================================

def descargar(url):
    if not url.startswith("https://"):
        return None

    try:
        peticion = urllib.request.Request(
            url,
            headers=CABECERAS
        )

        with urllib.request.urlopen(
            peticion,
            timeout=25
        ) as respuesta:

            url_final = respuesta.geturl()

            if not url_final.startswith("https://"):
                return None

            contenido = respuesta.read(8 * 1024 * 1024)

            return (
                contenido,
                respuesta.headers.get("Content-Type", ""),
                url_final
            )

    except Exception as error:
        print("No se pudo descargar:", url, str(error)[:150])
        return None


def extraer_pdf(contenido):
    try:
        from pypdf import PdfReader
        import io

        lector = PdfReader(io.BytesIO(contenido))

        paginas = []

        for pagina in lector.pages[:40]:
            texto = pagina.extract_text() or ""
            if texto.strip():
                paginas.append(texto)

        return "\n".join(paginas)

    except Exception as error:
        print("Error leyendo PDF:", str(error)[:150])
        return ""


def limpiar_texto(texto):
    texto = html.unescape(texto)
    texto = re.sub(r"\s+", " ", texto)
    return texto.strip()


def leer_fuente(url, dominios):
    if not dominio_permitido(url, dominios):
        print("Dominio no autorizado:", url)
        return None

    resultado = descargar(url)

    if not resultado:
        return None

    contenido, tipo, url_final = resultado

    if not dominio_permitido(url_final, dominios):
        print("Redirección a dominio no autorizado:", url_final)
        return None

    if "pdf" in tipo.lower() or url_final.lower().endswith(".pdf"):
        texto = extraer_pdf(contenido)
    else:
        try:
            contenido_html = contenido.decode(
                "utf-8",
                errors="replace"
            )

            lector = LectorHTML()
            lector.feed(contenido_html)
            texto = " ".join(lector.textos)

        except Exception:
            return None

    texto = limpiar_texto(texto)

    if len(texto) < MINIMO_CARACTERES:
        print("Fuente descartada: contenido insuficiente:", url_final)
        return None

    return {
        "url": url_final,
        "dominio": urlparse(url_final).hostname,
        "texto": texto[:18000]
    }


# ============================================================
# BUSCAR FUENTES OFICIALES
# ============================================================

def buscar_urls(tema, dominios):
    sitios = " OR ".join(
        "site:" + dominio
        for dominio in dominios
    )

    consulta = f"{tema} información oficial sanitaria ({sitios})"

    direccion = (
        "https://html.duckduckgo.com/html/?"
        + urllib.parse.urlencode({"q": consulta})
    )

    peticion = urllib.request.Request(
        direccion,
        headers=CABECERAS
    )

    try:
        with urllib.request.urlopen(
            peticion,
            timeout=25
        ) as respuesta:
            pagina = respuesta.read().decode(
                "utf-8",
                errors="replace"
            )

    except Exception as error:
        print("La búsqueda web no ha funcionado:", str(error)[:150])
        return []

    enlaces = re.findall(
        r'class="result__a"[^>]+href="([^"]+)"',
        pagina
    )

    urls = []

    for enlace in enlaces:
        enlace = html.unescape(enlace)

        if "uddg=" in enlace:
            parametros = parse_qs(urlparse(enlace).query)
            destino = parametros.get("uddg", [""])[0]
        else:
            destino = enlace

        destino = unquote(destino)

        if (
            destino.startswith("https://")
            and dominio_permitido(destino, dominios)
            and destino not in urls
        ):
            urls.append(destino)

    print("Resultados de búsqueda:", len(urls))

    return urls[:10]


# ============================================================
# INVESTIGACIÓN
# ============================================================

def investigar(tema, configuracion):
    dominios = configuracion.get("canales_oficiales", [])
    fuentes_iniciales = configuracion.get(
        "fuentes_iniciales", []
    )

    urls = []

    # Primero: fuentes oficiales guardadas para el tema.
    for fuente in fuentes_iniciales:
        if fuente.get("tema", "").strip().lower() == tema.lower():
            url = fuente.get("url", "")

            if url and url not in urls:
                urls.append(url)

    # Segundo: búsqueda de nuevas fuentes oficiales.
    nuevas = buscar_urls(tema, dominios)

    for url in nuevas:
        if url not in urls:
            urls.append(url)

    fuentes_validas = []
    urls_descartadas = []

    for url in urls:
        if len(fuentes_validas) >= MAXIMO_FUENTES:
            break

        print("Consultando:", url)

        fuente = leer_fuente(url, dominios)

        if fuente:
            fuentes_validas.append(fuente)
            print("Fuente válida:", fuente["dominio"])
        else:
            urls_descartadas.append(url)

        time.sleep(1)

    print("\nFUENTES VÁLIDAS:", len(fuentes_validas))

    for numero, fuente in enumerate(fuentes_validas, 1):
        print(f"[F{numero}] {fuente['url']}")

    if len(fuentes_validas) < MINIMO_FUENTES:
        raise RuntimeError(
            f"Solo se han consultado {len(fuentes_validas)} "
            f"fuentes válidas. Se necesitan al menos "
            f"{MINIMO_FUENTES}. No se generará el guion."
        )

    return fuentes_validas


# ============================================================
# GENERAR GUIÓN CON GEMINI
# ============================================================

def generar_guion(tema, fuentes):
    if not API_KEY:
        raise RuntimeError("Falta la clave GEMINI_API_KEY.")

    material = []

    for numero, fuente in enumerate(fuentes, 1):
        material.append(
            f"""
[F{numero}]
URL: {fuente['url']}
DOMINIO: {fuente['dominio']}
CONTENIDO EXTRAÍDO:
{fuente['texto']}
"""
        )

    instrucciones = f"""
Eres el documentalista y guionista de DETRÁS DE LA SANIDAD,
un proyecto español de divulgación sanitaria.

TEMA: {tema}

OBJETIVO:
Crear un documental divulgativo de entre 5 y 8 minutos,
en español de España, con rigor sanitario y lenguaje claro.

REGLAS OBLIGATORIAS:

1. Utiliza únicamente la información respaldada por las
fuentes proporcionadas.

2. No inventes estadísticas, fechas, leyes, protocolos,
porcentajes, organismos ni declaraciones.

3. No presentes datos antiguos como si fueran actuales.
Si utilizas un dato histórico, indica claramente su año.

4. Diferencia entre España y Cataluña. No generalices
procedimientos propios de una comunidad autónoma.

5. Distingue la legislación obligatoria de las recomendaciones
y documentos técnicos.

6. Si una fuente no permite confirmar una afirmación,
no la presentes como un hecho.

7. Cada apartado con información factual debe incluir
la referencia correspondiente: [F1], [F2], etc.

8. No inventes citas ni referencias. Utiliza solamente
las fuentes incluidas al final de este mensaje.

9. Si hay contradicciones entre fuentes, explícalas
o evita hacer una afirmación categórica.

10. No incluyas consejos médicos individualizados.
El contenido es educativo.

ESTRUCTURA:

1. TÍTULO atractivo y riguroso.
2. INTRODUCCIÓN con una pregunta o situación cotidiana.
3. DESARROLLO explicado por apartados.
4. EJEMPLOS prácticos cuando estén respaldados.
5. ERRORES O MITOS frecuentes, solo si las fuentes permiten
corregirlos.
6. CONCLUSIÓN.
7. LISTA FINAL DE FUENTES con organismo, nombre y URL.

ESTILO:
- Natural, profesional y documental.
- Español de España.
- Evita frases repetitivas y relleno.
- No suenes como un libro de texto.
- Explica los términos sanitarios de forma sencilla.
- No exageres ni alarmes al espectador.

IMPORTANTE:
Al final, añade un apartado llamado "COMPROBACIÓN
DOCUMENTAL" indicando:
- Qué afirmaciones importantes están respaldadas.
- Qué información no se ha podido confirmar.
- Qué datos son antiguos o específicos de Cataluña.
- Si hace falta revisión humana antes de publicar.

FUENTES DISPONIBLES:
{''.join(material)}
"""

    direccion = (
        "https://generativelanguage.googleapis.com/v1beta/"
        f"models/{MODELO}:generateContent?key={API_KEY}"
    )

    datos = {
        "contents": [
            {
                "parts": [
                    {"text": instrucciones}
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 8192
        }
    }

    cuerpo = json.dumps(datos).encode("utf-8")

    peticion = urllib.request.Request(
        direccion,
        data=cuerpo,
        headers={
            "Content-Type": "application/json"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            peticion,
            timeout=180
        ) as respuesta:
            resultado = json.loads(
                respuesta.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:
        detalle = error.read().decode(
            "utf-8",
            errors="replace"
        )
        raise RuntimeError(
            "Error de Gemini: "
            + str(error.code)
            + " "
            + detalle[:1000]
        )

    except Exception as error:
        raise RuntimeError(
            "No se pudo conectar con Gemini: " + str(error)
        )

    try:
        partes = resultado["candidates"][0]["content"]["parts"]
        texto = "\n".join(
            parte.get("text", "")
            for parte in partes
            if parte.get("text")
        )

        if not texto.strip():
            raise ValueError("Respuesta vacía")

        return texto

    except Exception:
        raise RuntimeError(
            "Gemini no ha devuelto un guion válido: "
            + json.dumps(resultado, ensure_ascii=False)[:1000]
        )


# ============================================================
# ELEGIR EL SIGUIENTE TEMA PENDIENTE
# ============================================================

def elegir_tema(temas):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    temas_ya_generados = set()

    for archivo in os.listdir(CARPETA_RESULTADOS):
        if not archivo.endswith(".txt"):
            continue

        ruta = os.path.join(CARPETA_RESULTADOS, archivo)

        try:
            with open(ruta, "r", encoding="utf-8") as f:
                contenido = f.read(1500)

            coincidencia = re.search(
                r"^TEMA:\s*(.+)$",
                contenido,
                re.MULTILINE
            )

            if coincidencia:
                temas_ya_generados.add(
                    coincidencia.group(1).strip().lower()
                )

        except Exception:
            pass

    for tema in temas:
        if tema.lower() not in temas_ya_generados:
            return tema

    print("Todos los temas tienen un guion. Se reinicia el ciclo.")
    return temas[0]


# ============================================================
# GUARDAR RESULTADO
# ============================================================

def guardar_resultado(tema, guion, fuentes):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    fecha = datetime.utcnow().strftime("%Y%m%d_%H%M%S")

    nombre = f"guion_{fecha}.txt"
    ruta = os.path.join(CARPETA_RESULTADOS, nombre)

    with open(ruta, "w", encoding="utf-8") as archivo:
        archivo.write("DETRÁS DE LA SANIDAD\n")
        archivo.write("=" * 50 + "\n\n")
        archivo.write(f"TEMA: {tema}\n")
        archivo.write(f"FECHA UTC: {fecha}\n")
        archivo.write(f"MODELO: {MODELO}\n\n")
        archivo.write("GUION DOCUMENTAL\n")
        archivo.write("=" * 50 + "\n\n")
        archivo.write(guion)
        archivo.write("\n\nFUENTES CONSULTADAS\n")
        archivo.write("=" * 50 + "\n")

        for numero, fuente in enumerate(fuentes, 1):
            archivo.write(
                f"\n[F{numero}] {fuente['url']}\n"
            )

    print("\nGUION GUARDADO:", ruta)


# ============================================================
# PROCESO PRINCIPAL
# ============================================================

def main():
    print("=" * 55)
    print("DETRÁS DE LA SANIDAD - PRODUCTORA AUTOMÁTICA")
    print("=" * 55)

    configuracion = cargar_json(ARCHIVO_FUENTES)
    temas = cargar_temas()

    tema = elegir_tema(temas)

    print("\nTEMA SELECCIONADO:", tema)
    print("\nFASE 1: INVESTIGACIÓN")

    fuentes = investigar(tema, configuracion)

    print("\nFASE 2: REDACCIÓN")

    guion = generar_guion(tema, fuentes)

    print("\nFASE 3: GUARDADO")

    guardar_resultado(tema, guion, fuentes)

    print("\nPROCESO COMPLETADO")
    print("Recuerda: el guion necesita revisión humana.")


if __name__ == "__main__":
    main()
