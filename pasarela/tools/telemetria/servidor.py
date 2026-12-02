#!/usr/bin/env python3
"""Pasarela de prueba para PLC_Out con interfaz web local (http://127.0.0.1:8080).

Uso:  python3 servidor.py [ip_plc]
Solo usa la libreria estandar de Python (funciona en Linux y Windows).
El catalogo se pide por HTTPS solo al pulsar 'Cargar catalogo'; las medidas van por UDP.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.request
import webbrowser

PLC = "172.21.10.1"
PUERTO = 5000
PUERTO_WEB = 8080
MAX_RANURAS = 256
AREAS = {"I": 0x81, "E": 0x81, "Q": 0x82, "A": 0x82, "M": 0x83, "DB": 0x84}
BYTES = {"bool": 0, "byte": 1, "usint": 1, "sint": 1, "char": 1, "word": 2, "uint": 2, "int": 2, "date": 2,
         "dword": 4, "udint": 4, "dint": 4, "real": 4, "time": 4, "time_of_day": 4,
         "lword": 8, "ulint": 8, "lint": 8, "lreal": 8}
CON_SIGNO = {"sint", "int", "dint", "lint", "time"}
DIRECCION = re.compile(r"^%?(?:DB(\d+)\.DB([XBWDL])?|([IEQAM])([BWDL])?)(\d+)(?:\.([0-7]))?$", re.I)
POR_TAMANO = {"B": "byte", "W": "word", "D": "dword", "L": "lword", "X": "bool"}


def leer_direccion(texto, tipo=None):
    """'%DB2.DBD2', 'I0.0', 'MW4' -> (area, db, byte, bit, tipo) o None si no es una direccion."""
    m = DIRECCION.match(texto.strip())
    if not m:
        return None
    db, tam_db, letra, tam, byte, bit = m.groups()
    area = AREAS["DB"] if db else AREAS[letra.upper()]
    tam = (tam_db or tam or ("X" if bit is not None else "B")).upper()
    return area, int(db or 0), int(byte), int(bit or 0), (tipo or POR_TAMANO[tam]).lower()


def valor(tipo, dato):
    if tipo == "bool":
        return bool(dato[0])
    if tipo in ("real", "lreal"):
        return round(struct.unpack(">f" if len(dato) == 4 else ">d", dato)[0], 4)
    if tipo == "char":
        return dato.decode("latin-1")
    return int.from_bytes(dato, "big", signed=tipo in CON_SIGNO)


def peticiones(subs):
    """Datagramas 'PS' con todas las suscripciones, como mucho 140 por datagrama."""
    filas = [struct.pack(">BBHHBBH", s["id"], s["area"], s["db"], s["byte"], s["bit"], BYTES[s["tipo"]], s["periodo"])
             for s in subs]
    return [b"PS" + bytes([1, len(filas[i:i + 140])]) + b"".join(filas[i:i + 140]) for i in range(0, len(filas), 140)]


def leer_datos(datagrama):
    """Datagrama 'PD' -> (secuencia, marca_ms, [(id, error, bytes)]) o None."""
    if len(datagrama) < 18 or datagrama[:3] != b"PD\x01":
        return None
    secuencia, marca, n = struct.unpack(">IQH", datagrama[4:18])
    pos, filas = 18, []
    for _ in range(n):
        if pos + 3 > len(datagrama):
            return None
        ident, error, largo = datagrama[pos:pos + 3]
        filas.append((ident, error, datagrama[pos + 3:pos + 3 + largo]))
        pos += 3 + largo
    return secuencia, marca, filas


class Web:
    """Servidor web del PLC: solo se usa al cargar/recargar el catalogo."""

    def __init__(self, ip):
        self.ip = ip
        self.token = None

    def _enviar_json(self, carga):
        cabeceras = {"Content-Type": "application/json"}
        if self.token:
            cabeceras["X-Auth-Token"] = self.token
        peticion = urllib.request.Request(f"https://{self.ip}/api/jsonrpc", json.dumps(carga).encode(), cabeceras)
        # certificado autofirmado del PLC: solo para la red de la maqueta
        with urllib.request.urlopen(peticion, context=ssl._create_unverified_context(), timeout=8) as r:
            return json.load(r)

    def llamar(self, metodo, params=None):
        mensaje = {"jsonrpc": "2.0", "id": 1, "method": metodo}
        if params is not None:
            mensaje["params"] = params
        datos = self._enviar_json(mensaje)
        if "error" in datos:
            raise RuntimeError(f"{metodo}: {datos['error'].get('message')}")
        return datos["result"]

    def llamar_lote(self, llamadas, tam=25):
        """Ejecuta [(metodo, params)] en lotes JSON-RPC 2.0 y devuelve [(ok, resultado_o_error)]."""
        salida = []
        for inicio in range(0, len(llamadas), tam):
            trozo = llamadas[inicio:inicio + tam]
            carga = []
            for idx, (metodo, params) in enumerate(trozo, 1):
                item = {"jsonrpc": "2.0", "id": idx, "method": metodo}
                if params is not None:
                    item["params"] = params
                carga.append(item)
            resp = self._enviar_json(carga)
            if isinstance(resp, dict) and "error" in resp:
                raise RuntimeError(resp["error"].get("message", "error en lote"))
            por_id = {r["id"]: r for r in resp if "id" in r}
            for idx in range(1, len(trozo) + 1):
                r = por_id.get(idx, {})
                if "result" in r:
                    salida.append((True, r["result"]))
                else:
                    salida.append((False, r.get("error", {}).get("message", "sin respuesta")))
        return salida

    @staticmethod
    def _segmento_api(nombre):
        return nombre if nombre.isidentifier() else f'"{nombre}"'

    @staticmethod
    def _fijar_bit(dir_txt, direccion, bits_por_byte):
        """FW V2.9 devuelve .0 en todos los Bool de PlcProgram.Browse; reconstruye el bit por orden."""
        area, db, byte, bit, tipo = direccion
        if tipo != "bool":
            return dir_txt, direccion
        clave = (area, db, byte)
        siguiente = bits_por_byte.get(clave, 0)
        if bit == 0 and siguiente > 0:
            bit = min(siguiente, 7)
            if dir_txt.endswith(".0"):
                dir_txt = dir_txt[:-1] + str(bit)
        bits_por_byte[clave] = max(siguiente, bit + 1)
        return dir_txt, (area, db, byte, bit, tipo)

    def cargar_catalogo(self, usuario, clave):
        """Inicia sesion HTTPS, recorre DBs y tags por niveles y cierra sesion."""
        self.token = self.llamar("Api.Login", {"user": usuario, "password": clave})["token"]
        try:
            entradas = []
            pendientes = []
            bits_raiz = {}
            for h in self.llamar("PlcProgram.Browse", {"mode": "children"}):
                if "array_dimensions" in h:
                    continue
                nombre = h["name"]
                if h.get("has_children"):
                    pendientes.append((nombre, f'"{nombre}"'))
                else:
                    tipo = h.get("datatype", "").lower()
                    dir_txt = h.get("address", "")
                    direccion = leer_direccion(dir_txt, tipo) if tipo in BYTES else None
                    if direccion:
                        dir_txt, direccion = self._fijar_bit(dir_txt, direccion, bits_raiz)
                        entradas.append(dict(nombre=nombre, tipo=tipo, dir=dir_txt, direccion=direccion))
            for _ in range(10):
                if not pendientes:
                    break
                lote = [("PlcProgram.Browse", {"mode": "children", "var": api}) for _, api in pendientes]
                respuestas = self.llamar_lote(lote)
                siguientes = []
                for (padre_nom, padre_api), (ok, hijos) in zip(pendientes, respuestas):
                    if not ok:
                        continue
                    bits_padre = {}
                    for h in hijos:
                        if "array_dimensions" in h:
                            continue
                        nom = f"{padre_nom}.{h['name']}"
                        api = f"{padre_api}.{self._segmento_api(h['name'])}"
                        if h.get("has_children"):
                            siguientes.append((nom, api))
                            continue
                        tipo = h.get("datatype", "").lower()
                        dir_txt = h.get("address", "")
                        direccion = leer_direccion(dir_txt, tipo) if tipo in BYTES else None
                        if direccion:
                            dir_txt, direccion = self._fijar_bit(dir_txt, direccion, bits_padre)
                            entradas.append(dict(nombre=nom, tipo=tipo, dir=dir_txt, direccion=direccion))
                pendientes = siguientes
            entradas.sort(key=lambda e: e["nombre"].lower())
            return entradas
        finally:
            try:
                self.llamar("Api.Logout")
            except (OSError, RuntimeError):
                pass
            self.token = None


class Pasarela:
    def __init__(self, ip=PLC, puerto=PUERTO):
        self.ip, self.puerto = ip, puerto
        self.web = Web(ip)
        self.subs, self.catalogo, self.por_nombre = {}, [], {}
        self.paquetes = self.perdidos = self.duplicados = 0
        self.seq_esperada = None
        self._lock = threading.Lock()
        self._renovar = threading.Event()
        self._parar = threading.Event()
        self._hilo = None

    def cargar_catalogo(self, ip, usuario, clave):
        self.web.ip = ip
        entradas = self.web.cargar_catalogo(usuario, clave)
        with self._lock:
            self.ip = ip
            self.catalogo = entradas
            self.por_nombre = {e["nombre"].lower(): e for e in entradas}
            for n, s in self.subs.items():
                if s["simbolica"]:
                    base, _, tipo_exp = n.partition(":")
                    ent = self.por_nombre.get(base.lower())
                    if ent:
                        tipo_act = tipo_exp.lower() or ent["direccion"][4]
                        s["area"], s["db"], s["byte"], s["bit"], s["tipo"] = (*ent["direccion"][:4], tipo_act)
        self._renovar.set()
        return len(entradas)

    def _poner_bloqueado(self, nombre, periodo):
        base, _, tipo_exp = nombre.strip().partition(":")
        tipo_exp = tipo_exp.lower()
        if tipo_exp and tipo_exp not in BYTES:
            raise RuntimeError(f"tipo {tipo_exp} no admitido")
        direccion = leer_direccion(base, tipo_exp or None)
        simbolica = direccion is None
        clave = nombre.strip()
        if simbolica:
            ent = self.por_nombre.get(base.lower())
            if not ent:
                raise RuntimeError(f"{base}: no esta en el catalogo (cargar catalogo o usar direccion directa)")
            direccion = (*ent["direccion"][:4], tipo_exp or ent["direccion"][4])
            clave = f"{ent['nombre']}:{tipo_exp}" if tipo_exp else ent["nombre"]
        if direccion[4] not in BYTES:
            raise RuntimeError(f"tipo {direccion[4]} no admitido")
        if clave in self.subs:
            ident = self.subs[clave]["id"]
        else:
            libres = set(range(MAX_RANURAS)) - {s["id"] for s in self.subs.values()}
            if not libres:
                raise RuntimeError(f"sin ranuras libres (max {MAX_RANURAS})")
            ident = min(libres)
        area, db, byte, bit, tipo = direccion
        self.subs[clave] = dict(
            id=ident, area=area, db=db, byte=byte, bit=bit, tipo=tipo,
            periodo=max(0, min(int(periodo), 65535)), simbolica=simbolica,
            valor="-", marca=None, real=None, muestras=0, error=False,
        )

    def poner(self, nombre, periodo):
        with self._lock:
            self._poner_bloqueado(nombre, periodo)
        self._renovar.set()

    def poner_varias(self, nombres, periodo):
        anadidas = omitidas = 0
        with self._lock:
            for nom in dict.fromkeys(nombres):
                try:
                    self._poner_bloqueado(nom, periodo)
                    anadidas += 1
                except RuntimeError as e:
                    if "sin ranuras" in str(e):
                        omitidas += 1
                    else:
                        raise
        self._renovar.set()
        return {"anadidas": anadidas, "omitidas": omitidas}

    def quitar(self, nombre):
        with self._lock:
            self.subs.pop(nombre, None)
        self._renovar.set()

    def quitar_todas(self):
        with self._lock:
            self.subs.clear()
        self._renovar.set()

    def cambiar_periodo_todas(self, periodo):
        p = max(0, min(int(periodo), 65535))
        with self._lock:
            for s in self.subs.values():
                s["periodo"] = p
        self._renovar.set()

    def reset_stats(self):
        with self._lock:
            self.paquetes = self.perdidos = self.duplicados = 0
            self.seq_esperada = None
            for s in self.subs.values():
                s["muestras"] = 0
                s["real"] = None
                s["marca"] = None

    def recibir(self, datagrama):
        leido = leer_datos(datagrama)
        if not leido:
            return
        seq, marca, filas = leido
        with self._lock:
            self.paquetes += 1
            if self.seq_esperada is None:
                self.seq_esperada = (seq + 1) & 0xFFFFFFFF
            elif seq == self.seq_esperada:
                self.seq_esperada = (seq + 1) & 0xFFFFFFFF
            elif seq > self.seq_esperada and seq - self.seq_esperada < 100000:
                self.perdidos += seq - self.seq_esperada
                self.seq_esperada = (seq + 1) & 0xFFFFFFFF
            elif seq < 10 and self.seq_esperada > 10000:
                self.seq_esperada = (seq + 1) & 0xFFFFFFFF
            else:
                self.duplicados += 1
            por_id = {s["id"]: s for s in self.subs.values()}
            for ident, error, dato in filas:
                s = por_id.get(ident)
                if not s or len(dato) != max(1, BYTES[s["tipo"]]):
                    continue
                if s["marca"]:
                    s["real"] = marca - s["marca"]
                s["marca"], s["error"] = marca, bool(error)
                s["muestras"] += 1
                s["valor"] = "ERROR DE LECTURA" if error else valor(s["tipo"], dato)

    def estado(self):
        with self._lock:
            reales = [s["real"] for s in self.subs.values() if s["real"] is not None]
            subs = [
                dict(nombre=n, id=s["id"], tipo=s["tipo"], periodo=s["periodo"],
                     valor=s["valor"], real=s["real"], muestras=s["muestras"], error=s["error"])
                for n, s in sorted(self.subs.items(), key=lambda par: par[1]["id"])
            ]
            return dict(
                ip=self.ip, puerto=self.puerto, ranuras=len(subs), max_ranuras=MAX_RANURAS,
                paquetes=self.paquetes, perdidos=self.perdidos, duplicados=self.duplicados,
                real_min=min(reales) if reales else None,
                real_med=sum(reales) // len(reales) if reales else None,
                real_max=max(reales) if reales else None,
                catalogo_total=len(self.catalogo), subs=subs,
            )

    def lista_catalogo(self):
        with self._lock:
            return [dict(nombre=e["nombre"], tipo=e["tipo"], dir=e["dir"]) for e in self.catalogo]

    def iniciar_udp(self):
        if self._hilo and self._hilo.is_alive():
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle_udp, daemon=True)
        self._hilo.start()

    def detener(self):
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=1)

    def _bucle_udp(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("0.0.0.0", self.puerto))
        s.settimeout(0.02)
        renovar = 0.0
        try:
            while not self._parar.is_set():
                ahora = time.monotonic()
                if self._renovar.is_set() or ahora >= renovar:
                    self._renovar.clear()
                    with self._lock:
                        ip = self.ip
                        paqs = peticiones(self.subs.values())
                    for d in paqs:
                        try:
                            s.sendto(d, (ip, self.puerto))
                        except OSError:
                            pass
                    renovar = ahora + 2.0
                try:
                    datagrama, origen = s.recvfrom(2048)
                except OSError:
                    continue
                if origen[0] == self.ip:
                    self.recibir(datagrama)
                s.settimeout(0.0)
                while not self._parar.is_set():
                    try:
                        datagrama, origen = s.recvfrom(2048)
                    except OSError:
                        break
                    if origen[0] == self.ip:
                        self.recibir(datagrama)
                s.settimeout(0.02)
        finally:
            s.close()


HTML = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Telemetria PLC CPLab</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 14px; background: #f6f7f9; color: #1b1f23; }
  h1 { font-size: 18px; margin: 0 0 10px; }
  .barra, .panel { background: #fff; border: 1px solid #d8dee4; border-radius: 8px; padding: 10px 12px; }
  .barra { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
  .grid { display: grid; grid-template-columns: 1fr 1.2fr; gap: 12px; align-items: start; }
  @media (max-width: 960px) { .grid { grid-template-columns: 1fr; } }
  input, button { font: inherit; padding: 5px 8px; border: 1px solid #c5ccd3; border-radius: 5px; }
  button { background: #eef1f5; cursor: pointer; }
  button.pri { background: #0969da; color: #fff; border-color: #0969da; }
  button.pel { background: #cf222e; color: #fff; border-color: #cf222e; }
  button.chip { font-size: 12px; padding: 3px 8px; }
  button.chip.act { background: #1f2328; color: #fff; border-color: #1f2328; }
  .fila { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 8px; }
  .stat { background: #f0f3f6; padding: 4px 8px; border-radius: 5px; font-size: 13px; }
  .aviso { margin-bottom: 10px; padding: 7px 10px; border-radius: 6px; display: none; font-size: 13px; }
  .aviso.err { display: block; background: #ffebe9; border: 1px solid #ff8182; color: #82071e; }
  .aviso.ok { display: block; background: #dafbe1; border: 1px solid #54aeff; color: #0a3069; }
  .lista { max-height: 58vh; overflow-y: auto; border: 1px solid #e5e8ec; border-radius: 5px; }
  .item { display: flex; gap: 8px; align-items: center; padding: 4px 8px; border-bottom: 1px solid #f0f2f4; font-size: 13px; }
  .item:hover { background: #f6f8fa; }
  .nom { flex: 1; font-family: monospace; word-break: break-all; }
  .meta { color: #57606a; font-size: 12px; font-family: monospace; white-space: nowrap; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 5px 6px; border-bottom: 1px solid #eaeef2; }
  td.num, th.num { text-align: right; font-family: monospace; }
  .tabla-box { max-height: 62vh; overflow-y: auto; }
  .errtxt { color: #cf222e; font-weight: 600; }
</style>
</head>
<body>
<h1>Telemetria UDP + HTTPS (CPLab)</h1>
<div class="barra">
  <label>PLC <input id="ip" size="13"></label>
  <label>Usuario <input id="user" size="10" placeholder="pasarela"></label>
  <label>Clave <input id="pass" type="password" size="10"></label>
  <button class="pri" onclick="cargarCatalogo()">Cargar catalogo (HTTPS)</button>
  <span class="stat" id="st_ranuras">Ranuras: 0/256</span>
  <span class="stat" id="st_pkts">Pkts: 0 | Perd: 0 | Dup: 0</span>
  <span class="stat" id="st_real">Real: -</span>
  <button onclick="api('/api/reset', {})">Reiniciar contadores</button>
</div>
<div id="aviso" class="aviso"></div>

<div class="grid">
  <div class="panel">
    <div class="fila">
      <input id="q" style="flex:1" placeholder="Buscar variable, tipo o direccion..." oninput="pintarCatalogo()">
      <label>Periodo (ms) <input id="per_def" type="number" min="0" max="65535" value="100" style="width:72px"></label>
    </div>
    <div class="fila" id="chips"></div>
    <div class="fila">
      <button class="pri" onclick="anadirFiltradas(false)">Anadir filtradas</button>
      <button onclick="anadirFiltradas(true)">Probar 256 ranuras</button>
      <span id="cat_info" style="font-size:12px;color:#57606a">Sin catalogo</span>
    </div>
    <div class="fila">
      <input id="dir_directa" style="flex:1" placeholder="Direccion directa: I0.0, DB2.DBD2:real...">
      <button onclick="anadirDirecta()">Anadir directa</button>
    </div>
    <div class="lista" id="lista_cat"></div>
  </div>

  <div class="panel">
    <div class="fila">
      <span>Barrido ms:</span>
      <button class="chip" onclick="periodoTodas(100)">100</button>
      <button class="chip" onclick="periodoTodas(50)">50</button>
      <button class="chip" onclick="periodoTodas(20)">20</button>
      <button class="chip" onclick="periodoTodas(10)">10</button>
      <button class="chip" onclick="periodoTodas(5)">5</button>
      <button class="chip" onclick="periodoTodas(1)">1</button>
      <button class="chip" onclick="periodoTodas(0)">0</button>
      <input id="per_todas" type="number" min="0" max="65535" value="50" style="width:68px">
      <button onclick="periodoTodas(document.getElementById('per_todas').value)">Aplicar</button>
      <button class="pel" onclick="quitarTodas()">Quitar todas</button>
    </div>
    <div class="tabla-box">
      <table>
        <thead><tr><th>Id</th><th>Variable</th><th class="num">Valor</th><th class="num">Pedido</th><th class="num">Real</th><th class="num">Muestras</th><th></th></tr></thead>
        <tbody id="tbody"></tbody>
      </table>
    </div>
  </div>
</div>

<script>
let catalogo = [];
let activas = new Set();
let filtroRaiz = "TODOS";

function msg(texto, esError) {
  const el = document.getElementById("aviso");
  if (!texto) { el.className = "aviso"; el.textContent = ""; return; }
  el.className = "aviso " + (esError ? "err" : "ok");
  el.textContent = texto;
}

async function api(ruta, cuerpo) {
  const opt = cuerpo !== undefined
    ? { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(cuerpo) }
    : {};
  const r = await fetch(ruta, opt);
  const d = await r.json();
  if (!r.ok) { msg(d.error || "Error", true); throw new Error(d.error); }
  return d;
}

function periodoDef() { return Math.max(0, Math.min(65535, parseInt(document.getElementById("per_def").value || "100", 10))); }

async function cargarCatalogo() {
  msg("Consultando catalogo HTTPS al PLC...", false);
  const res = await api("/api/catalogo", {
    ip: document.getElementById("ip").value.trim(),
    usuario: document.getElementById("user").value.trim(),
    clave: document.getElementById("pass").value
  });
  catalogo = res.catalogo;
  pintarChips();
  pintarCatalogo();
  msg("Catalogo cargado: " + catalogo.length + " variables.", false);
}

function raizDe(nombre) {
  const i = nombre.indexOf(".");
  return i === -1 ? "Tags I/Q/M" : nombre.slice(0, i);
}

function pintarChips() {
  const raices = ["TODOS", ...Array.from(new Set(catalogo.map(e => raizDe(e.nombre))))];
  const box = document.getElementById("chips");
  box.innerHTML = "";
  for (const r of raices) {
    const b = document.createElement("button");
    b.className = "chip" + (filtroRaiz === r ? " act" : "");
    b.textContent = r;
    b.onclick = () => { filtroRaiz = r; pintarChips(); pintarCatalogo(); };
    box.appendChild(b);
  }
}

function filtradas() {
  const terminos = document.getElementById("q").value.trim().toLowerCase().split(/\\s+/).filter(Boolean);
  return catalogo.filter(e => {
    if (filtroRaiz !== "TODOS" && raizDe(e.nombre) !== filtroRaiz) return false;
    const txt = (e.nombre + " " + e.tipo + " " + e.dir).toLowerCase();
    return terminos.every(t => txt.includes(t));
  });
}

function pintarCatalogo() {
  const list = filtradas();
  document.getElementById("cat_info").textContent = list.length + " de " + catalogo.length + " variables";
  const box = document.getElementById("lista_cat");
  box.innerHTML = "";
  const tope = list.slice(0, 300);
  for (const e of tope) {
    const row = document.createElement("label");
    row.className = "item";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = activas.has(e.nombre);
    cb.onchange = async () => {
      if (cb.checked) await api("/api/sub", { nombre: e.nombre, periodo: periodoDef() });
      else await api("/api/quitar", { nombre: e.nombre });
      refrescar();
    };
    const s1 = document.createElement("span"); s1.className = "nom"; s1.textContent = e.nombre;
    const s2 = document.createElement("span"); s2.className = "meta"; s2.textContent = e.tipo + " " + e.dir;
    row.append(cb, s1, s2);
    box.appendChild(row);
  }
  if (list.length > 300) {
    const av = document.createElement("div");
    av.className = "item";
    av.textContent = "... mostrando 300 de " + list.length + " (filtra para acotar o pulsa 'Anadir filtradas')";
    box.appendChild(av);
  }
}

async function anadirFiltradas(llenar256) {
  const list = (llenar256 ? catalogo : filtradas()).slice(0, 256).map(e => e.nombre);
  if (!list.length) { msg("Carga primero el catalogo o ajusta el filtro.", true); return; }
  const res = await api("/api/sub_lote", { nombres: list, periodo: periodoDef() });
  msg("Anadidas " + res.anadidas + " variables" + (res.omitidas ? " (" + res.omitidas + " fuera: max 256)" : ""), false);
  refrescar();
}

async function anadirDirecta() {
  const el = document.getElementById("dir_directa");
  if (!el.value.trim()) return;
  await api("/api/sub", { nombre: el.value.trim(), periodo: periodoDef() });
  el.value = "";
  msg("", false);
  refrescar();
}

async function periodoTodas(ms) {
  await api("/api/periodo", { periodo: parseInt(ms, 10) });
  refrescar();
}

async function quitarTodas() {
  await api("/api/quitar", { todas: true });
  refrescar();
}

async function refrescar() {
  try {
    const st = await api("/api/estado");
    if (!document.getElementById("ip").value) document.getElementById("ip").value = st.ip;
    document.getElementById("st_ranuras").textContent = "Ranuras: " + st.ranuras + "/" + st.max_ranuras;
    document.getElementById("st_pkts").textContent = "Pkts: " + st.paquetes + " | Perd: " + st.perdidos + " | Dup: " + st.duplicados;
    document.getElementById("st_real").textContent = st.real_min === null
      ? "Real: -"
      : "Real min/med/max: " + st.real_min + "/" + st.real_med + "/" + st.real_max + " ms";

    const nuevas = new Set(st.subs.map(s => s.nombre));
    const cambio = nuevas.size !== activas.size || [...nuevas].some(n => !activas.has(n));
    activas = nuevas;
    if (cambio) pintarCatalogo();

    if (document.activeElement && document.activeElement.dataset && document.activeElement.dataset.edit === "1") return;
    const tb = document.getElementById("tbody");
    tb.innerHTML = "";
    for (const s of st.subs) {
      const tr = document.createElement("tr");
      const tdId = document.createElement("td"); tdId.textContent = s.id;
      const tdNom = document.createElement("td"); tdNom.className = "nom"; tdNom.textContent = s.nombre;
      const tdVal = document.createElement("td"); tdVal.className = "num" + (s.error ? " errtxt" : ""); tdVal.textContent = s.valor;
      const tdPer = document.createElement("td"); tdPer.className = "num";
      const inp = document.createElement("input");
      inp.type = "number"; inp.min = 0; inp.max = 65535; inp.value = s.periodo; inp.style.width = "64px";
      inp.dataset.edit = "1";
      inp.onchange = async () => { await api("/api/sub", { nombre: s.nombre, periodo: parseInt(inp.value || "0", 10) }); inp.blur(); refrescar(); };
      tdPer.appendChild(inp);
      const tdReal = document.createElement("td"); tdReal.className = "num"; tdReal.textContent = s.real === null ? "-" : s.real + " ms";
      const tdM = document.createElement("td"); tdM.className = "num"; tdM.textContent = s.muestras;
      const tdB = document.createElement("td");
      const b = document.createElement("button"); b.textContent = "x";
      b.onclick = async () => { await api("/api/quitar", { nombre: s.nombre }); refrescar(); };
      tdB.appendChild(b);
      tr.append(tdId, tdNom, tdVal, tdPer, tdReal, tdM, tdB);
      tb.appendChild(tr);
    }
  } catch (_) {}
}

(async () => {
  try {
    const res = await api("/api/catalogo");
    catalogo = res.catalogo || [];
    pintarChips();
    pintarCatalogo();
  } catch (_) {}
  await refrescar();
  setInterval(refrescar, 200);
})();
</script>
</body>
</html>
"""


def crear_servidor_http(pasarela, host="127.0.0.1", puerto=PUERTO_WEB):
    class Manejador(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _responder(self, codigo, tipo, cuerpo):
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def _json(self, codigo, obj):
            self._responder(codigo, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

        def do_GET(self):
            if self.path == "/":
                self._responder(200, "text/html; charset=utf-8", HTML.encode("utf-8"))
            elif self.path == "/api/estado":
                self._json(200, pasarela.estado())
            elif self.path == "/api/catalogo":
                self._json(200, {"catalogo": pasarela.lista_catalogo()})
            else:
                self._json(404, {"error": "no encontrado"})

        def do_POST(self):
            try:
                largo = int(self.headers.get("Content-Length", "0"))
                datos = json.loads(self.rfile.read(largo) or b"{}")
                if self.path == "/api/catalogo":
                    total = pasarela.cargar_catalogo(
                        datos.get("ip") or pasarela.ip,
                        datos.get("usuario", ""),
                        datos.get("clave", ""),
                    )
                    self._json(200, {"total": total, "catalogo": pasarela.lista_catalogo()})
                elif self.path == "/api/sub":
                    pasarela.poner(datos["nombre"], int(datos.get("periodo", 100)))
                    self._json(200, {"ok": True})
                elif self.path == "/api/sub_lote":
                    res = pasarela.poner_varias(datos.get("nombres", []), int(datos.get("periodo", 100)))
                    self._json(200, res)
                elif self.path == "/api/periodo":
                    pasarela.cambiar_periodo_todas(int(datos["periodo"]))
                    self._json(200, {"ok": True})
                elif self.path == "/api/quitar":
                    if datos.get("todas"):
                        pasarela.quitar_todas()
                    else:
                        pasarela.quitar(datos.get("nombre", ""))
                    self._json(200, {"ok": True})
                elif self.path == "/api/reset":
                    pasarela.reset_stats()
                    self._json(200, {"ok": True})
                else:
                    self._json(404, {"error": "no encontrado"})
            except (KeyError, ValueError, RuntimeError) as e:
                self._json(400, {"error": str(e)})
            except OSError as e:
                self._json(502, {"error": str(e)})

    return ThreadingHTTPServer((host, puerto), Manejador)


def main():
    ip = sys.argv[1] if len(sys.argv) > 1 else PLC
    pasarela = Pasarela(ip=ip)
    pasarela.iniciar_udp()
    http = crear_servidor_http(pasarela)
    url = f"http://127.0.0.1:{PUERTO_WEB}"
    print(f"Interfaz web lista en {url} (PLC {ip}:{PUERTO}). Ctrl+C para salir.")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        http.server_close()
        pasarela.detener()


if __name__ == "__main__":
    main()
