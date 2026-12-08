# The Brushwork helper in a container: Python with numpy and OpenCV, and ffmpeg.
# The app's files aren't copied in: compose.yaml maps the project folder to /app, so an update
# only needs a restart.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-numpy python3-opencv ffmpeg \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app/helper
EXPOSE 8777
CMD ["python3", "brushwork.py", "serve"]
