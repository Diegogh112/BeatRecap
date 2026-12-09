FROM python:3.11-slim

# Instalar dependencias del sistema (ffmpeg incluido)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copiar dependencias primero para cachear la capa
COPY requirements.txt .

# Instalar sin imageio-ffmpeg (usamos el ffmpeg del sistema)
RUN pip install --no-cache-dir -r requirements.txt

# Copiar el resto del código
COPY . .

# Crear carpeta tmp
RUN mkdir -p tmp

# Usar el ffmpeg del sistema en lugar del de imageio-ffmpeg
ENV FFMPEG_BIN=ffmpeg

EXPOSE 8000

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
