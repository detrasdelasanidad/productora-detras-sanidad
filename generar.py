
import os
import json
import re
import html
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urlparse, parse_qs

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = "gemini-3.5-flash-lite"

if not API_KEY:
    raise RuntimeError("Falta la clave GEMINI_API_KEY.")

with open("fuentes.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

DOMINIOS = CONFIG["canales_oficiales"]
TEMAS = "temas.txt"
CARPETA = "resultados"

os.makedirs(CARPETA, exist_ok=True)


class LectorHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.textos = []
        self.titulo = False
        self.en_titulo = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.en_titulo = True
        if tag in ("script", "style", "nav", "footer", "header"):
            self.titulo += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.en_titulo = False
        if tag in ("script", "style", "nav", "footer", "header"):
            self.titulo = max(0, self.titulo - 1)

    def handle_data(self, data):
        texto = data.strip()
        if texto and self.titulo == 0:
            self.textos.append(texto)


def permitido(url):
    try:
        host = urlparse(url).hostname or ""
        return any(
            host == dominio or host.endswith("." + dominio)
            for dominio in DOMINIOS
        )
    except Exception:
        return False


def descargar(url, limite=150000):
    peticion = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; DetrasSanidad/1.0)"}
    )
    with urllib.request.urlopen(peticion, timeout=20) as respuesta:
        contenido = respuesta.read(limite)
        tipo = respuesta.headers.get("Content-Type", "").lower()
        final = respuesta.geturl()
    return contenido, tipo, final


def buscar_urls(tema):
    consulta = urllib.parse.quote(
        tema + " información sanitaria site:" +
        " OR site:".join(DOMINIOS)
    )
    url = "https://html.duckduckgo.com/html/?q=" + consulta

    try:
        contenido, tipo, final = descargar(url, 250000)
        pagina = contenido.decode("utf-8", errors="ignore")
    except Exception as e:
        print("No se pudo realizar la búsqueda:", e)
        return []

    enlaces = re.findall(
        r'class="result__a"[^>]*href="([^"]+)"',
        pagina
    )

    resultados = []
    for enlace in enlaces:
        enlace = html.unescape(enlace)
        if "uddg=" in enlace:
            valores = parse_qs(urlparse(enlace).query)
            enlace = valores.get("uddg", [enlace])[0]

        enlace = urllib.parse.unquote(enlace)

        if enlace.startswith("http") and permitido(enlace):
            if enlace not in resultados:
                resultados.append(enlace)

    return resultados[:8]


def leer_fuente(url):
    try:
        contenido, tipo, final = descargar(url)

        if not permitido(final):
            return None

        if "pdf" in tipo or final.lower().endswith(".pdf"):
            try:
                from pypdf import PdfReader
                import io
                lector = PdfReader(io.BytesIO(contenido))
                texto = "\n".join(
                    pagina.extract_text() or ""
                    for pagina in lector.pages[:15]
                )
            except Exception:
                return None
        else:
            parser = LectorHTML()
            parser.feed(contenido.decode("utf-8", errors="ignore"))
            texto = " ".join(parser.textos)

        texto = re.sub(r"\s+", " ", texto).strip()

        if len(texto) < 500:
            return None

        return {
            "url": final,
            "dominio": urlparse(final).hostname,
            "texto": texto[:9000]
        }

    except Exception as e:
        print("No se pudo leer", url, e)
        return None


def investigar(tema):
    urls = buscar_urls(tema)
    fuentes = []

    for url in urls:
        fuente = leer_fuente(url)
        if fuente:
            fuentes.append(fuente)

        if len(fuentes) >= 5:
            break

        time.sleep(1)

    return fuentes


def generar_guion(tema, fuentes):
    bloques = []

    for i, fuente in enumerate(fuentes, 1):
        bloques.append(
            f"[F{i}] URL: {fuente['url']}\n"
            f"DOMINIO: {fuente['dominio']}\n"
            f"CONTENIDO CONSULTADO:\n{fuente['texto']}"
        )

    investigacion = "\n\n".join(bloques)

    prompt = f"""
Eres guionista y documentalista especializado en el sistema
sanitario español.

TEMA: {tema}

FUENTES QUE SE HAN DESCARGADO Y CONSULTADO:
{investigacion}

REGLAS OBLIGATORIAS:

1. Utiliza únicamente información respaldada por las fuentes.
2. No inventes estadísticas, leyes, protocolos, cifras ni referencias.
3. No presentes recomendaciones como obligaciones legales.
4. Diferencia entre normativa, recomendaciones y prácticas habituales.
5. Si las fuentes no permiten confirmar algo, escribe:
   [PENDIENTE DE VERIFICACIÓN].
6. Coloca referencias [F1], [F2], etc. junto a las afirmaciones
   que respalden.
7. No afirmes que has consultado documentos que no aparecen arriba.
8. Explica las particularidades del sistema sanitario español.
9. Usa lenguaje claro, riguroso y natural.
10. No inventes testimonios ni casos reales.

ESTRUCTURA DEL DOCUMENTAL:

- Título atractivo y preciso.
- Introducción con gancho.
- Desarrollo por apartados.
- Explicación detallada y rigurosa.
- Ejemplos ilustrativos, identificados como ejemplos.
- Conclusión.
- Lista final de fuentes utilizadas con sus enlaces.

Duración aproximada: 5-8 minutos.
Idioma: español de España.

Entrega un guion documental completo, no un esquema.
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

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + MODELO + ":generateContent?key=" + API_KEY
    )

    peticion = urllib.request.Request(
        url,
        data=json.dumps(datos).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urllib.request.urlopen(peticion, timeout=120) as respuesta:
        resultado = json.loads(respuesta.read().decode("utf-8"))

    return resultado["candidates"][0]["content"]["parts"][0]["text"]


def main():
    with open(TEMAS, "r", encoding="utf-8") as f:
        temas = [line.strip() for line in f if line.strip()]

    if not temas:
        raise RuntimeError("No hay temas en temas.txt.")

    tema = temas[0]

    print("Tema seleccionado:", tema)
    print("Buscando fuentes oficiales...")

    fuentes = investigar(tema)

    if len(fuentes) < 2:
        raise RuntimeError(
            "No se han podido consultar al menos dos fuentes válidas. "
            "No se generará un guion sin investigación suficiente."
        )

    print("Fuentes consultadas:", len(fuentes))
    guion = generar_guion(tema, fuentes)

    fecha = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    ruta = os.path.join(CARPETA, f"guion_{fecha}.txt")

    with open(ruta, "w", encoding="utf-8") as f:
        f.write("DETRÁS DE LA SANIDAD\n")
        f.write("=" * 50 + "\n\n")
        f.write("TEMA: " + tema + "\n")
        f.write("FECHA UTC: " + fecha + "\n\n")
        f.write("GUION DOCUMENTAL\n")
        f.write("=" * 50 + "\n\n")
        f.write(guion)
        f.write("\n\nFUENTES DESCARGADAS\n")
        f.write("=" * 50 + "\n")

        for i, fuente in enumerate(fuentes, 1):
            f.write(f"\n[F{i}] {fuente['url']}\n")

        f.write(
            "\n\nIMPORTANTE: requiere revisión humana antes de publicarse.\n"
        )

    print("Guion guardado:", ruta)


if __name__ == "__main__":
    main()
