
import os
import re
import json
import urllib.request
import urllib.error
from datetime import datetime, timezone
from urllib.parse import urlparse
from html.parser import HTMLParser

# =========================================================
# CONFIGURACION
# =========================================================

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = "gemini-3.5-flash-lite"

ARCHIVO_TEMAS = "temas.txt"
ARCHIVO_FUENTES = "fuentes.json"
CARPETA_RESULTADOS = "resultados"

MINIMO_FUENTES = 2
MAXIMO_FUENTES = 8
MAXIMO_CARACTERES_POR_FUENTE = 12000
TIMEOUT = 25

API_URL = (
    "https://generativelanguage.googleapis.com/"
    f"v1beta/models/{MODELO}:generateContent"
)


# =========================================================
# EXTRACCION DE TEXTO WEB
# =========================================================

class ExtractorHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.textos = []
        self.oculto = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.oculto += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self.oculto = max(0, self.oculto - 1)

    def handle_data(self, data):
        if not self.oculto:
            texto = data.strip()
            if texto:
                self.textos.append(texto)


def extraer_texto_html(contenido):
    parser = ExtractorHTML()
    parser.feed(contenido)
    return " ".join(parser.textos)


# =========================================================
# ARCHIVOS Y CONFIGURACION
# =========================================================

def cargar_json(ruta):
    with open(ruta, "r", encoding="utf-8") as archivo:
        return json.load(archivo)


def cargar_temas():
    with open(ARCHIVO_TEMAS, "r", encoding="utf-8") as archivo:
        temas = [linea.strip() for linea in archivo if linea.strip()]

    if not temas:
        raise RuntimeError("temas.txt esta vacio.")

    return temas


def normalizar_dominio(url):
    dominio = (urlparse(url).hostname or "").lower()
    return dominio.removeprefix("www.")


def dominio_autorizado(url, permitidos):
    dominio = normalizar_dominio(url)

    return any(
        dominio == permitido.lower().removeprefix("www.")
        or dominio.endswith(
            "." + permitido.lower().removeprefix("www.")
        )
        for permitido in permitidos
    )


# =========================================================
# CONEXION GEMINI
# =========================================================

def llamada_gemini(texto):
    if not API_KEY:
        raise RuntimeError(
            "No existe la variable GEMINI_API_KEY."
        )

    datos = {
        "contents": [{
            "role": "user",
            "parts": [{"text": texto}]
        }],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192
        }
    }

    peticion = urllib.request.Request(
        API_URL + "?key=" + API_KEY,
        data=json.dumps(datos).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            peticion, timeout=180
        ) as respuesta:
            resultado = json.loads(
                respuesta.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:
        detalle = error.read().decode(
            "utf-8", errors="replace"
        )
        raise RuntimeError(
            f"Gemini HTTP {error.code}: {detalle[:1200]}"
        )

    except Exception as error:
        raise RuntimeError(
            f"Error de conexion con Gemini: {error}"
        )

    candidatos = resultado.get("candidates", [])

    if not candidatos:
        raise RuntimeError(
            "Gemini no ha devuelto una respuesta valida."
        )

    partes = candidatos[0].get(
        "content", {}
    ).get("parts", [])

    texto_respuesta = "\n".join(
        parte.get("text", "")
        for parte in partes
        if parte.get("text")
    ).strip()

    if not texto_respuesta:
        raise RuntimeError("Gemini ha devuelto una respuesta vacia.")

    return texto_respuesta


# =========================================================
# SELECCION DEL SIGUIENTE TEMA
# =========================================================

def elegir_tema(temas):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    generados = set()

    for nombre in os.listdir(CARPETA_RESULTADOS):
        if not nombre.endswith(".txt"):
            continue

        ruta = os.path.join(CARPETA_RESULTADOS, nombre)

        try:
            with open(ruta, "r", encoding="utf-8") as archivo:
                contenido = archivo.read(3000)

            coincidencia = re.search(
                r"^TEMA:\s*(.+)$",
                contenido,
                re.MULTILINE
            )

            if coincidencia:
                generados.add(
                    coincidencia.group(1).strip().lower()
                )

        except OSError:
            continue

    for tema in temas:
        if tema.lower() not in generados:
            return tema

    raise RuntimeError(
        "Los 100 temas ya tienen un guion registrado."
    )


# =========================================================
# RECOPILAR FUENTES
# =========================================================

def recopilar_urls(tema, configuracion):
    urls = []

    for fuente in configuracion.get("fuentes_iniciales", []):
        if fuente.get("tema", "").strip().lower() == tema.lower():
            urls.append({
                "nombre": fuente.get("nombre", "Fuente inicial"),
                "organismo": fuente.get("organismo", ""),
                "url": fuente.get("url", ""),
                "advertencia": fuente.get("advertencia", "")
            })

    for fuente in configuracion.get("fuentes_generales", []):
        urls.append({
            "nombre": fuente.get("nombre", "Fuente general"),
            "organismo": fuente.get("organismo", ""),
            "url": fuente.get("url", ""),
            "advertencia": ""
        })

    resultado = []
    vistas = set()

    for fuente in urls:
        url = fuente["url"]

        if (
            url.startswith("https://")
            and url not in vistas
        ):
            vistas.add(url)
            resultado.append(fuente)

    return resultado


# =========================================================
# DESCARGAR Y LEER FUENTES
# =========================================================

def descargar_fuente(fuente, permitidos):
    url = fuente["url"]

    if not dominio_autorizado(url, permitidos):
        print("Dominio no autorizado:", url)
        return None

    print("Consultando:", fuente["nombre"])

    peticion = urllib.request.Request(
        url,
        headers={
            "User-Agent": "DetrasDeLaSanidad/1.0",
            "Accept": "text/html,application/pdf"
        }
    )

    try:
        with urllib.request.urlopen(
            peticion, timeout=TIMEOUT
        ) as respuesta:

            url_final = respuesta.geturl()

            if not dominio_autorizado(url_final, permitidos):
                print("Redireccion a dominio no autorizado.")
                return None

            contenido = respuesta.read(4 * 1024 * 1024)
            tipo = respuesta.headers.get(
                "Content-Type", ""
            ).lower()

    except Exception as error:
        print("No se pudo consultar la fuente:", error)
        return None

    texto = ""

    if "pdf" in tipo or url_final.lower().endswith(".pdf"):
        try:
            from pypdf import PdfReader
            import io

            lector = PdfReader(io.BytesIO(contenido))

            for pagina in lector.pages[:20]:
                texto += (pagina.extract_text() or "") + "\n"

        except Exception as error:
            print("No se pudo leer el PDF:", error)
            return None

    else:
        try:
            codificado = contenido.decode(
                "utf-8", errors="replace"
            )
            texto = extraer_texto_html(codificado)
        except Exception:
            return None

    texto = re.sub(r"\s+", " ", texto).strip()

    if len(texto) < 500:
        print("Contenido insuficiente:", fuente["nombre"])
        return None

    return {
        "nombre": fuente["nombre"],
        "organismo": fuente["organismo"],
        "url": url_final,
        "dominio": normalizar_dominio(url_final),
        "advertencia": fuente["advertencia"],
        "contenido": texto[:MAXIMO_CARACTERES_POR_FUENTE]
    }


# =========================================================
# INVESTIGACION DOCUMENTAL
# =========================================================

def investigar(tema, configuracion):
    permitidos = configuracion.get(
        "canales_oficiales", []
    )

    if not permitidos:
        raise RuntimeError(
            "No hay dominios autorizados en fuentes.json."
        )

    candidatas = recopilar_urls(tema, configuracion)

    if not candidatas:
        raise RuntimeError(
            "No hay fuentes registradas para consultar."
        )

    fuentes = []

    for candidata in candidatas:
        fuente = descargar_fuente(candidata, permitidos)

        if fuente:
            fuentes.append(fuente)

        if len(fuentes) >= MAXIMO_FUENTES:
            break

    print("Documentos descargados:", len(fuentes))

    if len(fuentes) < MINIMO_FUENTES:
        raise RuntimeError(
            "No se han podido consultar al menos dos documentos "
            "oficiales. No se generara un guion sin investigacion."
        )

    documentos = []

    for numero, fuente in enumerate(fuentes, start=1):
        fuente["numero"] = numero

        documentos.append(
            f"""
FUENTE [F{numero}]
Nombre: {fuente['nombre']}
Organismo: {fuente['organismo']}
URL: {fuente['url']}
Advertencia: {fuente['advertencia']}

CONTENIDO EXTRAIDO:
{fuente['contenido']}
"""
        )

    material = "\n\n".join(documentos)

    prompt = f"""
Eres un investigador documental especializado en el sistema
sanitario español.

TEMA: {tema}

A continuacion recibes contenido descargado de paginas y
documentos oficiales.

DOCUMENTACION:
{material}

Tu tarea es elaborar un DOSSIER DE INVESTIGACION.

REGLAS OBLIGATORIAS:

1. Utiliza solamente informacion respaldada por el contenido.
2. No inventes datos, leyes, fechas, protocolos ni estadisticas.
3. No atribuyas a los documentos afirmaciones que no contienen.
4. Distingue España y Cataluña.
5. Indica el año de cualquier estadistica.
6. Advierte cuando un documento pueda ser antiguo.
7. Distingue leyes de recomendaciones.
8. No utilices conocimiento general como si estuviera
   demostrado por las fuentes.
9. Si la documentacion no responde al tema, indicalo.
10. Cita las fuentes mediante [F1], [F2], etc.

ESTRUCTURA:

- Resumen del tema.
- Hechos confirmados.
- Datos y fechas.
- Diferencias territoriales.
- Limitaciones de la documentacion.
- Afirmaciones que no se han podido confirmar.
- Fuentes que respaldan cada apartado.

No redactes el documental todavia.
"""

    print("Preparando dossier con Gemini...")

    dossier = llamada_gemini(prompt)

    referencias = set(
        re.findall(r"\[F(\d+)\]", dossier)
    )

    if len(referencias) < MINIMO_FUENTES:
        raise RuntimeError(
            "El dossier no utiliza suficientes referencias "
            "documentales. No se generara el guion."
        )

    return dossier, fuentes


# =========================================================
# REDACCION DEL DOCUMENTAL
# =========================================================

def redactar(tema, dossier, fuentes):
    lista_fuentes = "\n".join(
        f"[F{x['numero']}] {x['nombre']} | "
        f"{x['organismo']} | {x['url']}"
        for x in fuentes
    )

    prompt = f"""
Eres el guionista documental de DETRAS DE LA SANIDAD.

TEMA: {tema}

Redacta un documental de entre 5 y 8 minutos,
en español natural de España.

DOSSIER:
{dossier}

FUENTES:
{lista_fuentes}

REGLAS:

1. No inventes datos ni estadisticas.
2. No inventes declaraciones ni testimonios.
3. No generalices datos de Cataluña a toda España.
4. No confundas recomendaciones con leyes.
5. No añadas fuentes que no aparezcan en la lista.
6. Utiliza referencias [F1], [F2], etc.
7. No incluyas consejos medicos individualizados.
8. Si falta informacion, reconocelo.
9. Evita alarmismo y sensacionalismo.
10. Escribe para una narracion audiovisual natural.

ESTRUCTURA:

1. Titulo atractivo y riguroso.
2. Introduccion con gancho.
3. Desarrollo documental dividido en apartados.
4. Ejemplos explicativos respaldados.
5. Conclusion.
6. Comprobacion documental.
7. Fuentes consultadas.

En la comprobacion documental explica:
- Que afirmaciones estan respaldadas.
- Que aspectos no se han confirmado.
- Que datos pueden ser antiguos.
- Que informacion es especifica de Cataluña.
- Que debe revisar una persona antes de publicar.

No inventes bibliografia.
"""

    print("Redactando documental...")

    guion = llamada_gemini(prompt)

    referencias = set(
        re.findall(r"\[F(\d+)\]", guion)
    )

    validas = {
        str(fuente["numero"])
        for fuente in fuentes
    }

    if len(referencias.intersection(validas)) < MINIMO_FUENTES:
        raise RuntimeError(
            "El guion no contiene suficientes referencias validas."
        )

    return guion


# =========================================================
# GUARDAR DOCUMENTAL
# =========================================================

def guardar(tema, guion, fuentes):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    fecha = datetime.now(timezone.utc).strftime(
        "%Y%m%d_%H%M%S"
    )

    ruta = os.path.join(
        CARPETA_RESULTADOS,
        f"guion_{fecha}.txt"
    )

    with open(ruta, "w", encoding="utf-8") as archivo:
        archivo.write("DETRAS DE LA SANIDAD\n")
        archivo.write("=" * 55 + "\n")
        archivo.write(f"TEMA: {tema}\n")
        archivo.write(f"FECHA UTC: {fecha}\n")
        archivo.write(f"MODELO: {MODELO}\n\n")

        archivo.write("GUION DOCUMENTAL\n")
        archivo.write("=" * 55 + "\n\n")
        archivo.write(guion)

        archivo.write("\n\nFUENTES DESCARGADAS\n")
        archivo.write("=" * 55 + "\n")

        for fuente in fuentes:
            archivo.write(
                f"\n[F{fuente['numero']}] "
                f"{fuente['nombre']}\n"
                f"Organismo: {fuente['organismo']}\n"
                f"URL: {fuente['url']}\n"
            )

    print("Resultado guardado:", ruta)


# =========================================================
# EJECUCION PRINCIPAL
# =========================================================

def main():
    print("=" * 55)
    print("DETRAS DE LA SANIDAD")
    print("PRODUCTORA DOCUMENTAL")
    print("=" * 55)

    if not os.path.exists(ARCHIVO_FUENTES):
        raise RuntimeError("No existe fuentes.json.")

    if not os.path.exists(ARCHIVO_TEMAS):
        raise RuntimeError("No existe temas.txt.")

    configuracion = cargar_json(ARCHIVO_FUENTES)
    temas = cargar_temas()

    tema = elegir_tema(temas)

    print("\nTEMA SELECCIONADO:", tema)

    print("\nFASE 1: INVESTIGACION")
    dossier, fuentes = investigar(tema, configuracion)

    print("\nFASE 2: REDACCION")
    guion = redactar(tema, dossier, fuentes)

    print("\nFASE 3: GUARDADO")
    guardar(tema, guion, fuentes)

    print("\nPROCESO COMPLETADO.")
    print("El documental necesita revision humana.")


if __name__ == "__main__":
    main()
