
import os
import json
import random
import urllib.request
import urllib.error
from pathlib import Path
from datetime import datetime

# CONFIGURACIÓN
API_KEY = os.environ.get("GEMINI_API_KEY")
MODELO = "gemini-3.5-flash-lite"

# LEER TEMAS
archivo_temas = Path("temas.txt")

if not API_KEY:
    raise ValueError("Falta configurar la clave GEMINI_API_KEY")

if not archivo_temas.exists():
    raise FileNotFoundError("No encuentro temas.txt")

temas = [
    linea.strip()
    for linea in archivo_temas.read_text(encoding="utf-8").splitlines()
    if linea.strip()
]

if not temas:
    raise ValueError("No hay temas disponibles")

tema = random.choice(temas)

# INSTRUCCIONES PARA LA IA
prompt = f"""
Actúa como guionista profesional de un canal de
YouTube llamado Detrás de la Sanidad.

Tema: {tema}

Escribe un guion documental de aproximadamente
6 minutos, en español de España.

REQUISITOS:
- Introducción que capte la atención.
- Explicaciones claras y rigurosas.
- Desarrollo dividido en escenas.
- Narración natural para voz en off.
- Indicaciones de imágenes para cada escena.
- Conclusión y llamada a suscribirse.

IMPORTANTE:
No inventes datos, estadísticas ni referencias.
No inventes fuentes ni citas.
Si necesitas verificar un dato, indícalo
como pendiente de verificación.
Incluye al final una lista de fuentes oficiales
que se deben consultar.
"""

# ENVIAR SOLICITUD A GEMINI
url = (
    "https://generativelanguage.googleapis.com/v1beta/"
    f"models/{MODELO}:generateContent"
)

datos = {
    "contents": [
        {
            "parts": [
                {"text": prompt}
            ]
        }
    ]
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

try:
    with urllib.request.urlopen(peticion, timeout=120) as respuesta:
        resultado = json.loads(respuesta.read().decode("utf-8"))

    guion = "\n".join(
        parte["text"]
        for parte in resultado["candidates"][0]["content"]["parts"]
        if "text" in parte
    )

    carpeta = Path("resultados")
    carpeta.mkdir(exist_ok=True)

    fecha = datetime.now().strftime("%Y%m%d_%H%M")
    salida = carpeta / f"guion_{fecha}.txt"

    salida.write_text(
        f"TEMA: {tema}\n\n{guion}",
        encoding="utf-8"
    )

    print("¡GUION GENERADO!")
    print(f"Tema: {tema}")
    print(f"Archivo: {salida}")

except urllib.error.HTTPError as error:
    print("Error de Gemini:", error.code)
    print(error.read().decode("utf-8"))

except Exception as error:
    print("Error:", error)
    raise
