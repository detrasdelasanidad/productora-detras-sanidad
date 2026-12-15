
import os
import re
import json
import urllib.request
import urllib.error
from datetime import datetime
from urllib.parse import urlparse

# =========================================================
# CONFIGURACIÓN
# =========================================================

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = "gemini-3.5-flash-lite"

ARCHIVO_TEMAS = "temas.txt"
ARCHIVO_FUENTES = "fuentes.json"
CARPETA_RESULTADOS = "resultados"

MINIMO_FUENTES = 2
MAXIMO_FUENTES = 8

API_URL = (
    "https://generativelanguage.googleapis.com/"
    f"v1beta/models/{MODELO}:generateContent"
)


# =========================================================
# UTILIDADES
# =========================================================

def cargar_json(ruta):
    with open(ruta, "r", encoding="utf-8") as f:
        return json.load(f)


def cargar_temas():
    with open(ARCHIVO_TEMAS, "r", encoding="utf-8") as f:
        temas = [x.strip() for x in f if x.strip()]

    if not temas:
        raise RuntimeError("temas.txt está vacío.")

    return temas


def normalizar_dominio(url):
    dominio = (urlparse(url).hostname or "").lower()
    return dominio.removeprefix("www.")


def dominio_autorizado(url, permitidos):
    dominio = normalizar_dominio(url)

    return any(
        dominio == p.lower().removeprefix("www.")
        or dominio.endswith(
            "." + p.lower().removeprefix("www.")
        )
        for p in permitidos
    )


def llamada_gemini(texto, busqueda_google=False):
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

    if busqueda_google:
        datos["tools"] = [{"googleSearch": {}}]

    url = API_URL + "?key=" + API_KEY

    peticion = urllib.request.Request(
        url,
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
            f"Error de conexión con Gemini: {error}"
        )

    candidatos = resultado.get("candidates", [])

    if not candidatos:
        raise RuntimeError(
            "Gemini no ha devuelto candidatos. "
            + json.dumps(resultado, ensure_ascii=False)[:1000]
        )

    partes = candidatos[0].get(
        "content", {}
    ).get("parts", [])

    respuesta_texto = "\n".join(
        p.get("text", "") for p in partes
        if p.get("text")
    ).strip()

    if not respuesta_texto:
        raise RuntimeError("Gemini ha devuelto una respuesta vacía.")

    metadatos = candidatos[0].get(
        "groundingMetadata", {}
    )

    return respuesta_texto, metadatos


# =========================================================
# ELEGIR TEMA
# =========================================================

def elegir_tema(temas):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    generados = set()

    for nombre in os.listdir(CARPETA_RESULTADOS):
        if not nombre.endswith(".txt"):
            continue

        ruta = os.path.join(CARPETA_RESULTADOS, nombre)

        try:
            with open(ruta, "r", encoding="utf-8") as f:
                contenido = f.read(2000)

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

    print("Todos los temas tienen un guion.")
    return temas[0]


# =========================================================
# INVESTIGACIÓN CON GOOGLE SEARCH
# =========================================================

def investigar(tema, configuracion):
    permitidos = configuracion.get(
        "canales_oficiales", []
    )

    if not permitidos:
        raise RuntimeError(
            "No hay dominios autorizados en fuentes.json."
        )

    semillas = []

    for fuente in configuracion.get(
        "fuentes_iniciales", []
    ):
        if fuente.get("tema", "").lower() == tema.lower():
            url = fuente.get("url", "")

            if (
                url.startswith("https://")
                and dominio_autorizado(url, permitidos)
            ):
                semillas.append(url)

    texto_semillas = "\n".join(
        "- " + url for url in semillas
    ) or "No hay fuentes iniciales guardadas para este tema."

    prompt = f"""
Investiga el siguiente tema sanitario para un documental
educativo en español de España.

TEMA: {tema}

FUENTES DE REFERENCIA DEL REPOSITORIO:
{texto_semillas}

INSTRUCCIONES DE INVESTIGACIÓN:

1. Busca información actualizada utilizando Google Search.
2. Prioriza organismos públicos y fuentes sanitarias oficiales
de España y Cataluña.
3. Busca legislación en el BOE cuando corresponda.
4. Utiliza fuentes científicas o profesionales autorizadas
solo cuando sean pertinentes.
5. No inventes documentos, estadísticas ni enlaces.
6. Diferencia España, Cataluña y otras comunidades autónomas.
7. Indica el año de los datos estadísticos.
8. Distingue recomendaciones técnicas de normas legales.
9. Si una fuente es antigua, adviértelo.
10. No presentes una afirmación como confirmada si las
fuentes no la respaldan.

PREPARA UN DOSSIER DOCUMENTAL CON:

- Explicación del tema.
- Hechos importantes y sus matices.
- Datos y fechas, si existen.
- Diferencias territoriales relevantes.
- Aspectos que no se han podido confirmar.
- Una relación de las fuentes consultadas.

Necesito información basada en documentos y páginas reales.
No inventes referencias.

No redactes todavía el guion.
"""

    print("Investigando con Google Search...")

    dossier, metadatos = llamada_gemini(
        prompt,
        busqueda_google=True
    )

    chunks = metadatos.get("groundingChunks", [])
    consultas = metadatos.get("webSearchQueries", [])

    fuentes = []
    urls_vistas = set()

    for chunk in chunks:
        web = chunk.get("web", {})

        url = web.get("uri", "")
        titulo = web.get("title", "Fuente sin título")

        if not url.startswith("https://"):
            continue

        if not dominio_autorizado(url, permitidos):
            print("Fuente descartada por dominio:", url)
            continue

        if url in urls_vistas:
            continue

        urls_vistas.add(url)

        fuentes.append({
            "numero": len(fuentes) + 1,
            "titulo": titulo,
            "url": url,
            "dominio": normalizar_dominio(url)
        })

        if len(fuentes) >= MAXIMO_FUENTES:
            break

    print("Fuentes encontradas y autorizadas:", len(fuentes))

    for fuente in fuentes:
        print(
            f"[F{fuente['numero']}] "
            f"{fuente['titulo']} - {fuente['dominio']}"
        )

    if len(fuentes) < MINIMO_FUENTES:
        raise RuntimeError(
            f"Google Search solo ha devuelto "
            f"{len(fuentes)} fuentes autorizadas. "
            f"Se necesitan al menos {MINIMO_FUENTES}. "
            "No se generará el guion."
        )

    return dossier, fuentes, consultas


# =========================================================
# REDACCIÓN DEL DOCUMENTAL
# =========================================================

def redactar(tema, dossier, fuentes):
    lista_fuentes = "\n".join(
        f"[F{x['numero']}] {x['titulo']} | {x['url']}"
        for x in fuentes
    )

    prompt = f"""
Eres el guionista documental de DETRÁS DE LA SANIDAD.

TEMA: {tema}

Debes redactar un documental sanitario de entre 5 y 8 minutos,
en español de España.

Utiliza exclusivamente el dossier y las fuentes facilitadas.

DOSSIER DE INVESTIGACIÓN:
{dossier}

FUENTES AUTORIZADAS:
{lista_fuentes}

REGLAS:

1. No inventes datos, estadísticas, leyes, fechas ni protocolos.
2. No presentes datos antiguos como actuales.
3. No generalices a toda España lo que sea propio de Cataluña.
4. No confundas recomendaciones con obligaciones legales.
5. No inventes declaraciones ni testimonios.
6. No atribuyas a una fuente información que no aparece
respaldada en el dossier.
7. No añadas bibliografía que no esté en la lista facilitada.
8. Utiliza referencias [F1], [F2], etc. en los apartados
con información factual.
9. Si no se puede confirmar algo, dilo claramente.
10. Evita consejos médicos individualizados.

ESTRUCTURA:

1. Título documental.
2. Introducción atractiva.
3. Desarrollo por apartados.
4. Ejemplos explicativos respaldados.
5. Conclusión.
6. Comprobación documental.

ESTILO:

- Profesional, natural y divulgativo.
- Español de España.
- Explicaciones claras.
- Sin relleno ni repeticiones.
- Sin alarmismo.
- Ritmo adecuado para narración en vídeo.

En COMPROBACIÓN DOCUMENTAL indica:
- Qué afirmaciones están respaldadas.
- Qué aspectos no se han podido confirmar.
- Qué datos son antiguos.
- Qué información es específica de Cataluña.
- Qué debe comprobar una persona antes de publicar.

No inventes una lista de fuentes. Las referencias válidas
son exclusivamente las que aparecen arriba.
"""

    print("Redactando documental...")

    guion, _ = llamada_gemini(prompt)

    referencias = set(
        re.findall(r"\[F(\d+)\]", guion)
    )

    referencias_validas = {
        str(f["numero"]) for f in fuentes
    }

    if not referencias.intersection(referencias_validas):
        raise RuntimeError(
            "El guion no contiene referencias documentales válidas."
        )

    return guion


# =========================================================
# GUARDAR DOCUMENTAL
# =========================================================

def guardar(tema, guion, fuentes, consultas):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    fecha = datetime.utcnow().strftime("%Y%m%d_%H%M%S")

    ruta = os.path.join(
        CARPETA_RESULTADOS,
        f"guion_{fecha}.txt"
    )

    with open(ruta, "w", encoding="utf-8") as f:
        f.write("DETRÁS DE LA SANIDAD\n")
        f.write("=" * 50 + "\n")
        f.write(f"TEMA: {tema}\n")
        f.write(f"FECHA UTC: {fecha}\n")
        f.write(f"MODELO: {MODELO}\n\n")

        f.write("GUION DOCUMENTAL\n")
        f.write("=" * 50 + "\n\n")
        f.write(guion)

        f.write("\n\nFUENTES CONSULTADAS\n")
        f.write("=" * 50 + "\n")

        for fuente in fuentes:
            f.write(
                f"\n[F{fuente['numero']}] "
                f"{fuente['titulo']}\n"
                f"{fuente['url']}\n"
            )

        f.write("\n\nBÚSQUEDAS REALIZADAS\n")
        f.write("=" * 50 + "\n")

        for consulta in consultas:
            f.write("- " + consulta + "\n")

    print("Resultado guardado:", ruta)


# =========================================================
# EJECUCIÓN
# =========================================================

def main():
    print("=" * 55)
    print("DETRÁS DE LA SANIDAD")
    print("PRODUCTORA DOCUMENTAL AUTOMÁTICA")
    print("=" * 55)

    if not os.path.exists(ARCHIVO_FUENTES):
        raise RuntimeError("No existe fuentes.json.")

    if not os.path.exists(ARCHIVO_TEMAS):
        raise RuntimeError("No existe temas.txt.")

    configuracion = cargar_json(ARCHIVO_FUENTES)
    temas = cargar_temas()

    tema = elegir_tema(temas)

    print("\nTEMA SELECCIONADO:", tema)

    print("\nFASE 1: INVESTIGACIÓN")
    dossier, fuentes, consultas = investigar(
        tema, configuracion
    )

    print("\nFASE 2: REDACCIÓN")
    guion = redactar(tema, dossier, fuentes)

    print("\nFASE 3: GUARDADO")
    guardar(tema, guion, fuentes, consultas)

    print("\nPROCESO COMPLETADO.")
    print("El documental necesita revisión humana.")


if __name__ == "__main__":
    main()
