"""Тесты пула воркеров, который убирает блокирующие вызовы из главного event loop."""
import threading
import time

from utils.worker import UpdateWorkers


class FakeAPI:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def _factory(created):
    def make():
        api = FakeAPI()
        created.append(api)
        return api
    return make


def test_handler_runs_in_worker_thread_and_api_is_closed():
    created = []
    done = threading.Event()
    seen = {}

    async def handler(api, payload):
        seen["thread"] = threading.current_thread().name
        seen["payload"] = payload
        done.set()

    workers = UpdateWorkers(_factory(created), max_workers=1)
    workers.start()
    try:
        assert workers.submit(handler, {"update": 1}) is True
        assert done.wait(timeout=5), "апдейт не был обработан"
        assert seen["payload"] == {"update": 1}
        assert seen["thread"].startswith("update-")
        # счётчик уменьшается после того, как обработчик завершился
        deadline = time.time() + 5
        while workers.pending and time.time() < deadline:
            time.sleep(0.01)
        assert workers.pending == 0
    finally:
        workers.stop()

    assert created and created[0].closed is True


def test_handler_error_does_not_kill_worker():
    ok = threading.Event()

    async def boom(api, _):
        raise RuntimeError("падение обработчика")

    async def fine(api, _):
        ok.set()

    workers = UpdateWorkers(_factory([]), max_workers=1)
    workers.start()
    try:
        assert workers.submit(boom, None) is True
        assert workers.submit(fine, None) is True
        assert ok.wait(timeout=5), "воркер умер после ошибки в апдейте"
    finally:
        workers.stop()


def test_backpressure_drops_extra_updates():
    release = threading.Event()
    started = threading.Event()

    async def slow(api, _):
        started.set()
        release.wait(timeout=5)

    workers = UpdateWorkers(_factory([]), max_workers=1, max_pending=1)
    workers.start()
    try:
        assert workers.submit(slow, None) is True
        assert started.wait(timeout=5)
        # Очередь заполнена: следующий апдейт отбрасывается, а не копится без предела
        assert workers.submit(slow, None) is False
    finally:
        release.set()
        workers.stop()
