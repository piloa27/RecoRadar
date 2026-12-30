"""Configuración de gunicorn (servidor de producción en Linux, p. ej. Render).

gunicorn lee este archivo solo: el comando de arranque es `gunicorn wsgi:app`.
"""
import os

# Render indica el puerto en PORT (10000 por defecto) y exige escuchar en 0.0.0.0.
bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"

# Un solo proceso con varios hilos: entra en los 512 MB del plan gratuito y
# mantiene dentro de un mismo proceso el límite de 1 consulta/segundo a Nominatim.
workers = 1
threads = 4
timeout = 60

accesslog = "-"  # a la salida estándar, que es lo que muestra el hosting
