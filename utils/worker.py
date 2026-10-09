"""Пул потоков для обработки апдейтов MAX.

psycopg2 и redis-py синхронные: их вызовы блокируют поток. Если выполнять их
прямо в главном event loop aiohttp, один медленный запрос к БД (или исчерпание
пула соединений) останавливает весь сервер, а MAX ждёт ответ 200 не дольше
30 секунд — иначе присылает апдейт повторно (до 10 ретраев, потом отписка).

Поэтому каждый апдейт обрабатывается в отдельном потоке, у которого есть
собственный event loop и собственный HTTP-клиент MAX: сессия aiohttp привязана
к создавшему её loop, поэтому делить её между потоками нельзя.
Главный loop остаётся свободным и отвечает MAX немедленно.
"""
import asyncio
import logging
import queue
import threading
from typing import Awaitable, Callable, Optional

logger = logging.getLogger("bot.worker")

Handler = Callable[..., Awaitable[None]]


class UpdateWorkers:
    """Очередь апдейтов и пул потоков с постоянными event loop."""

    def __init__(
        self,
        api_factory: Callable[[], object],
        max_workers: int = 4,
        max_pending: int = 64,
    ):
        self._api_factory = api_factory
        self._max_workers = max(1, max_workers)
        self._max_pending = max_pending
        self._queue: "queue.Queue[Optional[tuple[Handler, tuple]]]" = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._pending = 0
        self._stopping = False

    # --- управление ---

    def start(self) -> None:
        for i in range(self._max_workers):
            t = threading.Thread(target=self._worker, name=f"update-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 5.0) -> None:
        """Останавливает воркеры: они дожидаются текущего апдейта и закрывают сессию."""
        with self._lock:
            self._stopping = True
        for _ in self._threads:
            self._queue.put(None)
        for t in self._threads:
            t.join(timeout=timeout)

    @property
    def pending(self) -> int:
        with self._lock:
            return self._pending

    # --- постановка задачи ---

    def submit(self, handler: Handler, *args) -> bool:
        """Ставит апдейт в очередь. False — если очередь переполнена (backpressure)."""
        with self._lock:
            if self._stopping:
                return False
            if self._pending >= self._max_pending:
                logger.error(
                    "Очередь апдейтов переполнена (%s в работе), апдейт пропущен", self._pending
                )
                return False
            self._pending += 1
        self._queue.put((handler, args))
        return True

    # --- воркер ---

    def _worker(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        api = self._api_factory()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                handler, args = item
                try:
                    loop.run_until_complete(handler(api, *args))
                except Exception:
                    logger.exception("Ошибка обработки апдейта в воркере")
                finally:
                    with self._lock:
                        self._pending -= 1
        finally:
            try:
                loop.run_until_complete(api.close())
            except Exception:
                logger.exception("Не удалось закрыть HTTP-сессию воркера")
            loop.close()
