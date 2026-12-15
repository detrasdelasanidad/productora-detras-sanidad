
import os
import json
import random
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime, timezone

# =====================================
# CONFIGURACION
# =====================================

API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = "gemini-3.5-flash-lite"

ARCHIVO_TEMAS = Path("temas.txt")
CARPETA_RESULTADOS = Path("resultados")

# =====================================
# COMPROBAR CONFIGURACION
# =====================================

if not API_KEY:
    raise ValueError(
        "ERROR: Falta configurar GEMINI_API_KEY "
        "en GitHub Secrets."
    )

if not ARCHIVO_TEMAS.exists():
    raise FileNotFoundError(
        "ERROR: No se encuentra el archivo temas.txt"
    )

temas = [
    linea.strip()
    for linea in ARCHIVO_TEMAS.read_text(
        encoding="utf-8"
    ).splitlines()
    if linea.strip()
    and not linea.strip().startswith("#")
]

if not temas:
    raise ValueError(
        "ERROR: No hay temas disponibles en temas.txt"
    )

tema = random.choice(temas)

print("=====================================")
print("DETRAS DE LA SANIDAD")
print("GENERADOR AUTOMATICO DE GUIONES")
print("=====================================")
print(f"Tema seleccionado: {tema}")

# =====================================
# INSTRUCCIONES EDITORIALES
# =====================================

prompt = f"""
Actúa como periodista científico, documentalista
y guionista especializado en el sistema sanitario español.

CANAL: Detrás de la Sanidad
TEMA: {tema}
IDIOMA: Español de España.
DURACIÓN: Aproximadamente 6 minutos.
PÚBLICO: Público general y profesionales sanitarios.

OBJETIVO:

Crear un guion documental interesante, riguroso,
claro y profesional sobre el tema seleccionado.

El contenido debe explicar cómo funciona realmente
la sanidad en España, evitando exageraciones.

REGLAS DE RIGOR SANITARIO:

1. No inventes estadísticas, porcentajes,
fechas, leyes, estudios ni resultados científicos.

2. No inventes nombres de documentos,
autores, publicaciones ni enlaces web.

3. No presentes como universal un procedimiento
que puede variar entre hospitales o comunidades autónomas.

4. Diferencia claramente entre normativa,
recomendaciones profesionales y prácticas habituales.

5. Si no estás seguro de un dato, indica:
[PENDIENTE DE VERIFICACIÓN].

6. No inventes testimonios ni casos clínicos reales.

7. No des instrucciones médicas individualizadas,
dosis ni consejos de automedicación.

8. Utiliza un lenguaje natural, preciso y comprensible.

9. No presentes las sugerencias de fuentes como
si ya hubieran sido consultadas.

ESTRUCTURA OBLIGATORIA:

1. TÍTULO:
Un título atractivo, claro y sin sensacionalismo.

2. INTRODUCCIÓN:
Un gancho que despierte curiosidad.

3. DESARROLLO:
Divide el contenido en escenas con tiempos aproximados.

4. VOZ EN OFF:
Narración natural, fluida y profesional.
Evita frases repetitivas y listas interminables.

5. INDICACIONES VISUALES:
Describe qué imágenes, planos, gráficos
y transiciones acompañarían cada escena.

6. CONCLUSIÓN:
Resume lo más importante.

7. CIERRE:
Invita a dar me gusta, compartir y suscribirse
a Detrás de la Sanidad.

8. REVISIÓN EDITORIAL:
Incluye una lista de afirmaciones que requieren
comprobación antes de publicar.

9. FUENTES PARA CONSULTAR:
Sugiere instituciones oficiales y documentos
que podrían ayudar a verificar el contenido.
No inventes títulos ni enlaces.

FUENTES PRIORITARIAS PARA CONSULTAR:

- Ministerio de Sanidad de España.
- Agencia Española de Medicamentos y Productos Sanitarios.
- Organización Mundial de la Salud.
- Servicio de Salud de cada comunidad autónoma.
- Departament de Salut de Catalunya.
- Instituto para el Uso Seguro de los Medicamentos.
- Sociedad Española de Farmacia Hospitalaria.
- Consejo General de Enfermería.
- Publicaciones científicas revisadas por pares.

IMPORTANTE:

No afirmes que has consultado fuentes externas.
No inventes referencias bibliográficas.
No rellenes lagunas de información con suposiciones.

El resultado debe parecer un documental sanitario
profesional, no un texto genérico generado por IA.
"""

# =====================================
# CONEXION CON GEMINI
# =====================================

url = (
    "https://generativelanguage.googleapis.com/v1beta/"
    f"models/{MODELO}:generateContent"
)

datos = {
    "contents": [
        {
            "role": "user",
            "parts": [
                {
                    "text": prompt
                }
            ]
        }
    ],
    "generationConfig": {
        "maxOutputTokens": 8192
    }
}

peticion = urllib.request.Request(
    url,
    data=json.dumps(datos).encode("utf-8"),
    headers={
        "Content-Type": "application/json",
        "x-goog-api-key": API_KEY
    },
    method="POST"
)

# =====================================
# GENERAR EL GUION
# =====================================

try:

    print("Conectando con Gemini...")

    with urllib.request.urlopen(
        peticion,
        timeout=180
    ) as respuesta:

        resultado = json.loads(
            respuesta.read().decode("utf-8")
        )

    candidatos = resultado.get("candidates", [])

    if not candidatos:
        raise ValueError(
            "Gemini no ha generado ningún resultado. "
            "Comprueba los límites de la API."
        )

    candidato = candidatos[0]

    partes = candidato.get(
        "content", {}
    ).get("parts", [])

    guion = "\n".join(
        parte["text"]
        for parte in partes
        if "text" in parte
    )

    if not guion.strip():
        raise ValueError(
            "El guion está vacío o la respuesta ha sido bloqueada."
        )

    # =================================
    # CREAR ARCHIVO
    # =================================

    CARPETA_RESULTADOS.mkdir(
        parents=True,
        exist_ok=True
    )

    fecha = datetime.now(
        timezone.utc
    ).strftime("%Y%m%d_%H%M%S")

    nombre_archivo = (
        f"guion_{fecha}.txt"
    )

    salida = (
        CARPETA_RESULTADOS / nombre_archivo
    )

    contenido = f"""
DETRAS DE LA SANIDAD
=====================================

TEMA: {tema}
FECHA DE GENERACION: {fecha}
MODELO: {MODELO}

=====================================
GUION DOCUMENTAL
=====================================

{guion}

=====================================
AVISO DE VERIFICACION EDITORIAL
=====================================

Este guion es un borrador generado mediante IA.

Las afirmaciones sanitarias, estadísticas,
fechas, leyes y procedimientos deben comprobarse
con fuentes oficiales antes de publicar.

Las fuentes sugeridas en el guion no implican
que hayan sido consultadas ni verificadas.

No publicar sin revisión editorial humana.
"""

    salida.write_text(
        contenido,
        encoding="utf-8"
    )

    # =================================
    # INFORMACION FINAL
    # =================================

    print("")
    print("=====================================")
    print("GUION GENERADO CORRECTAMENTE")
    print("=====================================")
    print(f"Tema: {tema}")
    print(f"Archivo: {salida}")
    print("Estado: Pendiente de revisión humana")
    print("")

except urllib.error.HTTPError as error:

    detalle = error.read().decode(
        "utf-8",
        errors="replace"
    )

    print("ERROR DE GEMINI")
    print(f"Codigo HTTP: {error.code}")
    print(detalle)

    raise

except urllib.error.URLError as error:

    print("ERROR DE CONEXION")
    print(str(error))

    raise

except Exception as error:

    print("ERROR AL GENERAR EL GUION")
    print(str(error))

    raise
