"""Cache TTL compartido entre los workers de gunicorn del mismo contenedor.

`TTLCache` vive en la memoria de cada worker: con 4 workers, un cálculo caro se
repite hasta 4 veces dentro del TTL, y dos pedidos simultáneos que caen en
workers distintos lo corren en paralelo. Contra una base chica (S0) eso satura
la CPU y multiplica el tiempo de todos.

Acá el valor se guarda además en un archivo del directorio temporal, que todos
los workers ven, y `lock()` serializa el cálculo entre procesos: lo hace uno y
el resto lo lee. Si el disco o el lock fallan, degrada a cache en memoria.

Solo para valores planos (sets, dicts, dataclasses) armados por esta app: se
serializan con pickle. El contenedor se recrea en cada deploy, así que no hay
archivos de una versión anterior del código.
"""
import hashlib
import logging
import os
import pickle
import tempfile
import threading
import time
from contextlib import contextmanager
from typing import Any, Optional

try:  # no existe en Windows (dev): ahí queda solo el lock entre threads
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

logger = logging.getLogger(__name__)

_CLEARED = ".cleared"  # su mtime cambia en cada `clear()`


class SharedTTLCache:
    def __init__(self, name: str, ttl_seconds: float, namespace: str = "", max_entries: int = 200,
                 stale_seconds: float = 0.0):
        """`namespace` separa instalaciones que comparten máquina (p.ej. un
        backend local contra SQLite y otro contra otra base).

        `stale_seconds`: cuánto más allá del TTL se conserva un valor vencido
        para que `get_or_build` lo sirva mientras se recalcula en segundo plano.
        `get()` nunca devuelve vencidos."""
        self.ttl_seconds = ttl_seconds
        self.stale_seconds = stale_seconds
        self._refreshing: set[tuple] = set()
        self._refresh_guard = threading.Lock()
        self._held = threading.local()
        self._seen_mtime: dict[tuple, int] = {}  # mtime del archivo ya cargado en memoria, por key
        self.max_entries = max_entries
        digest = hashlib.sha1(namespace.encode()).hexdigest()[:10]
        self._dir = os.path.join(tempfile.gettempdir(), f"espert-trade-cache-{name}-{digest}")
        self._memory: dict[tuple, tuple[float, Any]] = {}
        self._thread_lock = threading.Lock()
        self._disk_off = False  # el disco falló una vez: se sigue solo en memoria
        self._seen_generation = 0

    def _generation(self) -> int:
        """Cambia cada vez que CUALQUIER worker llama a `clear()`: es la marca
        con la que los demás se enteran de que lo que tienen en memoria ya no
        vale (sin esto seguían sirviéndolo hasta el TTL)."""
        try:
            return os.stat(os.path.join(self._dir, _CLEARED)).st_mtime_ns
        except OSError:
            return 0

    def _sync_generation(self) -> None:
        generation = self._generation()
        if generation != self._seen_generation:
            self._seen_generation = generation
            self._memory.clear()
            self._seen_mtime.clear()

    def _clock(self) -> float:
        """Reloj de pared (no monotónico): tiene que valer entre procesos."""
        return time.time()

    def _fresh(self, written_at: float) -> bool:
        return 0 <= self._clock() - written_at <= self.ttl_seconds

    def _kept(self, written_at: float) -> bool:
        """Vigente o vencido pero todavía servible mientras se recalcula."""
        return 0 <= self._clock() - written_at <= self.ttl_seconds + self.stale_seconds

    def _path(self, key: tuple) -> str:
        return os.path.join(self._dir, hashlib.sha1(repr(key).encode()).hexdigest() + ".pkl")

    def _disable_disk(self, why: str) -> None:
        if not self._disk_off:  # se avisa una sola vez, no en cada request
            self._disk_off = True
            logger.warning("shared_cache: sin disco, queda en memoria por worker (%s)", why, exc_info=True)

    def _disk_ready(self) -> bool:
        if self._disk_off:
            return False
        try:
            os.makedirs(self._dir, mode=0o700, exist_ok=True)
            # Solo se confía en una carpeta propia: de ahí se leen pickles.
            if hasattr(os, "getuid") and os.stat(self._dir).st_uid != os.getuid():
                raise PermissionError(f"{self._dir} es de otro usuario")
            return True
        except Exception:
            self._disable_disk("no se pudo preparar la carpeta")
            return False

    def get(self, key: tuple) -> Optional[Any]:
        """No toma locks: se puede llamar antes de `lock()` como camino rápido."""
        entry = self._load(key)
        return entry[1] if entry is not None and self._fresh(entry[0]) else None

    def peek(self, key: tuple) -> Optional[Any]:
        """El valor vigente o el vencido-conservado, sin recalcular nada."""
        entry = self._load(key)
        return entry[1] if entry is not None else None

    def get_or_refresh(self, key: tuple, build, *, lock_timeout: float = 120.0) -> Optional[Any]:
        """Como `get()`, pero si solo queda el vencido lo devuelve YA y lanza el
        recálculo en segundo plano. None si no hay nada: ahí calcula quien llama
        (con su `lock()`), que puede necesitar la sesión del request.

        `build()` corre en otro thread: no debe usar la sesión de DB del request."""
        entry = self._load(key)
        if entry is None:
            return None
        if not self._fresh(entry[0]):
            self._refresh_in_background(key, build, lock_timeout)
        return entry[1]

    def _load(self, key: tuple) -> Optional[tuple[float, Any]]:
        """`(escrito_en, valor)` vigente o vencido-conservado, o None. Si lo que
        hay en memoria venció, mira el disco: otro worker pudo haberlo renovado."""
        if not self._disk_off:
            self._sync_generation()
        entry = self._memory.get(key)
        if entry is not None:
            if self._fresh(entry[0]):
                return entry
            if not self._kept(entry[0]):
                self._memory.pop(key, None)
                entry = None
        if self._disk_off:
            return entry
        path = self._path(key)
        try:
            mtime = os.stat(path).st_mtime_ns
            if entry is not None and self._seen_mtime.get(key) == mtime:
                return entry  # el archivo es el que ya tenemos en memoria: no se relee
            with open(path, "rb") as fh:
                written_at, stored_key, value = pickle.load(fh)
        except FileNotFoundError:
            return entry
        except Exception:  # archivo a medio escribir o ilegible: se recalcula
            logger.warning("shared_cache: no se pudo leer %s", key, exc_info=True)
            return entry
        if stored_key != key or not self._kept(written_at):
            return entry
        self._seen_mtime[key] = mtime
        if entry is not None and entry[0] >= written_at:
            return entry
        self._remember(key, written_at, value)
        return (written_at, value)

    def get_or_build(self, key: tuple, build, *, lock_timeout: float = 120.0, allow_stale: bool = True):
        """El valor vigente; si venció pero se conserva (`stale_seconds`), el
        vencido YA y un recálculo en segundo plano; si no hay nada, lo calcula
        acá (una sola vez entre threads y workers) y espera.

        `build()` no recibe nada y puede correr en otro thread: no debe usar la
        sesión de DB del request."""
        entry = self._load(key)
        if entry is not None:
            if self._fresh(entry[0]):
                return entry[1]
            if allow_stale:
                self._refresh_in_background(key, build, lock_timeout)
                return entry[1]
        return self._build_locked(key, build, lock_timeout)

    def _build_locked(self, key: tuple, build, lock_timeout: float, require_lock: bool = False):
        """`require_lock`: si no se consiguió la exclusión (quien calcula tarda
        más que `lock_timeout`), NO calcular en paralelo y devolver None. Es lo
        que corresponde cuando hay un valor vencido para seguir sirviendo: sumar
        otro escaneo justo cuando la base está lenta la empeora."""
        with self.lock(timeout=lock_timeout) as acquired:
            value = self.get(key)  # otro pudo haberlo calculado mientras esperábamos
            if value is None:
                if require_lock and not acquired:
                    return None
                generation = self._generation()
                value = build()
                # Si alguien invalidó mientras se calculaba, este valor puede
                # ser de antes del cambio: se devuelve pero no se guarda.
                if self._generation() == generation:
                    self.set(key, value)
            return value

    def build_if_idle(self, key: tuple, build, *, lock_timeout: float = 120.0):
        """Para precalentar: calcula y guarda si falta, salvo que otro worker lo
        esté calculando y no termine dentro de `lock_timeout` (devuelve None)."""
        return self._build_locked(key, build, lock_timeout, require_lock=True)

    def _refresh_in_background(self, key: tuple, build, lock_timeout: float) -> None:
        with self._refresh_guard:
            if key in self._refreshing:  # ya hay un recálculo en curso en este worker
                return
            self._refreshing.add(key)

        def run() -> None:
            try:
                self._build_locked(key, build, lock_timeout, require_lock=True)
            except Exception:
                logger.exception("shared_cache: falló el recálculo de %s; se sigue sirviendo el vencido", key)
            finally:
                with self._refresh_guard:
                    self._refreshing.discard(key)

        try:
            threading.Thread(target=run, daemon=True, name="shared-cache-refresh").start()
        except Exception:  # sin threads disponibles: que el próximo pedido lo intente de nuevo
            with self._refresh_guard:
                self._refreshing.discard(key)
            logger.warning("shared_cache: no se pudo lanzar el recálculo de %s", key, exc_info=True)

    def _remember(self, key: tuple, written_at: float, value: Any) -> None:
        now = self._clock()
        for old in [k for k, (at, _v) in list(self._memory.items()) if not self._kept(at)]:
            self._memory.pop(old, None)
        if len(self._memory) >= self.max_entries:
            self._memory.clear()  # límite defensivo, como TTLCache
        self._memory[key] = (written_at, value)

    def set(self, key: tuple, value: Any) -> None:
        written_at = self._clock()
        self._remember(key, written_at, value)
        if not self._disk_ready():
            return
        try:
            self._purge_files(written_at)
            path = self._path(key)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                pickle.dump((written_at, key, value), fh, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, path)  # atómico: nadie lee un archivo a medias
            self._seen_mtime[key] = os.stat(path).st_mtime_ns
        except Exception:
            self._disable_disk("no se pudo escribir")

    def _purge_files(self, now: float) -> None:
        for name in os.listdir(self._dir):
            path = os.path.join(self._dir, name)
            try:
                if name not in (".lock", _CLEARED) and now - os.path.getmtime(path) > self.ttl_seconds + self.stale_seconds:
                    os.remove(path)
            except OSError:
                pass

    @contextmanager
    def lock(self, timeout: float = 45.0):
        """Exclusión entre threads y entre procesos para calcular una sola vez.
        Quien entra debe volver a consultar `get()`: otro pudo haber calculado
        mientras esperaba.

        La espera tiene tope: si quien calcula está colgado (p.ej. la base no
        responde), pasado `timeout` se sigue sin exclusión en vez de encolar
        requests hasta agotar los threads del worker."""
        # Reentrante por thread: un cálculo puede pedir otro valor del mismo
        # cache (un derivado pide el censo) sin esperarse a sí mismo.
        if getattr(self._held, "depth", 0) > 0:
            self._held.depth += 1
            try:
                yield self._held.acquired
            finally:
                self._held.depth -= 1
            return
        deadline = time.monotonic() + timeout
        got_thread = self._thread_lock.acquire(timeout=max(timeout, 0))
        fh = None
        try:
            if got_thread and fcntl is not None and self._disk_ready():
                try:
                    fh = open(os.path.join(self._dir, ".lock"), "w")
                    while True:
                        try:
                            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                fh.close()
                                fh = None
                                break
                            time.sleep(0.05)
                except Exception:
                    if fh is not None:
                        fh.close()
                        fh = None
                    self._disable_disk("no se pudo tomar el lock entre procesos")
            # ¿Hay exclusión de verdad? Entre threads, y entre procesos si el
            # disco está disponible (sin disco no hay nada que excluir).
            cross_process = fcntl is not None and not self._disk_off
            self._held.acquired = got_thread and (fh is not None or not cross_process)
            self._held.depth = 1
            yield self._held.acquired
        finally:
            self._held.depth = 0
            if fh is not None:
                try:
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except OSError:
                    pass
                fh.close()
            if got_thread:
                self._thread_lock.release()

    def clear(self) -> None:
        self._memory.clear()
        self._seen_mtime.clear()
        # Primero la marca para los otros workers (ver `_generation`), después
        # los archivos: un cálculo que termina en el medio ve la marca nueva y
        # no guarda un valor de antes del cambio.
        if self._disk_ready():
            try:
                marker = os.path.join(self._dir, _CLEARED)
                previous = self._generation()
                with open(marker, "wb") as fh:
                    fh.write(os.urandom(8))
                if self._generation() == previous:  # reloj del FS sin resolución suficiente
                    os.utime(marker, ns=(previous + 1, previous + 1))
                self._seen_generation = self._generation()
            except OSError:
                self._disable_disk("no se pudo marcar la invalidación")
        try:
            names = os.listdir(self._dir)
        except OSError:
            return
        for name in names:
            # Los `.tmp` son de un `set()` en curso de otro worker: borrárselos
            # le hace fallar el rename y lo deja sin disco.
            if name in (".lock", _CLEARED) or name.endswith(".tmp"):
                continue
            try:
                os.remove(os.path.join(self._dir, name))
            except OSError:  # otro worker lo borró o lo reemplazó: seguir con el resto
                pass
