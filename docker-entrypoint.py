#!/usr/bin/env python3
"""Точка входа контейнера: запуск server.py и потоковый TCP-переходник.

Только стандартная библиотека. Переходник копирует байты в обе стороны и не
разбирает HTTP: заголовки, cookie и тело запроса остаются без изменений.
"""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
DB = APP / "runtime" / "portal.sqlite3"
BUFFER = 65536
STARTUP_TIMEOUT = 30.0


def read_port():
    """Порт из окружения; по умолчанию 8775, как у server.py."""
    raw = os.environ.get("PORT", "").strip()
    if not raw:
        return 8775
    try:
        port = int(raw)
    except ValueError:
        sys.exit(f"Переменная PORT должна быть числом, получено: {raw!r}")
    if not 1024 <= port <= 65535:
        sys.exit(f"PORT должен быть от 1024 до 65535, получено: {port}")
    return port


def pump(source, destination):
    """Копирует байты до конца потока. Заголовки не читаются и не меняются."""
    try:
        while True:
            chunk = source.recv(BUFFER)
            if not chunk:
                break
            destination.sendall(chunk)
    except OSError:
        pass


def close(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def connect_upstream(port, timeout=STARTUP_TIMEOUT):
    """Подключение к server.py с повтором: сервер может ещё подниматься."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=5)
        except OSError:
            time.sleep(0.2)
    return None


def handle(client, port):
    upstream = connect_upstream(port)
    if upstream is None:
        close(client)
        return
    back = threading.Thread(target=pump, args=(upstream, client), daemon=True)
    back.start()
    pump(client, upstream)
    close(client)
    close(upstream)


def wait_for_server(port, child, timeout=STARTUP_TIMEOUT):
    """Ждёт, пока server.py займёт 127.0.0.1:port.

    Без этого ожидания порядок занятия порта не определён: если переходник
    успеет занять 0.0.0.0:port первым, server.py получит «Порт занят»
    и контейнер завершится.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def listen(port):
    """Занимает порт для приёма внешних подключений.

    Вызывается после того, как server.py уже слушает 127.0.0.1:port. На Linux
    0.0.0.0:port в этом случае занят (Errno 98), поэтому при конфликте
    переходник занимает адрес самого контейнера: Docker публикует порт
    именно на него, а 127.0.0.1 остаётся за server.py.
    """
    candidates = ["0.0.0.0"]
    try:
        address = socket.gethostbyname(socket.gethostname())
        if address and not address.startswith("127."):
            candidates.append(address)
    except OSError:
        pass
    for address in candidates:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((address, port))
            sock.listen(128)
            return sock, address
        except OSError:
            sock.close()
    return None, None


def main():
    # docker run --rm <образ> <команда> выполняет команду вместо портала.
    if len(sys.argv) > 1:
        os.execvp(sys.argv[1], sys.argv[1:])

    port = read_port()

    if not DB.is_file():
        sys.exit(
            "Нет базы данных runtime/portal.sqlite3.\n"
            "При первом запуске server.py спрашивает учебный пароль в терминале,\n"
            "а контейнер этого сделать не может и иначе ждал бы запроса навсегда.\n"
            "Создайте базу на хосте: python server.py --port 8775\n"
            "и введите учебный пароль, затем повторите docker compose up -d."
        )

    child = subprocess.Popen(
        [sys.executable, str(APP / "server.py"), "--port", str(port)],
        cwd=str(APP),
    )

    stopping = threading.Event()

    def request_stop(signum, frame):
        stopping.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    if not wait_for_server(port, child):
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
        sys.exit(f"server.py не принял подключений на 127.0.0.1:{port}. См. вывод выше.")

    listener, address = listen(port)
    if listener is None:
        child.terminate()
        child.wait(timeout=10)
        sys.exit(f"Не удалось занять порт {port}: он уже используется.")

    print(f"Переходник: {address}:{port} -> 127.0.0.1:{port}", flush=True)

    listener.settimeout(0.5)
    try:
        while not stopping.is_set():
            if child.poll() is not None:
                break
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=handle, args=(client, port), daemon=True).start()
    finally:
        listener.close()
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)

    # Останов по SIGTERM/SIGINT считается штатным: код 0, а не -15 от server.py.
    if stopping.is_set():
        return 0
    code = child.returncode
    return code if isinstance(code, int) and code > 0 else 0


if __name__ == "__main__":
    sys.exit(main())