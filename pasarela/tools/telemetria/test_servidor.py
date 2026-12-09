"""Pruebas sin PLC: python3 test_servidor.py"""
import json
import struct
import threading
import urllib.request

import servidor as S


def plc_falso(peticion, memoria):
    """Hace lo mismo que FB_Telemetria: lee lo pedido y devuelve un datagrama 'PD'."""
    assert peticion[:3] == b"PS\x01"
    filas = b""
    for i in range(peticion[3]):
        ident, area, db, byte, bit, largo, periodo = struct.unpack(">BBHHBBH", peticion[4 + 10 * i:14 + 10 * i])
        zona = memoria.get((area, db))
        if zona is None:
            filas += bytes([ident, 1, max(1, largo)]) + bytes(max(1, largo))
        elif largo == 0:
            filas += bytes([ident, 0, 1, (zona[byte] >> bit) & 1])
        else:
            filas += bytes([ident, 0, largo]) + zona[byte:byte + largo]
    return b"PD\x01\x00" + struct.pack(">IQH", 7, 1000, peticion[3]) + filas


def _web_falsa(p):
    """Conecta un arbol simulado de PlcProgram.Browse (modo single y lote)."""
    arbol = {
        None: [
            {"name": "DB_Estacion", "has_children": True, "db_number": 2, "datatype": "datablock"},
            {"name": "DB_Telemetria", "has_children": True, "db_number": 900, "datatype": "datablock"},
            {"name": "Marcha", "address": "%I0.0", "area": "I", "datatype": "bool"},
        ],
        '"DB_Estacion"': [
            {"name": "Hora_actual", "db_number": 2, "datatype": "udint", "address": "%DB2.DBD2"},
            {"name": "Estado", "has_children": True, "db_number": 2, "datatype": "struct"},
            {"name": "Buffer", "db_number": 2, "datatype": "byte", "address": "%DB2.DBB10",
             "array_dimensions": [{"start_index": 0, "count": 4}]},
        ],
        '"DB_Estacion".Estado': [
            {"name": "Modo_auto", "db_number": 2, "datatype": "bool", "address": "%DB2.DBX6.0"},
            {"name": "Etapa", "db_number": 2, "datatype": "int", "address": "%DB2.DBW8"},
        ],
        '"DB_Telemetria"': [
            {"name": "Conectado", "db_number": 900, "datatype": "bool"},
        ],
    }

    def despachar(carga):
        if isinstance(carga, list):
            return [despachar(c) for c in carga]
        m = carga["method"]
        params = carga.get("params") or {}
        if m == "Api.Login":
            res = {"token": "t"}
        elif m == "Api.Logout":
            res = True
        elif m == "PlcProgram.Browse":
            res = arbol.get(params.get("var"), [])
        else:
            return {"jsonrpc": "2.0", "id": carga["id"], "error": {"code": 1, "message": "unknown"}}
        return {"jsonrpc": "2.0", "id": carga["id"], "result": res}

    p.web._enviar_json = despachar


def test_direcciones():
    assert S.leer_direccion("%DB2.DBD2", "udint") == (0x84, 2, 2, 0, "udint")
    assert S.leer_direccion("DB2.DBX1.1") == (0x84, 2, 1, 1, "bool")
    assert S.leer_direccion("I0.3") == (0x81, 0, 0, 3, "bool")
    assert S.leer_direccion("%MW43") == (0x83, 0, 43, 0, "word")
    assert S.leer_direccion("DB_Estacion.Hora_actual") is None


def test_ida_y_vuelta():
    p = S.Pasarela()
    for nombre in ("DB2.DBD2", "DB2.DBX0.3", "DB2.DBD6:real", "DB2.DBW10:int", "DB99.DBB0"):
        p.poner(nombre, 100)
    zona = bytearray(16)
    zona[0] = 0b1000
    zona[2:6] = (123456).to_bytes(4, "big")
    zona[6:10] = struct.pack(">f", 1.5)
    zona[10:12] = (-3).to_bytes(2, "big", signed=True)
    for d in S.peticiones(p.subs.values()):
        p.recibir(plc_falso(d, {(0x84, 2): bytes(zona)}))
    assert [s["valor"] for s in p.subs.values()] == [123456, True, 1.5, -3, "ERROR DE LECTURA"]


def test_catalogo_https_simulado():
    p = S.Pasarela()
    _web_falsa(p)
    total = p.cargar_catalogo("172.21.10.1", "pasarela", "clave")
    assert total == 4
    assert [e["nombre"] for e in p.catalogo] == [
        "DB_Estacion.Estado.Etapa",
        "DB_Estacion.Estado.Modo_auto",
        "DB_Estacion.Hora_actual",
        "Marcha",
    ]


def test_suscripciones_sin_limite_50ms_y_tope_256():
    p = S.Pasarela()
    _web_falsa(p)
    p.cargar_catalogo("172.21.10.1", "pasarela", "clave")
    # Alta por catalogo sin mas llamadas HTTPS (desconectamos _enviar_json para probarlo)
    p.web._enviar_json = lambda *_: (_ for _ in ()).throw(AssertionError("no debe llamar HTTPS"))
    p.poner("db_estacion.hora_actual", 10)
    s = p.subs["DB_Estacion.Hora_actual"]
    assert (s["db"], s["byte"], s["tipo"], s["periodo"]) == (2, 2, "udint", 10)
    p.poner("DB2.DBW0", 0)
    assert p.subs["DB2.DBW0"]["periodo"] == 0
    p.poner("DB2.DBW2", 99999)
    assert p.subs["DB2.DBW2"]["periodo"] == 65535

    p.cambiar_periodo_todas(5)
    assert all(x["periodo"] == 5 for x in p.subs.values())
    p.quitar("DB2.DBW0")
    assert "DB2.DBW0" not in p.subs
    p.quitar_todas()
    assert len(p.subs) == 0

    res = p.poner_varias([f"DB2.DBB{i}" for i in range(260)], 20)
    assert res == {"anadidas": 256, "omitidas": 4} and len(p.subs) == 256


def test_trocea_en_datagramas():
    subs = [dict(id=i, area=0x84, db=2, byte=i, bit=0, tipo="byte", periodo=100) for i in range(150)]
    d = S.peticiones(subs)
    assert [x[3] for x in d] == [140, 10] and max(len(x) for x in d) <= 1440


def test_secuencia_perdidos_duplicados_y_reinicio():
    p = S.Pasarela()
    p.poner("DB2.DBW0", 10)
    p.recibir(b"PD\x01\x00" + struct.pack(">IQH", 10, 1000, 1) + bytes([0, 0, 2, 0, 1]))
    p.recibir(b"PD\x01\x00" + struct.pack(">IQH", 13, 1010, 1) + bytes([0, 0, 2, 0, 2]))
    p.recibir(b"PD\x01\x00" + struct.pack(">IQH", 12, 1005, 1) + bytes([0, 0, 2, 0, 3]))
    assert p.paquetes == 3 and p.perdidos == 2 and p.duplicados == 1

    # Simula reinicio de CPU (secuencia vuelve cerca de 0 tras > 10000)
    p.seq_esperada = 15000
    p.recibir(b"PD\x01\x00" + struct.pack(">IQH", 0, 1020, 1) + bytes([0, 0, 2, 0, 4]))
    assert p.paquetes == 4 and p.duplicados == 1 and p.seq_esperada == 1


def test_api_http_local():
    p = S.Pasarela()
    httpd = S.crear_servidor_http(p, host="127.0.0.1", puerto=0)
    puerto = httpd.server_address[1]
    hilo = threading.Thread(target=httpd.serve_forever, daemon=True)
    hilo.start()
    base = f"http://127.0.0.1:{puerto}"
    try:
        with urllib.request.urlopen(f"{base}/") as r:
            assert r.status == 200 and b"Telemetria UDP" in r.read()

        def post(ruta, datos):
            req = urllib.request.Request(f"{base}{ruta}", json.dumps(datos).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                return json.load(r)

        assert post("/api/sub", {"nombre": "DB2.DBW0", "periodo": 10}) == {"ok": True}
        st = json.loads(urllib.request.urlopen(f"{base}/api/estado").read())
        assert st["ranuras"] == 1 and st["subs"][0]["periodo"] == 10

        assert post("/api/periodo", {"periodo": 0}) == {"ok": True}
        st = json.loads(urllib.request.urlopen(f"{base}/api/estado").read())
        assert st["subs"][0]["periodo"] == 0

        assert post("/api/reset", {}) == {"ok": True}
        assert post("/api/quitar", {"nombre": "DB2.DBW0"}) == {"ok": True}
        st = json.loads(urllib.request.urlopen(f"{base}/api/estado").read())
        assert st["ranuras"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_bits_fw29_todos_cero():
    p = S.Pasarela()
    arbol = {
        None: [
            {"name": "Entradas_Basico", "has_children": True, "datatype": "struct"},
            {"name": "DB_Estacion", "has_children": True, "db_number": 2, "datatype": "datablock"},
            {"name": "Flag_v3", "address": "%M0.5", "datatype": "bool"},
        ],
        '"Entradas_Basico"': [
            {"name": n, "datatype": "bool", "address": "%I1.0"} for n in (
                "Boton_marcha", "Boton_paro", "Selector_modo", "Boton_rearme",
                "Sensor_ind_bien_pos", "Seta_emergencia", "Sensor_palet_izq", "Sensor_palet_dch",
            )
        ],
        '"DB_Estacion"': [
            {"name": f"B{i}", "datatype": "bool", "address": "%DB2.DBX0.0"} for i in range(8)
        ] + [
            {"name": f"C{i}", "datatype": "bool", "address": "%DB2.DBX1.0"} for i in range(2)
        ],
    }

    def despachar(carga):
        if isinstance(carga, list):
            return [despachar(c) for c in carga]
        m, params = carga["method"], carga.get("params") or {}
        res = {"token": "t"} if m == "Api.Login" else (True if m == "Api.Logout" else arbol.get(params.get("var"), []))
        return {"jsonrpc": "2.0", "id": carga["id"], "result": res}

    p.web._enviar_json = despachar
    p.cargar_catalogo("172.21.10.1", "u", "k")
    por_nom = {e["nombre"]: e for e in p.catalogo}
    assert por_nom["Entradas_Basico.Boton_marcha"]["dir"] == "%I1.0"
    assert por_nom["Entradas_Basico.Seta_emergencia"]["dir"] == "%I1.5"
    assert por_nom["Entradas_Basico.Seta_emergencia"]["direccion"] == (0x81, 0, 1, 5, "bool")
    assert por_nom["DB_Estacion.B7"]["dir"] == "%DB2.DBX0.7"
    assert por_nom["DB_Estacion.C0"]["dir"] == "%DB2.DBX1.0"
    assert por_nom["DB_Estacion.C1"]["dir"] == "%DB2.DBX1.1"
    assert por_nom["Flag_v3"]["dir"] == "%M0.5"
    assert por_nom["Flag_v3"]["direccion"] == (0x83, 0, 0, 5, "bool")

    p.poner("Entradas_Basico.Boton_marcha", 50)
    p.poner("Entradas_Basico.Seta_emergencia", 50)
    for d in S.peticiones(p.subs.values()):
        p.recibir(plc_falso(d, {(0x81, 0): bytes([0, 0b00100000])}))
    assert p.subs["Entradas_Basico.Boton_marcha"]["valor"] is False
    assert p.subs["Entradas_Basico.Seta_emergencia"]["valor"] is True


if __name__ == "__main__":
    for nombre, prueba in list(globals().items()):
        if nombre.startswith("test_"):
            prueba()
            print("OK", nombre)
