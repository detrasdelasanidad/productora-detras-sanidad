
import os
import re
import io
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
MAXIMO_CARACTERES = 14000
TIMEOUT = 30

API_URL = (
    "https://generativelanguage.googleapis.com/"
    f"v1beta/models/{MODELO}:generateContent"
)


# =========================================================
# EXTRACCION DE TEXTO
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


def extraer_html(contenido):
    parser = ExtractorHTML()
    parser.feed(contenido)
    return " ".join(parser.textos)


def limpiar_texto(texto):
    texto = re.sub(r"\s+", " ", texto)
    return texto.strip()


# =========================================================
# ARCHIVOS
# =========================================================

def cargar_json(ruta):
    with open(ruta, "r", encoding="utf-8") as archivo:
        return json.load(archivo)


def cargar_temas():
    with open(ARCHIVO_TEMAS, "r", encoding="utf-8") as archivo:
        temas = [x.strip() for x in archivo if x.strip()]

    if not temas:
        raise RuntimeError("No hay temas en temas.txt.")

    return temas


def guardar_texto(ruta, contenido):
    with open(ruta, "w", encoding="utf-8") as archivo:
        archivo.write(contenido)


# =========================================================
# DOMINIOS AUTORIZADOS
# =========================================================

def normalizar_dominio(url):
    dominio = (urlparse(url).hostname or "").lower()
    return dominio.removeprefix("www.")


def dominio_autorizado(url, permitidos):
    dominio = normalizar_dominio(url)

    for permitido in permitidos:
        permitido = permitido.lower().removeprefix("www.")

        if dominio == permitido or dominio.endswith("." + permitido):
            return True

    return False


# =========================================================
# CONEXION GEMINI
# =========================================================

def llamada_gemini(texto):
    if not API_KEY:
        raise RuntimeError("Falta GEMINI_API_KEY.")

    datos = {
        "contents": [{
            "role": "user",
            "parts": [{"text": texto}]
        }],
        "generationConfig": {
            "temperature": 0.15,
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
            f"Error Gemini HTTP {error.code}: {detalle[:1500]}"
        )

    except Exception as error:
        raise RuntimeError(
            f"Error de conexion con Gemini: {error}"
        )

    candidatos = resultado.get("candidates", [])

    if not candidatos:
        raise RuntimeError("Gemini no ha devuelto contenido.")

    partes = candidatos[0].get(
        "content", {}
    ).get("parts", [])

    respuesta = "\n".join(
        parte.get("text", "")
        for parte in partes
        if parte.get("text")
    ).strip()

    if not respuesta:
        raise RuntimeError("Gemini ha devuelto texto vacio.")

    return respuesta


# =========================================================
# ELEGIR TEMA SIN REPETIR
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

    raise RuntimeError("Todos los temas ya tienen un resultado.")


# =========================================================
# FUENTES ESPECIFICAS DEL EPISODIO
# =========================================================

def obtener_fuentes_especificas(tema, configuracion):
    fuentes = []

    for fuente in configuracion.get("fuentes_iniciales", []):
        if fuente.get("tema", "").strip().lower() != tema.lower():
            continue

        fuentes.append({
            "nombre": fuente.get("nombre", ""),
            "organismo": fuente.get("organismo", ""),
            "url": fuente.get("url", ""),
            "tipo": fuente.get("tipo", ""),
            "advertencia": fuente.get("advertencia", "")
        })

    # No se utilizan las fuentes_generales como pruebas.
    # Son directorios generales, no documentos especificos.

    resultado = []
    urls_vistas = set()

    for fuente in fuentes:
        url = fuente["url"]

        if (
            url.startswith("https://")
            and url not in urls_vistas
        ):
            urls_vistas.add(url)
            resultado.append(fuente)

    return resultado


# =========================================================
# DESCARGA DE DOCUMENTOS
# =========================================================

def descargar_documento(fuente, permitidos):
    url = fuente["url"]

    if not dominio_autorizado(url, permitidos):
        print("Dominio no autorizado:", url)
        return None

    print("Consultando documento:", fuente["nombre"])

    peticion = urllib.request.Request(
        url,
        headers={
            "User-Agent": "DetrasDeLaSanidad/2.0",
            "Accept": "text/html,application/pdf"
        }
    )

    try:
        with urllib.request.urlopen(
            peticion, timeout=TIMEOUT
        ) as respuesta:

            url_final = respuesta.geturl()

            if not dominio_autorizado(url_final, permitidos):
                print("Redireccion fuera de dominios autorizados.")
                return None

            contenido = respuesta.read(4 * 1024 * 1024)

            tipo = respuesta.headers.get(
                "Content-Type", ""
            ).lower()

    except Exception as error:
        print("Error descargando documento:", error)
        return None

    texto = ""

    es_pdf = (
        "pdf" in tipo
        or url_final.lower().endswith(".pdf")
        or contenido.startswith(b"%PDF")
    )

    if es_pdf:
        try:
            from pypdf import PdfReader

            lector = PdfReader(io.BytesIO(contenido))

            for pagina in lector.pages[:30]:
                texto += (pagina.extract_text() or "") + "\n"

        except Exception as error:
            print("Error leyendo PDF:", error)
            return None

    else:
        try:
            html = contenido.decode(
                "utf-8", errors="replace"
            )
            texto = extraer_html(html)

        except Exception as error:
            print("Error leyendo pagina:", error)
            return None

    texto = limpiar_texto(texto)

    if len(texto) < 500:
        print("Documento demasiado corto. Se descarta.")
        return None

    return {
        "nombre": fuente["nombre"],
        "organismo": fuente["organismo"],
        "url": url_final,
        "tipo": fuente["tipo"],
        "advertencia": fuente["advertencia"],
        "contenido": texto[:MAXIMO_CARACTERES]
    }


# =========================================================
# COMPROBACION DE REFERENCIAS
# =========================================================

def comprobar_referencias(texto, cantidad_fuentes):
    utilizadas = set(
        int(x)
        for x in re.findall(r"\[F(\d+)\]", texto)
    )

    validas = set(range(1, cantidad_fuentes + 1))

    invalidas = utilizadas - validas

    if invalidas:
        raise RuntimeError(
            f"Hay referencias inexistentes: {sorted(invalidas)}"
        )

    if len(utilizadas) < MINIMO_FUENTES:
        raise RuntimeError(
            "El texto no utiliza al menos dos fuentes distintas."
        )

    return sorted(utilizadas)


# =========================================================
# INVESTIGACION
# =========================================================

def investigar(tema, configuracion):
    permitidos = configuracion.get(
        "canales_oficiales", []
    )

    if not permitidos:
        raise RuntimeError("No hay dominios oficiales configurados.")

    candidatas = obtener_fuentes_especificas(
        tema, configuracion
    )

    print("Fuentes especificas registradas:", len(candidatas))

    if len(candidatas) < MINIMO_FUENTES:
        raise RuntimeError(
            "Este episodio no tiene suficientes fuentes especificas "
            "registradas. No se utilizaran paginas generales para "
            "simular una investigacion."
        )

    documentos = []

    for fuente in candidatas:
        documento = descargar_documento(fuente, permitidos)

        if documento:
            documentos.append(documento)

        if len(documentos) >= MAXIMO_FUENTES:
            break

    if len(documentos) < MINIMO_FUENTES:
        raise RuntimeError(
            "No se han podido descargar dos documentos especificos "
            "y utilizables. No se generara el documental."
        )

    for i, documento in enumerate(documentos, start=1):
        documento["numero"] = i

    bloques = []

    for documento in documentos:
        bloques.append(f"""
[F{documento['numero']}]
TITULO: {documento['nombre']}
ORGANISMO: {documento['organismo']}
TIPO: {documento['tipo']}
URL: {documento['url']}
ADVERTENCIA: {documento['advertencia']}

CONTENIDO EXTRAIDO:
{documento['contenido']}
""")

    material = "\n\n".join(bloques)

    prompt = f"""
Actua como investigador documental especializado en sanidad
española y catalana.

TEMA: {tema}

DOCUMENTOS OFICIALES DESCARGADOS:
{material}

Elabora un DOSSIER DE INVESTIGACION basado exclusivamente
en los documentos anteriores.

REGLAS OBLIGATORIAS:

1. No inventes datos, cifras, leyes ni fechas.
2. No presentes una cifra antigua como actual.
3. Indica el año de cada estadistica cuando aparezca.
4. Distingue España de Cataluña.
5. Distingue normativa de recomendaciones.
6. No atribuyas a una fuente informacion que no contiene.
7. No uses conocimiento externo como si estuviera demostrado.
8. No inventes referencias.
9. Si falta informacion, dilo expresamente.
10. Cada afirmacion importante debe llevar [F1], [F2], etc.
11. No confundas la fecha de consulta con la fecha de publicacion.
12. Si no puedes determinar la fecha de un dato, indicalo.

ESTRUCTURA:

A. Resumen del tema.
B. Hechos documentados.
C. Datos y estadisticas con sus fechas.
D. Normativa y recomendaciones.
E. Informacion especifica de Cataluña.
F. Informacion aplicable al conjunto de España.
G. Aspectos que no se han podido confirmar.
H. Fuentes que respaldan cada apartado.

No redactes todavia el documental.
"""

    print("Gemini esta analizando los documentos...")
    dossier = llamada_gemini(prompt)

    comprobar_referencias(dossier, len(documentos))

    return dossier, documentos


# =========================================================
# REDACCION DEL DOCUMENTAL
# =========================================================

def redactar(tema, dossier, documentos):
    lista = "\n".join(
        f"[F{x['numero']}] {x['nombre']} | "
        f"{x['organismo']} | {x['url']}"
        for x in documentos
    )

    prompt = f"""
Eres el guionista de DETRAS DE LA SANIDAD,
un proyecto documental sobre el sistema sanitario español.

TEMA:
{tema}

DOSSIER DE INVESTIGACION:
{dossier}

DOCUMENTOS DISPONIBLES:
{lista}

Redacta un documental de entre 5 y 8 minutos,
en español natural de España.

ESTRUCTURA:

1. Titulo riguroso y atractivo.
2. Introduccion con gancho.
3. Desarrollo dividido en apartados.
4. Ejemplos explicativos.
5. Conclusion.
6. Comprobacion documental.
7. Fuentes consultadas.

REGLAS DE CALIDAD:

- No inventes estadisticas ni cifras.
- No presentes datos de 2007 como actuales.
- No inventes testimonios ni declaraciones.
- No inventes protocolos clinicos.
- No confundas recomendaciones con obligaciones legales.
- No generalices Cataluña a toda España.
- Utiliza [F1], [F2], etc. para respaldar afirmaciones.
- Las cifras deben llevar su año.
- Si una afirmacion no esta documentada, no la presentes
  como un hecho.
- No añadas bibliografia que no este en los documentos.
- No uses lenguaje sensacionalista.
- No des consejos medicos personalizados.

En la comprobacion documental explica:
- Que afirmaciones estan respaldadas.
- Que datos son antiguos.
- Que aspectos no se han confirmado.
- Que informacion es especifica de Cataluña.
- Que debe revisarse antes de publicar.

No afirmes que has comprobado informacion que no aparece
en los documentos.
"""

    print("Redactando documental...")
    guion = llamada_gemini(prompt)

    comprobar_referencias(guion, len(documentos))

    return guion


# =========================================================
# REVISION AUTOMATICA DE CALIDAD
# =========================================================

def revisar_calidad(tema, guion, dossier, documentos):
    lista = "\n".join(
        f"[F{x['numero']}] {x['nombre']} - {x['url']}"
        for x in documentos
    )

    prompt = f"""
Actua como revisor de calidad documental sanitaria.

TEMA: {tema}

DOSSIER:
{dossier}

GUION:
{guion}

FUENTES DISPONIBLES:
{lista}

Revisa el guion comparando sus afirmaciones con el dossier.

Busca especialmente:
- Cifras sin respaldo.
- Datos antiguos presentados como actuales.
- Afirmaciones que no aparecen en los documentos.
- Referencias incorrectas.
- Confusion entre España y Cataluña.
- Confusion entre leyes y recomendaciones.
- Afirmaciones medicas demasiado generales.
- Conclusiones que no se desprenden de las fuentes.

Devuelve el guion completo corregido.

No añadas informacion nueva.
No inventes fuentes.
No inventes datos para rellenar apartados.
Conserva las referencias validas [F1], [F2], etc.

Al final incluye un apartado llamado INFORME DE REVISION
con los problemas encontrados y las limitaciones que siguen
pendientes de comprobacion humana.
"""

    print("Realizando revision adicional...")
    revisado = llamada_gemini(prompt)

    comprobar_referencias(revisado, len(documentos))

    return revisado


# =========================================================
# GUARDAR RESULTADO
# =========================================================

def guardar(tema, dossier, guion, documentos):
    os.makedirs(CARPETA_RESULTADOS, exist_ok=True)

    fecha = datetime.now(timezone.utc).strftime(
        "%Y%m%d_%H%M%S"
    )

    ruta = os.path.join(
        CARPETA_RESULTADOS,
        f"guion_{fecha}.txt"
    )

    partes = [
        "DETRAS DE LA SANIDAD",
        "=" * 55,
        f"TEMA: {tema}",
        f"FECHA UTC: {fecha}",
        f"MODELO: {MODELO}",
        "",
        "DOSSIER DE INVESTIGACION",
        "=" * 55,
        dossier,
        "",
        "GUION DOCUMENTAL REVISADO",
        "=" * 55,
        guion,
        "",
        "DOCUMENTOS DESCARGADOS",
        "=" * 55
    ]

    for documento in documentos:
        partes.append(
            f"\n[F{documento['numero']}] {documento['nombre']}\n"
            f"Organismo: {documento['organismo']}\n"
            f"Tipo: {documento['tipo']}\n"
            f"URL: {documento['url']}\n"
            f"Advertencia: {documento['advertencia']}\n"
        )

    guardar_texto(ruta, "\n".join(partes))

    print("Archivo guardado:", ruta)


# =========================================================
# PROCESO PRINCIPAL
# =========================================================

def main():
    print("=" * 55)
    print("DETRAS DE LA SANIDAD")
    print("PRODUCTORA DOCUMENTAL - VERSION MEJORADA")
    print("=" * 55)

    if not API_KEY:
        raise RuntimeError("No se encuentra GEMINI_API_KEY.")

    configuracion = cargar_json(ARCHIVO_FUENTES)
    temas = cargar_temas()

    tema = elegir_tema(temas)

    print("\nTEMA:", tema)

    print("\nFASE 1: INVESTIGACION DOCUMENTAL")
    dossier, documentos = investigar(tema, configuracion)

    print("\nFASE 2: REDACCION")
    guion = redactar(tema, dossier, documentos)

    print("\nFASE 3: REVISION DE CALIDAD")
    guion = revisar_calidad(
        tema, guion, dossier, documentos
    )

    print("\nFASE 4: GUARDADO")
    guardar(tema, dossier, guion, documentos)

    print("\nPROCESO COMPLETADO.")
    print("REQUIERE REVISION HUMANA ANTES DE PUBLICAR.")


if __name__ == "__main__":
    main()
