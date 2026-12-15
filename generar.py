
import os
import json
import re
import html
import time
import io
import urllib.request
import urllib.parse
import urllib.error

from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urlparse, parse_qs

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = "gemini-3.5-flash-lite"

MAX_DESCARGA = 5_000_000
CARPETA = "resultados"


# CONFIGURACIÓN

if not API_KEY:
    raise RuntimeError("ERROR: falta GEMINI_API_KEY.")

with open("fuentes.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

DOMINIOS = CONFIG.get("canales_oficiales", [])
FUENTES_INICIALES = CONFIG.get("fuentes_iniciales", [])

if not DOMINIOS:
    raise RuntimeError("No hay dominios autorizados en fuentes.json.")

os.makedirs(CARPETA, exist_ok=True)


# LECTOR HTML

class LectorHTML(HTMLParser):

    def __init__(self):
        super().__init__()
        self.textos = []
        self.titulo = ""
        self.en_titulo = False
        self.excluir = 0

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.en_titulo = True
        if tag in ("script", "style", "nav", "footer", "header"):
            self.excluir += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.en_titulo = False
        if tag in ("script", "style", "nav", "footer", "header"):
            self.excluir = max(0, self.excluir - 1)

    def handle_data(self, data):
        texto = data.strip()
        if self.en_titulo:
            self.titulo += texto + " "
        if texto and self.excluir == 0:
            self.textos.append(texto)


# COMPROBAR DOMINIOS

def permitido(url):
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(
            host == dominio.lower()
            or host.endswith("." + dominio.lower())
            for dominio in DOMINIOS
        )
    except Exception:
        return False


# DESCARGAR PÁGINAS

def descargar(url):

    if not permitido(url):
        raise ValueError("Dominio no autorizado: " + url)

    peticion = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; DetrasSanidad/1.0)",
            "Accept": "text/html,application/pdf,*/*"
        }
    )

    with urllib.request.urlopen(peticion, timeout=30) as respuesta:

        final = respuesta.geturl()

        if not permitido(final):
            raise ValueError("Redirección a dominio no autorizado.")

        contenido = respuesta.read(MAX_DESCARGA + 1)

        if len(contenido) > MAX_DESCARGA:
            raise ValueError("Documento demasiado grande.")

        tipo = respuesta.headers.get("Content-Type", "").lower()

    return contenido, tipo, final


# LEER FUENTES

def leer_fuente(url):

    try:
        print("Intentando consultar:", url)

        contenido, tipo, final = descargar(url)

        if "pdf" in tipo or final.lower().endswith(".pdf"):

            try:
                from pypdf import PdfReader

                lector = PdfReader(io.BytesIO(contenido))

                texto = "\n".join(
                    pagina.extract_text() or ""
                    for pagina in lector.pages[:20]
                )

                titulo = "Documento PDF"

            except Exception as error:
                print("ERROR AL LEER PDF:", error)
                return None

        else:

            parser = LectorHTML()
            parser.feed(
                contenido.decode("utf-8", errors="ignore")
            )

            texto = " ".join(parser.textos)
            titulo = parser.titulo.strip()

        texto = re.sub(r"\s+", " ", texto).strip()

        if len(texto) < 500:
            print("DESCARTADA: contenido insuficiente.")
            return None

        print("FUENTE CONSULTADA CORRECTAMENTE:", final)

        return {
            "url": final,
            "dominio": urlparse(final).hostname,
            "titulo": titulo,
            "texto": texto[:9000]
        }

    except Exception as error:
        print("ERROR AL DESCARGAR FUENTE:", url)
        print("MOTIVO:", str(error))
        return None


# BUSCAR FUENTES

def buscar_urls(tema):

    urls = []

    consulta = tema + " información sanitaria"

    sitios = " OR ".join(
        "site:" + dominio for dominio in DOMINIOS
    )

    consulta = consulta + " (" + sitios + ")"

    direccion = (
        "https://html.duckduckgo.com/html/?q="
        + urllib.parse.quote(consulta)
    )

    print("BUSCANDO EN DUCKDUCKGO...")
    print("CONSULTA:", consulta)

    try:

        peticion = urllib.request.Request(
            direccion,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/html"
            }
        )

        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            pagina = respuesta.read(500000).decode(
                "utf-8", errors="ignore"
            )

        enlaces = re.findall(
            r'class="result__a"[^>]*href="([^"]+)"',
            pagina
        )

        print("ENLACES ENCONTRADOS:", len(enlaces))

        for enlace in enlaces:

            enlace = html.unescape(enlace)

            if "uddg=" in enlace:
                valores = parse_qs(urlparse(enlace).query)
                enlace = valores.get("uddg", [enlace])[0]

            enlace = urllib.parse.unquote(enlace)

            if enlace.startswith("http") and permitido(enlace):
                if enlace not in urls:
                    urls.append(enlace)

        print("RESULTADOS AUTORIZADOS:", urls)

    except Exception as error:
        print("ERROR EN LA BÚSQUEDA:", str(error))

    return urls[:10]


# INVESTIGACIÓN

def investigar(tema):

    fuentes = []
    urls = []

    print("\nCOMIENZA LA INVESTIGACIÓN")
    print("TEMA:", tema)

    for fuente in FUENTES_INICIALES:

        if fuente.get("tema", "").strip().lower() == tema.strip().lower():

            url = fuente.get("url", "")

            if url and permitido(url):
                urls.append(url)

    print("FUENTES INICIALES:", urls)

    resultados_busqueda = buscar_urls(tema)

    for url in resultados_busqueda:
        if url not in urls:
            urls.append(url)

    for url in urls:

        fuente = leer_fuente(url)

        if fuente:
            if all(f["url"] != fuente["url"] for f in fuentes):
                fuentes.append(fuente)

        if len(fuentes) >= 5:
            break

        time.sleep(1)

    print("\nRESULTADO DE INVESTIGACIÓN")
    print("FUENTES DESCARGADAS:", len(fuentes))

    for i, fuente in enumerate(fuentes, 1):
        print(f"[F{i}] {fuente['url']}")

    return fuentes


# GENERAR GUION

def generar_guion(tema, fuentes):

    bloques = []

    for i, fuente in enumerate(fuentes, 1):

        bloques.append(
            f"""
[F{i}]
TÍTULO: {fuente['titulo']}
URL: {fuente['url']}
DOMINIO: {fuente['dominio']}

CONTENIDO CONSULTADO:
{fuente['texto']}
"""
        )

    investigacion = "\n\n".join(bloques)

    prompt = f"""
Eres documentalista especializado en el sistema sanitario español.

TEMA: {tema}

FUENTES REALMENTE DESCARGADAS:
{investigacion}

REGLAS:

1. Utiliza únicamente información respaldada por las fuentes.
2. No inventes estadísticas, leyes, protocolos ni cifras.
3. No inventes referencias bibliográficas.
4. Diferencia normativa, recomendaciones y prácticas habituales.
5. No presentes recomendaciones como obligaciones legales.
6. Si una afirmación no está respaldada, indica:
[PENDIENTE DE VERIFICACIÓN].
7. Añade [F1], [F2], etc. junto a las afirmaciones respaldadas.
8. No afirmes que has consultado documentos que no aparecen arriba.
9. Explica el sistema sanitario español.
10. No inventes testimonios ni casos reales.

ESTRUCTURA:

- Título atractivo.
- Introducción con gancho.
- Desarrollo por apartados.
- Explicaciones detalladas.
- Ejemplos ilustrativos.
- Conclusión.
- Fuentes utilizadas con sus enlaces.

Duración: 5-8 minutos.
Idioma: español de España.

Entrega un guion documental completo.
"""

    datos = {
        "contents": [{
            "parts": [{"text": prompt}]
        }],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 7000
        }
    }

    direccion = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + MODELO
        + ":generateContent?key="
        + API_KEY
    )

    peticion = urllib.request.Request(
        direccion,
        data=json.dumps(datos).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:

        with urllib.request.urlopen(peticion, timeout=120) as respuesta:
            resultado = json.loads(
                respuesta.read().decode("utf-8")
            )

        return resultado["candidates"][0]["content"]["parts"][0]["text"]

    except urllib.error.HTTPError as error:

        detalle = error.read().decode("utf-8", errors="ignore")

        print("ERROR DE GEMINI:", error.code)
        print(detalle[:3000])

        raise RuntimeError("Gemini no ha podido generar el guion.")


# PROGRAMA PRINCIPAL

def main():

    with open("temas.txt", "r", encoding="utf-8") as f:
        temas = [
            linea.strip()
            for linea in f
            if linea.strip()
        ]

    if not temas:
        raise RuntimeError("No hay temas en temas.txt.")

    tema = temas[0]

    print("=" * 50)
    print("DETRÁS DE LA SANIDAD")
    print("=" * 50)
    print("TEMA:", tema)

    fuentes = investigar(tema)

    if len(fuentes) < 2:

        print("\nNO HAY SUFICIENTES FUENTES.")
        print("No se generará el guion.")

        raise RuntimeError(
            f"Solo se han consultado {len(fuentes)} fuentes válidas. "
            "Se necesitan al menos dos."
        )

    print("\nGENERANDO GUION CON GEMINI...")

    guion = generar_guion(tema, fuentes)

    fecha = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    ruta = os.path.join(
        CARPETA,
        f"guion_{fecha}.txt"
    )

    with open(ruta, "w", encoding="utf-8") as f:

        f.write("DETRÁS DE LA SANIDAD\n")
        f.write("=" * 50 + "\n\n")

        f.write("TEMA: " + tema + "\n")
        f.write("FECHA UTC: " + fecha + "\n\n")

        f.write("GUION DOCUMENTAL\n")
        f.write("=" * 50 + "\n\n")

        f.write(guion)

        f.write("\n\nFUENTES CONSULTADAS\n")
        f.write("=" * 50 + "\n")

        for i, fuente in enumerate(fuentes, 1):
            f.write(
                f"\n[F{i}] {fuente['titulo']}\n"
                f"{fuente['url']}\n"
            )

        f.write(
            "\n\nIMPORTANTE: requiere revisión humana antes de publicarse.\n"
        )

    print("\nGUION GUARDADO:", ruta)


if __name__ == "__main__":
    main()
