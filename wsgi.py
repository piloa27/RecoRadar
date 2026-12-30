"""Punto de entrada: `flask run` (ver .flaskenv) o cualquier servidor WSGI."""
from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run()
