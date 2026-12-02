"""Cache compartido entre workers (`utils/shared_cache.py`)."""
import pytest

from app.utils.shared_cache import SharedTTLCache


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    return SharedTTLCache("test", ttl_seconds=60.0, namespace="a")


def _other_worker(cache: SharedTTLCache) -> SharedTTLCache:
    other = SharedTTLCache("test", ttl_seconds=cache.ttl_seconds, namespace="a")
    assert other._dir == cache._dir
    return other


def test_set_y_get(cache):
    assert cache.get(("k", 1)) is None
    cache.set(("k", 1), {"a": {1, 2}})
    assert cache.get(("k", 1)) == {"a": {1, 2}}


def test_otro_proceso_lee_lo_escrito(cache):
    cache.set(("k",), [1, 2, 3])
    assert _other_worker(cache).get(("k",)) == [1, 2, 3]


def test_vence_en_todos_los_workers_a_la_misma_hora(cache, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache.set(("k",), "v")
    other = _other_worker(cache)
    now[0] += 50
    assert other.get(("k",)) == "v"  # lo levanta de disco a los 50 s
    now[0] += 11  # 61 s desde que se escribió: vence aunque el otro lo leyó después
    assert other.get(("k",)) is None
    assert cache.get(("k",)) is None


def test_archivo_corrupto_se_ignora(cache):
    cache.set(("k",), "v")
    with open(cache._path(("k",)), "wb") as fh:
        fh.write(b"basura")
    assert _other_worker(cache).get(("k",)) is None


def test_namespace_separa_instalaciones(cache):
    cache.set(("k",), "v")
    assert SharedTTLCache("test", ttl_seconds=60.0, namespace="b").get(("k",)) is None


def test_clear_borra_memoria_y_disco(cache):
    cache.set(("k",), "v")
    cache.clear()
    assert cache.get(("k",)) is None
    assert _other_worker(cache).get(("k",)) is None


def test_sin_disco_sigue_andando_en_memoria(cache, monkeypatch):
    monkeypatch.setattr("os.makedirs", lambda *a, **k: (_ for _ in ()).throw(OSError("sin disco")))
    cache.set(("k",), "v")
    with cache.lock():
        assert cache.get(("k",)) == "v"
    assert cache._disk_off


def test_lock_excluye_entre_threads_y_entre_instancias(cache):
    import threading
    import time

    inside, overlaps = [0], [0]

    def work(c):
        with c.lock():
            inside[0] += 1
            overlaps[0] += inside[0] > 1
            time.sleep(0.05)
            inside[0] -= 1

    # Dos instancias = dos "workers" (flock); la misma dos veces = dos threads.
    threads = [threading.Thread(target=work, args=(c,)) for c in (cache, cache, _other_worker(cache))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert overlaps[0] == 0


def test_lock_se_libera_si_el_calculo_falla(cache):
    with pytest.raises(RuntimeError):
        with cache.lock():
            raise RuntimeError("la base no respondió")
    with _other_worker(cache).lock(timeout=0.2):
        pass
    assert cache._thread_lock.acquire(blocking=False)
    cache._thread_lock.release()


def test_lock_no_espera_para_siempre(cache):
    import time

    other = _other_worker(cache)
    with cache.lock():
        t = time.monotonic()
        with other.lock(timeout=0.2):  # el que calcula está colgado: se sigue igual
            pass
        assert time.monotonic() - t < 2


def test_la_memoria_no_acumula_vencidos(cache, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache.set(("ayer",), "v")
    now[0] += 61
    assert cache.get(("ayer",)) is None
    cache.set(("hoy",), "v")
    assert list(cache._memory) == [("hoy",)]


# ── get_or_build: servir vencido mientras se recalcula ─────────────────────

def _stale_cache():
    c = SharedTTLCache("test", ttl_seconds=60.0, namespace="swr", stale_seconds=600.0)
    c.clear()
    return c


def _wait_refresh(cache):
    import time
    for _ in range(200):
        with cache._refresh_guard:
            if not cache._refreshing:
                return
        time.sleep(0.01)
    raise AssertionError("el recálculo en segundo plano no terminó")


def test_get_or_build_calcula_una_vez_y_reusa():
    cache, calls = _stale_cache(), []
    build = lambda: calls.append(1) or "v"  # noqa: E731
    assert cache.get_or_build(("k",), build) == "v"
    assert cache.get_or_build(("k",), build) == "v"
    assert calls == [1]
    cache.clear()


def test_get_or_build_sirve_vencido_y_recalcula_en_segundo_plano(monkeypatch):
    import threading
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache = _stale_cache()
    cache.set(("k",), "viejo")
    now[0] += 120  # vencido, pero dentro de lo que se conserva
    assert cache.get(("k",)) is None  # get() nunca devuelve vencidos
    gate, calls = threading.Event(), []

    def build():
        calls.append(1)
        gate.wait(5)
        return "nuevo"

    assert cache.get_or_build(("k",), build) == "viejo"  # no espera al recálculo
    assert cache.get_or_build(("k",), build) == "viejo"  # ni lanza otro
    gate.set()
    _wait_refresh(cache)
    assert calls == [1]
    assert cache.get_or_build(("k",), build) == "nuevo"
    other = SharedTTLCache("test", ttl_seconds=60.0, namespace="swr", stale_seconds=600.0)
    assert other.get(("k",)) == "nuevo"  # el otro worker ve el renovado
    cache.clear()


def test_get_or_build_pasado_el_tope_de_vencido_espera_el_calculo(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache = _stale_cache()
    cache.set(("k",), "viejo")
    now[0] += 60 + 600 + 1
    assert cache.get_or_build(("k",), lambda: "nuevo") == "nuevo"
    cache.clear()


def test_get_or_build_si_el_recalculo_falla_sigue_el_vencido(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache = _stale_cache()
    cache.set(("k",), "viejo")
    now[0] += 120

    def boom():
        raise RuntimeError("la base no responde")

    assert cache.get_or_build(("k",), boom) == "viejo"
    _wait_refresh(cache)
    assert cache.get_or_build(("k",), lambda: "nuevo") == "viejo"  # y vuelve a intentar
    _wait_refresh(cache)
    assert cache.get_or_build(("k",), lambda: "x") == "nuevo"
    cache.clear()


def test_get_or_build_anidado_no_se_espera_a_si_mismo():
    import time
    cache = _stale_cache()
    t0 = time.monotonic()
    value = cache.get_or_build(("derivado",), lambda: cache.get_or_build(("base",), lambda: 2, lock_timeout=5) * 10, lock_timeout=5)
    assert value == 20 and time.monotonic() - t0 < 2
    cache.clear()


def test_recalculo_en_segundo_plano_no_arranca_si_otro_worker_tiene_el_lock(monkeypatch):
    import threading
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache = _stale_cache()
    cache.set(("k",), "viejo")
    now[0] += 120
    otro = SharedTTLCache("test", ttl_seconds=60.0, namespace="swr", stale_seconds=600.0)
    entered, release, calls = threading.Event(), threading.Event(), []

    def hold():
        with otro.lock():
            entered.set()
            release.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    entered.wait(5)
    try:
        # El otro worker está calculando y tarda más que la espera: no se suma un segundo cálculo.
        assert cache.get_or_build(("k",), lambda: calls.append(1) or "nuevo", lock_timeout=0.2) == "viejo"
        _wait_refresh(cache)
        assert calls == []
        assert cache.build_if_idle(("otra",), lambda: calls.append(1) or "x", lock_timeout=0.2) is None
        assert calls == []
    finally:
        release.set()
        t.join()
    assert cache.build_if_idle(("otra",), lambda: "x") == "x"
    cache.clear()


def test_escrituras_simultaneas_del_mismo_worker_no_rompen_el_archivo():
    import threading
    cache = _stale_cache()
    threads = [threading.Thread(target=cache.set, args=(("k",), list(range(20000)))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert cache._disk_off is False
    otro = SharedTTLCache("test", ttl_seconds=60.0, namespace="swr", stale_seconds=600.0)
    assert otro.get(("k",)) == list(range(20000))
    cache.clear()


def test_vencido_en_memoria_no_relee_el_archivo_si_no_cambio(monkeypatch):
    import pickle
    now = [1000.0]
    monkeypatch.setattr(SharedTTLCache, "_clock", lambda self: now[0])
    cache = _stale_cache()
    cache.set(("k",), "viejo")
    now[0] += 120
    loads = []
    real = pickle.load
    monkeypatch.setattr(pickle, "load", lambda fh: loads.append(1) or real(fh))
    assert cache._load(("k",))[1] == "viejo" and cache._load(("k",))[1] == "viejo"
    assert loads == []
    cache.clear()


def test_clear_de_un_worker_invalida_la_memoria_de_los_otros(tmp_path, monkeypatch):
    """Dos instancias con el mismo nombre/namespace = dos workers. Antes, el
    que no llamó a `clear()` seguía sirviendo su copia en memoria hasta el TTL."""
    import tempfile
    from app.utils.shared_cache import SharedTTLCache
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    a = SharedTTLCache("gen", ttl_seconds=600, namespace="t", stale_seconds=3600)
    b = SharedTTLCache("gen", ttl_seconds=600, namespace="t", stale_seconds=3600)
    a.set(("k",), "viejo")
    assert b.get(("k",)) == "viejo"  # b lo carga en memoria
    a.clear()
    assert b.get(("k",)) is None and b.peek(("k",)) is None
    assert a.get(("k",)) is None
    b.set(("k",), "nuevo")
    assert a.get(("k",)) == "nuevo"
    a.clear(); a.clear()  # dos seguidos también se notan
    assert b.get(("k",)) is None


def test_build_en_curso_durante_un_clear_no_se_guarda(tmp_path, monkeypatch):
    import tempfile
    from app.utils.shared_cache import SharedTTLCache
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    a = SharedTTLCache("gen2", ttl_seconds=600, namespace="t")
    b = SharedTTLCache("gen2", ttl_seconds=600, namespace="t")

    def build():
        b.clear()  # otro worker invalida mientras se calcula
        return "de antes del cambio"

    assert a.get_or_build(("k",), build) == "de antes del cambio"
    assert a.get(("k",)) is None and b.get(("k",)) is None
    assert a.get_or_build(("k",), lambda: "nuevo") == "nuevo"
    assert b.get(("k",)) == "nuevo"
