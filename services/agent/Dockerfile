FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY drugpaper ./drugpaper
COPY config ./config
COPY prompts ./prompts
COPY skills ./skills
RUN pip install --no-cache-dir .
EXPOSE 8000
CMD ["drugpaper", "serve", "--host", "0.0.0.0", "--port", "8000"]
