"""WSGI մուտքի կետ արտադրական սերվերի համար (օր․ `gunicorn -w 3 -b 0.0.0.0:$PORT wsgi:app`)։"""
from app import create_app

app = create_app()
