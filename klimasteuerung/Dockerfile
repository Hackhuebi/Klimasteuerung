FROM python:3.12-alpine
RUN apk add --no-cache tzdata
COPY app /app
CMD [ "python3", "-u", "/app/main.py" ]
