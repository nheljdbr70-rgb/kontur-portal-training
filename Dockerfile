# Учебный портал «Контур»: только серверная основа и клиентская вёрстка.
# Внешние зависимости не устанавливаются: server.py и docker-entrypoint.py
# работают на стандартной библиотеке Python.
FROM python:3.12-slim

WORKDIR /app

# В образ попадают только исходники. База, почтовый ящик и секреты не копируются.
COPY server.py docker-entrypoint.py ./
COPY web ./web

EXPOSE 8775

ENTRYPOINT ["python", "docker-entrypoint.py"]